from fastapi.testclient import TestClient

from app.agent import SalesAgent
from app.main import build_app

from .conftest import FakeClient, text, tool_use

ORDER_INPUT = {
    "items": [{"producto_id": "CAF-002", "cantidad": 1, "opcion": "en grano"}],
    "nombre_cliente": "Luis",
    "entrega": "retiro",
    "direccion": "",
}


def make_agent(client, db, business, sales):
    return SalesAgent(client=client, db=db, business=business, sales=sales, model="claude-opus-5-5")


def test_create_order_returns_qr_and_persists_history(db, business, sales):
    client = FakeClient(
        [
            ("tool_use", [text("Genero tu pedido."), tool_use("tu_1", "crear_pedido", ORDER_INPUT)]),
            ("end_turn", [text("Listo, el total es $11.800. Escaneá el QR para pagar.")]),
        ]
    )
    agent = make_agent(client, db, business, sales)
    res = agent.chat("conv-a", "Confirmo, lo retiro yo. Soy Luis")

    assert "Escaneá" in res.reply
    assert len(res.attachments) == 1
    qr = res.attachments[0]
    assert qr["tipo"] == "qr_pago" and qr["qr_png"].startswith("data:image/png")
    assert qr["total"] == "$11.800"

    # Solicitud con caché, fallbacks y herramientas estrictas
    first = client.calls[0]
    assert first["fallbacks"] == "default"
    assert all(t["strict"] for t in first["tools"])
    # El resultado de la herramienta vuelve al modelo con el tool_use_id correcto
    tool_msg = client.calls[1]["messages"][-1]
    assert tool_msg["content"][0]["tool_use_id"] == "tu_1"

    roles = [m["role"] for m in db.get_messages("conv-a")]
    assert roles == ["user", "assistant", "user", "assistant"]


def test_payment_notice_is_sent_on_next_turn(db, business, sales, provider):
    order = sales.create_order("conv-b", [{"producto_id": "ACC-001", "cantidad": 1, "opcion": ""}], "Eva", "retiro", "")
    provider.simulate(order["provider_ref"], "aprobado")
    sales.verify(order["id"])

    client = FakeClient([("end_turn", [text("¡Gracias! Tu pago ya está acreditado.")])])
    agent = make_agent(client, db, business, sales)
    agent.chat("conv-b", "¿Llegó mi pago?")

    msgs = client.calls[0]["messages"]
    assert msgs[-1]["role"] == "system" and "pagado" in msgs[-1]["content"]
    # No se repite el aviso en el turno siguiente
    client.script.append(("end_turn", [text("De nada")]))
    agent.chat("conv-b", "gracias")
    assert all(m["role"] != "system" for m in client.calls[1]["messages"][-1:])


def test_cannot_query_other_conversation_orders(db, business, sales):
    order = sales.create_order("otra", [{"producto_id": "ACC-001", "cantidad": 1, "opcion": ""}], "X", "retiro", "")
    client = FakeClient(
        [
            ("tool_use", [tool_use("tu_9", "consultar_pago", {"pedido_id": order["id"]})]),
            ("end_turn", [text("No encontré ese pedido.")]),
        ]
    )
    make_agent(client, db, business, sales).chat("conv-c", f"¿pagaron {order['id']}?")
    result = client.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True


def test_http_flow_with_mock_payment(db, business, sales, provider):
    client = FakeClient(
        [
            ("tool_use", [tool_use("tu_1", "crear_pedido", ORDER_INPUT)]),
            ("end_turn", [text("Total $11.800, escaneá el QR.")]),
        ]
    )
    agent = make_agent(client, db, business, sales)
    app = build_app(db=db, sales=sales, agent=agent, reconcile=False)
    with TestClient(app) as http:
        r = http.post("/api/chat", json={"message": "quiero el etiopía en grano, retiro, Luis"})
        data = r.json()
        conv = data["conversation_id"]
        order_id = data["attachments"][0]["id"]

        st = http.get(f"/api/orders/{order_id}", params={"conversation_id": conv}).json()
        assert st["estado"] == "pendiente"
        # Otra conversación no puede ver el pedido
        assert http.get(f"/api/orders/{order_id}", params={"conversation_id": "x" * 12}).status_code == 404

        ref = db.get_order(order_id)["provider_ref"]
        assert http.get(f"/dev/pagar/{ref}").status_code == 200
        http.post(f"/dev/pagar/{ref}", data={"r": "aprobado"})

        st = http.get(f"/api/orders/{order_id}", params={"conversation_id": conv}).json()
        assert st["estado"] == "pagado"
        assert "Pago recibido" in st["mensaje"]


def test_missing_credentials_returns_friendly_reply(db, business, sales):
    class NoCreds(FakeClient):
        def _create(self, **kwargs):
            raise TypeError("Could not resolve authentication method.")

    agent = make_agent(NoCreds([]), db, business, sales)
    res = agent.chat("conv-z", "Hola")
    assert "Disculpá" in res.reply
    # Se guarda el mensaje del cliente, sin turnos incompletos
    assert [m["role"] for m in db.get_messages("conv-z")] == ["user"]
