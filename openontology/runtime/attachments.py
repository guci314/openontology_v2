"""Hardened content-addressed Attachment Store for files, images, and PDFs (Layer B · Runtime PSM).

Security invariants:
* **Magic-Byte MIME Verification**: Rejects HTML, SVG, JavaScript, executables, or disguised files
  even if the client claims ``image/png`` or ``application/pdf`` (prevents stored XSS & polyglots).
* **Content-Addressed Path Safety**: Raw bytes are stored strictly under ``<store_dir>/<sha256[:2]>/<sha256>``;
  user-supplied filenames are sanitized and NEVER used as filesystem paths (path traversal impossible).
* **Actor RLS Isolation**: Every uploaded attachment records the uploader's ``rls_tags``; downloads
  enforce ``rls_scope_matches(actor, record.rls_tags)`` unless ``actor.role == "admin"``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from ..dsl import Actor, AttachmentRef
from ..errors import GovernanceViolationError, NotFoundError, PermissionDeniedError
from .security import rls_scope_matches

DEFAULT_MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024  # 10 MB

ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
        "application/pdf",
        "text/plain",
        "text/csv",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }
)

INLINE_SAFE_MIME_TYPES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
        "application/pdf",
    }
)


def sanitize_filename(filename: str) -> str:
    """Strip directory traversal, control chars, and unsafe symbols from an uploaded filename."""
    base = Path(str(filename or "file").replace("\\", "/")).name
    cleaned = re.sub(r"[\x00-\x1f\x7f<>:\"/\\|?*]+", "_", base).strip().strip(".")
    return cleaned[:128] or "attachment.bin"


def sniff_verified_mime(filename: str, raw_bytes: bytes, declared_mime: str | None = None) -> str:
    """Verify actual binary magic bytes and return canonical MIME type, or raise ``UNSUPPORTED_ATTACHMENT_TYPE``."""
    if not raw_bytes:
        raise GovernanceViolationError("附件内容为空，无法上传", code="EMPTY_ATTACHMENT")

    head = raw_bytes[:64]
    low_name = str(filename or "").strip().lower()
    low_decl = str(declared_mime or "").split(";", 1)[0].strip().lower()

    # Explicitly reject active web/script/executable payloads before anything else
    head_l = head.lstrip().lower()
    if (
        head_l.startswith((b"<!doctype html", b"<html", b"<script", b"<svg", b"<?xml"))
        and (b"<svg" in raw_bytes[:512].lower() or b"<html" in raw_bytes[:512].lower() or b"<script" in raw_bytes[:512].lower())
    ):
        raise GovernanceViolationError("安全策略禁止上传 HTML/SVG/脚本类文件", code="UNSUPPORTED_ATTACHMENT_TYPE")
    if head.startswith((b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe")):
        raise GovernanceViolationError("安全策略禁止上传可执行程序文件", code="UNSUPPORTED_ATTACHMENT_TYPE")
    if low_name.endswith((".html", ".htm", ".svg", ".js", ".mjs", ".exe", ".sh", ".bat", ".cmd")):
        raise GovernanceViolationError("安全策略禁止上传网页脚本或可执行文件类型", code="UNSUPPORTED_ATTACHMENT_TYPE")

    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp"
    if raw_bytes.startswith(b"%PDF-"):
        return "application/pdf"
    if raw_bytes.startswith(b"PK\x03\x04"):
        if low_name.endswith(".xlsx") or low_decl == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        raise GovernanceViolationError("仅支持 .xlsx 表格压缩包，不支持任意 ZIP 归档", code="UNSUPPORTED_ATTACHMENT_TYPE")

    # Plain text / CSV (must decode cleanly as UTF-8 or GB18030 with no NUL bytes)
    if b"\x00" not in raw_bytes[:4096] and (
        low_name.endswith((".csv", ".txt")) or low_decl in ("text/csv", "text/plain")
    ):
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                raw_bytes.decode(enc)
                return "text/csv" if (low_name.endswith(".csv") or low_decl == "text/csv") else "text/plain"
            except UnicodeDecodeError:
                continue

    raise GovernanceViolationError(
        "不支持的附件格式（仅支持 PNG/JPG/WebP 图片、PDF 文档、CSV/Excel 表格与纯文本）",
        code="UNSUPPORTED_ATTACHMENT_TYPE",
    )


@dataclass(frozen=True)
class StoredAttachment:
    attachment_id: str
    world_uri: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    uploaded_by: str
    rls_tags: dict[str, str]
    created_at: str

    def to_ref(self) -> AttachmentRef:
        return AttachmentRef(
            attachment_id=self.attachment_id,
            filename=self.filename,
            content_type=self.content_type,
            size_bytes=self.size_bytes,
            sha256=self.sha256,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "attachment_id": self.attachment_id,
            "world_uri": self.world_uri,
            "filename": self.filename,
            "content_type": self.content_type,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "uploaded_by": self.uploaded_by,
            "rls_tags": dict(self.rls_tags),
            "created_at": self.created_at,
        }


class AttachmentStore:
    """Content-addressed local disk blob store + SQLite metadata registry with Actor RLS."""

    def __init__(
        self,
        store_dir: Path | str,
        *,
        max_bytes: int = DEFAULT_MAX_ATTACHMENT_BYTES,
    ) -> None:
        self.store_dir = Path(store_dir).expanduser().resolve()
        self.store_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.store_dir / "attachments.sqlite3"
        self.max_bytes = max(1024, int(max_bytes))
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS oo_attachments (
                    attachment_id TEXT PRIMARY KEY,
                    world_uri TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    uploaded_by TEXT NOT NULL,
                    rls_tags_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """
            )

    def _blob_path(self, sha256_hex: str) -> Path:
        if not re.match(r"^[0-9a-f]{64}$", sha256_hex):
            raise GovernanceViolationError("无效附件摘要", code="INVALID_ATTACHMENT_HASH")
        return self.store_dir / "blobs" / sha256_hex[:2] / sha256_hex

    def save(
        self,
        *,
        actor: Actor,
        world_uri: str,
        filename: str,
        raw_bytes: bytes,
        declared_content_type: str | None = None,
    ) -> StoredAttachment:
        if len(raw_bytes) > self.max_bytes:
            mb = self.max_bytes / (1024 * 1024)
            raise GovernanceViolationError(f"附件大小超过限制（最大 {mb:.1f} MB）", code="ATTACHMENT_TOO_LARGE")
        safe_name = sanitize_filename(filename)
        verified_mime = sniff_verified_mime(safe_name, raw_bytes, declared_content_type)
        digest = hashlib.sha256(raw_bytes).hexdigest()
        blob_path = self._blob_path(digest)
        blob_path.parent.mkdir(parents=True, exist_ok=True)
        if not blob_path.exists():
            tmp = blob_path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_bytes(raw_bytes)
            os.replace(tmp, blob_path)

        att_id = f"ATT-{uuid.uuid4().hex[:12].upper()}"
        now = datetime.now(timezone.utc).isoformat()
        rls_clean = {str(k): str(v) for k, v in (actor.rls_tags or {}).items() if v is not None and str(v) != ""}
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO oo_attachments
                    (attachment_id, world_uri, filename, content_type, size_bytes, sha256, uploaded_by, rls_tags_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    att_id,
                    str(world_uri),
                    safe_name,
                    verified_mime,
                    len(raw_bytes),
                    digest,
                    str(actor.actor_id),
                    json.dumps(rls_clean, ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
        return StoredAttachment(
            attachment_id=att_id,
            world_uri=str(world_uri),
            filename=safe_name,
            content_type=verified_mime,
            size_bytes=len(raw_bytes),
            sha256=digest,
            uploaded_by=str(actor.actor_id),
            rls_tags=rls_clean,
            created_at=now,
        )

    def load(
        self,
        attachment_id: str,
        *,
        actor: Actor,
        world_uri: str | None = None,
    ) -> tuple[StoredAttachment, bytes]:
        aid = str(attachment_id or "").strip()
        if not aid:
            raise NotFoundError("附件编号不能为空", code="ATTACHMENT_NOT_FOUND")
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM oo_attachments WHERE attachment_id = ?", (aid,)).fetchone()
        if row is None:
            raise NotFoundError(f"附件 {aid!r} 不存在", code="ATTACHMENT_NOT_FOUND")
        if world_uri and str(row["world_uri"]) != str(world_uri):
            raise PermissionDeniedError("无权跨世界访问该附件", code="ATTACHMENT_WORLD_FORBIDDEN")
        rls_tags = json.loads(row["rls_tags_json"]) if row["rls_tags_json"] else {}
        if actor.role != "admin" and rls_tags and not rls_scope_matches(actor, rls_tags):
            raise PermissionDeniedError("当前账号无权查看该数据范围之外的附件", code="RLS_READ_FORBIDDEN")
        rec = StoredAttachment(
            attachment_id=str(row["attachment_id"]),
            world_uri=str(row["world_uri"]),
            filename=str(row["filename"]),
            content_type=str(row["content_type"]),
            size_bytes=int(row["size_bytes"]),
            sha256=str(row["sha256"]),
            uploaded_by=str(row["uploaded_by"]),
            rls_tags=rls_tags if isinstance(rls_tags, dict) else {},
            created_at=str(row["created_at"]),
        )
        blob = self._blob_path(rec.sha256)
        if not blob.is_file():
            raise NotFoundError(f"附件文件实体已丢失：{aid}", code="ATTACHMENT_BLOB_MISSING")
        return rec, blob.read_bytes()
