"""Proveedor simulado para desarrollo y demos.

El QR apunta a `/dev/pagar/{ref}` en este mismo servidor: al abrirlo (desde el
celular o el navegador) se muestra un botón que "aprueba" el pago. El bot lo
detecta igual que con un proveedor real.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any, Mapping

from .base import PaymentCheck, PaymentLink, PaymentProvider


class MockProvider(PaymentProvider):
    name = "mock"

    def __init__(self, public_base_url: str):
        self.public_base_url = public_base_url
        self._lock = threading.Lock()
        # ref -> {"status": ..., "amount": ..., "currency": ..., "order_id": ...}
        self.payments: dict[str, dict[str, Any]] = {}

    def create_payment(self, order: dict[str, Any], description: str) -> PaymentLink:
        ref = "MOCK-" + uuid.uuid4().hex[:12]
        with self._lock:
            self.payments[ref] = {
                "status": "sin_pago",
                "amount": order["total"],
                "currency": order["currency"],
                "order_id": order["id"],
            }
        return PaymentLink(provider_ref=ref, url=f"{self.public_base_url}/dev/pagar/{ref}")

    def simulate(self, ref: str, status: str = "aprobado") -> dict[str, Any] | None:
        with self._lock:
            p = self.payments.get(ref)
            if p:
                p["status"] = status
            return p

    def check(self, order: dict[str, Any]) -> PaymentCheck:
        p = self.payments.get(order.get("provider_ref") or "")
        if not p:
            return PaymentCheck(status="sin_pago")
        return PaymentCheck(
            status=p["status"],
            payment_id=order["provider_ref"] if p["status"] == "aprobado" else None,
            amount=p["amount"],
            currency=p["currency"],
        )

    def order_ids_from_webhook(
        self, headers: Mapping[str, str], query: Mapping[str, str], body: dict[str, Any]
    ) -> list[str]:
        return []
