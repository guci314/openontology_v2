"""Enterprise 3-piece essentials worker handlers: CSV/Excel import-export, Attachments, and Print HTML (Layer C · MCP)."""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from ..errors import GovernanceViolationError, NotFoundError, PermissionDeniedError
from ..runtime.attachments import AttachmentStore
from ..runtime.migrations import resolve_sqlite_file_path
from ..runtime.print_doc import render_entity_print_html
from ..runtime.security import json_safe as _json_safe
from ..runtime.tabular import build_import_template_csv, export_entity_tabular, run_batch_import

if TYPE_CHECKING:
    from ._m0_worker import M0SessionWorker

ENTERPRISE_WORLD_OPS = frozenset(
    {
        "export_tabular",
        "import_tabular",
        "import_template",
        "upload_attachment",
        "get_attachment",
        "render_print_doc",
    }
)


def _resolve_attachment_store(w: "M0SessionWorker") -> AttachmentStore:
    cached = getattr(w, "_attachment_store", None)
    if cached is not None:
        return cached
    env_att_dir = str(os.environ.get("OO_ATTACHMENTS_DIR") or "").strip()
    db_file = resolve_sqlite_file_path(w.runtime.db_url)
    if env_att_dir:
        base_dir = Path(env_att_dir).expanduser().resolve()
    elif db_file is not None:
        base_dir = db_file.parent / ".attachments"
    else:
        base_dir = Path(w._adapter_dir).expanduser().resolve() / ".attachments"
    meta_url = None if db_file is not None or str(w.runtime.db_url).startswith("sqlite") else w.runtime.db_url
    store = AttachmentStore(base_dir, metadata_db_url=meta_url)
    setattr(w, "_attachment_store", store)
    return store


def handle_enterprise_ops(w: "M0SessionWorker", op: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """Execute generic OSDK-governed tabular export/import, attachment upload/download, and A4 print HTML."""
    # Attachments are permitted on internal role AND mailbox surfaces (so field operators can attach evidence),
    # while tabular export/import and print docs require an internal role surface.
    if op in ("upload_attachment", "get_attachment"):
        if w.surface == "public":
            raise PermissionDeniedError("公开自助门户禁止直接访问内部附件库", code="PERMISSION_DENIED")
    else:
        if w.surface in ("public", "mailbox"):
            raise PermissionDeniedError(
                f"world_ops op={op!r} is forbidden on surface={w.surface!r}",
                code="MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN" if w.surface == "mailbox" else "PERMISSION_DENIED",
            )

    if op == "export_tabular":
        entity = str(params.get("entity") or "").strip()
        fmt = str(params.get("format") or "csv").strip().lower()
        where = params.get("where") if isinstance(params.get("where"), Mapping) else None
        limit = int(params.get("limit") or 1000)
        res = export_entity_tabular(w.runtime, w.actor, entity, fmt=fmt, where=where, limit=limit)
        return {
            "entity": res["entity"],
            "format": res["format"],
            "filename": res["filename"],
            "mime_type": res["mime_type"],
            "row_count": res["row_count"],
            "content_base64": base64.b64encode(res["bytes"]).decode("ascii"),
        }

    if op == "import_template":
        action_name = str(params.get("action") or "").strip()
        tpl = build_import_template_csv(w.runtime, w.actor, action_name)
        return {
            "action": tpl["action"],
            "filename": tpl["filename"],
            "mime_type": tpl["mime_type"],
            "columns": tpl["columns"],
            "content_base64": base64.b64encode(tpl["bytes"]).decode("ascii"),
        }

    if op == "import_tabular":
        action_name = str(params.get("action") or "").strip()
        filename = str(params.get("filename") or "import.csv").strip()
        raw_b64 = str(params.get("content_base64") or "").strip()
        if not raw_b64:
            raise GovernanceViolationError("导入文件内容不能为空", code="EMPTY_IMPORT_FILE")
        try:
            raw_bytes = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:
            raise GovernanceViolationError("导入文件 Base64 编码无效", code="INVALID_TABULAR_FILE") from exc
        dry_run = bool(params.get("dry_run", True))
        atomic = bool(params.get("atomic", True))
        col_map = params.get("column_map") if isinstance(params.get("column_map"), Mapping) else None
        report = run_batch_import(
            w.runtime,
            w.actor,
            action_name,
            filename=filename,
            raw_bytes=raw_bytes,
            dry_run=dry_run,
            atomic=atomic,
            column_map=col_map,
        )
        return _json_safe(report)

    if op == "upload_attachment":
        filename = str(params.get("filename") or "attachment.bin").strip()
        raw_b64 = str(params.get("content_base64") or "").strip()
        if not raw_b64:
            raise GovernanceViolationError("附件内容不能为空", code="EMPTY_ATTACHMENT")
        try:
            raw_bytes = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:
            raise GovernanceViolationError("附件 Base64 编码无效", code="INVALID_ATTACHMENT_ENCODING") from exc
        store = _resolve_attachment_store(w)
        rec = store.save(
            actor=w.actor,
            world_uri=w.runtime.world_uri,
            filename=filename,
            raw_bytes=raw_bytes,
            declared_content_type=str(params.get("content_type") or "") or None,
        )
        return {"attachment": rec.to_ref().model_dump(mode="json"), "meta": rec.to_dict()}

    if op == "get_attachment":
        att_id = str(params.get("attachment_id") or "").strip()
        store = _resolve_attachment_store(w)
        rec, raw_bytes = store.load(
            att_id,
            actor=w.actor,
            world_uri=w.runtime.world_uri,
            rls_unscoped=w.runtime._is_rls_unscoped(w.actor),
        )
        return {
            "attachment_id": rec.attachment_id,
            "filename": rec.filename,
            "content_type": rec.content_type,
            "size_bytes": rec.size_bytes,
            "sha256": rec.sha256,
            "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
        }

    if op == "render_print_doc":
        entity_name = str(params.get("entity") or "").strip()
        pk_val = params.get("pk")
        ecls = w.runtime.ontology.entities.get(entity_name)
        if ecls is None:
            raise GovernanceViolationError(f"未知业务对象：{entity_name}", code="UNKNOWN_ENTITY")
        if pk_val is None or str(pk_val).strip() == "":
            raise GovernanceViolationError("打印单据必须提供主键值 pk", code="MISSING_PK")
        obj = w.sdk.objects(ecls).get(pk_val)
        if obj is None:
            raise NotFoundError(f"未找到单据 {entity_name}({pk_val}) 或当前账号无权查看", code="ENTITY_NOT_FOUND")
        raw_item = _json_safe(obj.to_dict())
        masked = ecls.__oo_masked__
        safe_item = (
            dict(raw_item)
            if w.actor.unmasked
            else {k: ("***" if k in masked else v) for k, v in raw_item.items()}
        )
        state_labels = dict(getattr(ecls, "__oo_state_labels__", {}) or {})
        st_field = ecls.__oo_status_field__
        raw_st = str(safe_item.get(st_field) or "")
        status_label = str(state_labels.get(raw_st) or raw_st) if raw_st else ""
        from decimal import Decimal as _Decimal

        fields_meta = [
            {
                "name": fn,
                "label": str(fm.description or "").strip() or w._COMMON_FIELD_ZH.get(fn, fn),
                "choice_labels": dict(getattr(fm, "choice_labels", {}) or {}),
                "is_numeric": getattr(fm, "base_type", None) in (_Decimal, float),
            }
            for fn, fm in ecls.__oo_fields__.items()
            if fn not in ("rls_scope", "_entity_type")
        ]
        related = w._build_related_tables(ecls, pk_val)
        for rt_tbl in related:
            rel_ecls = w.runtime.ontology.entities.get(str(rt_tbl.get("entity_type") or ""))
            if rel_ecls is not None:
                for c in rt_tbl.get("columns") or []:
                    fm = rel_ecls.__oo_fields__.get(str(c.get("name") or ""))
                    if fm is not None:
                        c["is_numeric"] = getattr(fm, "base_type", None) in (_Decimal, float)
        ent_label = w._entity_display_label(ecls)
        org_title = w._world_display_name or w._ontology_display_label()
        role_disp = ""
        if w.actor.role in w.runtime.ontology.roles:
            role_disp = w._display_label_from_doc(w.runtime.ontology.roles[w.actor.role].description, w.actor.role)
        base_actor = w.actor_display_name or w.actor.actor_id
        actor_label = (
            f"{base_actor}（{role_disp}）"
            if role_disp and base_actor and role_disp not in base_actor
            else base_actor
        )
        top_ref_labels = w._resolve_ref_labels_for_rows(ecls, [safe_item])
        act_lbls_map = w._actor_labels_map()
        if act_lbls_map:
            for fn, val in safe_item.items():
                if fn not in masked and isinstance(val, str) and val in act_lbls_map:
                    top_ref_labels.setdefault(fn, {})[val] = act_lbls_map[val]
        clk_dt = w.runtime.clock.now
        local_dt = clk_dt.astimezone() if clk_dt.tzinfo is not None else clk_dt
        html_doc = render_entity_print_html(
            org_title=org_title,
            entity_label=ent_label,
            pk_value=str(pk_val),
            status_label=status_label,
            fields=fields_meta,
            item=safe_item,
            related_tables=related,
            actor_label=actor_label,
            printed_at=local_dt.strftime("%Y-%m-%d %H:%M"),
            state_labels=state_labels,
            ref_labels=top_ref_labels,
        )
        return {
            "entity": entity_name,
            "pk": str(pk_val),
            "title": f"{ent_label} · {pk_val}",
            "html": html_doc,
        }

    raise ValueError(f"Unsupported enterprise world_ops op: {op!r}")
