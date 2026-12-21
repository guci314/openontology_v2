"""Minimal error hierarchy for OpenOntology v2."""

from __future__ import annotations


class OpenOntologyError(Exception):
    """Base error for all OpenOntology v2 failures."""

    def __init__(self, message: str, *, code: str = "OPEN_ONTOLOGY_ERROR") -> None:
        super().__init__(message)
        self.code = code


class InvariantError(OpenOntologyError):
    """Raised when a domain invariant or FSM transition rule is violated."""

    def __init__(self, message: str, *, code: str = "INVARIANT_VIOLATION") -> None:
        super().__init__(message, code=code)


class PermissionDeniedError(OpenOntologyError):
    """Raised when RBAC or row-level security denies an operation."""

    def __init__(self, message: str, *, code: str = "PERMISSION_DENIED") -> None:
        super().__init__(message, code=code)


class NotFoundError(OpenOntologyError):
    """Raised when an entity, action, or role cannot be found (or is hidden by RLS)."""

    def __init__(self, message: str, *, code: str = "NOT_FOUND") -> None:
        super().__init__(message, code=code)


class SideChannelViolationError(OpenOntologyError):
    """Raised when masked fields are indexed or used in query predicates/ordering."""

    def __init__(self, message: str, *, code: str = "SIDE_CHANNEL_VIOLATION") -> None:
        super().__init__(message, code=code)


class SettlementError(OpenOntologyError):
    """Raised when external device homomorphic settlement fails or violates single-write."""

    def __init__(self, message: str, *, code: str = "SETTLEMENT_FAILED") -> None:
        super().__init__(message, code=code)


class GovernanceViolationError(OpenOntologyError):
    """Raised when governance rules (such as ledger immutability) are violated."""

    def __init__(self, message: str, *, code: str = "GOVERNANCE_VIOLATION") -> None:
        super().__init__(message, code=code)
