"""Isolate existing HTTP protocol and SQL unit tests from offline series provisioning."""
from unittest.mock import AsyncMock

from app.llm import spend_journal


def isolate_wire_test(monkeypatch):
    # Only alongside an injected fake send. W2 and journal integration tests
    # exercise the real authority, including missing permissions and recovery.
    monkeypatch.setattr(spend_journal, "standard", AsyncMock(return_value=None))
