"""Agente de ventas: Claude + herramientas del negocio (bucle manual de tool use)."""

from __future__ import annotations

import json
import logging
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import anthropic

from .business import Business, build_system_prompt
from .db import Database
from .sales import OrderError, SalesService

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 8
FALLBACK_REPLY = (
    "Disculpá, tuve un problema para responder. ¿Podés repetirme tu consulta? "
    "Si preferís, también podés escribirnos a nuestro contacto."
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "buscar_productos",
        "description": (
            "Busca en el catálogo del negocio y devuelve productos con precio, stock y "
            "opciones disponibles. Pasá una cadena vacía para listar todo el catálogo."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "consulta": {
                    "type": "string",
                    "description": "Palabras clave (por ejemplo 'etiopía', 'prensa', 'regalo') o '' para todo.",
                }
            },
            "required": ["consulta"],
            "additionalProperties": False,
        },
    },
    {
        "name": "crear_pedido",
        "description": (
            "Crea el pedido y genera el cobro. El sistema calcula precios y envío desde el "
            "catálogo y muestra al cliente un QR de pago automáticamente. Usala solo cuando "
            "el cliente confirmó productos, cantidades, opciones, entrega, nombre y dirección."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "producto_id": {"type": "string", "description": "ID del catálogo, ej. CAF-001"},
                            "cantidad": {"type": "integer"},
                            "opcion": {
                                "type": "string",
                                "description": "Opción elegida si el producto tiene opciones; '' si no aplica.",
                            },
                        },
                        "required": ["producto_id", "cantidad", "opcion"],
                        "additionalProperties": False,
                    },
                },
                "nombre_cliente": {"type": "string"},
                "entrega": {"type": "string", "enum": ["envio", "retiro"]},
                "direccion": {"type": "string", "description": "Dirección de envío; '' si es retiro."},
            },
            "required": ["items", "nombre_cliente", "entrega", "direccion"],
            "additionalProperties": False,
        },
    },
    {
        "name": "consultar_pago",
        "description": (
            "Verifica con el proveedor de pagos el estado real de un pedido "
            "(pendiente, pagado, vencido o rechazado)."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"pedido_id": {"type": "string"}},
            "required": ["pedido_id"],
            "additionalProperties": False,
        },
    },
]


@dataclass
class ChatResult:
    reply: str
    attachments: list[dict[str, Any]] = field(default_factory=list)


class SalesAgent:
    def __init__(
        self,
        client: anthropic.Anthropic,
        db: Database,
        business: Business,
        sales: SalesService,
        model: str,
        effort: str = "medium",
    ):
        self.client = client
        self.db = db
        self.biz = business
        self.sales = sales
        self.model = model
        self.effort = effort
        self.system = build_system_prompt(business)
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)

    # ------------------------------------------------------------------
    def chat(self, conversation_id: str, user_text: str) -> ChatResult:
        # Un mensaje a la vez por conversación, para no mezclar el historial.
        with self._locks[conversation_id]:
            return self._chat(conversation_id, user_text)

    def _chat(self, conversation_id: str, user_text: str) -> ChatResult:
        history = self.db.get_messages(conversation_id)
        new_msgs: list[dict[str, Any]] = [{"role": "user", "content": user_text}]

        # Si un pago se acreditó (o venció) desde el último turno, se le avisa al bot
        # con un mensaje de sistema a mitad de conversación (no rompe el caché).
        notice = self._status_notice(conversation_id)
        if notice:
            new_msgs.append({"role": "system", "content": notice})

        attachments: list[dict[str, Any]] = []
        for _ in range(MAX_TOOL_ROUNDS):
            try:
                response = self.client.beta.messages.create(
                    model=self.model,
                    max_tokens=16000,
                    system=self.system,
                    tools=TOOLS,
                    messages=history + new_msgs,
                    output_config={"effort": self.effort},
                    cache_control={"type": "ephemeral"},
                    # Si el modelo declina por un falso positivo de seguridad, la API
                    # reintenta con un modelo de respaldo dentro de la misma llamada.
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                )
            except anthropic.RateLimitError:
                log.warning("Rate limit de la API de Claude")
                return self._finish(conversation_id, new_msgs, FALLBACK_REPLY, attachments, persist=False)
            except anthropic.APIStatusError as e:
                log.error("Error de la API de Claude %s: %s", e.status_code, e.message)
                return self._finish(conversation_id, new_msgs, FALLBACK_REPLY, attachments, persist=False)
            except anthropic.APIConnectionError:
                log.error("Sin conexión con la API de Claude")
                return self._finish(conversation_id, new_msgs, FALLBACK_REPLY, attachments, persist=False)
            except TypeError as e:
                # El SDK lanza TypeError si no encuentra credenciales.
                log.error(
                    "No hay credenciales de Claude: configurá ANTHROPIC_API_KEY en .env "
                    "o ejecutá `ant auth login` (%s)", e
                )
                return self._finish(conversation_id, new_msgs, FALLBACK_REPLY, attachments, persist=False)

            if response.stop_reason == "refusal":
                reply = f"Solo puedo ayudarte con consultas y compras de {self.biz.nombre}."
                new_msgs.append({"role": "assistant", "content": reply})
                return self._finish(conversation_id, new_msgs, reply, attachments)

            if response.stop_reason == "max_tokens":
                # Respuesta cortada (posible tool_use incompleto): no se guarda.
                return self._finish(conversation_id, new_msgs, FALLBACK_REPLY, attachments, persist=False)

            content = [b.to_dict() for b in response.content]
            new_msgs.append({"role": "assistant", "content": content})

            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason != "tool_use" or not tool_uses:
                text = "\n".join(b.text for b in response.content if b.type == "text").strip()
                return self._finish(conversation_id, new_msgs, text or FALLBACK_REPLY, attachments)

            results = []
            for tu in tool_uses:
                output, is_error, attachment = self._run_tool(conversation_id, tu.name, tu.input)
                if attachment:
                    attachments.append(attachment)
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": json.dumps(output, ensure_ascii=False),
                        "is_error": is_error,
                    }
                )
            # Todos los resultados juntos en un solo mensaje de usuario.
            new_msgs.append({"role": "user", "content": results})

        log.warning("Se alcanzó el máximo de rondas de herramientas en %s", conversation_id)
        return self._finish(conversation_id, new_msgs, FALLBACK_REPLY, attachments, persist=False)

    # ------------------------------------------------------------------
    def _finish(
        self,
        conversation_id: str,
        new_msgs: list[dict[str, Any]],
        reply: str,
        attachments: list[dict[str, Any]],
        persist: bool = True,
    ) -> ChatResult:
        if not persist:
            # Se guarda solo el texto del cliente para no perder contexto, sin turnos incompletos.
            new_msgs = [m for m in new_msgs if m["role"] == "user" and isinstance(m["content"], str)]
        for m in new_msgs:
            self.db.add_message(conversation_id, m["role"], m["content"])
        return ChatResult(reply=reply, attachments=attachments)

    def _status_notice(self, conversation_id: str) -> str | None:
        changed = self.db.orders_to_notify(conversation_id)
        if not changed:
            return None
        lines = []
        for o in changed:
            lines.append(f"- Pedido {o['id']} ({self.biz.fmt(o['total'])}): estado {o['status']}.")
            self.db.update_order(o["id"], notified_status=o["status"])
        return "Actualización automática del sistema de pagos:\n" + "\n".join(lines)

    def _run_tool(
        self, conversation_id: str, name: str, args: dict[str, Any]
    ) -> tuple[Any, bool, dict[str, Any] | None]:
        try:
            if name == "buscar_productos":
                found = self.sales.search_products(str(args.get("consulta", "")))
                return ({"productos": found} if found else {"productos": [], "nota": "Sin resultados"}), False, None

            if name == "crear_pedido":
                order = self.sales.create_order(
                    conversation_id=conversation_id,
                    items=list(args.get("items") or []),
                    customer_name=str(args.get("nombre_cliente", "")),
                    delivery=str(args.get("entrega", "")),
                    address=str(args.get("direccion", "")),
                )
                public = self.sales.public_order(order)
                attachment = {"tipo": "qr_pago", **self.sales.public_order(order, with_qr=True)}
                public["nota"] = "El QR de pago ya se le muestra al cliente debajo de tu mensaje."
                return public, False, attachment

            if name == "consultar_pago":
                pedido_id = str(args.get("pedido_id", "")).strip()
                order = self.db.get_order(pedido_id)
                # Un cliente solo puede consultar pedidos de su propia conversación.
                if not order or order["conversation_id"] != conversation_id:
                    return {"error": "No encontré ese pedido en esta conversación."}, True, None
                order = self.sales.verify(pedido_id) or order
                if order["status"] != "pendiente":
                    self.db.update_order(pedido_id, notified_status=order["status"])
                info = self.sales.public_order(order)
                if order.get("ultimo_chequeo"):
                    info["ultimo_chequeo"] = order["ultimo_chequeo"]
                return info, False, None

            return {"error": f"Herramienta desconocida: {name}"}, True, None
        except OrderError as e:
            return {"error": str(e)}, True, None
        except Exception:
            log.exception("Fallo la herramienta %s", name)
            return {"error": "Error interno. Pedile al cliente que intente de nuevo en un momento."}, True, None
