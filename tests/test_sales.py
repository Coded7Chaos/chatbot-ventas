import hashlib
import hmac
import time

import pytest

from app.payments.base import WebhookRejected
from app.payments.mercadopago import verify_signature
from app.sales import OrderError


def _order(sales, **kw):
    args = dict(
        conversation_id="conv-1",
        items=[{"producto_id": "CAF-001", "cantidad": 2, "opcion": "molido"}],
        customer_name="Ana",
        delivery="envio",
        address="Calle 123",
    )
    args.update(kw)
    return sales.create_order(**args)


def test_total_uses_catalog_prices_and_shipping(sales):
    o = _order(sales)
    assert o["subtotal"] == 19000
    assert o["shipping"] == 3500
    assert o["total"] == 22500
    assert o["payment_url"].startswith("http://test/dev/pagar/")
    assert o["status"] == "pendiente"


def test_free_shipping_and_pickup(sales):
    o = _order(sales, items=[{"producto_id": "CAF-003", "cantidad": 2, "opcion": "en grano"}])
    assert o["shipping"] == 0  # supera gratis_desde
    o2 = _order(sales, delivery="retiro", address="")
    assert o2["shipping"] == 0 and o2["address"] is None


@pytest.mark.parametrize(
    "kw, msg",
    [
        ({"items": [{"producto_id": "NOPE", "cantidad": 1, "opcion": ""}]}, "No existe"),
        ({"items": [{"producto_id": "CAF-001", "cantidad": 1, "opcion": ""}]}, "opción"),
        ({"items": [{"producto_id": "ACC-001", "cantidad": 99, "opcion": ""}]}, "Solo hay"),
        ({"address": ""}, "dirección"),
        ({"customer_name": " "}, "nombre"),
    ],
)
def test_validation(sales, kw, msg):
    with pytest.raises(OrderError, match=msg):
        _order(sales, **kw)


def test_verify_marks_paid_only_when_provider_approves(sales, provider):
    o = _order(sales)
    assert sales.verify(o["id"])["status"] == "pendiente"
    provider.simulate(o["provider_ref"], "rechazado")
    assert sales.verify(o["id"])["status"] == "pendiente"
    provider.simulate(o["provider_ref"], "aprobado")
    paid = sales.verify(o["id"])
    assert paid["status"] == "pagado" and paid["payment_id"]


def test_pending_order_expires(sales, db):
    o = _order(sales)
    db.update_order(o["id"], expires_at=time.time() - 1)
    sales.reconcile_pending()
    assert db.get_order(o["id"])["status"] == "vencido"


def test_public_order_includes_qr(sales):
    o = _order(sales)
    pub = sales.public_order(o, with_qr=True)
    assert pub["qr_png"].startswith("data:image/png;base64,")
    assert pub["total"] == "$22.500"


def test_mercadopago_signature():
    secret, req_id, data_id, ts = "s3cr3t", "req-1", "123456", "1700000000"
    manifest = f"id:{data_id};request-id:{req_id};ts:{ts};"
    v1 = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    verify_signature(secret, f"ts={ts},v1={v1}", req_id, data_id)
    with pytest.raises(WebhookRejected):
        verify_signature(secret, f"ts={ts},v1={'0' * 64}", req_id, data_id)
    with pytest.raises(WebhookRejected):
        verify_signature(secret, "", req_id, data_id)
