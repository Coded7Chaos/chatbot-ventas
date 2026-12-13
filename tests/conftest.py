from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.business import load_business  # noqa: E402
from app.config import ROOT  # noqa: E402
from app.db import Database  # noqa: E402
from app.payments.mock import MockProvider  # noqa: E402
from app.sales import SalesService  # noqa: E402


class Block(SimpleNamespace):
    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in vars(self).items()}


def text(t: str) -> Block:
    return Block(type="text", text=t)


def tool_use(id_: str, name: str, input_: dict[str, Any]) -> Block:
    return Block(type="tool_use", id=id_, name=name, input=input_)


class FakeClient:
    """Imita client.beta.messages.create devolviendo respuestas guionadas."""

    def __init__(self, script: list[tuple[str, list[Block]]]):
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        stop_reason, content = self.script.pop(0)
        return SimpleNamespace(stop_reason=stop_reason, content=content)


@pytest.fixture
def business():
    return load_business(ROOT / "config" / "negocio.yaml")


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "test.db")


@pytest.fixture
def provider():
    return MockProvider(public_base_url="http://test")


@pytest.fixture
def sales(db, business, provider):
    return SalesService(db, business, provider)
