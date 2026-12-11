from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
from types import MappingProxyType

import pytest

from app.orchestration_runtime import serialization
from app.orchestration_runtime.errors import RuntimeContractError


class Label(str, Enum):
    TEST = "метка"


@dataclass(frozen=True)
class Record:
    label: Label
    created: datetime
    numbers: tuple
    flags: frozenset


def test_canonical_bytes_and_fingerprint_for_supported_values():
    record = Record(
        label=Label.TEST,
        created=datetime(2026, 12, 9, 15, tzinfo=timezone(timedelta(hours=3))),
        numbers=(-(2**63), 2**63 - 1, -0.0),
        flags=frozenset({True, "🙂"}),
    )
    value = MappingProxyType({"record": record, "empty": [None, False]})
    expected = (
        '{"empty":[null,false],"record":{"created":"2026-12-09T12:00:00+00:00",'
        '"flags":["🙂",true],"label":"метка","numbers":[-9223372036854775808,9223372036854775807,-0.0]}}'
    )
    assert serialization.canonical(serialization.bounded(value)) == expected
    assert serialization.fingerprint(value) == hashlib.sha256(expected.encode("utf-8")).hexdigest()


class StringSubclass(str):
    pass


class IntegerSubclass(int):
    pass


@pytest.mark.parametrize(("value", "error"), [
    (2**63, "integer out of range"),
    (-(2**63) - 1, "integer out of range"),
    (float("inf"), "non-finite JSON"),
    (float("-inf"), "non-finite JSON"),
    (float("nan"), "non-finite JSON"),
    ("x\x00y", "invalid JSON Unicode"),
    ("\ufffd\ud800🙂", "invalid JSON Unicode"),
    ("\udfff", "invalid JSON Unicode"),
    (StringSubclass("text"), "unsupported JSON value"),
    (IntegerSubclass(1), "unsupported JSON value"),
    ({StringSubclass("key"): "value"}, "non-string JSON key"),
    (datetime(2026, 12, 9), "naive timestamp"),
])
@pytest.mark.parametrize("operation", [serialization.bounded, serialization.fingerprint])
def test_bounded_and_fingerprint_keep_the_same_value_validation(operation, value, error):
    with pytest.raises(RuntimeContractError, match=error):
        operation(value)


@pytest.mark.parametrize("operation", [serialization.bounded, serialization.fingerprint])
def test_bounded_and_fingerprint_enforce_utf8_bytes_and_nesting(monkeypatch, operation):
    value = "Я🙂"
    with monkeypatch.context() as measured:
        measured.setattr(serialization, "MAX_BYTES", len(f'"{value}"'.encode("utf-8")))
        operation(value)
        measured.setattr(serialization, "MAX_BYTES", serialization.MAX_BYTES - 1)
        with pytest.raises(RuntimeContractError, match="serialization byte limit exceeded"):
            operation(value)

    value = None
    for _ in range(serialization.MAX_DEPTH):
        value = [value]
    operation(value)
    with pytest.raises(RuntimeContractError, match="serialization depth exceeded"):
        operation([value])
