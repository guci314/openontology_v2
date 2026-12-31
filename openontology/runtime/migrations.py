"""Zero-downtime safe additive schema migration & SQLite online backup engine (Layer B · Runtime PSM).

Design invariants:
* **100% PSM-Transparent**: Migration audit metadata (``ontology_schema_migrations``) and backup
  files live strictly in the runtime/storage layer and never pollute PIM entities or M0 business cards.
* **Online ACID Backup**: Always uses ``sqlite3.Connection.backup()`` (never raw file copy) so active
  WAL-mode databases snapshot cleanly, verified immediately via ``PRAGMA integrity_check``.
* **Zero Silent Data Loss**: Additive changes (new tables, new nullable/defaulted columns, new indexes)
  can be safely auto-applied after an automatic pre-migration backup; destructive changes (column
  removal, incompatible type change, NOT NULL column without default on a non-empty table) fail
  closed with ``SCHEMA_DESTRUCTIVE_DRIFT`` (or ``SCHEMA_DRIFT_DETECTED`` in strict non-migrating mode).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, inspect as sa_inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.sql import sqltypes

from ..dsl import WorkItem, WorkItemGroup
from ..errors import GovernanceViolationError
from .orm_compiler import compile_ontology_tables, runtime_metadata

if TYPE_CHECKING:
    from .engine import OntologyRuntime

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _quote_ident(name: str) -> str:
    if not _SAFE_IDENT_RE.match(str(name or "")):
        raise GovernanceViolationError(f"Unsafe SQL identifier in migration: {name!r}", code="UNSAFE_MIGRATION_IDENTIFIER")
    return f'"{name}"'


@dataclass(frozen=True)
class AdditiveColumnOp:
    table_name: str
    column_name: str
    sql_type: str
    nullable: bool
    sql_default: str | None
    indexed: bool = False
    reason: str = "pim_additive_field"


@dataclass(frozen=True)
class AdditiveIndexOp:
    table_name: str
    index_name: str
    columns: tuple[str, ...]
    unique: bool = False


@dataclass(frozen=True)
class MigrationPlan:
    ontology_name: str
    additive_tables: tuple[str, ...] = ()
    additive_columns: tuple[AdditiveColumnOp, ...] = ()
    additive_indexes: tuple[AdditiveIndexOp, ...] = ()
    destructive_drifts: tuple[str, ...] = ()
    schema_fingerprint: str = ""

    @property
    def has_changes(self) -> bool:
        return bool(self.additive_tables or self.additive_columns or self.additive_indexes)

    @property
    def safe_to_auto_apply(self) -> bool:
        return len(self.destructive_drifts) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ontology_name": self.ontology_name,
            "additive_tables": list(self.additive_tables),
            "additive_columns": [
                {
                    "table": c.table_name,
                    "column": c.column_name,
                    "sql_type": c.sql_type,
                    "nullable": c.nullable,
                    "sql_default": c.sql_default,
                    "indexed": c.indexed,
                    "reason": c.reason,
                }
                for c in self.additive_columns
            ],
            "additive_indexes": [
                {
                    "table": ix.table_name,
                    "index": ix.index_name,
                    "columns": list(ix.columns),
                    "unique": ix.unique,
                }
                for ix in self.additive_indexes
            ],
            "destructive_drifts": list(self.destructive_drifts),
            "safe_to_auto_apply": self.safe_to_auto_apply,
            "has_changes": self.has_changes,
            "schema_fingerprint": self.schema_fingerprint,
        }


@dataclass(frozen=True)
class BackupRecord:
    path: str
    size_bytes: int
    created_at: str
    reason: str
    integrity_ok: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "size_bytes": self.size_bytes,
            "created_at": self.created_at,
            "reason": self.reason,
            "integrity_ok": self.integrity_ok,
        }


def build_migrations_table(sys_meta: MetaData) -> Table:
    """Internal PSM migration ledger table (never shown in M0 business cards)."""
    return Table(
        "ontology_schema_migrations",
        sys_meta,
        Column("migration_id", String, primary_key=True),
        Column("ontology_name", String, nullable=False, index=True),
        Column("schema_fingerprint", String, nullable=False),
        Column("backup_path", String, nullable=True),
        Column("operations_json", Text, nullable=False),
        Column("applied_at", DateTime, nullable=False, index=True),
    )


def resolve_sqlite_file_path(db_url: str) -> Path | None:
    """Return resolved filesystem Path if ``db_url`` points to a file-backed SQLite DB, else None."""
    try:
        url_obj = make_url(db_url)
    except Exception:
        return None
    if not url_obj.drivername.startswith("sqlite"):
        return None
    if not url_obj.database or url_obj.database == ":memory:" or "mode=memory" in db_url:
        return None
    return Path(url_obj.database).expanduser().resolve()


def _sanitize_reason(reason: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(reason or "manual").strip()).strip("_")
    return cleaned[:32] or "manual"


def _verify_sqlite_integrity(db_path: Path) -> bool:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return bool(row and str(row[0]).lower() == "ok")
    finally:
        conn.close()


def backup_sqlite_db(
    db_path: Path | str,
    *,
    backup_dir: Path | str | None = None,
    reason: str = "startup",
    keep_last: int = 14,
) -> BackupRecord:
    """Create an ACID-consistent online backup of a SQLite file DB using ``Connection.backup()``.

    Immediately verifies ``PRAGMA integrity_check`` on the backup copy and enforces rolling
    retention (pruning only older backups matching the same database stem).
    """
    src_path = Path(db_path).expanduser().resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"SQLite database file not found: {src_path}")

    bdir = Path(backup_dir).expanduser().resolve() if backup_dir else (src_path.parent / ".backups")
    bdir.mkdir(parents=True, exist_ok=True)

    ts_now = datetime.now(timezone.utc)
    ts_slug = ts_now.strftime("%Y%m%dT%H%M%S%fZ")
    safe_reason = _sanitize_reason(reason)
    stem = src_path.stem
    dst_path = bdir / f"{stem}.{ts_slug}.{safe_reason}.sqlite3"
    tmp_path = bdir / f".{stem}.{ts_slug}.{uuid.uuid4().hex[:6]}.tmp"

    src_conn = sqlite3.connect(str(src_path), timeout=15.0)
    try:
        dst_conn = sqlite3.connect(str(tmp_path), timeout=15.0)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    finally:
        src_conn.close()

    ok = _verify_sqlite_integrity(tmp_path)
    if not ok:
        tmp_path.unlink(missing_ok=True)
        raise GovernanceViolationError(
            f"SQLite backup integrity check failed for {src_path}",
            code="BACKUP_INTEGRITY_FAILED",
        )
    os.replace(tmp_path, dst_path)

    # Rolling retention: prune oldest backups for this DB stem beyond keep_last
    if keep_last > 0:
        matching = sorted(bdir.glob(f"{stem}.*.sqlite3"), key=lambda p: p.name, reverse=True)
        for stale in matching[keep_last:]:
            try:
                stale.unlink()
            except OSError:
                pass

    return BackupRecord(
        path=str(dst_path),
        size_bytes=dst_path.stat().st_size,
        created_at=ts_now.isoformat(),
        reason=safe_reason,
        integrity_ok=True,
    )


def list_sqlite_backups(
    db_path: Path | str,
    *,
    backup_dir: Path | str | None = None,
) -> list[BackupRecord]:
    """List verified backup snapshots for a file-backed SQLite database (newest first)."""
    src_path = Path(db_path).expanduser().resolve()
    bdir = Path(backup_dir).expanduser().resolve() if backup_dir else (src_path.parent / ".backups")
    if not bdir.is_dir():
        return []
    stem = src_path.stem
    out: list[BackupRecord] = []
    for p in sorted(bdir.glob(f"{stem}.*.sqlite3"), key=lambda item: item.name, reverse=True):
        parts = p.name.split(".")
        reason = parts[-2] if len(parts) >= 4 else "backup"
        stat = p.stat()
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
        out.append(
            BackupRecord(
                path=str(p),
                size_bytes=stat.st_size,
                created_at=mtime,
                reason=reason,
                integrity_ok=True,
            )
        )
    return out


def restore_sqlite_db(
    backup_path: Path | str,
    target_db_path: Path | str,
    *,
    backup_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Safely restore a verified SQLite backup onto ``target_db_path`` using online backup API."""
    src_bak = Path(backup_path).expanduser().resolve()
    tgt_path = Path(target_db_path).expanduser().resolve()
    if not src_bak.is_file():
        raise FileNotFoundError(f"Backup file not found: {src_bak}")
    if not _verify_sqlite_integrity(src_bak):
        raise GovernanceViolationError(
            f"Refusing to restore corrupted SQLite backup: {src_bak}",
            code="BACKUP_INTEGRITY_FAILED",
        )
    pre_restore_bak: str | None = None
    if tgt_path.is_file() and tgt_path.stat().st_size > 0:
        rec = backup_sqlite_db(tgt_path, backup_dir=backup_dir, reason="pre_restore", keep_last=20)
        pre_restore_bak = rec.path
    tgt_path.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(src_bak), timeout=15.0)
    try:
        dst_conn = sqlite3.connect(str(tgt_path), timeout=15.0)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
    finally:
        src_conn.close()
    return {
        "restored_from": str(src_bak),
        "target_db": str(tgt_path),
        "pre_restore_backup": pre_restore_bak,
        "integrity_ok": _verify_sqlite_integrity(tgt_path),
    }


def _pg_cli_url(db_url: str) -> str:
    """Normalize SQLAlchemy ``postgresql+psycopg://...`` URL to libpq ``postgresql://...`` for pg_dump."""
    return re.sub(r"^postgresql\+[A-Za-z0-9_]+://", "postgresql://", str(db_url).strip())


def backup_postgres_db(
    db_url: str,
    *,
    backup_dir: Path | str,
    reason: str = "manual",
    keep_last: int = 14,
) -> BackupRecord:
    """Create a consistent PostgreSQL custom-format snapshot using ``pg_dump`` with rolling retention."""
    pg_dump = shutil.which("pg_dump")
    if not pg_dump:
        raise GovernanceViolationError(
            "PostgreSQL 在线备份需要本机安装 pg_dump 命令",
            code="PG_DUMP_NOT_FOUND",
        )
    url_obj = make_url(db_url)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", str(url_obj.database or "postgres")).strip("_") or "postgres"
    bdir = Path(backup_dir).expanduser().resolve()
    bdir.mkdir(parents=True, exist_ok=True)
    ts_now = datetime.now(timezone.utc)
    ts_slug = ts_now.strftime("%Y%m%dT%H%M%S%fZ")
    safe_reason = re.sub(r"[^A-Za-z0-9_-]+", "_", str(reason or "manual")).strip("_") or "manual"
    dst_path = bdir / f"{stem}.{ts_slug}.{safe_reason}.pgdump"
    tmp_path = bdir / f".{dst_path.name}.tmp"
    proc = subprocess.run(
        [pg_dump, "--format=custom", "--no-owner", "--file", str(tmp_path), _pg_cli_url(db_url)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
        tmp_path.unlink(missing_ok=True)
        raise GovernanceViolationError(
            f"PostgreSQL 备份失败：{(proc.stderr or proc.stdout).strip()[:300]}",
            code="PG_BACKUP_FAILED",
        )
    os.replace(tmp_path, dst_path)
    if keep_last > 0:
        matching = sorted(bdir.glob(f"{stem}.*.pgdump"), key=lambda p: p.name, reverse=True)
        for stale in matching[keep_last:]:
            try:
                stale.unlink()
            except OSError:
                pass
    return BackupRecord(
        path=str(dst_path),
        created_at=ts_now.isoformat(),
        size_bytes=dst_path.stat().st_size,
        reason=safe_reason,
        integrity_ok=True,
    )


def list_postgres_backups(db_url: str, *, backup_dir: Path | str) -> list[BackupRecord]:
    """List PostgreSQL ``.pgdump`` snapshots in newest-first order."""
    bdir = Path(backup_dir).expanduser().resolve()
    if not bdir.is_dir():
        return []
    url_obj = make_url(db_url)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", str(url_obj.database or "postgres")).strip("_") or "postgres"
    out: list[BackupRecord] = []
    for p in sorted(bdir.glob(f"{stem}.*.pgdump"), key=lambda item: item.name, reverse=True):
        parts = p.name.split(".")
        reason = parts[-2] if len(parts) >= 4 else "manual"
        st = p.stat()
        out.append(
            BackupRecord(
                path=str(p),
                created_at=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                size_bytes=st.st_size,
                reason=reason,
                integrity_ok=st.st_size > 0,
            )
        )
    return out


def _sa_column_to_ddl_type(col: Column[Any], dialect_name: str = "sqlite") -> str:
    tp = col.type
    impl = getattr(tp, "impl", tp)
    if isinstance(impl, type):
        try:
            impl = impl()
        except Exception:
            pass
    if isinstance(tp, sqltypes.Boolean) or isinstance(impl, sqltypes.Boolean):
        return "BOOLEAN"
    if isinstance(tp, sqltypes.Integer) or isinstance(impl, sqltypes.Integer):
        return "INTEGER"
    if isinstance(tp, sqltypes.Float) or isinstance(impl, sqltypes.Float):
        return "DOUBLE PRECISION" if dialect_name == "postgresql" else "FLOAT"
    if isinstance(tp, sqltypes.DateTime) or isinstance(impl, sqltypes.DateTime):
        return "TIMESTAMP" if dialect_name == "postgresql" else "DATETIME"
    if isinstance(tp, sqltypes.Date) or isinstance(impl, sqltypes.Date):
        return "DATE"
    if isinstance(tp, sqltypes.JSON) or isinstance(impl, sqltypes.JSON):
        return "TEXT"
    if isinstance(tp, sqltypes.Text) or isinstance(impl, sqltypes.Text):
        return "TEXT"
    return "VARCHAR"


def _sql_literal_default(val: Any, sql_type: str, dialect_name: str = "sqlite") -> str | None:
    if val is None:
        return None
    if isinstance(val, bool):
        if dialect_name == "postgresql":
            return "TRUE" if val else "FALSE"
        return "1" if val else "0"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, Decimal):
        return f"'{str(val)}'"
    if isinstance(val, (list, dict)):
        raw = json.dumps(val, ensure_ascii=False).replace("'", "''")
        return f"'{raw}'"
    if isinstance(val, (datetime,)):
        return f"'{val.isoformat()}'"
    if isinstance(val, str):
        escaped = val.replace("'", "''")
        return f"'{escaped}'"
    if sql_type in ("TEXT", "VARCHAR"):
        escaped = str(val).replace("'", "''")
        return f"'{escaped}'"
    return None


def _resolve_column_default_sql(
    col: Column[Any],
    sql_type: str,
    dialect_name: str = "sqlite",
) -> tuple[str | None, bool]:
    """Return ``(sql_default_literal, has_explicit_default)`` for a SQLAlchemy Column."""
    if col.default is not None:
        arg = getattr(col.default, "arg", None)
        if not callable(arg):
            lit = _sql_literal_default(arg, sql_type, dialect_name=dialect_name)
            if lit is not None:
                return lit, True
        else:
            # Handle common zero-arg default factories (list, dict)
            try:
                sample = arg()
                lit = _sql_literal_default(sample, sql_type, dialect_name=dialect_name)
                if lit is not None:
                    return lit, True
            except Exception:
                pass
    if col.nullable:
        return "NULL", True
    return None, False


def _table_row_count(engine: Engine, table_name: str) -> int:
    q_tbl = _quote_ident(table_name)
    with engine.connect() as conn:
        row = conn.execute(text(f"SELECT COUNT(*) FROM {q_tbl}")).fetchone()
    return int(row[0] or 0) if row else 0


def _schema_fingerprint(current_desc: Mapping[str, Any]) -> str:
    raw = json.dumps(current_desc.get("entities", {}), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def plan_schema_migration(
    rt: "OntologyRuntime",
    entity_tables: Sequence[Table],
    current_desc: Mapping[str, Any],
) -> MigrationPlan:
    """Inspect live DB vs compiled PIM tables and classify additive vs destructive schema changes."""
    insp = sa_inspect(rt.engine)
    existing_tables = set(insp.get_table_names())
    additive_tables: list[str] = []
    additive_columns: list[AdditiveColumnOp] = []
    additive_indexes: list[AdditiveIndexOp] = []
    destructive_drifts: list[str] = []

    for tbl in entity_tables:
        if tbl.name not in existing_tables:
            additive_tables.append(tbl.name)
            continue

        existing_cols = {c["name"] for c in insp.get_columns(tbl.name)}
        expected_cols = {c.name for c in tbl.columns}
        removed_physical = sorted((existing_cols - expected_cols) - {"_entity_type"})
        for rcol in removed_physical:
            destructive_drifts.append(
                f"Table {tbl.name!r} has persisted column {rcol!r} removed from PIM relative to persisted DB"
            )
        existing_idx_names = {str(ix.get("name") or "") for ix in insp.get_indexes(tbl.name)}
        row_count: int | None = None

        for col in tbl.columns:
            if col.name not in existing_cols:
                d_name = rt.engine.dialect.name
                sql_type = _sa_column_to_ddl_type(col, dialect_name=d_name)
                sql_default, has_default = _resolve_column_default_sql(col, sql_type, dialect_name=d_name)
                if not col.nullable and not has_default:
                    if row_count is None:
                        row_count = _table_row_count(rt.engine, tbl.name)
                    if row_count > 0:
                        destructive_drifts.append(
                            f"Table {tbl.name!r} has {row_count} existing row(s) and new NOT NULL column "
                            f"{col.name!r} has no default value; provide a default or make it Optional."
                        )
                        continue
                    # Empty table: safe to add with neutral fallback or NULL-free empty literal
                    if sql_type == "INTEGER":
                        sql_default = "0"
                    elif sql_type in ("FLOAT", "DOUBLE PRECISION"):
                        sql_default = "0.0"
                    elif sql_type == "BOOLEAN":
                        sql_default = "FALSE" if d_name == "postgresql" else "0"
                    else:
                        sql_default = "''"
                additive_columns.append(
                    AdditiveColumnOp(
                        table_name=tbl.name,
                        column_name=col.name,
                        sql_type=sql_type,
                        nullable=bool(col.nullable),
                        sql_default=sql_default,
                        indexed=bool(col.index),
                    )
                )

        # Check missing explicit indexes on already-existing columns
        for ix in tbl.indexes:
            ix_name = str(ix.name or "")
            if not ix_name or ix_name in existing_idx_names:
                continue
            ix_cols = tuple(c.name for c in ix.columns)
            if ix_cols and all(cn in existing_cols for cn in ix_cols):
                additive_indexes.append(
                    AdditiveIndexOp(
                        table_name=tbl.name,
                        index_name=ix_name,
                        columns=ix_cols,
                        unique=bool(ix.unique),
                    )
                )

    # Check persisted PIM registry for destructive field removals or type changes
    if "ontology_registry" in existing_tables:
        prev_desc = rt._read_registry_json(rt.ontology.name)
        if prev_desc and isinstance(prev_desc.get("entities"), dict):
            prev_entities: dict[str, Any] = prev_desc["entities"]
            cur_entities: dict[str, Any] = current_desc.get("entities", {})
            for ename, cur_meta in cur_entities.items():
                prev_meta = prev_entities.get(ename)
                if not isinstance(prev_meta, dict):
                    continue
                prev_fields = prev_meta.get("fields", {})
                cur_fields = cur_meta.get("fields", {})
                if not isinstance(prev_fields, dict) or not isinstance(cur_fields, dict):
                    continue
                for fname, prev_finfo in prev_fields.items():
                    cur_finfo = cur_fields.get(fname)
                    if cur_finfo is None:
                        destructive_drifts.append(
                            f"Entity {ename}.{fname} was removed from PIM relative to persisted DB"
                        )
                    elif isinstance(prev_finfo, dict) and isinstance(cur_finfo, dict):
                        if prev_finfo.get("type") != cur_finfo.get("type"):
                            destructive_drifts.append(
                                f"Entity {ename}.{fname} type changed: "
                                f"{prev_finfo.get('type')!r} -> {cur_finfo.get('type')!r}"
                            )

    return MigrationPlan(
        ontology_name=rt.ontology.name,
        additive_tables=tuple(additive_tables),
        additive_columns=tuple(additive_columns),
        additive_indexes=tuple(additive_indexes),
        destructive_drifts=tuple(destructive_drifts),
        schema_fingerprint=_schema_fingerprint(current_desc),
    )


_BUILTIN_WORK_ITEM_ADDITIVE_COLS: frozenset[str] = frozenset(
    {"assignee_actor_id", "claimed_by", "reply_role", "group_id", "deadline_at"}
)
_BUILTIN_WORK_ITEM_GROUP_ADDITIVE_COLS: frozenset[str] = frozenset({"from_role"})


def _migrate_builtin_work_items_tables(rt: "OntologyRuntime", entity_tables: Sequence[Table]) -> None:
    """Auto-backfill additive framework WorkItem/WorkItemGroup columns on pre-existing persisted DBs."""
    work_item_tbl_names = {
        cls.__tablename__
        for cls in rt.ontology.entities.values()
        if issubclass(cls, WorkItem) and getattr(cls, "__tablename__", None)
    }
    group_tbl_names = {
        cls.__tablename__
        for cls in rt.ontology.entities.values()
        if issubclass(cls, WorkItemGroup) and getattr(cls, "__tablename__", None)
    }
    insp = sa_inspect(rt.engine)
    existing_tables = set(insp.get_table_names())
    dt_sql = "TIMESTAMP" if rt.engine.dialect.name == "postgresql" else "DATETIME"
    builtin_additive_cols = (
        ("assignee_actor_id", "VARCHAR NOT NULL DEFAULT ''", True),
        ("claimed_by", "VARCHAR NOT NULL DEFAULT ''", True),
        ("reply_role", "VARCHAR NOT NULL DEFAULT ''", True),
        ("group_id", "VARCHAR NOT NULL DEFAULT ''", True),
        ("deadline_at", dt_sql, False),
    )
    for tbl in entity_tables:
        if tbl.name not in existing_tables:
            continue
        if tbl.name in work_item_tbl_names:
            specs = builtin_additive_cols
        elif tbl.name in group_tbl_names:
            specs = (("from_role", "VARCHAR NOT NULL DEFAULT ''", False),)
        else:
            continue
        existing_cols = {c["name"] for c in insp.get_columns(tbl.name)}
        missing_builtin = [item for item in specs if item[0] in tbl.c and item[0] not in existing_cols]
        if not missing_builtin:
            continue
        q_tbl = _quote_ident(tbl.name)
        with rt.engine.begin() as conn:
            for col_name, col_ddl, wants_idx in missing_builtin:
                q_col = _quote_ident(col_name)
                conn.execute(text(f"ALTER TABLE {q_tbl} ADD COLUMN {q_col} {col_ddl}"))
                if wants_idx and rt.engine.dialect.name in ("sqlite", "postgresql"):
                    q_ix = _quote_ident(f"ix_{tbl.name}_{col_name}")
                    conn.execute(text(f"CREATE INDEX IF NOT EXISTS {q_ix} ON {q_tbl} ({q_col})"))


def apply_safe_schema_migration(
    rt: "OntologyRuntime",
    plan: MigrationPlan,
    *,
    backup_keep_last: int = 14,
) -> dict[str, Any] | None:
    """Apply safe additive DDL operations transactionally after creating an online backup."""
    if not plan.safe_to_auto_apply:
        raise GovernanceViolationError(
            "Destructive PIM schema drift detected (refusing unsafe auto-migration):\n- "
            + "\n- ".join(plan.destructive_drifts)
            + "\nCreate a manual data migration or keep backward-compatible columns before restarting.",
            code="SCHEMA_DESTRUCTIVE_DRIFT",
        )
    if not plan.additive_columns and not plan.additive_indexes:
        return None

    backup_path: str | None = None
    db_file = resolve_sqlite_file_path(rt.db_url)
    if db_file is not None and db_file.is_file() and db_file.stat().st_size > 0:
        bak = backup_sqlite_db(db_file, reason="pre_migrate", keep_last=backup_keep_last)
        backup_path = bak.path

    executed_ops: list[dict[str, Any]] = []
    with rt.engine.begin() as conn:
        for op in plan.additive_columns:
            q_tbl = _quote_ident(op.table_name)
            q_col = _quote_ident(op.column_name)
            if op.nullable:
                default_clause = f" DEFAULT {op.sql_default}" if (op.sql_default and op.sql_default != "NULL") else ""
                ddl = f"ALTER TABLE {q_tbl} ADD COLUMN {q_col} {op.sql_type}{default_clause}"
            else:
                default_clause = f" DEFAULT {op.sql_default}" if op.sql_default is not None else " DEFAULT ''"
                ddl = f"ALTER TABLE {q_tbl} ADD COLUMN {q_col} {op.sql_type} NOT NULL{default_clause}"
            conn.execute(text(ddl))
            executed_ops.append({"op": "add_column", "table": op.table_name, "column": op.column_name, "ddl": ddl})
            if op.indexed:
                ix_name = f"ix_{op.table_name}_{op.column_name}"
                q_ix = _quote_ident(ix_name)
                ix_ddl = f"CREATE INDEX IF NOT EXISTS {q_ix} ON {q_tbl} ({q_col})"
                conn.execute(text(ix_ddl))
                executed_ops.append({"op": "create_index", "table": op.table_name, "index": ix_name, "ddl": ix_ddl})

        for ix in plan.additive_indexes:
            q_tbl = _quote_ident(ix.table_name)
            q_ix = _quote_ident(ix.index_name)
            cols_sql = ", ".join(_quote_ident(c) for c in ix.columns)
            uniq = "UNIQUE " if ix.unique else ""
            ix_ddl = f"CREATE {uniq}INDEX IF NOT EXISTS {q_ix} ON {q_tbl} ({cols_sql})"
            conn.execute(text(ix_ddl))
            executed_ops.append({"op": "create_index", "table": ix.table_name, "index": ix.index_name, "ddl": ix_ddl})

    migration_id = f"MIG-{uuid.uuid4().hex[:10].upper()}"
    applied_at = rt.clock.now if hasattr(rt, "clock") and rt.clock is not None else datetime.now(timezone.utc)
    rt._sys_meta.create_all(rt.engine)
    with rt.engine.begin() as conn:
        conn.execute(
            rt._migrations_tbl.insert().values(
                migration_id=migration_id,
                ontology_name=rt.ontology.name,
                schema_fingerprint=plan.schema_fingerprint,
                backup_path=backup_path,
                operations_json=json.dumps(executed_ops, ensure_ascii=False),
                applied_at=applied_at,
            )
        )
    return {
        "migration_id": migration_id,
        "ontology_name": rt.ontology.name,
        "schema_fingerprint": plan.schema_fingerprint,
        "backup_path": backup_path,
        "operations": executed_ops,
        "applied_at": applied_at.isoformat(),
    }


def list_schema_migrations(rt: "OntologyRuntime", *, limit: int = 50) -> list[dict[str, Any]]:
    """Return applied schema migration audit history (newest first)."""
    insp = sa_inspect(rt.engine)
    if "ontology_schema_migrations" not in set(insp.get_table_names()):
        return []
    stmt = (
        select(rt._migrations_tbl)
        .where(rt._migrations_tbl.c.ontology_name == rt.ontology.name)
        .order_by(rt._migrations_tbl.c.applied_at.desc())
        .limit(limit)
    )
    with rt.engine.connect() as conn:
        rows = conn.execute(stmt).mappings().all()
    out: list[dict[str, Any]] = []
    for r in rows:
        out.append(
            {
                "migration_id": r["migration_id"],
                "ontology_name": r["ontology_name"],
                "schema_fingerprint": r["schema_fingerprint"],
                "backup_path": r["backup_path"],
                "operations": json.loads(r["operations_json"]) if r["operations_json"] else [],
                "applied_at": r["applied_at"].isoformat() if hasattr(r["applied_at"], "isoformat") else str(r["applied_at"]),
            }
        )
    return out


def init_runtime_schema(
    rt: "OntologyRuntime",
    *,
    strict_schema: bool,
    auto_migrate: bool,
    auto_backup: bool,
    backup_keep_last: int = 14,
) -> dict[str, Any] | None:
    """Initialize tables, optional pre-start backup, safe additive auto-migration, and ledger triggers."""
    entity_tables = compile_ontology_tables(rt.ontology)
    current_desc = rt.ontology.describe()

    if rt.engine.dialect.name == "postgresql":
        # Serialize concurrent multi-node schema init / DDL across replicas via PG session advisory lock
        lock_key = f"openontology_schema_init:{rt.ontology.name}"
        with rt.engine.connect() as lock_conn:
            lock_conn.execute(text("SELECT pg_advisory_lock(hashtext(:k))"), {"k": lock_key})
            lock_conn.commit()
            try:
                return _init_runtime_schema_locked(
                    rt,
                    entity_tables=entity_tables,
                    current_desc=current_desc,
                    strict_schema=strict_schema,
                    auto_migrate=auto_migrate,
                    auto_backup=auto_backup,
                    backup_keep_last=backup_keep_last,
                )
            finally:
                try:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(hashtext(:k))"), {"k": lock_key})
                    lock_conn.commit()
                except Exception:
                    pass
    return _init_runtime_schema_locked(
        rt,
        entity_tables=entity_tables,
        current_desc=current_desc,
        strict_schema=strict_schema,
        auto_migrate=auto_migrate,
        auto_backup=auto_backup,
        backup_keep_last=backup_keep_last,
    )


def _init_runtime_schema_locked(
    rt: "OntologyRuntime",
    *,
    entity_tables: list[Table],
    current_desc: Mapping[str, Any],
    strict_schema: bool,
    auto_migrate: bool,
    auto_backup: bool,
    backup_keep_last: int = 14,
) -> dict[str, Any] | None:
    db_file = resolve_sqlite_file_path(rt.db_url)
    if auto_backup and db_file is not None and db_file.is_file() and db_file.stat().st_size > 0:
        backup_sqlite_db(db_file, reason="startup", keep_last=backup_keep_last)

    applied_mig: dict[str, Any] | None = None
    pre_plan = plan_schema_migration(rt, entity_tables, current_desc)
    wi_tbl_names = {
        cls.__tablename__
        for cls in rt.ontology.entities.values()
        if issubclass(cls, WorkItem) and getattr(cls, "__tablename__", None)
    }
    grp_tbl_names = {
        cls.__tablename__
        for cls in rt.ontology.entities.values()
        if issubclass(cls, WorkItemGroup) and getattr(cls, "__tablename__", None)
    }
    if not auto_migrate and strict_schema:
        drifts: list[str] = []
        missing_by_tbl: dict[str, list[str]] = {}
        for op in pre_plan.additive_columns:
            if op.table_name in wi_tbl_names and op.column_name in _BUILTIN_WORK_ITEM_ADDITIVE_COLS:
                continue
            if op.table_name in grp_tbl_names and op.column_name in _BUILTIN_WORK_ITEM_GROUP_ADDITIVE_COLS:
                continue
            missing_by_tbl.setdefault(op.table_name, []).append(op.column_name)
        for tname, cols in sorted(missing_by_tbl.items()):
            drifts.append(f"Table {tname!r} is missing PIM column(s): {sorted(cols)}")
        drifts.extend(pre_plan.destructive_drifts)
        if drifts:
            raise GovernanceViolationError(
                "Persisted M0 Brain DB schema does not match current PIM model:\n- "
                + "\n- ".join(drifts)
                + "\nEnable auto_migrate=True (for safe additive columns) or migrate the persisted DB before continuing.",
                code="SCHEMA_DRIFT_DETECTED",
            )

    _migrate_builtin_work_items_tables(rt, entity_tables)

    plan = pre_plan
    if auto_migrate:
        plan = plan_schema_migration(rt, entity_tables, current_desc)
        applied_mig = apply_safe_schema_migration(rt, plan, backup_keep_last=backup_keep_last)

    runtime_metadata().create_all(rt.engine, tables=entity_tables)
    rt._sys_meta.create_all(rt.engine)

    # Backfill system tables on pre-existing persisted DBs
    insp = sa_inspect(rt.engine)
    existing_sys_tables = set(insp.get_table_names())
    if "ontology_ledger" in existing_sys_tables:
        ledger_cols = {c["name"] for c in insp.get_columns("ontology_ledger")}
        if "actor_rls_tags_json" not in ledger_cols:
            with rt.engine.begin() as conn:
                conn.execute(
                    text("ALTER TABLE ontology_ledger ADD COLUMN actor_rls_tags_json TEXT NOT NULL DEFAULT '{}'")
                )
    if "ontology_outbox" in existing_sys_tables:
        outbox_cols = {c["name"] for c in insp.get_columns("ontology_outbox")}
        dt_sql = "TIMESTAMP" if rt.engine.dialect.name == "postgresql" else "DATETIME"
        outbox_migrations = [
            ("mode", "VARCHAR NOT NULL DEFAULT 'sync'"),
            ("origin", "VARCHAR NOT NULL DEFAULT 'domain_commitment'"),
            ("source_entity_type", "VARCHAR"),
            ("source_entity_id", "VARCHAR"),
            ("sync_rule_id", "VARCHAR"),
            ("attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("max_retries", "INTEGER NOT NULL DEFAULT 3"),
            ("dead_letter_role", "VARCHAR NOT NULL DEFAULT ''"),
            ("rls_tags_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("lease_until", dt_sql),
        ]
        missing_ob = [(c, ddl) for c, ddl in outbox_migrations if c not in outbox_cols]
        if missing_ob:
            with rt.engine.begin() as conn:
                for col_name, col_ddl in missing_ob:
                    conn.execute(text(f'ALTER TABLE ontology_outbox ADD COLUMN "{col_name}" {col_ddl}'))

    if rt.engine.dialect.name == "sqlite":
        with rt.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TRIGGER IF NOT EXISTS trg_ledger_no_delete
                    BEFORE DELETE ON ontology_ledger
                    BEGIN
                        SELECT RAISE(ABORT, 'GOVERNANCE_VIOLATION: ontology_ledger is append-only');
                    END;
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TRIGGER IF NOT EXISTS trg_ledger_no_update
                    BEFORE UPDATE ON ontology_ledger
                    BEGIN
                        SELECT RAISE(ABORT, 'GOVERNANCE_VIOLATION: ontology_ledger is append-only');
                    END;
                    """
                )
            )
    elif rt.engine.dialect.name == "postgresql":
        with rt.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE OR REPLACE FUNCTION oo_ledger_append_only() RETURNS trigger AS $$
                    BEGIN
                        RAISE EXCEPTION 'GOVERNANCE_VIOLATION: ontology_ledger is append-only';
                    END;
                    $$ LANGUAGE plpgsql;
                    """
                )
            )
            conn.execute(text("DROP TRIGGER IF EXISTS trg_ledger_no_delete ON ontology_ledger"))
            conn.execute(
                text(
                    """
                    CREATE TRIGGER trg_ledger_no_delete
                    BEFORE DELETE ON ontology_ledger
                    FOR EACH ROW EXECUTE FUNCTION oo_ledger_append_only();
                    """
                )
            )
            conn.execute(text("DROP TRIGGER IF EXISTS trg_ledger_no_update ON ontology_ledger"))
            conn.execute(
                text(
                    """
                    CREATE TRIGGER trg_ledger_no_update
                    BEFORE UPDATE ON ontology_ledger
                    FOR EACH ROW EXECUTE FUNCTION oo_ledger_append_only();
                    """
                )
            )

    # Do not silently overwrite ontology_registry during non-migrating inspection (strict_schema=False, auto_migrate=False)
    if auto_migrate or strict_schema or not plan.has_changes:
        rt._write_registry_json(rt.ontology.name, current_desc)
    return applied_mig
