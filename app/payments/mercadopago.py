"""Mercado Pago (Checkout Pro) con verificación automática del pago.

Flujo:
1. Se crea una *preferencia* con `external_reference = id del pedido`. Su
   `init_point` se codifica en el QR: el cliente lo escanea con el celular y
   paga con la app de Mercado Pago, tarjeta, etc.
2. Mercado Pago avisa por webhook (`/webhooks/mercadopago`). Se valida la firma
   `x-signature` y se re-consulta el pago en la API (nunca se confía en el cuerpo).
3. Como respaldo, un proceso en segundo plano busca pagos por
   `external_reference` para todos los pedidos pendientes.

Documentación: https://www.mercadopago.com/developers/es/docs
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Any, Mapping

import httpx2 as httpx

from .base import (
    PaymentCheck,
    PaymentLink,
    PaymentProvider,
    WebhookRejected,
    amount_matches,
)

API = "https://api.mercadopago.com"


class MercadoPagoProvider(PaymentProvider):
    name = "mercadopago"

    def __init__(self, access_token: str, webhook_secret: str, public_base_url: str):
        if not access_token:
            raise ValueError("Falta MP_ACCESS_TOKEN para usar Mercado Pago")
        self.webhook_secret = webhook_secret
        self.public_base_url = public_base_url
        self.http = httpx.Client(
            base_url=API,
            timeout=15,
            headers={"Authorization": f"Bearer {access_token}"},
        )

    # ------------------------------------------------------------------
    def create_payment(self, order: dict[str, Any], description: str) -> PaymentLink:
        items = [
            {
                "id": it["id"],
                "title": it["nombre"][:250],
                "quantity": it["cantidad"],
                "unit_price": float(it["precio_unitario"]),
                "currency_id": order["currency"],
            }
            for it in order["items"]
        ]
        if order["shipping"] > 0:
            items.append(
                {
                    "id": "ENVIO",
                    "title": "Envío",
                    "quantity": 1,
                    "unit_price": float(order["shipping"]),
                    "currency_id": order["currency"],
                }
            )
        expires = datetime.fromtimestamp(order["expires_at"], tz=timezone.utc)
        body = {
            "items": items,
            "external_reference": order["id"],
            "statement_descriptor": description[:22],
            "expires": True,
            "expiration_date_to": expires.isoformat(timespec="milliseconds"),
            "metadata": {"order_id": order["id"]},
        }
        if self.public_base_url.startswith("https://"):
            # Mercado Pago solo acepta notification_url públicas (https).
            body["notification_url"] = f"{self.public_base_url}/webhooks/mercadopago"

        r = self.http.post(
            "/checkout/preferences",
            json=body,
            headers={"X-Idempotency-Key": f"pref-{order['id']}"},
        )
        r.raise_for_status()
        data = r.json()
        url = data.get("init_point") or data.get("sandbox_init_point")
        return PaymentLink(provider_ref=data["id"], url=url)

    # ------------------------------------------------------------------
    def check(self, order: dict[str, Any]) -> PaymentCheck:
        r = self.http.get(
            "/v1/payments/search",
            params={
                "external_reference": order["id"],
                "sort": "date_created",
                "criteria": "desc",
            },
        )
        r.raise_for_status()
        results = r.json().get("results", [])
        if not results:
            return PaymentCheck(status="sin_pago")

        for p in results:
            if (
                p.get("status") == "approved"
                and p.get("currency_id") == order["currency"]
                and amount_matches(p.get("transaction_amount"), order["total"])
            ):
                return PaymentCheck(
                    status="aprobado",
                    payment_id=str(p["id"]),
                    amount=p.get("transaction_amount"),
                    currency=p.get("currency_id"),
                )
        if any(p.get("status") in ("pending", "in_process", "authorized") for p in results):
            return PaymentCheck(status="pendiente", detail="El pago está en proceso de acreditación.")
        last = results[0]
        return PaymentCheck(
            status="rechazado",
            payment_id=str(last.get("id")),
            detail=str(last.get("status_detail") or last.get("status")),
        )

    # ------------------------------------------------------------------
    def order_ids_from_webhook(
        self, headers: Mapping[str, str], query: Mapping[str, str], body: dict[str, Any]
    ) -> list[str]:
        topic = query.get("type") or query.get("topic") or body.get("type") or body.get("topic")
        data_id = query.get("data.id") or str((body.get("data") or {}).get("id") or query.get("id") or "")
        if topic not in ("payment",) or not data_id:
            return []

        if self.webhook_secret:
            verify_signature(
                secret=self.webhook_secret,
                x_signature=headers.get("x-signature", ""),
                x_request_id=headers.get("x-request-id", ""),
                data_id=data_id,
            )

        r = self.http.get(f"/v1/payments/{data_id}")
        if r.status_code == 404:
            return []
        r.raise_for_status()
        ref = r.json().get("external_reference")
        return [ref] if ref else []


def verify_signature(secret: str, x_signature: str, x_request_id: str, data_id: str) -> None:
    """Valida la cabecera `x-signature` (formato `ts=...,v1=...`) de Mercado Pago."""
    parts = dict(
        p.strip().split("=", 1) for p in x_signature.split(",") if "=" in p
    )
    ts, v1 = parts.get("ts"), parts.get("v1")
    if not ts or not v1:
        raise WebhookRejected("x-signature ausente o mal formada")
    # Si el id es alfanumérico, Mercado Pago lo firma en minúsculas.
    manifest = f"id:{data_id.lower()};request-id:{x_request_id};ts:{ts};"
    expected = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, v1):
        raise WebhookRejected("Firma inválida")
