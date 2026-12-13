(() => {
  const $messages = document.getElementById("messages");
  const $form = document.getElementById("composer");
  const $input = document.getElementById("input");
  const $send = $form.querySelector("button");
  const POLL_MS = 3000;

  let conversationId = localStorage.getItem("conversation_id");
  const watching = new Map(); // order_id -> {card, timer}

  fetch("/api/info").then(r => r.json()).then(info => {
    document.getElementById("biz-name").textContent = info.nombre;
    document.getElementById("biz-desc").textContent = info.descripcion;
    document.title = `${info.nombre} · Chat`;
  });

  function scroll() { $messages.scrollTop = $messages.scrollHeight; }

  function addMessage(text, kind) {
    const el = document.createElement("div");
    el.className = `msg msg--${kind}`;
    el.textContent = text; // textContent: nunca se interpreta HTML del modelo
    $messages.appendChild(el);
    scroll();
    return el;
  }

  function addPaymentCard(order) {
    const card = document.createElement("div");
    card.className = "pay";

    const title = document.createElement("div");
    title.textContent = `Pedido ${order.id}`;
    const total = document.createElement("div");
    total.className = "pay__total";
    total.textContent = order.total;

    const items = document.createElement("ul");
    items.className = "pay__items";
    for (const it of order.items) {
      const li = document.createElement("li");
      li.textContent = `${it.cantidad} × ${it.nombre}`;
      items.appendChild(li);
    }
    if (order.envio && order.entrega === "envio") {
      const li = document.createElement("li");
      li.textContent = `Envío: ${order.envio}`;
      items.appendChild(li);
    }

    const img = document.createElement("img");
    img.alt = "Código QR de pago";
    img.src = order.qr_png;

    const btn = document.createElement("a");
    btn.className = "pay__btn";
    btn.href = order.payment_url;
    btn.target = "_blank";
    btn.rel = "noopener";
    btn.textContent = "Pagar desde este dispositivo";

    const state = document.createElement("div");
    state.className = "pay__state";
    state.textContent = `Escaneá el QR para pagar · vence en ${order.vence_en_minutos} min · esperando pago…`;

    card.append(title, total, items, img, document.createElement("br"), btn, state);
    $messages.appendChild(card);
    scroll();
    watchOrder(order.id, card, state);
  }

  function watchOrder(orderId, card, state) {
    if (watching.has(orderId)) return;
    const tick = async () => {
      try {
        const r = await fetch(`/api/orders/${encodeURIComponent(orderId)}?conversation_id=${encodeURIComponent(conversationId)}`);
        if (!r.ok) return;
        const o = await r.json();
        if (o.estado === "pagado") {
          stop();
          card.classList.add("paid");
          state.textContent = "Pago acreditado ✔";
          addMessage(o.mensaje, "status");
        } else if (o.estado === "vencido") {
          stop();
          card.classList.add("expired");
          state.textContent = "QR vencido";
          addMessage(o.mensaje, "status").classList.add("warn");
        }
      } catch (_) { /* reintenta en el próximo tick */ }
    };
    const timer = setInterval(tick, POLL_MS);
    const stop = () => { clearInterval(timer); watching.delete(orderId); };
    watching.set(orderId, { card, timer });
  }

  async function send(text) {
    addMessage(text, "user");
    const typing = addMessage("Escribiendo…", "bot");
    typing.classList.add("msg--typing");
    $send.disabled = true;
    try {
      const r = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ conversation_id: conversationId, message: text }),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const data = await r.json();
      conversationId = data.conversation_id;
      localStorage.setItem("conversation_id", conversationId);
      typing.remove();
      addMessage(data.reply, "bot");
      for (const a of data.attachments || []) {
        if (a.tipo === "qr_pago") addPaymentCard(a);
      }
    } catch (err) {
      typing.remove();
      addMessage("No pude conectarme. Probá de nuevo en un momento.", "bot");
    } finally {
      $send.disabled = false;
      $input.focus();
    }
  }

  $form.addEventListener("submit", e => {
    e.preventDefault();
    const text = $input.value.trim();
    if (!text) return;
    $input.value = "";
    send(text);
  });

  document.getElementById("reset").addEventListener("click", () => {
    localStorage.removeItem("conversation_id");
    conversationId = null;
    for (const { timer } of watching.values()) clearInterval(timer);
    watching.clear();
    $messages.innerHTML = "";
    addMessage("¡Hola! ¿En qué te puedo ayudar hoy?", "bot");
  });

  addMessage("¡Hola! ¿En qué te puedo ayudar hoy?", "bot");
})();
