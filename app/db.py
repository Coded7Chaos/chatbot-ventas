"""Persistencia en SQLite: conversaciones y pedidos."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,          -- JSON (str o lista de bloques)
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    delivery TEXT NOT NULL,          -- envio | retiro
    address TEXT,
    items TEXT NOT NULL,             -- JSON
    subtotal REAL NOT NULL,
    shipping REAL NOT NULL,
    total REAL NOT NULL,
    currency TEXT NOT NULL,
    status TEXT NOT NULL,            -- pendiente | pagado | rechazado | vencido
    provider TEXT NOT NULL,
    provider_ref TEXT,               -- id de preferencia/orden en el proveedor
    payment_url TEXT,
    payment_id TEXT,                 -- id del pago aprobado en el proveedor
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    paid_at REAL,
    notified_status TEXT             -- último estado ya informado al bot
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    # --- Conversaciones -------------------------------------------------
    def add_message(self, conversation_id: str, role: str, content: Any) -> None:
        with self.conn() as c:
            c.execute(
                "INSERT INTO messages (conversation_id, role, content, created_at) VALUES (?,?,?,?)",
                (conversation_id, role, json.dumps(content, ensure_ascii=False), time.time()),
            )

    def get_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT role, content FROM messages WHERE conversation_id=? ORDER BY id",
                (conversation_id,),
            ).fetchall()
        return [{"role": r["role"], "content": json.loads(r["content"])} for r in rows]

    # --- Pedidos --------------------------------------------------------
    def create_order(self, **fields: Any) -> dict[str, Any]:
        order_id = fields.pop("id", None) or "PED-" + uuid.uuid4().hex[:10].upper()
        now = time.time()
        data = {
            "id": order_id,
            "status": "pendiente",
            "created_at": now,
            **fields,
        }
        data["items"] = json.dumps(data["items"], ensure_ascii=False)
        cols = ",".join(data)
        marks = ",".join("?" for _ in data)
        with self.conn() as c:
            c.execute(f"INSERT INTO orders ({cols}) VALUES ({marks})", tuple(data.values()))
        return self.get_order(order_id)  # type: ignore[return-value]

    def update_order(self, order_id: str, **fields: Any) -> None:
        sets = ",".join(f"{k}=?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE orders SET {sets} WHERE id=?", (*fields.values(), order_id))

    def mark_paid(self, order_id: str, payment_id: str) -> bool:
        """Marca como pagado solo si seguía pendiente (idempotente). Devuelve True si cambió."""
        with self.conn() as c:
            cur = c.execute(
                "UPDATE orders SET status='pagado', payment_id=?, paid_at=? "
                "WHERE id=? AND status IN ('pendiente','vencido','rechazado')",
                (payment_id, time.time(), order_id),
            )
            return cur.rowcount > 0

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        return _order(row) if row else None

    def find_order_by_ref(self, provider_ref: str) -> dict[str, Any] | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM orders WHERE provider_ref=?", (provider_ref,)).fetchone()
        return _order(row) if row else None

    def orders_for_conversation(self, conversation_id: str) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT * FROM orders WHERE conversation_id=? ORDER BY created_at",
                (conversation_id,),
            ).fetchall()
        return [_order(r) for r in rows]

    def orders_to_notify(self, conversation_id: str) -> list[dict[str, Any]]:
        """Pedidos cuyo estado cambió desde la última vez que se le avisó al bot."""
        with self.conn() as c:
            rows = c.execute(
                "SELECT * FROM orders WHERE conversation_id=? AND status!='pendiente' "
                "AND (notified_status IS NULL OR notified_status!=status)",
                (conversation_id,),
            ).fetchall()
        return [_order(r) for r in rows]

    def pending_orders(self) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM orders WHERE status='pendiente'").fetchall()
        return [_order(r) for r in rows]


def _order(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["items"] = json.loads(d["items"])
    return d
