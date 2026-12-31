"""Generic OSDK-governed CSV & Excel (.xlsx) Export and Two-Phase Batch Import (Layer B · Runtime PSM).

Zero third-party Excel libraries required (pure Python stdlib ``csv`` + ``zipfile`` + ``xml.etree``).
Design invariants:
* **100% OSDK-Governed**: Exports read strictly through ``Actor`` OSDK (enforcing RLS & field masking
  so masked fields remain ``***`` and unauthorized rows never leak). Imports validate & execute every
  row through governed ``OntologyRuntime.execute`` (enforcing RBAC, RLS, FSM, and ``@invariant``).
* **CSV Formula Injection Guard**: String cells starting with ``=``, ``+``, ``-``, ``@``, ``\t``, or ``\r``
  are neutralized with a leading apostrophe on CSV export.
* **ZIP Bomb Guard**: ``.xlsx`` parsing caps uncompressed entry sizes and row counts.
* **Two-Phase Import**: ``preview_batch_import`` validates every row inside a rolled-back savepoint
  (zero DB mutation), returning exact per-row diffs and errors before ``commit_batch_import``.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Mapping, Sequence
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as _xml_escape

from ..dsl import Actor, AttachmentRef, Entity, WorkItem, _TX_STATUS_WRITE_LOG
from ..errors import GovernanceViolationError, InvariantError, NotFoundError, OpenOntologyError, PermissionDeniedError

if TYPE_CHECKING:
    from .engine import OntologyRuntime

_MAX_XLSX_BYTES = 15 * 1024 * 1024
_MAX_XLSX_XML_BYTES = 25 * 1024 * 1024
_MAX_IMPORT_ROWS = 2000
_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")
_COL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


def _format_attachment_ref(val: Any) -> str | None:
    if isinstance(val, Mapping) and "attachment_id" in val and "filename" in val:
        fname = str(val.get("filename") or "").strip()
        if fname:
            return fname
        return str(val.get("attachment_id") or "")
    return None


def _neutralize_csv_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "是" if val else "否"
    att_txt = _format_attachment_ref(val)
    if att_txt is not None:
        s = att_txt
    elif isinstance(val, (dict, list)):
        s = json.dumps(val, ensure_ascii=False, default=str)
    elif isinstance(val, (datetime, date)):
        s = val.isoformat()
    else:
        s = str(val)
    if s and s[0] in _FORMULA_TRIGGERS:
        # Preserve negative numbers like -12.50 while neutralizing formulas like -CMD|...
        if s[0] == "-" and re.match(r"^-\d+(?:\.\d+)?$", s):
            return s
        return "'" + s
    return s


def _col_index_to_excel_letters(idx0: int) -> str:
    n = idx0 + 1
    out: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(65 + rem))
    return "".join(reversed(out))


def _excel_letters_to_col_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def export_rows_to_csv_bytes(
    columns: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
) -> bytes:
    """Export OSDK-filtered rows to UTF-8-with-BOM CSV bytes (opens cleanly in Chinese Excel)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    col_names = [str(c["name"]) for c in columns]
    col_headers = [str(c.get("label") or c["name"]) for c in columns]
    writer.writerow(col_headers)
    for row in rows:
        writer.writerow([_neutralize_csv_cell(row.get(cn)) for cn in col_names])
    return buf.getvalue().encode("utf-8-sig")


def export_rows_to_xlsx_bytes(
    columns: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    *,
    sheet_name: str = "数据导出",
) -> bytes:
    """Export OSDK-filtered rows to a standards-compliant minimal OOXML ``.xlsx`` workbook."""
    safe_sheet = re.sub(r"[\[\]:*?/\\]+", "_", str(sheet_name or "Export")).strip()[:31] or "Export"
    col_names = [str(c["name"]) for c in columns]
    col_headers = [str(c.get("label") or c["name"]) for c in columns]

    def _cell_xml(row_idx1: int, col_idx0: int, raw: Any, *, is_header: bool = False) -> str:
        ref = f"{_col_index_to_excel_letters(col_idx0)}{row_idx1}"
        style_attr = ' s="1"' if is_header else ""
        if raw is None or raw == "":
            return f'<c r="{ref}"{style_attr}/>'
        if not is_header and isinstance(raw, (int, float, Decimal)) and not isinstance(raw, bool):
            return f'<c r="{ref}"{style_attr}><v>{raw}</v></c>'
        att_txt = _format_attachment_ref(raw)
        if att_txt is not None:
            txt = att_txt
        elif isinstance(raw, bool):
            txt = "是" if raw else "否"
        elif isinstance(raw, (dict, list)):
            txt = json.dumps(raw, ensure_ascii=False, default=str)
        elif isinstance(raw, (datetime, date)):
            txt = raw.isoformat()
        else:
            txt = str(raw)
        # Strip illegal XML 1.0 control characters and neutralize spreadsheet formula triggers
        txt = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", txt)
        if not is_header and txt and txt[0] in _FORMULA_TRIGGERS:
            if not (txt[0] == "-" and re.match(r"^-\d+(?:\.\d+)?$", txt)):
                txt = "'" + txt
        return f'<c r="{ref}" t="inlineStr"{style_attr}><is><t xml:space="preserve">{_xml_escape(txt)}</t></is></c>'

    xml_rows: list[str] = []
    hdr_cells = "".join(_cell_xml(1, ci, h, is_header=True) for ci, h in enumerate(col_headers))
    xml_rows.append(f'<row r="1">{hdr_cells}</row>')
    for r_idx, row in enumerate(rows, start=2):
        cells = "".join(_cell_xml(r_idx, ci, row.get(cn)) for ci, cn in enumerate(col_names))
        xml_rows.append(f'<row r="{r_idx}">{cells}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        "</worksheet>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{_xml_escape(safe_sheet)}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        "</fonts>"
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        "</cellXfs>"
        "</styleSheet>"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels_xml.encode("utf-8"))
        zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml.encode("utf-8"))
        zf.writestr("xl/styles.xml", styles_xml.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml.encode("utf-8"))
    return out.getvalue()


def export_entity_tabular(
    rt: "OntologyRuntime",
    actor: Actor,
    entity_name: str,
    *,
    fmt: str = "csv",
    where: Mapping[str, Any] | None = None,
    limit: int = 1000,
) -> dict[str, Any]:
    """Query an Entity strictly through Actor OSDK (RLS + masking enforced) and serialize to CSV or XLSX."""
    ecls = rt.ontology.entities.get(entity_name)
    if ecls is None:
        raise GovernanceViolationError(f"未知业务对象：{entity_name}", code="UNKNOWN_ENTITY")
    eff_fmt = str(fmt or "csv").strip().lower()
    if eff_fmt not in ("csv", "xlsx"):
        raise GovernanceViolationError(f"不支持的导出格式：{eff_fmt}", code="UNSUPPORTED_EXPORT_FORMAT")

    sdk = rt.osdk(actor)
    qs = sdk.objects(ecls)
    if where:
        qs = qs.where(**dict(where))
    proxies = qs.limit(max(1, min(int(limit), 5000))).all()
    masked = ecls.__oo_masked__
    state_labels = dict(getattr(ecls, "__oo_state_labels__", {}) or {})
    columns: list[dict[str, Any]] = []
    for fname, fmeta in ecls.__oo_fields__.items():
        if fname in ("rls_scope", "_entity_type"):
            continue
        columns.append(
            {
                "name": fname,
                "label": str(fmeta.description or "").strip() or fname,
                "masked": fname in masked,
                "base_type": getattr(fmeta, "base_type", None),
                "choice_labels": dict(getattr(fmeta, "choice_labels", {}) or {}),
            }
        )

    rows_out: list[dict[str, Any]] = []
    for p in proxies:
        raw = p.to_dict()
        clean_row: dict[str, Any] = {}
        for col in columns:
            cn = col["name"]
            val = raw.get(cn)
            if col["masked"] and not actor.unmasked:
                clean_row[cn] = "***"
            elif cn == ecls.__oo_status_field__ and isinstance(val, str) and val in state_labels:
                clean_row[cn] = state_labels[val]
            elif isinstance(val, str) and col["choice_labels"] and val in col["choice_labels"]:
                clean_row[cn] = col["choice_labels"][val]
            elif isinstance(val, str) and col["base_type"] in (Decimal, int, float):
                try:
                    if col["base_type"] is int:
                        clean_row[cn] = int(val)
                    elif col["base_type"] is float:
                        clean_row[cn] = float(val)
                    else:
                        clean_row[cn] = Decimal(val)
                except Exception:
                    clean_row[cn] = val
            else:
                clean_row[cn] = val
        rows_out.append(clean_row)

    doc_title = (ecls.__doc__ or "").strip().splitlines()[0] if ecls.__doc__ else entity_name
    sheet_title = re.split(r"[：:（(。，,\n]", doc_title)[0].strip() or entity_name
    if eff_fmt == "xlsx":
        payload = export_rows_to_xlsx_bytes(columns, rows_out, sheet_name=sheet_title)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ext = "xlsx"
    else:
        payload = export_rows_to_csv_bytes(columns, rows_out)
        mime = "text/csv; charset=utf-8"
        ext = "csv"
    safe_stem = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", sheet_title).strip("_") or entity_name
    return {
        "entity": entity_name,
        "format": eff_fmt,
        "filename": f"{safe_stem}.{ext}",
        "mime_type": mime,
        "row_count": len(rows_out),
        "bytes": payload,
    }


def _read_zip_member_capped(zf: zipfile.ZipFile, name: str, max_bytes: int) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > max_bytes:
        raise GovernanceViolationError("Excel 表格内容过大，超出导入限制", code="IMPORT_FILE_TOO_LARGE")
    with zf.open(info, "r") as fp:
        data = fp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise GovernanceViolationError("Excel 表格解压体积超出导入限制", code="IMPORT_FILE_TOO_LARGE")
    return data


def _parse_xlsx_bytes(raw_bytes: bytes) -> tuple[list[str], list[dict[str, str]]]:
    if len(raw_bytes) > _MAX_XLSX_BYTES:
        raise GovernanceViolationError("Excel 文件超过 15MB 限制", code="IMPORT_FILE_TOO_LARGE")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise GovernanceViolationError("无法解析 Excel (.xlsx) 文件格式", code="INVALID_TABULAR_FILE") from exc

    with zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(_read_zip_member_capped(zf, "xl/sharedStrings.xml", _MAX_XLSX_XML_BYTES))
            for si in ss_root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared_strings.append("".join(parts))

        sheet_target = "xl/worksheets/sheet1.xml"
        if sheet_target not in names:
            sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            if not sheets:
                raise GovernanceViolationError("Excel 文件中未找到有效工作表", code="INVALID_TABULAR_FILE")
            sheet_target = sheets[0]

        sh_root = ET.fromstring(_read_zip_member_capped(zf, sheet_target, _MAX_XLSX_XML_BYTES))
        grid_rows: list[list[str]] = []
        for row_el in sh_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            row_cells: dict[int, str] = {}
            next_col = 0
            for c_el in row_el:
                if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                    continue
                ref = str(c_el.attrib.get("r") or "")
                m = _COL_REF_RE.match(ref)
                col_idx = _excel_letters_to_col_index(m.group(1)) if m else next_col
                next_col = col_idx + 1
                ctype = str(c_el.attrib.get("t") or "")
                val_txt = ""
                if ctype == "inlineStr":
                    val_txt = "".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t")
                else:
                    v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    raw_v = v_el.text if v_el is not None and v_el.text is not None else ""
                    if ctype == "s" and raw_v.isdigit():
                        idx_ss = int(raw_v)
                        val_txt = shared_strings[idx_ss] if 0 <= idx_ss < len(shared_strings) else ""
                    elif ctype == "b":
                        val_txt = "true" if raw_v == "1" else "false"
                    else:
                        val_txt = raw_v
                row_cells[col_idx] = val_txt.strip()
            if row_cells:
                max_c = max(row_cells.keys())
                grid_rows.append([row_cells.get(i, "") for i in range(max_c + 1)])
            if len(grid_rows) > _MAX_IMPORT_ROWS + 1:
                raise GovernanceViolationError(f"单次批量导入最多支持 {_MAX_IMPORT_ROWS} 行", code="IMPORT_ROW_LIMIT_EXCEEDED")

    if not grid_rows:
        return [], []
    headers = [h.strip() for h in grid_rows[0]]
    records: list[dict[str, str]] = []
    for raw_r in grid_rows[1:]:
        if all(not str(x).strip() for x in raw_r):
            continue
        rec = {headers[i]: (raw_r[i] if i < len(raw_r) else "") for i in range(len(headers)) if headers[i]}
        records.append(rec)
    return [h for h in headers if h], records


def _parse_csv_bytes(raw_bytes: bytes) -> tuple[list[str], list[dict[str, str]]]:
    if len(raw_bytes) > _MAX_XLSX_BYTES:
        raise GovernanceViolationError("CSV 文件超过 15MB 限制", code="IMPORT_FILE_TOO_LARGE")
    text_str: str | None = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text_str = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text_str is None:
        raise GovernanceViolationError("无法识别 CSV 文件编码（支持 UTF-8 / GBK）", code="INVALID_TABULAR_FILE")
    reader = csv.reader(io.StringIO(text_str))
    rows = list(reader)
    if not rows:
        return [], []
    headers = [str(h or "").strip() for h in rows[0]]
    records: list[dict[str, str]] = []
    for raw_r in rows[1:]:
        if all(not str(x or "").strip() for x in raw_r):
            continue
        if len(records) >= _MAX_IMPORT_ROWS:
            raise GovernanceViolationError(f"单次批量导入最多支持 {_MAX_IMPORT_ROWS} 行", code="IMPORT_ROW_LIMIT_EXCEEDED")
        rec = {headers[i]: str(raw_r[i] if i < len(raw_r) else "").strip() for i in range(len(headers)) if headers[i]}
        records.append(rec)
    return [h for h in headers if h], records


def parse_tabular_bytes(filename: str, raw_bytes: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Parse ``.csv`` or ``.xlsx`` bytes into ``(headers, list_of_row_dicts)``."""
    low = str(filename or "").strip().lower()
    if low.endswith(".xlsx") or raw_bytes[:4] == b"PK\x03\x04":
        return _parse_xlsx_bytes(raw_bytes)
    return _parse_csv_bytes(raw_bytes)


def _infer_created_entities(rt: "OntologyRuntime", aspec: Any, hints: Mapping[str, Any]) -> list[type[Entity]]:
    """Infer target Entity class(es) created by a batch-import action (100% generic)."""
    found: list[type[Entity]] = []
    seen: set[str] = set()
    for h in hints.values():
        auto_info = h.get("auto_id") if isinstance(h, Mapping) else None
        if isinstance(auto_info, Mapping) and auto_info.get("entity"):
            en = str(auto_info["entity"])
            ecls = rt.ontology.entities.get(en)
            if ecls is not None and en not in seen:
                seen.add(en)
                found.append(ecls)
    if aspec.entity_cls is not None and aspec.entity_cls.__name__ not in seen:
        seen.add(aspec.entity_cls.__name__)
        found.append(aspec.entity_cls)
    try:
        sem = rt.ontology._extract_action_semantics(aspec, rt.ontology.entities)
        for en, _ in sem.get("creates", ()):
            ecls = rt.ontology.entities.get(en)
            if ecls is not None and en not in seen:
                seen.add(en)
                found.append(ecls)
    except Exception:
        pass
    return found


def _resolve_batch_pk_param(rt: "OntologyRuntime", aspec: Any, hints: Mapping[str, Any]) -> str | None:
    """Resolve the action's own creation primary-key parameter for in-batch duplicate detection.

    Strictly prioritizes ``auto_id`` params first, then the created target entity's own primary key
    (excluding foreign-key ``Ref[T]`` parameters like ``client_code`` so multiple rows for the same
    parent entity never trigger false duplicate-key collisions!).
    """
    model_fields = aspec.params_model.model_fields
    # 1. Explicit or inferred auto-generated creation PK always wins
    for p, h in hints.items():
        if isinstance(h, Mapping) and h.get("auto_id") and p in model_fields:
            return p
    # 2. Target created entity's own primary key (must NOT be a foreign key Ref[T])
    for ecls in _infer_created_entities(rt, aspec, hints):
        pk_name = ecls.primary_key_name()
        if pk_name in model_fields:
            h = hints.get(pk_name) or {}
            if not (isinstance(h, Mapping) and h.get("ref_entity")):
                return pk_name
    # 3. Generic fallback: non-FK, non-RLS *_id / *_code param
    all_rls_cols = {col for ec in rt.ontology.entities.values() for col in ec.__oo_rls__}
    for p in model_fields:
        h = hints.get(p) or {}
        if isinstance(h, Mapping) and h.get("ref_entity"):
            continue
        if p in all_rls_cols:
            continue
        if p.endswith("_id") or p.endswith("_code"):
            return p
    return None


def _auto_build_column_map(
    rt: "OntologyRuntime",
    action_name: str,
    headers: Sequence[str],
    explicit_map: Mapping[str, str] | None = None,
) -> dict[str, str]:
    aspec = rt.ontology.actions.get(action_name)
    if aspec is None:
        raise GovernanceViolationError(f"未知导入动作：{action_name}", code="UNKNOWN_ACTION")
    hints = rt.ontology.infer_action_param_hints(aspec)
    target_entities = _infer_created_entities(rt, aspec, hints)
    label_to_param: dict[str, str] = {}

    def _reg_label(raw_lbl: str, pname: str) -> None:
        s = str(raw_lbl or "").strip()
        if not s:
            return
        label_to_param.setdefault(s.lower(), pname)
        short = re.split(r"[：:。，,（(\n]", s)[0].strip()
        if short:
            label_to_param.setdefault(short.lower(), pname)

    for pname, finfo in aspec.params_model.model_fields.items():
        ann_s = str(getattr(finfo, "annotation", ""))
        if "AttachmentRef" in ann_s or getattr(finfo, "annotation", None) is AttachmentRef:
            continue
        label_to_param[pname.lower()] = pname
        # Register target created entity's own field descriptions FIRST so exported CSV headers
        # (e.g. Order.customer_code -> "客户编码") round-trip cleanly into import!
        for ecls in target_entities:
            fmeta = ecls.__oo_fields__.get(pname)
            if fmeta is not None and fmeta.description:
                _reg_label(fmeta.description, pname)
        desc = str((hints.get(pname) or {}).get("description") or finfo.description or "").strip()
        if desc:
            _reg_label(desc, pname)

    mapping: dict[str, str] = {}
    for h in headers:
        if explicit_map and h in explicit_map and explicit_map[h]:
            mapping[h] = str(explicit_map[h])
            continue
        norm = h.strip().lower()
        if norm in label_to_param:
            mapping[h] = label_to_param[norm]
            continue
        norm_short = re.split(r"[：:。，,（(\n]", h)[0].strip().lower()
        if norm_short in label_to_param:
            mapping[h] = label_to_param[norm_short]
    return mapping


def _coerce_param_value(raw_val: str, pname: str, finfo: Any, hint: Mapping[str, Any]) -> Any:
    val = str(raw_val or "").strip()
    if val == "":
        return None
    # Strip CSV/XLSX formula-neutralization apostrophe prefix added on export (e.g. "'-20C" -> "-20C")
    if len(val) >= 2 and val[0] == "'" and val[1] in _FORMULA_TRIGGERS:
        val = val[1:]
    # If cell carries display-labeled Ref text like "Acme Corp (CLI-01)", extract inner code cleanly
    if hint.get("ref_entity"):
        m_ref = re.search(r"[（(]([A-Za-z0-9][A-Za-z0-9_.:-]*)[）)]\s*$", val)
        if m_ref and m_ref.start() > 0:
            val = m_ref.group(1).strip()
    # Reverse-map Chinese choice labels back to canonical enum keys if applicable
    choice_labels = hint.get("choice_labels")
    if isinstance(choice_labels, Mapping):
        for ck, clbl in choice_labels.items():
            if str(clbl).strip() == val:
                val = str(ck)
                break
    ann = getattr(finfo, "annotation", str)
    s_ann = str(ann)
    if "bool" in s_ann:
        if val.lower() in ("true", "1", "yes", "y", "是"):
            return True
        if val.lower() in ("false", "0", "no", "n", "否"):
            return False
    if "dict" in s_ann or "list" in s_ann:
        if val.startswith(("{", "[")):
            try:
                return json.loads(val)
            except Exception:
                pass
    return val


def _assert_batch_action_rbac(rt: "OntologyRuntime", actor: Actor, aspec: Any) -> None:
    """Enforce actor registration & role RBAC upfront for template download and batch import."""
    rt._enforce_registered_actor(actor)
    role_spec = rt.ontology.roles.get(actor.role)
    if aspec.service_cls is not None and aspec.method_name is not None:
        svc_spec = rt.ontology.services.get(aspec.service_cls.__name__)
        op_spec = svc_spec.operations.get(aspec.method_name) if svc_spec else None
        if op_spec is not None and op_spec.is_webhook and actor.role != "admin":
            raise PermissionDeniedError("系统回调接口禁止通过批量导入调用", code="WEBHOOK_DIRECT_INVOKE_FORBIDDEN")
    if not rt.ontology.is_role_allowed(actor.role, aspec, role_spec=role_spec):
        raise PermissionDeniedError(
            f"当前岗位无权使用「{aspec.name}」的批量导入或模板下载功能",
            code="PERMISSION_DENIED",
        )


def build_import_template_csv(
    rt: "OntologyRuntime",
    actor: Actor,
    action_name: str,
) -> dict[str, Any]:
    """Build a UTF-8-BOM CSV import template with pure Chinese headers matching ``export_entity_tabular``."""
    aspec = rt.ontology.actions.get(action_name)
    if aspec is None:
        raise GovernanceViolationError(f"未知导入动作：{action_name}", code="UNKNOWN_ACTION")
    _assert_batch_action_rbac(rt, actor, aspec)
    hints = rt.ontology.infer_action_param_hints(aspec)
    target_entities = _infer_created_entities(rt, aspec, hints)
    locked_rls = {k for k, v in actor.rls_tags.items() if v is not None and str(v) != "*"}

    columns: list[dict[str, Any]] = []
    for pname, finfo in aspec.params_model.model_fields.items():
        if pname in locked_rls:
            continue
        ann_s = str(getattr(finfo, "annotation", ""))
        if "AttachmentRef" in ann_s or getattr(finfo, "annotation", None) is AttachmentRef:
            continue
        h = hints.get(pname) or {}
        lbl = ""
        for ecls in target_entities:
            fmeta = ecls.__oo_fields__.get(pname)
            if fmeta is not None and fmeta.description:
                lbl = str(fmeta.description).strip()
                break
        if not lbl:
            lbl = str(h.get("description") or finfo.description or pname).strip()
        is_auto = bool(h.get("auto_id"))
        is_req = bool(finfo.is_required()) and not is_auto
        columns.append(
            {
                "name": pname,
                "label": lbl,
                "required": is_req,
                "auto_generated": is_auto,
            }
        )

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([c["label"] for c in columns])
    raw_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    safe_stem = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", action_name.split(".")[-1]) or "template"
    return {
        "action": action_name,
        "filename": f"{safe_stem}_导入模板.csv",
        "mime_type": "text/csv; charset=utf-8",
        "columns": columns,
        "bytes": raw_bytes,
    }


def _execute_batch_single_tx(
    rt: "OntologyRuntime",
    actor: Actor,
    aspec: Any,
    hints: Mapping[str, Any],
    prepared_rows: Sequence[tuple[int, dict[str, Any]]],
    *,
    dry_run: bool,
    atomic: bool,
) -> tuple[list[dict[str, Any]], bool]:
    """Execute all rows inside ONE single DB transaction (truly atomic on commit; catches cross-row invariants)."""
    import uuid
    from pydantic import ValidationError
    from sqlalchemy import event as sa_event
    from ._tx_context import (
        _SessionTxContext,
        _TxChangeTracker,
        _format_visible_tx_outputs,
        _validate_fsm_transitions,
    )
    from .engine import _BEGIN_IMMEDIATE_VAR, _IN_TX_DEPTH_VAR
    from .security import collect_masked_fields, collect_sensitive_values, sanitize_error_message
    from .sync_rules import evaluate_sync_rules_in_savepoint
    from ..dsl import ActionResult

    role_spec = rt.ontology.roles.get(actor.role)
    by_entity_masked, all_masked_fields = collect_masked_fields(rt.ontology)
    row_reports: list[dict[str, Any]] = []
    batch_results: list[ActionResult] = []
    batch_open_items: list[tuple[str, dict[str, Any]]] = []
    batch_outbox: list[tuple[str, dict[str, Any]]] = []
    batch_replies: list[tuple[str, dict[str, Any]]] = []
    committed = False

    depth_tok = _IN_TX_DEPTH_VAR.set(_IN_TX_DEPTH_VAR.get() + 1)
    imm_tok = _BEGIN_IMMEDIATE_VAR.set(rt._is_file_sqlite and not dry_run)
    try:
        with rt._write_lock:
            with rt._session_factory() as session:
                with session.begin():
                    allocated_by_ent: dict[str, set[str]] = {}
                    for row_num, raw_params in prepared_rows:
                        run_id = f"run_{uuid.uuid4().hex[:12]}"
                        eff_params = dict(raw_params)
                        # Allocate blank auto_id PKs atomically INSIDE this single BEGIN IMMEDIATE TX!
                        for pname, h_meta in hints.items():
                            auto_info = h_meta.get("auto_id") if isinstance(h_meta, Mapping) else None
                            if not isinstance(auto_info, Mapping):
                                continue
                            ent_name = str(auto_info.get("entity") or "")
                            seen_ent = allocated_by_ent.setdefault(ent_name, set())
                            rv = eff_params.get(pname)
                            if rv is not None and str(rv).strip():
                                seen_ent.add(str(rv).strip())
                            else:
                                ecls = rt.ontology.entities.get(ent_name)
                                if ecls is not None:
                                    nid = rt.generate_next_id(
                                        ecls,
                                        prefix=str(auto_info.get("prefix") or ""),
                                        session=session,
                                        extra_existing=seen_ent,
                                    )
                                    eff_params[pname] = nid
                                    seen_ent.add(str(nid))

                        param_sens = collect_sensitive_values(eff_params, all_masked_fields)
                        sp = session.begin_nested()
                        try:
                            try:
                                validated = aspec.params_model.model_validate(eff_params)
                                clean_params = {k: getattr(validated, k) for k in aspec.params_model.model_fields}
                            except ValidationError as exc:
                                friendly_v = rt._format_validation_error_zh(exc, aspec)
                                raise InvariantError(
                                    sanitize_error_message(friendly_v, sensitive_values=param_sens),
                                    code="INVALID_PARAMS",
                                ) from exc

                            tx = _SessionTxContext(rt, session, actor)
                            tracker = _TxChangeTracker()
                            status_writes: list[tuple[Any, str, Any, Any]] = []
                            sw_tok = _TX_STATUS_WRITE_LOG.set(status_writes)
                            sa_event.listen(session, "before_flush", tracker.capture)
                            action_name = aspec.name
                            try:
                                if aspec.entity_cls is not None and aspec.method_name is not None:
                                    pk_name = aspec.entity_cls.primary_key_name()
                                    pk_val = clean_params.pop(pk_name)
                                    instance = session.get(aspec.entity_cls, pk_val)
                                    if instance is None or not rt._rls_allows(actor, instance, session=session):
                                        raise NotFoundError(
                                            f"{aspec.entity_cls.__name__}:{pk_val} not found",
                                            code="ENTITY_NOT_FOUND",
                                        )
                                    runtime_aname = f"{type(instance).__name__}.{aspec.method_name}"
                                    eff_spec = rt.ontology.actions.get(runtime_aname, aspec)
                                    action_name = eff_spec.name
                                    if not rt.ontology.is_role_allowed(actor.role, eff_spec, role_spec=role_spec):
                                        raise PermissionDeniedError(
                                            f"Role {actor.role!r} is not allowed to invoke {eff_spec.name!r}"
                                        )
                                    call_kw = dict(clean_params)
                                    if eff_spec.tx_param_name:
                                        call_kw[eff_spec.tx_param_name] = tx
                                    if eff_spec.injects_actor:
                                        call_kw["actor"] = actor
                                    ret_val = getattr(instance, aspec.method_name)(**call_kw)
                                elif aspec.service_cls is not None and aspec.method_name is not None:
                                    call_kw = dict(clean_params)
                                    if aspec.tx_param_name:
                                        call_kw[aspec.tx_param_name] = tx
                                    if aspec.injects_actor:
                                        call_kw["actor"] = actor
                                    ret_val = getattr(aspec.service_cls(), aspec.method_name)(**call_kw)
                                else:
                                    call_kw = dict(clean_params)
                                    if aspec.tx_param_name:
                                        call_kw[aspec.tx_param_name] = tx
                                    if aspec.injects_actor:
                                        call_kw["actor"] = actor
                                    ret_val = aspec.fn(**call_kw)
                                diffs, open_items, replied_items = tracker.finalize(session)
                            finally:
                                _TX_STATUS_WRITE_LOG.reset(sw_tok)
                                sa_event.remove(session, "before_flush", tracker.capture)

                            if actor.role != "admin":
                                scope_desc = (
                                    "，".join(f"{k}={v}" for k, v in actor.rls_tags.items())
                                    if actor.rls_tags
                                    else "未分配"
                                )
                                for (_et, _eid), (upd_obj, _bmap) in tracker._updated.items():
                                    if not rt._rls_allows(actor, upd_obj, session=session):
                                        raise PermissionDeniedError(
                                            f"当前岗位无权将记录修改到数据范围之外（当前数据范围：{scope_desc}）",
                                            code="RLS_WRITE_FORBIDDEN",
                                        )
                                for (_et, _eid), new_obj in tracker._created.items():
                                    if not rt._rls_allows(actor, new_obj, session=session):
                                        raise PermissionDeniedError(
                                            f"当前岗位无权写入数据范围之外的新记录（当前数据范围：{scope_desc}）",
                                            code="RLS_WRITE_FORBIDDEN",
                                        )

                            _validate_fsm_transitions(
                                diffs,
                                rt.ontology,
                                status_writes=status_writes,
                                created_keys=tracker._created.keys(),
                            )
                            session.flush()

                            inv_tx = _SessionTxContext(
                                rt,
                                session,
                                Actor(actor_id="__invariant__", role="admin", unmasked=True),
                            )
                            for inv in rt.ontology.invariants.values():
                                if inv.fn(inv_tx) is False:
                                    inv_msg = (inv.description or "").strip() or f"业务红线校验未通过（{inv.code or inv.name}）"
                                    raise InvariantError(inv_msg, code=inv.code)

                            staged_ob = list(tx._staged_outbox)
                            psm_ob = evaluate_sync_rules_in_savepoint(rt, session, inv_tx, diffs, actor, dry_run=dry_run)
                            if psm_ob:
                                staged_ob.extend(psm_ob)

                            raw_dh, visible_diffs, visible_ob, safe_ret = _format_visible_tx_outputs(
                                actor=actor,
                                diffs=diffs,
                                staged_outbox=staged_ob,
                                ret_val=ret_val,
                                by_entity_masked=by_entity_masked,
                                all_masked_fields=all_masked_fields,
                                pre_state_snapshots=tracker._pre_snapshots,
                            )

                            if not dry_run:
                                rt._append_ledger(
                                    run_id=run_id,
                                    actor=actor,
                                    action_name=action_name,
                                    params=eff_params,
                                    diffs=diffs,
                                    status="COMMITTED",
                                    conn=session.connection(),
                                )
                            sp.commit()
                            row_reports.append(
                                {
                                    "row_num": row_num,
                                    "ok": True,
                                    "params": eff_params,
                                    **({"run_id": run_id} if not dry_run else {}),
                                    "diffs_count": len(visible_diffs),
                                    "error_code": None,
                                    "error_message": None,
                                }
                            )
                            if not dry_run:
                                batch_results.append(
                                    ActionResult(
                                        run_id=run_id,
                                        action=action_name,
                                        status="COMMITTED",
                                        diff=tuple(visible_diffs),
                                        diff_hash=raw_dh,
                                        staged_outbox=tuple(visible_ob),
                                        return_value=safe_ret,
                                    )
                                )
                                for oi in open_items:
                                    batch_open_items.append((run_id, oi))
                                for ob in staged_ob:
                                    batch_outbox.append((run_id, ob))
                                for ri in replied_items:
                                    batch_replies.append((run_id, ri))
                        except Exception as exc:
                            try:
                                if sp.is_active:
                                    sp.rollback()
                            except Exception:
                                pass
                            safe_msg = sanitize_error_message(str(exc), sensitive_values=param_sens)
                            row_reports.append(
                                {
                                    "row_num": row_num,
                                    "ok": False,
                                    "params": eff_params,
                                    "diffs_count": 0,
                                    "error_code": str(getattr(exc, "code", type(exc).__name__)),
                                    "error_message": safe_msg,
                                }
                            )

                    has_failures = any(not r["ok"] for r in row_reports)
                    if dry_run or (atomic and has_failures):
                        session.rollback()
                        committed = False
                    else:
                        session.commit()
                        committed = True
    finally:
        _IN_TX_DEPTH_VAR.reset(depth_tok)
        _BEGIN_IMMEDIATE_VAR.reset(imm_tok)

    # Post-commit dispatch ONLY when the single atomic transaction committed!
    if committed and not dry_run:
        for res_item in batch_results:
            for listener in rt._commit_listeners:
                listener(res_item)
        if rt.auto_dispatch and batch_open_items:
            for rid, item_d in batch_open_items:
                rt._push_work_item(item_d, run_id=rid)
        if rt.auto_dispatch and batch_outbox:
            for rid, ob_r in batch_outbox:
                rt._dispatch_service_outbox(ob_r, run_id=rid)
        if batch_replies:
            for rid, item_d in batch_replies:
                rt._push_work_item_reply(item_d, run_id=rid)

    return row_reports, committed


def run_batch_import(
    rt: "OntologyRuntime",
    actor: Actor,
    action_name: str,
    *,
    filename: str,
    raw_bytes: bytes,
    dry_run: bool = True,
    atomic: bool = True,
    column_map: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Two-phase OSDK-governed CSV/XLSX batch import (``dry_run=True`` preview or ``dry_run=False`` commit).

    Every single row passes through full RBAC, RLS, FSM, and ``@invariant`` enforcement. When
    ``dry_run=False`` and ``atomic=True``, ALL rows execute inside ONE single database transaction
    (all-or-nothing DB rollback if ANY row or cross-row cumulative invariant fails).
    """
    aspec = rt.ontology.actions.get(action_name)
    if aspec is None:
        raise GovernanceViolationError(f"未知导入动作：{action_name}", code="UNKNOWN_ACTION")
    _assert_batch_action_rbac(rt, actor, aspec)
    headers, records = parse_tabular_bytes(filename, raw_bytes)
    col_map = _auto_build_column_map(rt, action_name, headers, explicit_map=column_map)
    hints = rt.ontology.infer_action_param_hints(aspec)

    prepared_rows: list[tuple[int, dict[str, Any]]] = []
    for idx, rec in enumerate(records, start=2):
        params: dict[str, Any] = {}
        for h, pname in col_map.items():
            finfo = aspec.params_model.model_fields.get(pname)
            if finfo is None:
                continue
            coerced = _coerce_param_value(rec.get(h, ""), pname, finfo, hints.get(pname) or {})
            if coerced is not None:
                params[pname] = coerced
        # Inject actor's mandatory RLS tags if the action expects them and row omitted them
        for rls_k, rls_v in actor.rls_tags.items():
            if rls_k in aspec.params_model.model_fields and rls_k not in params:
                params[rls_k] = rls_v
        prepared_rows.append((idx, params))

    pk0 = _resolve_batch_pk_param(rt, aspec, hints)
    # Upfront duplicate explicit PK check inside the same batch
    if pk0:
        seen_explicit: set[str] = set()
        dup_rows: dict[int, str] = {}
        for row_num, params in prepared_rows:
            sv = str(params.get(pk0) or "").strip()
            if sv:
                if sv in seen_explicit:
                    dup_rows[row_num] = sv
                else:
                    seen_explicit.add(sv)
        if dup_rows and (dry_run or atomic):
            # Run single-tx dry_run on non-dup rows to surface all errors cleanly, then mark dup rows
            non_dup = [(rn, p) for rn, p in prepared_rows if rn not in dup_rows]
            sub_reports, _ = _execute_batch_single_tx(
                rt, actor, aspec, hints, non_dup, dry_run=True, atomic=True
            )
            by_rn = {r["row_num"]: r for r in sub_reports}
            merged: list[dict[str, Any]] = []
            for row_num, params in prepared_rows:
                if row_num in dup_rows:
                    merged.append(
                        {
                            "row_num": row_num,
                            "ok": False,
                            "params": params,
                            "diffs_count": 0,
                            "error_code": "DUPLICATE_BATCH_KEY",
                            "error_message": f"批次内存在重复编号：{dup_rows[row_num]}",
                        }
                    )
                else:
                    merged.append(by_rn[row_num])
            succ = sum(1 for r in merged if r["ok"])
            return {
                "mode": "dry_run" if dry_run else "commit_aborted_atomic",
                "action": action_name,
                "filename": filename,
                "headers": headers,
                "column_map": col_map,
                "total": len(merged),
                "succeeded": succ,
                "failed": len(merged) - succ,
                "committed": False,
                "rows": merged,
            }

    if dry_run:
        row_reports, _ = _execute_batch_single_tx(
            rt, actor, aspec, hints, prepared_rows, dry_run=True, atomic=True
        )
        succeeded = sum(1 for r in row_reports if r["ok"])
        return {
            "mode": "dry_run",
            "action": action_name,
            "filename": filename,
            "headers": headers,
            "column_map": col_map,
            "total": len(row_reports),
            "succeeded": succeeded,
            "failed": len(row_reports) - succeeded,
            "committed": False,
            "rows": row_reports,
        }

    if atomic:
        row_reports, committed = _execute_batch_single_tx(
            rt, actor, aspec, hints, prepared_rows, dry_run=False, atomic=True
        )
        succeeded = sum(1 for r in row_reports if r["ok"])
        failed = len(row_reports) - succeeded
        if not committed:
            return {
                "mode": "commit_aborted_atomic",
                "action": action_name,
                "filename": filename,
                "headers": headers,
                "column_map": col_map,
                "total": len(row_reports),
                "succeeded": succeeded,
                "failed": failed,
                "committed": False,
                "rows": row_reports,
            }
        return {
            "mode": "commit",
            "action": action_name,
            "filename": filename,
            "headers": headers,
            "column_map": col_map,
            "total": len(row_reports),
            "succeeded": succeeded,
            "failed": failed,
            "committed": True,
            "rows": row_reports,
        }

    # Best-effort non-atomic commit: each row executes in its own governed transaction
    row_reports_na: list[dict[str, Any]] = []
    committed_count = 0
    for row_num, params in prepared_rows:
        try:
            res = rt.execute(actor, action_name, dry_run=False, **params)
            committed_count += 1
            row_reports_na.append(
                {
                    "row_num": row_num,
                    "ok": True,
                    "params": params,
                    "run_id": res.run_id,
                    "diffs_count": len(res.diff),
                    "error_code": None,
                    "error_message": None,
                }
            )
        except Exception as exc:
            row_reports_na.append(
                {
                    "row_num": row_num,
                    "ok": False,
                    "params": params,
                    "diffs_count": 0,
                    "error_code": str(getattr(exc, "code", type(exc).__name__)),
                    "error_message": str(exc),
                }
            )
    return {
        "mode": "commit",
        "action": action_name,
        "filename": filename,
        "headers": headers,
        "column_map": col_map,
        "total": len(row_reports_na),
        "succeeded": committed_count,
        "failed": len(row_reports_na) - committed_count,
        "committed": committed_count > 0,
        "rows": row_reports_na,
    }
