"""M1.5 Pure-Python Composable Pattern Library (RFC-0004 & RFC-0005).

Zero runtime, SQLAlchemy, or IO imports — 100% Gate-1 PIM-purity compliant.
Provides parameterized, transparent ``@invariant`` combinators for cross-industry
L0 dynamics (REA conservation, header-line totals, separation of duties,
conflict-of-interest recusal, and policy effective-window hygiene) without heavy
philosophical base-class inheritance or hidden dynamic ``type(...)`` class creation.
"""

from __future__ import annotations

from .invariants import (
    bind_header_lines_invariant,
    bind_non_negative_ledger_invariant,
    bind_policy_effective_window_invariant,
    bind_recusal_invariant,
    bind_sod_invariant,
)

__all__ = [
    "bind_header_lines_invariant",
    "bind_non_negative_ledger_invariant",
    "bind_policy_effective_window_invariant",
    "bind_recusal_invariant",
    "bind_sod_invariant",
]
