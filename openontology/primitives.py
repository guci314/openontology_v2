"""OpenOntology v4 Cross-Industry Standard ``Value`` Primitives (Pure PIM, Zero IO/ORM).

Provides the thin, domain-agnostic value objects shared across autonomous industry
ontologies and horizontal cross-industry Protocol Packs (RFC-0006):

* ``Money``              -- Exact ``Decimal`` monetary amount + ISO-style currency code
* ``Quantity``           -- Exact ``Decimal`` physical quantity + unit of measure
* ``DateRange``          -- Closed ``[start, end]`` calendar interval with ordering invariant
* ``ExternalIdentifier`` -- Commercial cross-org anchor (``scheme:code``; never internal UUIDs)
* ``ProtocolEnvelope``   -- Mandatory cross-organization federation metadata envelope
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from pydantic import field_validator, model_validator

from .dsl import Value


def _coerce_decimal(value: Any, *, field_name: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a numeric Decimal, not bool")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{field_name} must be finite")
        return value
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid decimal for {field_name}: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return dec


class Money(Value):
    """Immutable exact monetary value with currency safety (zero float drift)."""

    amount: Decimal
    currency: str = "CNY"

    @field_validator("amount", mode="before")
    @classmethod
    def _validate_amount(cls, v: Any) -> Decimal:
        return _coerce_decimal(v, field_name="amount")

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency(cls, v: Any) -> str:
        code = str(v or "").strip().upper()
        if len(code) < 3 or len(code) > 8 or not code.isascii() or not code.isalnum():
            raise ValueError(f"Invalid currency code: {v!r}")
        return code

    def quantized(self, places: str = "0.01") -> "Money":
        """Return a new ``Money`` rounded with ``ROUND_HALF_UP``."""
        return Money(amount=self.amount.quantize(Decimal(places), rounding=ROUND_HALF_UP), currency=self.currency)

    def _assert_same_currency(self, other: "Money") -> None:
        if self.currency != other.currency:
            raise ValueError(f"Currency mismatch: {self.currency} vs {other.currency}")

    def __add__(self, other: "Money") -> "Money":
        if not isinstance(other, Money):
            return NotImplemented
        self._assert_same_currency(other)
        return Money(amount=self.amount + other.amount, currency=self.currency)

    def __sub__(self, other: "Money") -> "Money":
        if not isinstance(other, Money):
            return NotImplemented
        self._assert_same_currency(other)
        return Money(amount=self.amount - other.amount, currency=self.currency)

    def __neg__(self) -> "Money":
        return Money(amount=-self.amount, currency=self.currency)

    def scale(self, factor: Decimal | int | str) -> "Money":
        fac = _coerce_decimal(factor, field_name="factor")
        return Money(amount=self.amount * fac, currency=self.currency)

    @property
    def is_zero(self) -> bool:
        return self.amount == Decimal("0")

    @property
    def is_negative(self) -> bool:
        return self.amount < Decimal("0")


class Quantity(Value):
    """Immutable exact physical quantity bound to a unit of measure."""

    value: Decimal
    unit: str

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, v: Any) -> Decimal:
        return _coerce_decimal(v, field_name="value")

    @field_validator("unit", mode="before")
    @classmethod
    def _validate_unit(cls, v: Any) -> str:
        u = str(v or "").strip()
        if not u or len(u) > 24:
            raise ValueError(f"Invalid unit of measure: {v!r}")
        return u

    def _assert_same_unit(self, other: "Quantity") -> None:
        if self.unit != other.unit:
            raise ValueError(f"Unit mismatch: {self.unit!r} vs {other.unit!r}")

    def __add__(self, other: "Quantity") -> "Quantity":
        if not isinstance(other, Quantity):
            return NotImplemented
        self._assert_same_unit(other)
        return Quantity(value=self.value + other.value, unit=self.unit)

    def __sub__(self, other: "Quantity") -> "Quantity":
        if not isinstance(other, Quantity):
            return NotImplemented
        self._assert_same_unit(other)
        return Quantity(value=self.value - other.value, unit=self.unit)

    @property
    def is_zero(self) -> bool:
        return self.value == Decimal("0")


class DateRange(Value):
    """Immutable closed calendar interval ``[start, end]``."""

    start: date
    end: date

    @model_validator(mode="after")
    def _check_order(self) -> "DateRange":
        if self.end < self.start:
            raise ValueError(f"DateRange end ({self.end}) must be >= start ({self.start})")
        return self

    @property
    def days_inclusive(self) -> int:
        return (self.end - self.start).days + 1

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end

    def overlaps(self, other: "DateRange") -> bool:
        return self.start <= other.end and other.start <= self.end


class ExternalIdentifier(Value):
    """Cross-organization commercial anchor (never exposes internal database UUIDs).

    Examples: ``ExternalIdentifier(scheme="uscc", code="91310000123456789A")``,
    ``ExternalIdentifier(scheme="waybill", code="WB-2026-0001")``.
    """

    scheme: str
    code: str

    @field_validator("scheme", mode="before")
    @classmethod
    def _validate_scheme(cls, v: Any) -> str:
        s = str(v or "").strip().lower()
        if not s or len(s) > 32 or not all(ch.isalnum() or ch in ("_", "-") for ch in s):
            raise ValueError(f"Invalid identifier scheme: {v!r}")
        return s

    @field_validator("code", mode="before")
    @classmethod
    def _validate_code(cls, v: Any) -> str:
        c = str(v or "").strip()
        if not c or len(c) > 128 or any(ch.isspace() for ch in c):
            raise ValueError(f"Invalid identifier code: {v!r}")
        return c

    @property
    def urn(self) -> str:
        return f"{self.scheme}:{self.code}"

    @classmethod
    def parse(cls, raw: str) -> "ExternalIdentifier":
        text = str(raw or "").strip()
        if ":" not in text:
            raise ValueError(f"ExternalIdentifier string must be '<scheme>:<code>', got {raw!r}")
        scheme, code = text.split(":", 1)
        return cls(scheme=scheme, code=code)


class ProtocolEnvelope(Value):
    """Standard metadata envelope carried on every cross-organization federation call."""

    protocol_id: str
    protocol_version: str = "1.0.0"
    idempotency_key: str
    correlation_id: str
    sender_org: str
    issued_at: datetime = datetime(2026, 1, 1, tzinfo=timezone.utc)
    commercial_ref: ExternalIdentifier | None = None

    @field_validator("protocol_id", "protocol_version", "idempotency_key", "correlation_id", "sender_org", mode="before")
    @classmethod
    def _validate_non_empty(cls, v: Any) -> str:
        s = str(v or "").strip()
        if not s:
            raise ValueError("ProtocolEnvelope metadata fields must be non-empty")
        return s


__all__ = [
    "Money",
    "Quantity",
    "DateRange",
    "ExternalIdentifier",
    "ProtocolEnvelope",
]
