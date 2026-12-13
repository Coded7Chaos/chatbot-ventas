"""Interfaz común para proveedores de pago."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Literal, Mapping

PaymentStatus = Literal["aprobado", "pendiente", "rechazado", "sin_pago"]


@dataclass
class PaymentLink:
    provider_ref: str   # id de la preferencia/orden en el proveedor
    url: str            # se codifica en el QR; abre el checkout del proveedor


@dataclass
class PaymentCheck:
    status: PaymentStatus
    payment_id: str | None = None
    amount: float | None = None
    currency: str | None = None
    detail: str = ""


class WebhookRejected(Exception):
    """El webhook no pasó la validación de firma."""


class PaymentProvider(ABC):
    name: str

    @abstractmethod
    def create_payment(self, order: dict[str, Any], description: str) -> PaymentLink:
        """Crea el cobro en el proveedor y devuelve el enlace que va en el QR."""

    @abstractmethod
    def check(self, order: dict[str, Any]) -> PaymentCheck:
        """Consulta al proveedor si el pedido está pagado. Es la ÚNICA fuente de verdad."""

    @abstractmethod
    def order_ids_from_webhook(
        self, headers: Mapping[str, str], query: Mapping[str, str], body: dict[str, Any]
    ) -> list[str]:
        """Valida el webhook y devuelve los IDs de pedido a re-verificar.

        El contenido del webhook nunca se usa para marcar un pago: solo indica
        qué pedidos hay que volver a consultar con `check`.
        """


def amount_matches(paid: float | None, expected: float) -> bool:
    return paid is not None and paid + 0.01 >= expected
