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
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Protocol

from sqlalchemy import Column, Integer, MetaData, String, Table, Text, create_engine, event as sa_event, select
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url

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
    """Verify actual binary magic bytes & container structure, or raise ``UNSUPPORTED_ATTACHMENT_TYPE``."""
    if not raw_bytes:
        raise GovernanceViolationError("附件内容为空，无法上传", code="EMPTY_ATTACHMENT")

    head = raw_bytes[:64]
    sample_4k = raw_bytes[:4096]
    low_name = str(filename or "").strip().lower()
    low_decl = str(declared_mime or "").split(";", 1)[0].strip().lower()

    # Explicitly reject executable payloads before anything else
    if head.startswith((b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe")):
        raise GovernanceViolationError("安全策略禁止上传可执行程序文件", code="UNSUPPORTED_ATTACHMENT_TYPE")
    if low_name.endswith((".html", ".htm", ".svg", ".js", ".mjs", ".exe", ".sh", ".bat", ".cmd")):
        raise GovernanceViolationError("安全策略禁止上传网页脚本或可执行文件类型", code="UNSUPPORTED_ATTACHMENT_TYPE")

    # Strip HTML comments & whitespace over the first 4KB to catch comment/whitespace-padded XSS/SVG payloads
    sample_low = re.sub(rb"<!--.*?-->", b"", sample_4k, flags=re.DOTALL).lstrip().lower()
    _active_web_re = re.compile(
        rb"(<!doctype\s+html|<html\b|<script\b|<svg\b|<iframe\b|<body\b|javascript:|on(?:load|error|click)\s*=)",
        re.IGNORECASE,
    )

    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        # Structural PNG verification: valid IHDR chunk at offset 8 + reject polyglot active HTML/script
        if len(raw_bytes) < 24 or raw_bytes[12:16] != b"IHDR" or _active_web_re.search(sample_4k):
            raise GovernanceViolationError("PNG 图片结构校验未通过或包含非法嵌入式脚本", code="UNSUPPORTED_ATTACHMENT_TYPE")
        try:
            import io as _io
            from PIL import Image as _PilImage  # type: ignore[import-not-found]

            with _PilImage.open(_io.BytesIO(raw_bytes)) as _im:
                _im.verify()
        except ImportError:
            pass
        except Exception as exc:
            raise GovernanceViolationError(f"PNG 图片文件损坏或格式伪造：{exc}", code="UNSUPPORTED_ATTACHMENT_TYPE") from exc
        return "image/png"

    if raw_bytes.startswith(b"\xff\xd8\xff"):
        if len(raw_bytes) < 16 or _active_web_re.search(sample_4k):
            raise GovernanceViolationError("JPEG 图片结构校验未通过或包含非法嵌入式脚本", code="UNSUPPORTED_ATTACHMENT_TYPE")
        try:
            import io as _io
            from PIL import Image as _PilImage  # type: ignore[import-not-found]

            with _PilImage.open(_io.BytesIO(raw_bytes)) as _im:
                _im.verify()
        except ImportError:
            pass
        except Exception as exc:
            raise GovernanceViolationError(f"JPEG 图片文件损坏或格式伪造：{exc}", code="UNSUPPORTED_ATTACHMENT_TYPE") from exc
        return "image/jpeg"

    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        if _active_web_re.search(sample_4k):
            raise GovernanceViolationError("WebP 图片包含非法嵌入式脚本", code="UNSUPPORTED_ATTACHMENT_TYPE")
        try:
            import io as _io
            from PIL import Image as _PilImage  # type: ignore[import-not-found]

            with _PilImage.open(_io.BytesIO(raw_bytes)) as _im:
                _im.verify()
        except ImportError:
            pass
        except Exception as exc:
            raise GovernanceViolationError(f"WebP 图片文件损坏或格式伪造：{exc}", code="UNSUPPORTED_ATTACHMENT_TYPE") from exc
        return "image/webp"

    if raw_bytes.startswith(b"%PDF-"):
        if _active_web_re.search(sample_4k):
            raise GovernanceViolationError("PDF 文件包含非法嵌入式网页脚本", code="UNSUPPORTED_ATTACHMENT_TYPE")
        return "application/pdf"

    if raw_bytes.startswith(b"PK\x03\x04"):
        if low_name.endswith(".xlsx") or low_decl == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            import io as _io
            import zipfile as _zipfile

            try:
                with _zipfile.ZipFile(_io.BytesIO(raw_bytes)) as zf:
                    names = set(zf.namelist())
                    if "[Content_Types].xml" not in names or not any(n.startswith("xl/") for n in names):
                        raise GovernanceViolationError("伪造的 .xlsx 文件（缺少标准 Excel 工作簿结构）", code="UNSUPPORTED_ATTACHMENT_TYPE")
                    total_uncompressed = sum(info.file_size for info in zf.infolist())
                    if total_uncompressed > max(50 * 1024 * 1024, len(raw_bytes) * 100):
                        raise GovernanceViolationError("Excel 压缩包解压体积异常，已拦截", code="UNSUPPORTED_ATTACHMENT_TYPE")
            except GovernanceViolationError:
                raise
            except Exception as exc:
                raise GovernanceViolationError(f"无效的 .xlsx 表格文件：{exc}", code="UNSUPPORTED_ATTACHMENT_TYPE") from exc
            return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        raise GovernanceViolationError("仅支持 .xlsx 表格压缩包，不支持任意 ZIP 归档", code="UNSUPPORTED_ATTACHMENT_TYPE")

    if _active_web_re.search(sample_low):
        raise GovernanceViolationError("安全策略禁止上传 HTML/SVG/脚本类文件", code="UNSUPPORTED_ATTACHMENT_TYPE")

    # Plain text / CSV (must decode cleanly as UTF-8 or GB18030 with no NUL bytes)
    if b"\x00" not in sample_4k and (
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


class BlobBackend(Protocol):
    """Pluggable content-addressed binary blob storage protocol (local disk, shared NFS/PVC, or S3/OSS)."""

    def put_blob(self, sha256_hex: str, raw_bytes: bytes) -> None: ...
    def get_blob(self, sha256_hex: str) -> bytes | None: ...


class LocalDiskBlobBackend:
    """Atomic content-addressed local/shared-volume blob store (sharded by SHA-256 prefix)."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).expanduser().resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _blob_path(self, sha256_hex: str) -> Path:
        if not re.match(r"^[0-9a-f]{64}$", sha256_hex):
            raise GovernanceViolationError("无效附件摘要", code="INVALID_ATTACHMENT_HASH")
        return self.root_dir / "blobs" / sha256_hex[:2] / sha256_hex

    def put_blob(self, sha256_hex: str, raw_bytes: bytes) -> None:
        blob_path = self._blob_path(sha256_hex)
        blob_path.parent.mkdir(parents=True, exist_ok=True)
        if not blob_path.exists():
            tmp = blob_path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_bytes(raw_bytes)
            os.replace(tmp, blob_path)

    def get_blob(self, sha256_hex: str) -> bytes | None:
        blob_path = self._blob_path(sha256_hex)
        if not blob_path.is_file():
            return None
        return blob_path.read_bytes()


class AttachmentStore:
    """Multi-backend (SQLite / PostgreSQL) metadata registry + pluggable content-addressed blob store with Actor RLS."""

    def __init__(
        self,
        store_dir: Path | str,
        *,
        max_bytes: int = DEFAULT_MAX_ATTACHMENT_BYTES,
        metadata_db_url: str | None = None,
        blob_backend: BlobBackend | None = None,
    ) -> None:
        self.store_dir = Path(store_dir).expanduser().resolve()
        self.store_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.store_dir / "attachments.sqlite3"
        self.metadata_db_url = str(metadata_db_url).strip() if metadata_db_url else f"sqlite:///{self.db_path}"
        self.blobs: BlobBackend = blob_backend or LocalDiskBlobBackend(self.store_dir)
        self.max_bytes = max(1024, int(max_bytes))
        self._lock = threading.RLock()
        url_obj = make_url(self.metadata_db_url)
        eng_kwargs: dict[str, Any] = {"future": True}
        if url_obj.drivername.startswith("sqlite"):
            eng_kwargs["connect_args"] = {"check_same_thread": False}
        else:
            eng_kwargs["pool_pre_ping"] = True
        self._engine: Engine = create_engine(self.metadata_db_url, **eng_kwargs)
        if url_obj.drivername.startswith("sqlite"):
            @sa_event.listens_for(self._engine, "connect")
            def _cfg_sq(dbapi_conn: Any, _rec: Any) -> None:
                cur = dbapi_conn.cursor()
                try:
                    cur.execute("PRAGMA journal_mode=WAL")
                    cur.execute("PRAGMA busy_timeout=5000")
                finally:
                    cur.close()
        self._meta = MetaData()
        self._tbl = Table(
            "oo_attachments",
            self._meta,
            Column("attachment_id", String(64), primary_key=True),
            Column("world_uri", String(256), nullable=False),
            Column("filename", String(512), nullable=False),
            Column("content_type", String(128), nullable=False),
            Column("size_bytes", Integer, nullable=False),
            Column("sha256", String(64), nullable=False),
            Column("uploaded_by", String(128), nullable=False),
            Column("rls_tags_json", Text, nullable=False, default="{}"),
            Column("created_at", String(64), nullable=False),
        )
        self._meta.create_all(self._engine)

    def close(self) -> None:
        self._engine.dispose()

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
        self.blobs.put_blob(digest, raw_bytes)

        att_id = f"ATT-{uuid.uuid4().hex[:12].upper()}"
        now = datetime.now(timezone.utc).isoformat()
        rls_clean = {str(k): str(v) for k, v in (actor.rls_tags or {}).items() if v is not None and str(v) != ""}
        with self._lock, self._engine.begin() as conn:
            conn.execute(
                self._tbl.insert().values(
                    attachment_id=att_id,
                    world_uri=str(world_uri),
                    filename=safe_name,
                    content_type=verified_mime,
                    size_bytes=len(raw_bytes),
                    sha256=digest,
                    uploaded_by=str(actor.actor_id),
                    rls_tags_json=json.dumps(rls_clean, ensure_ascii=False, sort_keys=True),
                    created_at=now,
                )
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
        rls_unscoped: bool = False,
    ) -> tuple[StoredAttachment, bytes]:
        aid = str(attachment_id or "").strip()
        if not aid:
            raise NotFoundError("附件编号不能为空", code="ATTACHMENT_NOT_FOUND")
        with self._engine.connect() as conn:
            row = conn.execute(select(self._tbl).where(self._tbl.c.attachment_id == aid)).mappings().first()
        if row is None:
            raise NotFoundError(f"附件 {aid!r} 不存在", code="ATTACHMENT_NOT_FOUND")
        if world_uri and str(row["world_uri"]) != str(world_uri):
            raise PermissionDeniedError("无权跨世界访问该附件", code="ATTACHMENT_WORLD_FORBIDDEN")
        rls_tags = json.loads(row["rls_tags_json"]) if row["rls_tags_json"] else {}
        if actor.role == "__public__":
            if str(row["uploaded_by"] or "").strip() != str(actor.actor_id or "").strip():
                raise PermissionDeniedError("公开访客无权查阅非本人上传的内部或他人附件", code="ATTACHMENT_OWNERSHIP_FORBIDDEN")
        if actor.role != "admin" and not rls_unscoped and rls_tags and not rls_scope_matches(actor, rls_tags):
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
        raw = self.blobs.get_blob(rec.sha256)
        if raw is None:
            raise NotFoundError(f"附件文件实体已丢失：{aid}", code="ATTACHMENT_BLOB_MISSING")
        return rec, raw
