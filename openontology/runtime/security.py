"""Centralized runtime security, serialization, redaction, and SQL governance helpers.

Belongs strictly to the ``runtime`` layer (PSM). Shared across ``engine.py``, ``osdk.py``,
``adapters.py``, ``gateway.py``, ``directory.py``, ``brain_sim.py``, and ``mcp/``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from pydantic import BaseModel

from ..dsl import Actor, Ontology, Value, WorkItem, WorkItemGroup
from ..memory import EpisodeCase, KnowledgeDoc
from ..errors import GovernanceViolationError, PermissionDeniedError, SideChannelViolationError

RESERVED_SYSTEM_ROLES: frozenset[str] = frozenset({"admin", "system", "ClockDaemon"})

_SYSTEM_SQL_TABLES: frozenset[str] = frozenset(
    {
        "ontology_ledger",
        "ontology_outbox",
        "ontology_actors",
        "ontology_webhook_receipts",
        "ontology_registry",
        "ontology_sync_links",
        "ontology_bindings",
        "ontology_work_dispatch",
        "ontology_role_leases",
        "ontology_counter_threads",
        "ontology_counter_turns",
        "ontology_counter_settings",
        "sqlite_master",
        "sqlite_schema",
        "sqlite_temp_master",
        "sqlite_temp_schema",
        "sqlite_sequence",
    }
)

_FORBIDDEN_SQL_KEYWORDS: frozenset[str] = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "CREATE",
        "ATTACH",
        "DETACH",
        "PRAGMA",
        "VACUUM",
        "REINDEX",
        "REPLACE",
        "SAVEPOINT",
        "RELEASE",
        "ROLLBACK",
        "COMMIT",
        "LOAD_EXTENSION",
    }
)

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "bank_acct",
    "bank_account",
    "card_no",
    "id_card",
    "password",
    "passwd",
    "secret",
    "token",
    "ssn",
    "phone",
    "mobile",
    "tel_no",
    "tax_id",
)

_FROM_END_KEYWORDS: frozenset[str] = frozenset(
    {
        "WHERE",
        "GROUP",
        "HAVING",
        "ORDER",
        "LIMIT",
        "OFFSET",
        "UNION",
        "INTERSECT",
        "EXCEPT",
        "SET",
        "VALUES",
        "WINDOW",
    }
)

_CLAUSE_STOP_KEYWORDS: frozenset[str] = _FROM_END_KEYWORDS | frozenset(
    {
        "JOIN",
        "INNER",
        "LEFT",
        "RIGHT",
        "FULL",
        "CROSS",
        "NATURAL",
        "OUTER",
        "ON",
        "USING",
    }
)

_JOIN_MODIFIERS: frozenset[str] = frozenset({"INNER", "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL", "OUTER"})

_DEC_INT_WIDTH = 24
_DEC_FRAC_WIDTH = 12
_NINE_TRANS = str.maketrans("0123456789", "9876543210")


def json_safe(val: Any) -> Any:
    """Serialize Python/Pydantic values to JSON-safe primitives WITHOUT losing Decimal precision."""
    if isinstance(val, Value):
        return json_safe(val.model_dump(mode="python"))
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, BaseModel):
        return json_safe(val.model_dump(mode="python"))
    if isinstance(val, dict):
        return {str(k): json_safe(v) for k, v in val.items()}
    if isinstance(val, (list, tuple, set)):
        return [json_safe(v) for v in val]
    return val


def normalize_for_shadow(val: Any) -> Any:
    """Normalize heterogeneous Python values (Decimal, date, datetime, Value) for stable restart-safe comparison."""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, Decimal):
        norm = val.normalize()
        if norm == 0:
            return "0"
        return format(norm, "f")
    if isinstance(val, datetime):
        return val.isoformat()
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, Value):
        return normalize_for_shadow(val.model_dump(mode="python"))
    if isinstance(val, BaseModel):
        return normalize_for_shadow(val.model_dump(mode="python"))
    if isinstance(val, dict):
        return {str(k): normalize_for_shadow(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [normalize_for_shadow(v) for v in val]
    if isinstance(val, str):
        return val
    return val


def decimal_sort_key(val: Any) -> str | None:
    """Convert a Decimal or numeric string into a fixed-width lexicographically sortable exact key."""
    if val is None:
        return None
    try:
        dec = val if isinstance(val, Decimal) else Decimal(str(val).strip())
    except (InvalidOperation, ValueError, TypeError):
        return str(val)
    if dec.is_nan() or dec.is_infinite():
        return str(val)
    if dec == 0:
        return "P" + ("0" * _DEC_INT_WIDTH) + "." + ("0" * _DEC_FRAC_WIDTH)
    neg = dec < 0
    abs_dec = -dec if neg else dec
    formatted = format(abs_dec, "f")
    if "." in formatted:
        int_part, frac_part = formatted.split(".", 1)
    else:
        int_part, frac_part = formatted, ""
    int_padded = int_part.zfill(_DEC_INT_WIDTH)
    frac_padded = frac_part[:_DEC_FRAC_WIDTH].ljust(_DEC_FRAC_WIDTH, "0")
    if neg:
        return "N" + int_padded.translate(_NINE_TRANS) + "." + frac_padded.translate(_NINE_TRANS)
    return "P" + int_padded + "." + frac_padded


def fingerprint_secret(val: Any) -> str | None:
    """Compute a non-reversible SHA-256 fingerprint for masked fields stored in sync shadows."""
    if val is None:
        return None
    norm = normalize_for_shadow(val)
    raw = str(norm)
    if raw.startswith("sha256:") and len(raw) == 71:
        return raw
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def collect_masked_fields(ontology: Ontology) -> tuple[dict[str, set[str]], set[str]]:
    """Return ``(by_entity_name, all_masked_field_names)`` for an ontology."""
    by_entity: dict[str, set[str]] = {}
    all_masked: set[str] = set()
    for ename, ecls in ontology.entities.items():
        mset = set(ecls.__oo_masked__)
        if mset:
            by_entity[ename] = mset
            all_masked.update(mset)
    return by_entity, all_masked


def collect_sensitive_values(
    obj: Any,
    masked_keys: set[str],
    *,
    extra_key_tokens: Sequence[str] = _SENSITIVE_KEY_TOKENS,
) -> set[str]:
    """Recursively harvest non-empty plaintext values stored under masked/sensitive keys."""
    found: set[str] = set()
    lower_masked = {k.lower() for k in masked_keys}

    def _walk(node: Any) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                kl = str(k).lower()
                is_sens = kl in lower_masked or any(tok in kl for tok in extra_key_tokens)
                if is_sens and v is not None and not isinstance(v, (Mapping, list, tuple)):
                    sv = str(v).strip()
                    if len(sv) >= 4 and sv != "***":
                        found.add(sv)
                else:
                    _walk(v)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)

    _walk(obj)
    return found


def sanitize_error_message(
    message: str,
    *,
    sensitive_values: Sequence[str] | set[str] = (),
) -> str:
    """Scrub SQLAlchemy bound params, Pydantic input_value echoes, and known sensitive literals."""
    out = str(message or "")
    out = re.sub(r"\[parameters:.*?\]", "[parameters: <redacted>]", out, flags=re.S)
    out = re.sub(
        r"input_value=(?:'[^']*'|\"[^\"]*\"|\{[^}]*\}|\[[^\]]*\]|[^,\)\n]+)",
        "input_value=<redacted>",
        out,
    )
    for sv in sorted((str(v) for v in sensitive_values if v and len(str(v)) >= 4 and str(v) != "***"), key=len, reverse=True):
        if sv in out:
            out = out.replace(sv, "***")
    return out


def redact_masked_data(
    obj: Any,
    *,
    masked_keys: set[str],
    by_entity: Mapping[str, set[str]] | None = None,
    entity_type: str | None = None,
    sensitive_values: set[str] | None = None,
    match_sensitive_tokens: bool = False,
) -> Any:
    """Recursively redact masked fields and sensitive literal echoes in dicts/lists/strings."""
    lower_masked = {k.lower() for k in masked_keys}
    sens_vals = set(sensitive_values or ())
    if masked_keys or match_sensitive_tokens:
        sens_vals |= collect_sensitive_values(
            obj,
            masked_keys,
            extra_key_tokens=_SENSITIVE_KEY_TOKENS if match_sensitive_tokens else (),
        )

    def _walk(node: Any, active_entity: str | None) -> Any:
        if isinstance(node, Mapping):
            ent = str(node.get("_entity_type") or node.get("entity_type") or active_entity or "") or None
            ent_masked: set[str] | None = None
            if ent and by_entity is not None:
                ent_masked = {k.lower() for k in by_entity.get(ent, set())}
            out: dict[str, Any] = {}
            for k, v in node.items():
                ks = str(k)
                kl = ks.lower()
                if ent_masked is not None and ks not in ("before", "after", "params", "payload", "result_payload"):
                    key_is_masked = kl in ent_masked
                else:
                    key_is_masked = kl in lower_masked
                if match_sensitive_tokens and not key_is_masked:
                    key_is_masked = any(tok in kl for tok in _SENSITIVE_KEY_TOKENS)
                if key_is_masked:
                    if isinstance(v, Mapping):
                        out[ks] = _walk(v, None)
                    elif isinstance(v, list):
                        out[ks] = ["***" if not isinstance(it, Mapping) else _walk(it, None) for it in v]
                    else:
                        out[ks] = "***"
                elif ks in ("before", "after") and isinstance(v, Mapping):
                    out[ks] = _walk(v, ent)
                else:
                    out[ks] = _walk(v, None if ks in ("params", "payload", "result_payload", "diff") else ent)
            return out
        if isinstance(node, list):
            return [_walk(item, active_entity) for item in node]
        if isinstance(node, tuple):
            return [_walk(item, active_entity) for item in node]
        if isinstance(node, str) and sens_vals:
            return sanitize_error_message(node, sensitive_values=sens_vals)
        if not isinstance(node, bool) and isinstance(node, (int, float, Decimal)) and sens_vals:
            s_raw = str(node)
            s_norm = str(normalize_for_shadow(node))
            if s_raw in sens_vals or s_norm in sens_vals:
                return "***"
        return node

    return _walk(obj, entity_type)


def rls_scope_matches(actor: Actor, scope: Mapping[str, Any] | None) -> bool:
    """Check whether ``actor`` is permitted to observe a record tagged with ``scope``."""
    if actor.role == "admin":
        return True
    if actor.role == "ClockDaemon" and not actor.rls_tags:
        return True
    if not scope:
        return True
    for k, v in scope.items():
        if v is None or str(v) == "":
            continue
        sk = str(k)
        if sk not in actor.rls_tags:
            return False
        if str(actor.rls_tags[sk]) != str(v):
            return False
    return True


# ---------------------------------------------------------------------------
# Tokenizer-based read_sql guard & unbypassable RLS rewriter
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _SqlToken:
    kind: str  # "WORD" | "IDENT" | "STRING" | "NUMBER" | "OP" | "PUNCT"
    raw: str
    value: str  # unquoted identifier or upper keyword or literal
    start: int
    end: int


def _tokenize_sql(sql: str) -> list[_SqlToken]:
    tokens: list[_SqlToken] = []
    n = len(sql)
    i = 0
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        # Line comment
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            raise GovernanceViolationError("SQL comments are forbidden in read_sql", code="SQL_COMMENT_FORBIDDEN")
        # Block comment
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            raise GovernanceViolationError("SQL comments are forbidden in read_sql", code="SQL_COMMENT_FORBIDDEN")
        # Single-quoted string literal
        if ch == "'":
            start = i
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                buf.append(sql[i])
                i += 1
            if not closed:
                raise GovernanceViolationError("Unterminated SQL string literal", code="SQL_SYNTAX_ERROR")
            tokens.append(_SqlToken("STRING", sql[start:i], "".join(buf), start, i))
            continue
        # Double-quoted or backtick identifier
        if ch in ('"', "`"):
            quote = ch
            start = i
            i += 1
            buf = []
            closed = False
            while i < n:
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        buf.append(quote)
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                buf.append(sql[i])
                i += 1
            if not closed:
                raise GovernanceViolationError("Unterminated quoted SQL identifier", code="SQL_SYNTAX_ERROR")
            tokens.append(_SqlToken("IDENT", sql[start:i], "".join(buf), start, i))
            continue
        # Bracket-quoted SQLite identifier [table]
        if ch == "[":
            start = i
            end_idx = sql.find("]", i + 1)
            if end_idx == -1:
                raise GovernanceViolationError("Unterminated bracketed SQL identifier", code="SQL_SYNTAX_ERROR")
            tokens.append(_SqlToken("IDENT", sql[start : end_idx + 1], sql[start + 1 : end_idx], start, end_idx + 1))
            i = end_idx + 1
            continue
        # Numbers
        if ch.isdigit():
            start = i
            while i < n and (sql[i].isdigit() or sql[i] == "."):
                i += 1
            tokens.append(_SqlToken("NUMBER", sql[start:i], sql[start:i], start, i))
            continue
        # Unquoted word / identifier
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            raw = sql[start:i]
            tokens.append(_SqlToken("WORD", raw, raw, start, i))
            continue
        # Multi-char operators
        if i + 1 < n and sql[i : i + 2] in ("||", "!=", "<>", "<=", ">="):
            tokens.append(_SqlToken("OP", sql[i : i + 2], sql[i : i + 2], i, i + 2))
            i += 2
            continue
        if ch in ("(", ")", ",", ".", ";", "*"):
            tokens.append(_SqlToken("PUNCT", ch, ch, i, i + 1))
            i += 1
            continue
        tokens.append(_SqlToken("OP", ch, ch, i, i + 1))
        i += 1
    return tokens


def restore_masked_placeholders(submitted: Any, stored: Any) -> Any:
    """Recursively restore ``'***'`` masked placeholders from a server-side preview snapshot."""
    if submitted == "***" and stored is not None:
        return stored
    if isinstance(submitted, Mapping) and isinstance(stored, Mapping):
        return {
            k: (restore_masked_placeholders(v, stored[k]) if k in stored else v)
            for k, v in submitted.items()
        }
    if isinstance(submitted, list) and isinstance(stored, list) and len(submitted) == len(stored):
        return [restore_masked_placeholders(sv, tv) for sv, tv in zip(submitted, stored)]
    return submitted


def validate_and_rewrite_read_sql(
    sql: str,
    *,
    actor: Actor,
    ontology: Ontology,
) -> tuple[str, dict[str, Any], set[str], bool]:
    """Validate and RLS-rewrite a read-only SQL statement.

    Returns ``(exec_sql, bind_params, all_masked_cols, force_empty_result)``.
    """
    cleaned = sql.strip().rstrip(";").strip()
    if not cleaned:
        raise GovernanceViolationError("read_sql requires a non-empty SELECT statement")
    tokens = _tokenize_sql(cleaned)
    if not tokens:
        raise GovernanceViolationError("read_sql requires a non-empty SELECT statement")

    if any(t.kind == "PUNCT" and t.value == ";" for t in tokens):
        raise GovernanceViolationError("Multiple SQL statements are forbidden in read_sql")

    first = tokens[0]
    if first.kind != "WORD" or first.value.upper() not in ("SELECT", "WITH"):
        raise GovernanceViolationError("read_sql only allows read-only SELECT statements")

    for tok in tokens:
        if tok.kind == "WORD" and tok.value.upper() in _FORBIDDEN_SQL_KEYWORDS:
            raise GovernanceViolationError("Mutation SQL keywords are forbidden in read_sql")

    # Collect WorkItem, WorkItemGroup & Memory tables + ALL entity tables (with RLS / masked metadata)
    work_item_tables: set[str] = {
        "work_items",
        "work_item_groups",
        "ontology_knowledge_docs",
        "ontology_episode_cases",
    }
    rls_tables: dict[str, type[Any]] = {}
    entity_tables: dict[str, type[Any]] = {}
    all_masked: set[str] = set()
    for ecls in ontology.entities.values():
        tname = str(ecls.__oo_tablename__).lower()
        if issubclass(ecls, (WorkItem, WorkItemGroup, KnowledgeDoc, EpisodeCase)):
            work_item_tables.add(tname)
        else:
            if tname not in entity_tables or ecls.__oo_parent_entity__ is None:
                entity_tables[tname] = ecls
            if ecls.__oo_rls__:
                rls_tables[tname] = ecls
        all_masked.update(ecls.__oo_masked__)

    def _physical_table_columns(cls: type[Any]) -> tuple[list[str], set[str]]:
        parent = cls.__oo_parent_entity__
        if parent is None:
            cols = list(cls.__oo_own_fields__.keys())
            if "_entity_type" not in cols:
                cols.append("_entity_type")
            m_cols = set(cls.__oo_masked__)
            for other in ontology.entities.values():
                if other is not cls and str(other.__oo_tablename__).lower() == str(cls.__oo_tablename__).lower():
                    m_cols.update(other.__oo_masked__)
            return cols, m_cols
        pk_name = cls.__oo_pk__
        cols = [pk_name] + [fn for fn in cls.__oo_own_fields__.keys() if fn != pk_name]
        m_cols = {c for c in cols if c in cls.__oo_masked__}
        return cols, m_cols

    forbidden_tables = _SYSTEM_SQL_TABLES | work_item_tables

    # 1. Block direct non-admin access to system tables (including any ontology_* PSM table), work_items, and SQLite pragma_* functions
    if actor.role != "admin":
        for tok in tokens:
            if tok.kind in ("WORD", "IDENT"):
                tl = tok.value.lower()
                if (
                    tl in forbidden_tables
                    or (tl.startswith("ontology_") and tl not in entity_tables)
                    or tl == "pragma"
                    or tl.startswith("pragma_")
                ):
                    raise PermissionDeniedError(
                        f"Direct SQL access to system/internal table or pragma {tok.value!r} requires role='admin'",
                        code="SYSTEM_TABLE_SQL_FORBIDDEN",
                    )

    # 2. Detect CTE names (and forbid shadowing an RLS/masked table name as a CTE)
    protected_tables = set(rls_tables.keys()) | {
        tn for tn, ec in entity_tables.items() if (not actor.unmasked and ec.__oo_masked__)
    }
    cte_names: set[str] = set()
    if tokens[0].kind == "WORD" and tokens[0].value.upper() == "WITH":
        depth = 0
        idx = 1
        if idx < len(tokens) and tokens[idx].kind == "WORD" and tokens[idx].value.upper() == "RECURSIVE":
            idx += 1
        expect_cte = True
        while idx < len(tokens):
            tk = tokens[idx]
            if tk.value == "(":
                depth += 1
            elif tk.value == ")":
                depth = max(0, depth - 1)
            elif depth == 0:
                if expect_cte and tk.kind in ("WORD", "IDENT"):
                    cname = tk.value.lower()
                    if actor.role != "admin" and cname in protected_tables:
                        raise PermissionDeniedError(
                            f"CTE name {tk.value!r} cannot shadow governed entity table",
                            code="SQL_RLS_SHADOW_FORBIDDEN",
                        )
                    cte_names.add(cname)
                    expect_cte = False
                elif tk.kind == "PUNCT" and tk.value == ",":
                    expect_cte = True
                elif tk.kind == "WORD" and tk.value.upper() == "SELECT" and not expect_cte:
                    break
            idx += 1

    # 3. Masked column anti-side-channel & anti-alias/expression enforcement
    lower_masked = {m.lower() for m in all_masked}
    if not actor.unmasked and lower_masked:
        has_compound = any(
            t.kind == "WORD" and t.value.upper() in ("UNION", "INTERSECT", "EXCEPT")
            for t in tokens
        )
        # Find top-level SELECT ... FROM token range
        depth = 0
        top_select_idx: int | None = None
        top_from_idx: int | None = None
        for idx, tk in enumerate(tokens):
            if tk.value == "(":
                depth += 1
            elif tk.value == ")":
                depth = max(0, depth - 1)
            elif depth == 0 and tk.kind == "WORD":
                up = tk.value.upper()
                if up == "SELECT" and top_select_idx is None:
                    top_select_idx = idx
                elif up == "FROM" and top_select_idx is not None and top_from_idx is None:
                    top_from_idx = idx
                    break

        for idx, tk in enumerate(tokens):
            if tk.kind not in ("WORD", "IDENT"):
                continue
            if tk.value.lower() not in lower_masked:
                continue
            # Ignore if this identifier is a table qualifier like `masked_name.col`
            if idx + 1 < len(tokens) and tokens[idx + 1].value == ".":
                continue
            if has_compound:
                raise SideChannelViolationError(
                    f"Referencing masked column {tk.value!r} in compound UNION/INTERSECT/EXCEPT SQL is forbidden",
                    code="SQL_MASKED_SIDE_CHANNEL",
                )
            # Must be strictly inside the top-level SELECT list (before FROM) and standalone (no alias/expr/func)
            if top_select_idx is None or top_from_idx is None or not (top_select_idx < idx < top_from_idx):
                raise SideChannelViolationError(
                    f"SQL predicate, join, subquery, or ordering on masked column {tk.value!r} is forbidden",
                    code="SQL_MASKED_SIDE_CHANNEL",
                )
            # Determine start of projection item (allow `tbl.masked_col` or bare `masked_col`)
            item_start = idx
            if idx >= 2 and tokens[idx - 1].value == "." and tokens[idx - 2].kind in ("WORD", "IDENT"):
                item_start = idx - 2
            prev_tok = tokens[item_start - 1] if item_start > 0 else None
            next_tok = tokens[idx + 1] if idx + 1 < len(tokens) else None
            prev_ok = prev_tok is not None and (
                (prev_tok.kind == "PUNCT" and prev_tok.value == ",")
                or (prev_tok.kind == "WORD" and prev_tok.value.upper() in ("SELECT", "DISTINCT", "ALL"))
            )
            next_ok = next_tok is not None and (
                (next_tok.kind == "PUNCT" and next_tok.value == ",")
                or (next_tok.kind == "WORD" and next_tok.value.upper() == "FROM")
            )
            if not (prev_ok and next_ok):
                raise SideChannelViolationError(
                    f"Aliasing or transforming masked column {tk.value!r} in SQL is forbidden",
                    code="SQL_MASKED_SIDE_CHANNEL",
                )

    # 4. Unbypassable RLS + source-level masked projection rewriting across FROM, JOIN, ON+comma-joins,
    #    parenthesized table refs `FROM (tbl)`, subqueries, CTEs, UNION, schema prefixes & quotes
    if actor.role == "admin" and actor.unmasked:
        return cleaned, {}, all_masked, False

    bind_params: dict[str, Any] = {}
    p_idx = 0
    replacements: list[tuple[int, int, str]] = []
    # Track table-list context per parenthesis depth so `FROM a JOIN b ON a.id=b.id, c` and `FROM (a)` work accurately
    in_from_list: dict[int, bool] = {0: False}
    depth = 0
    i = 0
    n_tok = len(tokens)

    def _next_is_table_alias(after_idx: int) -> bool:
        if after_idx >= n_tok:
            return False
        nt = tokens[after_idx]
        if nt.kind == "WORD" and nt.value.upper() == "AS":
            return True
        if nt.kind in ("WORD", "IDENT"):
            if nt.kind == "WORD" and nt.value.upper() in _CLAUSE_STOP_KEYWORDS:
                return False
            return True
        return False

    while i < n_tok:
        tk = tokens[i]
        if tk.value == "(":
            depth += 1
            in_from_list[depth] = False
            i += 1
            continue
        if tk.value == ")":
            in_from_list.pop(depth, None)
            depth = max(0, depth - 1)
            i += 1
            continue

        expect_table = False
        if tk.kind == "WORD":
            up = tk.value.upper()
            if up == "FROM":
                in_from_list[depth] = True
                expect_table = True
                i += 1
            elif up == "JOIN":
                expect_table = True
                i += 1
            elif up in _FROM_END_KEYWORDS:
                in_from_list[depth] = False
                i += 1
                continue
            else:
                i += 1
                continue
        elif tk.kind == "PUNCT" and tk.value == "," and in_from_list.get(depth, False):
            expect_table = True
            i += 1
        else:
            i += 1
            continue

        # Handle parenthesized table expressions `FROM (tbl)` / `FROM ((a JOIN b))` vs derived subqueries `FROM (SELECT ...)`
        while expect_table and i < n_tok and tokens[i].value == "(":
            peek = i + 1
            while peek < n_tok and tokens[peek].value == "(":
                peek += 1
            if (
                peek < n_tok
                and tokens[peek].kind == "WORD"
                and tokens[peek].value.upper() in ("SELECT", "VALUES", "WITH")
            ):
                expect_table = False
                break
            depth += 1
            in_from_list[depth] = True
            i += 1

        if not expect_table or i >= n_tok:
            continue

        # Parse optional schema prefix: `main.table_name` or `"main"."table_name"`
        span_start = tokens[i].start
        tbl_tok_idx = i
        if (
            i + 2 < n_tok
            and tokens[i].kind in ("WORD", "IDENT")
            and tokens[i + 1].value == "."
            and tokens[i + 2].kind in ("WORD", "IDENT")
        ):
            tbl_tok_idx = i + 2

        tbl_tok = tokens[tbl_tok_idx]
        if tbl_tok.kind not in ("WORD", "IDENT"):
            continue
        tbl_lower = tbl_tok.value.lower()
        span_end = tbl_tok.end
        after_idx = tbl_tok_idx + 1

        if tbl_lower in entity_tables and tbl_lower not in cte_names:
            cls = entity_tables[tbl_lower]
            phys_cols, table_masked = _physical_table_columns(cls)
            need_rls = (actor.role != "admin") and bool(cls.__oo_rls__)
            need_mask = (not actor.unmasked) and bool(table_masked)
            if need_rls or need_mask:
                if need_mask:
                    proj = ", ".join(
                        f"'***' AS \"{c}\"" if c in table_masked else f'"{c}"'
                        for c in phys_cols
                    )
                else:
                    proj = "*"
                where_sql = ""
                if need_rls:
                    conds: list[str] = []
                    own_col_set = set(phys_cols)
                    for rcol in sorted(cls.__oo_rls__):
                        if rcol not in actor.rls_tags:
                            return cleaned, {}, all_masked, True
                        pkey = f"_oo_rls_{p_idx}"
                        p_idx += 1
                        bind_params[pkey] = str(actor.rls_tags[rcol])
                        if rcol in own_col_set:
                            conds.append(f'"{rcol}" = :{pkey}')
                        else:
                            root_cls = cls
                            while root_cls.__oo_parent_entity__ is not None:
                                root_cls = root_cls.__oo_parent_entity__
                            pk_c = cls.__oo_pk__
                            conds.append(
                                f'"{pk_c}" IN (SELECT "{pk_c}" FROM "{root_cls.__oo_tablename__}" WHERE "{rcol}" = :{pkey})'
                            )
                    where_sql = " WHERE " + " AND ".join(conds)
                real_tname = cls.__oo_tablename__
                subq = f'(SELECT {proj} FROM "{real_tname}"{where_sql})'
                if not _next_is_table_alias(after_idx):
                    subq = f'{subq} AS "{real_tname}"'
                replacements.append((span_start, span_end, subq))
        i = after_idx

    # Apply replacements back-to-front so offsets remain valid
    exec_sql = cleaned
    for start, end, repl in sorted(replacements, key=lambda x: x[0], reverse=True):
        exec_sql = exec_sql[:start] + repl + exec_sql[end:]

    return exec_sql, bind_params, all_masked, False
