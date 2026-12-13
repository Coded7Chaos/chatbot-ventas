from __future__ import annotations

from ..config import Settings
from .base import PaymentCheck, PaymentLink, PaymentProvider, WebhookRejected


def get_provider(settings: Settings) -> PaymentProvider:
    if settings.payment_provider == "mercadopago":
        from .mercadopago import MercadoPagoProvider

        return MercadoPagoProvider(
            access_token=settings.mp_access_token,
            webhook_secret=settings.mp_webhook_secret,
            public_base_url=settings.public_base_url,
        )
    if settings.payment_provider == "mock":
        from .mock import MockProvider

        return MockProvider(public_base_url=settings.public_base_url)
    raise ValueError(f"PAYMENT_PROVIDER desconocido: {settings.payment_provider}")


__all__ = [
    "PaymentCheck",
    "PaymentLink",
    "PaymentProvider",
    "WebhookRejected",
    "get_provider",
]
