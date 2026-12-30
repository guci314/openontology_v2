"""Tests for zero-downtime safe additive schema auto-migration & online SQLite backup/restore."""

from __future__ import annotations

import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor, Entity, Ontology, TxContext, field
from openontology.errors import GovernanceViolationError
from openontology.runtime import OntologyRuntime, backup_sqlite_db, list_sqlite_backups, restore_sqlite_db

ROOT = Path(__file__).resolve().parents[1]


def test_safe_additive_auto_migration_creates_pre_backup_adds_columns_and_preserves_data(tmp_path: Path) -> None:
    db_file = tmp_path / "prod_brain.sqlite3"
    db_url = f"sqlite:///{db_file}"

    # V1 schema + seed real business row
    onto_v1 = Ontology("mig_v1_demo")

    @onto_v1.entity
    class MigRecord(Entity):
        rec_id: str = field(primary_key=True)
        title: str

    @onto_v1.action(roles=("admin",))
    def create_rec(tx: TxContext, rec_id: str, title: str) -> str:
        tx.add(MigRecord(rec_id=rec_id, title=title))
        return rec_id

    rt1 = OntologyRuntime(onto_v1, db_url=db_url)
    try:
        rt1.execute(Actor(actor_id="a1", role="admin"), "create_rec", rec_id="R-001", title="老数据")
    finally:
        rt1.close()

    # V2 schema in fresh subprocess (avoids SQLAlchemy imperative mapper name collision):
    # adds defaulted int, optional str, indexed str, and Decimal default columns + auto_migrate=True
    probe = tmp_path / "mig_v2.py"
    probe.write_text(
        f"""
from decimal import Decimal
from openontology import Actor, Entity, Ontology, TxContext, field
from openontology.runtime import OntologyRuntime

onto = Ontology("mig_v1_demo")

@onto.entity
class MigRecord(Entity):
    rec_id: str = field(primary_key=True)
    title: str
    priority: int = 2
    category: str = field(default="standard", index=True)
    note: str | None = None
    fee: Decimal = Decimal("12.50")

@onto.action(roles=("admin",))
def create_rec(tx: TxContext, rec_id: str, title: str, priority: int = 5, note: str | None = None) -> str:
    tx.add(MigRecord(rec_id=rec_id, title=title, priority=priority, note=note))
    return rec_id

rt = OntologyRuntime(onto, db_url={db_url!r}, auto_migrate=True)
try:
    assert rt.last_migration is not None
    assert rt.last_migration["backup_path"], "Pre-migration backup must be created automatically"
    sdk = rt.osdk(Actor(actor_id="a1", role="admin"))
    old_row = sdk.objects(MigRecord).get("R-001")
    assert old_row is not None
    assert old_row.title == "老数据"
    assert old_row.priority == 2
    assert old_row.category == "standard"
    assert old_row.note is None
    assert old_row.fee == Decimal("12.50")

    sdk.actions.invoke("create_rec", rec_id="R-002", title="新数据", priority=9, note="已升级")
    new_row = sdk.objects(MigRecord).get("R-002")
    assert new_row is not None and new_row.priority == 9 and new_row.note == "已升级"

    migs = rt.schema_migrations()
    assert len(migs) == 1
    assert len(migs[0]["operations"]) >= 4
    baks = rt.list_backups()
    assert len(baks) >= 1 and baks[0].reason == "pre_migrate"
    print("MIGRATE_V2_OK")
finally:
    rt.close()
""",
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(probe)], cwd=str(ROOT), capture_output=True, text=True, check=True)
    assert "MIGRATE_V2_OK" in proc.stdout


def test_destructive_schema_drift_hard_blocked_even_with_auto_migrate(tmp_path: Path) -> None:
    db_file = tmp_path / "dest_brain.sqlite3"
    db_url = f"sqlite:///{db_file}"

    onto_v1 = Ontology("dest_demo")

    @onto_v1.entity
    class DestItem(Entity):
        item_id: str = field(primary_key=True)
        label: str
        qty: int = 1

    @onto_v1.action(roles=("admin",))
    def add_item(tx: TxContext, item_id: str, label: str) -> str:
        tx.add(DestItem(item_id=item_id, label=label))
        return item_id

    rt1 = OntologyRuntime(onto_v1, db_url=db_url)
    try:
        rt1.execute(Actor(actor_id="a1", role="admin"), "add_item", item_id="D-1", label="已存记录")
    finally:
        rt1.close()

    # Case A: Removing existing column OR adding NOT NULL column without default on non-empty table MUST fail closed
    probe = tmp_path / "dest_v2.py"
    probe.write_text(
        f"""
from openontology import Entity, Ontology, field
from openontology.errors import GovernanceViolationError
from openontology.runtime import OntologyRuntime

onto = Ontology("dest_demo")

@onto.entity
class DestItem(Entity):
    item_id: str = field(primary_key=True)
    label: str
    # qty removed AND required_code added with no default on non-empty table!
    required_code: str

try:
    OntologyRuntime(onto, db_url={db_url!r}, auto_migrate=True)
except GovernanceViolationError as exc:
    print("DESTRUCTIVE_CODE:" + exc.code)
    assert "removed from PIM" in str(exc)
    assert "no default value" in str(exc)
else:
    raise SystemExit("Expected SCHEMA_DESTRUCTIVE_DRIFT")
""",
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(probe)], cwd=str(ROOT), capture_output=True, text=True, check=True)
    assert "DESTRUCTIVE_CODE:SCHEMA_DESTRUCTIVE_DRIFT" in proc.stdout


def test_online_sqlite_backup_rolling_retention_and_restore(tmp_path: Path) -> None:
    db_file = tmp_path / "live.sqlite3"
    db_url = f"sqlite:///{db_file}"

    onto = Ontology("bak_demo")

    @onto.entity
    class NoteDoc(Entity):
        doc_id: str = field(primary_key=True)
        body: str

    @onto.action(roles=("admin",))
    def save_doc(tx: TxContext, doc_id: str, body: str) -> str:
        tx.add(NoteDoc(doc_id=doc_id, body=body))
        return doc_id

    rt = OntologyRuntime(onto, db_url=db_url, auto_backup=True, backup_keep_last=3)
    try:
        rt.execute(Actor(actor_id="a1", role="admin"), "save_doc", doc_id="N-1", body="第一版")
        b1 = rt.backup_database(reason="checkpoint1", keep_last=3)
        assert b1.integrity_ok is True
        assert Path(b1.path).is_file()

        # Add more data after b1
        rt.execute(Actor(actor_id="a1", role="admin"), "save_doc", doc_id="N-2", body="第二版误操作")
        # Create 3 more backups to verify rolling retention caps at 3
        for idx in range(3):
            backup_sqlite_db(db_file, reason=f"rot_{idx}", keep_last=3)
        assert len(list_sqlite_backups(db_file)) == 3
    finally:
        rt.close()

    # Restore from an explicit backup saved before N-2 was added
    snap_dir = tmp_path / "custom_snaps"
    rt2 = OntologyRuntime(onto, db_url=db_url)
    try:
        # First make a known backup with 2 rows, then add row 3, then restore
        snap = rt2.backup_database(reason="known_good", backup_dir=snap_dir, keep_last=5)
        rt2.execute(Actor(actor_id="a1", role="admin"), "save_doc", doc_id="N-3", body="待回滚记录")
        assert rt2.osdk(Actor(actor_id="a1", role="admin")).objects(NoteDoc).get("N-3") is not None
    finally:
        rt2.close()

    res = restore_sqlite_db(snap.path, db_file, backup_dir=snap_dir)
    assert res["integrity_ok"] is True
    assert res["pre_restore_backup"] is not None

    rt3 = OntologyRuntime(onto, db_url=db_url)
    try:
        sdk = rt3.osdk(Actor(actor_id="a1", role="admin"))
        assert sdk.objects(NoteDoc).get("N-1") is not None
        assert sdk.objects(NoteDoc).get("N-2") is not None
        assert sdk.objects(NoteDoc).get("N-3") is None
    finally:
        rt3.close()
