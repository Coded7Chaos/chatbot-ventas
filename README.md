# Chatbot de ventas con cobro por QR

Asistente de ventas por chat para un negocio. Responde **solo** sobre el negocio (catálogo, precios, envíos, políticas), guía al cliente hasta la compra, **genera un QR de pago** dentro del chat y **detecta solo** cuando el pago se acreditó.

- IA: Claude (`claude-opus-5-5`) a través de la API de Anthropic, con herramientas propias.
- Pagos: Mercado Pago (Checkout Pro) y un proveedor **simulado** para probar sin dinero real.
- Backend: Python 3.11+ · FastAPI · SQLite. Frontend: widget web sin dependencias.

![Demo](docs/demo.png)

## Cómo funciona

```
Cliente ──chat──▶ /api/chat ──▶ Claude ──herramientas──▶ buscar_productos
                                                      ├─▶ crear_pedido ──▶ Mercado Pago (preferencia)
                                                      │                    └─▶ QR en el chat
                                                      └─▶ consultar_pago
Mercado Pago ──webhook──▶ /webhooks/mercadopago ──▶ re-consulta el pago en la API ──▶ pedido "pagado"
Conciliador (cada 15 s) ──▶ busca pagos de pedidos pendientes (respaldo si el webhook falla)
Widget ──consulta cada 3 s──▶ /api/orders/{id} ──▶ "✅ ¡Pago recibido!"
```

1. El bot conversa usando la información de `config/negocio.yaml`. Si le preguntan algo ajeno al negocio, lo rechaza con amabilidad.
2. Cuando el cliente confirma productos, opción, entrega y datos, el bot llama a `crear_pedido`. **El servidor** calcula el total con los precios del catálogo y el costo de envío: el modelo no puede inventar ni cambiar precios.
3. Se crea el cobro en Mercado Pago con `external_reference = id del pedido`, y su enlace se muestra como **QR** (para escanear con el celular) y como botón.
4. El pago se marca como acreditado **solo** después de consultarlo en la API de Mercado Pago (estado `approved`, misma moneda y monto ≥ total). El cuerpo del webhook nunca se usa como prueba de pago, y su firma `x-signature` se valida.
5. El widget muestra la confirmación al instante, y en el siguiente mensaje el bot recibe un aviso del sistema con el nuevo estado del pedido.

## Puesta en marcha

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Credenciales de Claude: en tu máquina, `ant auth login` (inicio de sesión desde el navegador, sin clave), o poné `ANTHROPIC_API_KEY` en `.env`.

```bash
uvicorn app.main:app --reload
```

Abrí <http://localhost:8000>. Con `PAYMENT_PROVIDER=mock`, el QR abre una página de pago simulado con los botones **Pagar** y **Rechazar**, y el chat confirma solo.

> Para escanear el QR simulado desde el celular, poné en `PUBLIC_BASE_URL` la IP de tu computadora en la red local (por ejemplo `http://192.168.0.10:8000`) y arrancá con `--host 0.0.0.0`.

### Adaptarlo a tu negocio

Editá `config/negocio.yaml`: nombre, tono, contacto, catálogo (id, precio, stock, opciones), envío, políticas y preguntas frecuentes. El bot solo sabe lo que figura ahí.

### Cobros reales con Mercado Pago

1. Creá una aplicación en <https://www.mercadopago.com/developers/panel> y copiá el **Access Token** (usá primero las credenciales de prueba).
2. Publicá el servidor con HTTPS (un hosting, o `ngrok`/`cloudflared` para probar) y poné esa URL en `PUBLIC_BASE_URL`.
3. En el panel, configurá el webhook `https://TU-DOMINIO/webhooks/mercadopago` con el evento **Pagos** y copiá la **clave secreta** en `MP_WEBHOOK_SECRET`.
4. En `.env`: `PAYMENT_PROVIDER=mercadopago` y `MP_ACCESS_TOKEN=...`. Ajustá `moneda` en `negocio.yaml` (ARS, MXN, CLP, COP, PEN, UYU, BRL).

Si el webhook no llega (servidor caído, URL mal configurada), el conciliador igual detecta el pago consultando la API cada `RECONCILE_INTERVAL_SECONDS`.

Para usar otro proveedor (Stripe, PayPal, transferencias con QR del país, etc.), implementá la interfaz `PaymentProvider` de `app/payments/base.py`: `create_payment`, `check` y `order_ids_from_webhook`.

## Estructura

```
app/
  main.py            API (chat, estado de pedidos, webhooks) y simulador de pagos
  agent.py           Claude + herramientas (bucle de tool use, avisos de pago)
  sales.py           Precios, validación de pedidos, QR y verificación de pagos
  business.py        Carga de negocio.yaml y prompt de sistema
  db.py              SQLite: conversaciones y pedidos
  payments/          base.py (interfaz) · mercadopago.py · mock.py
config/negocio.yaml  Datos del negocio
static/              Widget de chat (HTML/CSS/JS)
tests/               Pruebas con un cliente de Claude simulado
```

## Pruebas

```bash
pip install -r requirements-dev.txt
pytest
```

Las pruebas no llaman a la API de Claude ni a Mercado Pago.

## Seguridad y límites

- Precios, envío y totales se calculan en el servidor a partir del catálogo; el modelo solo elige productos y cantidades.
- Un cliente solo puede consultar los pedidos de su propia conversación.
- El texto del bot se muestra como texto plano (sin HTML) en el widget.
- Las rutas `/dev/*` existen solo con `PAYMENT_PROVIDER=mock`.
- El stock de `negocio.yaml` se valida al crear el pedido pero no se descuenta. Para descontarlo, conectá el catálogo a tu sistema de inventario.
- Antes de producción, agregá límites de solicitudes por IP en `/api/chat` (cada mensaje consume tokens de la API) y un aviso al dueño del negocio cuando entra un pago (email o WhatsApp).
