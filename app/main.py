"""Servidor web: API del chat, webhooks de pago y widget estático."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re
import uuid
from typing import Any
from urllib.parse import parse_qs

import anthropic
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import SalesAgent
from .business import load_business
from .config import ROOT, settings
from .db import Database
from .payments import WebhookRejected, get_provider
from .payments.mock import MockProvider
from .sales import SalesService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("chatbot")

CONV_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class ChatIn(BaseModel):
    conversation_id: str | None = None
    message: str = Field(min_length=1, max_length=2000)


def build_app(
    db: Database | None = None,
    sales: SalesService | None = None,
    agent: SalesAgent | None = None,
    reconcile: bool = True,
) -> FastAPI:
    business = load_business(settings.business_file)
    db = db or Database(settings.database_path)
    sales = sales or SalesService(db, business, get_provider(settings))
    agent = agent or SalesAgent(
        client=anthropic.Anthropic(),
        db=db,
        business=business,
        sales=sales,
        model=settings.claude_model,
        effort=settings.claude_effort,
    )

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(_reconciler(sales)) if reconcile else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title=f"Chatbot de ventas - {business.nombre}", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(ROOT / "static" / "index.html")

    @app.get("/api/info")
    def info() -> dict[str, Any]:
        return {"nombre": business.nombre, "descripcion": business.raw.get("descripcion", "")}

    @app.post("/api/chat")
    async def chat(body: ChatIn) -> dict[str, Any]:
        conv = body.conversation_id
        if not conv or not CONV_ID_RE.match(conv):
            conv = uuid.uuid4().hex
        result = await run_in_threadpool(agent.chat, conv, body.message.strip())
        return {"conversation_id": conv, "reply": result.reply, "attachments": result.attachments}

    @app.get("/api/orders/{order_id}")
    async def order_status(order_id: str, conversation_id: str) -> dict[str, Any]:
        order = db.get_order(order_id)
        if not order or order["conversation_id"] != conversation_id:
            raise HTTPException(404, "Pedido no encontrado")
        if order["status"] == "pendiente":
            order = await run_in_threadpool(sales.verify, order_id) or order
        data = sales.public_order(order)
        if order["status"] == "pagado":
            data["mensaje"] = (
                f"✅ ¡Pago recibido! Tu pedido {order['id']} por {data['total']} está confirmado. "
                + (
                    "Te avisaremos cuando salga el envío."
                    if order["delivery"] == "envio"
                    else "Te avisamos cuando esté listo para retirar."
                )
            )
        elif order["status"] == "vencido":
            data["mensaje"] = "⌛ El QR de pago venció. Si querés, te genero uno nuevo."
        return data

    @app.post("/webhooks/mercadopago")
    async def mp_webhook(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        try:
            order_ids = await run_in_threadpool(
                sales.provider.order_ids_from_webhook,
                {k.lower(): v for k, v in request.headers.items()},
                dict(request.query_params),
                body if isinstance(body, dict) else {},
            )
        except WebhookRejected as e:
            log.warning("Webhook rechazado: %s", e)
            raise HTTPException(401, "firma inválida") from e
        except Exception:
            log.exception("Error procesando webhook")
            # 500 => Mercado Pago reintenta más tarde.
            raise HTTPException(500, "error") from None
        for oid in order_ids:
            await run_in_threadpool(sales.verify, oid)
        return JSONResponse({"ok": True})

    # --- Simulador de pagos (solo PAYMENT_PROVIDER=mock) ----------------
    if isinstance(sales.provider, MockProvider):
        mock: MockProvider = sales.provider

        @app.get("/dev/pagar/{ref}", response_class=HTMLResponse)
        def mock_checkout(ref: str) -> str:
            p = mock.payments.get(ref)
            if not p:
                raise HTTPException(404, "Cobro inexistente")
            total = html.escape(business.fmt(p["amount"]))
            ref_e = html.escape(ref)
            return f"""<!doctype html><meta name=viewport content="width=device-width">
<title>Pago simulado</title>
<body style="font-family:system-ui;max-width:420px;margin:40px auto;text-align:center">
<h2>Pago simulado</h2><p>Pedido {html.escape(p['order_id'])}</p><h1>{total}</h1>
<p>Estado: <b id=s>{html.escape(p['status'])}</b></p>
<form method=post action="/dev/pagar/{ref_e}"><button name=r value=aprobado style="font-size:18px;padding:12px 24px">Pagar</button>
<button name=r value=rechazado style="font-size:18px;padding:12px 24px">Rechazar</button></form>
<p style="color:#888">Modo desarrollo: no se cobra dinero real.</p></body>"""

        @app.post("/dev/pagar/{ref}", response_class=HTMLResponse)
        async def mock_pay(ref: str, request: Request) -> str:
            form = parse_qs((await request.body()).decode())
            status = "rechazado" if form.get("r") == ["rechazado"] else "aprobado"
            p = mock.simulate(ref, status)
            if not p:
                raise HTTPException(404, "Cobro inexistente")
            await run_in_threadpool(sales.verify, p["order_id"])
            msg = "¡Listo! Pago aprobado. Volvé al chat." if status == "aprobado" else "Pago rechazado."
            return f"<body style='font-family:system-ui;text-align:center;margin-top:60px'><h2>{msg}</h2></body>"

    return app


async def _reconciler(sales: SalesService) -> None:
    """Respaldo del webhook: consulta periódicamente los pagos pendientes."""
    while True:
        await asyncio.sleep(settings.reconcile_interval_seconds)
        try:
            await run_in_threadpool(sales.reconcile_pending)
        except Exception:
            log.exception("Fallo la conciliación de pagos")


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """`uvicorn app.main:app` crea la app recién al importarla (los tests usan build_app)."""
    global _app
    if name == "app":
        if _app is None:
            _app = build_app()
        return _app
    raise AttributeError(name)
