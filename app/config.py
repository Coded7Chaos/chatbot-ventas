"""Configuración leída de variables de entorno (.env)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    # Claude
    claude_model: str = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
    claude_effort: str = os.getenv("CLAUDE_EFFORT", "medium")

    # Negocio y datos
    business_file: Path = Path(os.getenv("BUSINESS_FILE", ROOT / "config" / "negocio.yaml"))
    database_path: Path = Path(os.getenv("DATABASE_PATH", ROOT / "data" / "ventas.db"))

    # URL pública de este servidor (necesaria para webhooks y el QR del modo mock)
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")

    # Pagos
    payment_provider: str = os.getenv("PAYMENT_PROVIDER", "mock")  # mock | mercadopago
    mp_access_token: str = os.getenv("MP_ACCESS_TOKEN", "")
    mp_webhook_secret: str = os.getenv("MP_WEBHOOK_SECRET", "")

    # Cada cuántos segundos se consultan los pagos pendientes (respaldo del webhook)
    reconcile_interval_seconds: int = int(os.getenv("RECONCILE_INTERVAL_SECONDS", "15"))


settings = Settings()
