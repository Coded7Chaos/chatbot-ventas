"""Lógica de pedidos: precios, creación del cobro con QR y verificación del pago."""

from __future__ import annotations

import base64
import io
import logging
import threading
import time
from typing import Any

import qrcode

from .business import Business
from .db import Database
from .payments import PaymentProvider

log = logging.getLogger(__name__)


class OrderError(ValueError):
    """Error de validación que se le devuelve al modelo para que lo explique."""


class SalesService:
    def __init__(self, db: Database, business: Business, provider: PaymentProvider):
        self.db = db
        self.biz = business
        self.provider = provider
        self._verify_lock = threading.Lock()

    # ------------------------------------------------------------------
    def search_products(self, query: str) -> list[dict[str, Any]]:
        q = query.strip().lower()
        out = []
        for p in self.biz.products.values():
            text = f"{p.id} {p.nombre} {p.descripcion}".lower()
            if not q or any(w in text for w in q.split()):
                out.append(
                    {
                        "id": p.id,
                        "nombre": p.nombre,
                        "descripcion": p.descripcion,
                        "precio": self.biz.fmt(p.precio),
                        "disponible": p.stock > 0,
                        "stock": p.stock,
                        "opciones": p.opciones,
                    }
                )
        return out

    # ------------------------------------------------------------------
    def create_order(
        self,
        conversation_id: str,
        items: list[dict[str, Any]],
        customer_name: str,
        delivery: str,
        address: str,
    ) -> dict[str, Any]:
        if not items:
            raise OrderError("El pedido no tiene productos.")
        if not customer_name.strip():
            raise OrderError("Falta el nombre del cliente.")
        if delivery not in ("envio", "retiro"):
            raise OrderError("La entrega debe ser 'envio' o 'retiro'.")
        if delivery == "envio" and not address.strip():
            raise OrderError("Falta la dirección de envío.")
        if delivery == "retiro" and not (self.biz.raw.get("envio") or {}).get("retiro_en_local"):
            raise OrderError("Este negocio no ofrece retiro en el local.")

        lines: list[dict[str, Any]] = []
        for it in items:
            prod = self.biz.products.get(str(it.get("producto_id", "")).strip())
            if not prod:
                raise OrderError(f"No existe el producto '{it.get('producto_id')}'. Usá buscar_productos.")
            qty = int(it.get("cantidad", 0))
            if qty < 1 or qty > 100:
                raise OrderError(f"Cantidad inválida para {prod.nombre}.")
            if qty > prod.stock:
                raise OrderError(f"Solo hay {prod.stock} unidades de {prod.nombre}.")
            option = (it.get("opcion") or "").strip()
            if prod.opciones and option not in prod.opciones:
                raise OrderError(
                    f"Para {prod.nombre} hay que elegir una opción: {', '.join(prod.opciones)}."
                )
            nombre = f"{prod.nombre} ({option})" if option else prod.nombre
            lines.append(
                {
                    "id": prod.id,
                    "nombre": nombre,
                    "cantidad": qty,
                    "precio_unitario": prod.precio,
                    "subtotal": prod.precio * qty,
                }
            )

        subtotal = sum(line["subtotal"] for line in lines)
        shipping = self.biz.shipping_cost(subtotal, delivery)
        now = time.time()
        order = self.db.create_order(
            conversation_id=conversation_id,
            customer_name=customer_name.strip(),
            delivery=delivery,
            address=address.strip() if delivery == "envio" else None,
            items=lines,
            subtotal=subtotal,
            shipping=shipping,
            total=subtotal + shipping,
            currency=self.biz.moneda,
            provider=self.provider.name,
            expires_at=now + self.biz.expira_minutos * 60,
        )

        link = self.provider.create_payment(order, description=self.biz.nombre)
        self.db.update_order(order["id"], provider_ref=link.provider_ref, payment_url=link.url)
        return self.db.get_order(order["id"])  # type: ignore[return-value]

    # ------------------------------------------------------------------
    def verify(self, order_id: str) -> dict[str, Any] | None:
        """Consulta al proveedor y actualiza el estado. Devuelve el pedido actualizado."""
        order = self.db.get_order(order_id)
        if not order:
            return None
        if order["status"] == "pagado":
            return order
        with self._verify_lock:
            try:
                check = self.provider.check(order)
            except Exception:  # red caída, proveedor con error: se reintenta luego
                log.exception("No se pudo verificar el pago de %s", order_id)
                return order
            if check.status == "aprobado" and check.payment_id:
                if self.db.mark_paid(order_id, check.payment_id):
                    log.info("Pedido %s pagado (pago %s)", order_id, check.payment_id)
            elif order["status"] == "pendiente" and time.time() > order["expires_at"]:
                self.db.update_order(order_id, status="vencido")
            order = self.db.get_order(order_id)
            if order is not None:
                order["ultimo_chequeo"] = {"estado": check.status, "detalle": check.detail}
            return order

    def reconcile_pending(self) -> None:
        for order in self.db.pending_orders():
            self.verify(order["id"])

    # ------------------------------------------------------------------
    def public_order(self, order: dict[str, Any], with_qr: bool = False) -> dict[str, Any]:
        data = {
            "id": order["id"],
            "estado": order["status"],
            "cliente": order["customer_name"],
            "entrega": order["delivery"],
            "direccion": order["address"],
            "items": order["items"],
            "subtotal": self.biz.fmt(order["subtotal"]),
            "envio": self.biz.fmt(order["shipping"]),
            "total": self.biz.fmt(order["total"]),
            "moneda": order["currency"],
            "vence_en_minutos": max(0, int((order["expires_at"] - time.time()) // 60)),
        }
        if with_qr and order.get("payment_url"):
            data["payment_url"] = order["payment_url"]
            data["qr_png"] = qr_data_url(order["payment_url"])
        return data


def qr_data_url(content: str) -> str:
    img = qrcode.make(content, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
