"""仓库权威文档目录（docs/）→ 多视角验收委员会企业长期记忆（KnowledgeDoc）幂等同步适配器。

遵循 RFC-0014（企业双态记忆内核）与 Gate 1（PIM 纯净度）：
* 所有文件系统读取严格位于 PSM ``runtime/`` 层，零侵入纯 PIM ``domain/``；
* 严格依据 ``docs/memory_manifest.json`` 白名单同步，物理排除 ``docs/archive/`` 与未并入基线的 Draft RFC；
* 全量变更经受控 OSDK 动作（``KnowledgeDoc.create_draft`` + ``KnowledgeDoc.publish``）执行，
  内容未变化时零写入、零版本抖动；内容更新时自动递增版本、原子替代旧生效版并写入不可变 ``Ledger``。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from openontology import Actor, KnowledgeDoc
from openontology.runtime import OntologyRuntime

DEFAULT_REPO_DOCS_DIR = Path(__file__).resolve().parents[3] / "docs"
MANIFEST_FILENAME = "memory_manifest.json"


def resolve_default_docs_dir() -> Path | None:
    """定位仓库默认 docs/ 目录（当存在 memory_manifest.json 时返回，否则返回 None）。"""
    cand = DEFAULT_REPO_DOCS_DIR
    if cand.is_dir() and (cand / MANIFEST_FILENAME).is_file():
        return cand
    return None


def _norm_str_list(raw: Any) -> list[str]:
    if not raw or not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    for item in raw:
        s = str(item or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def _matches_existing_published(existing: Any, desired: dict[str, Any]) -> bool:
    if existing is None or str(getattr(existing, "status", "")) != "PUBLISHED":
        return False
    return (
        str(existing.title or "") == desired["title"]
        and str(existing.doc_kind or "") == desired["doc_kind"]
        and str(existing.governance_tier or "") == desired["governance_tier"]
        and str(existing.summary or "") == desired["summary"]
        and str(existing.content_md or "") == desired["content_md"]
        and list(existing.audience_roles or ()) == desired["audience_roles"]
        and bool(existing.mandatory_on_dock) == desired["mandatory_on_dock"]
        and list(existing.linked_entities or ()) == desired["linked_entities"]
        and str(existing.owner_role or "") == desired["owner_role"]
    )


def sync_docs_directory_to_memory(
    runtime: OntologyRuntime,
    *,
    docs_dir: str | Path | None = None,
    actor: Actor | None = None,
    manifest_name: str = MANIFEST_FILENAME,
) -> dict[str, Any]:
    """将 ``docs/memory_manifest.json`` 声明的权威文档幂等同步为 ``KnowledgeDoc`` 企业长期记忆。"""
    root = Path(docs_dir).expanduser().resolve() if docs_dir is not None else resolve_default_docs_dir()
    if root is None or not root.is_dir():
        return {"ok": False, "skipped": True, "reason": "docs_dir_not_found", "created": 0, "updated": 0, "unchanged": 0}
    manifest_path = root / manifest_name
    if not manifest_path.is_file():
        return {"ok": False, "skipped": True, "reason": "manifest_not_found", "created": 0, "updated": 0, "unchanged": 0}

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = manifest.get("documents")
    if not isinstance(entries, list):
        raise ValueError(f"Invalid memory manifest {manifest_path}: 'documents' must be a list")

    eff_actor = actor or Actor(actor_id="auditor:meta", role="BlindSpotAuditor")
    sdk = runtime.osdk(eff_actor)
    existing_by_slug: dict[str, Any] = {
        str(doc.slug): doc
        for doc in sdk.objects(KnowledgeDoc).where(status="PUBLISHED").all()
    }

    created = 0
    updated = 0
    unchanged = 0
    synced_slugs: list[str] = []

    for item in entries:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "").strip()
        rel_path = str(item.get("path") or "").strip()
        if not slug or not rel_path:
            raise ValueError(f"Manifest entry missing slug or path: {item!r}")
        file_path = (root / rel_path).resolve()
        if not file_path.is_relative_to(root):
            raise ValueError(f"Manifest path escapes docs_dir boundary: {rel_path!r}")
        if not file_path.is_file():
            raise FileNotFoundError(f"Manifest document file not found: {file_path}")

        content_md = file_path.read_text(encoding="utf-8")
        desired = {
            "slug": slug,
            "title": str(item.get("title") or slug).strip(),
            "doc_kind": str(item.get("doc_kind") or "reference").strip().lower(),
            "governance_tier": str(item.get("governance_tier") or "L1_OPERATIONAL").strip().upper(),
            "summary": str(item.get("summary") or "").strip(),
            "content_md": content_md,
            "audience_roles": _norm_str_list(item.get("audience_roles")) or ["*"],
            "mandatory_on_dock": bool(item.get("mandatory_on_dock", False)),
            "linked_entities": _norm_str_list(item.get("linked_entities")),
            "owner_role": str(item.get("owner_role") or "BlindSpotAuditor").strip(),
        }

        cur = existing_by_slug.get(slug)
        if _matches_existing_published(cur, desired):
            unchanged += 1
            synced_slugs.append(slug)
            continue

        doc_id = sdk.actions.invoke("KnowledgeDoc.create_draft", **desired).return_value
        sdk.actions.invoke("KnowledgeDoc.publish", doc_id=doc_id)
        if cur is None:
            created += 1
        else:
            updated += 1
        synced_slugs.append(slug)

    return {
        "ok": True,
        "docs_dir": str(root),
        "total": len(synced_slugs),
        "created": created,
        "updated": updated,
        "unchanged": unchanged,
        "slugs": synced_slugs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="将 OpenOntology docs/ 权威文档目录幂等同步入多视角验收委员会长期记忆库")
    parser.add_argument("--db", required=True, help="持久化 SQLite 脑库路径（如 data/brain.sqlite3）或 SQLAlchemy db_url")
    parser.add_argument("--docs-dir", default=str(DEFAULT_REPO_DOCS_DIR), help="权威文档目录路径（默认仓库 docs/）")
    args = parser.parse_args(argv)

    from examples.multi_perspective_qa.runtime.multi_perspective_qa_runtime import build_runtime

    db_url = args.db if "://" in args.db else f"sqlite:///{Path(args.db).expanduser().resolve()}"
    rt = build_runtime(db_url=db_url, sync_repo_docs=False)
    try:
        report = sync_docs_directory_to_memory(rt, docs_dir=args.docs_dir)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    finally:
        rt.close()


if __name__ == "__main__":
    raise SystemExit(main())
