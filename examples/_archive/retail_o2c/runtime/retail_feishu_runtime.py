"""Real-Feishu retail O2C Runtime assembly (AI-FDE deliverable: production organ wiring).

This module is the *body layer* counterpart of :mod:`examples._archive.retail_o2c.runtime.retail_runtime`: it keeps the exact
same pure-PIM brain (``examples._archive.retail_o2c.domain.retail_o2c_domain`` / ``examples._archive.o2c.domain.o2c_domain`` are untouched and
read-only) and re-binds only the peripheral ``FeishuApprovalBot`` organ from the deterministic
in-memory fake to the **real Feishu open-platform organ** (``FeishuOpenApiOrganAdapter``), driven by
the local ``.env`` credentials.

Architectural red lines honoured here (see ``architecture.md`` §5 and ``skills/fde/SKILL.md``):

* **Gate 3 — zero network IO inside a DB transaction**: the Feishu HTTP call happens inside the
  adapter seam of a *Post-Commit* ``WorkItem`` push; this module only supplies the binding.
* **Zero polling**: no loop / timer thread — the runtime's Post-Commit auto-dispatch is the only
  delivery mechanism (plus the first-class ``Clock`` already wired by the base assembly).
* **Gate 4 — trust boundary**: the ``trust="organ"`` ``FeishuApprovalBot`` target is only ever bound
  to an ``OrganAdapter`` subclass (``FeishuOpenApiOrganAdapter``), never to a counterparty adapter.
* **No secret in source**: credentials are read from ``$FEISHU_APP_ID`` / ``$FEISHU_APP_SECRET`` /
  ``$FEISHU_APPROVER_OPEN_ID`` (or the repo-local ``.env``, chmod 600, git-ignored) at assembly time.

Usage::

    from examples._archive.retail_o2c.runtime.retail_feishu_runtime import build_runtime
    runtime = build_runtime()                    # real Feishu organ when credentials exist
    runtime = build_runtime(real_send=False)     # deterministic fake (offline / unit tests)

When credentials are missing the assembly degrades safely to the deterministic fake organ, so the
module can still be imported (and MCP-verified) on a machine without a Feishu app.
"""

from __future__ import annotations

import os
from pathlib import Path

from examples._archive.retail_o2c.runtime.feishu_organ import (
    FeishuOpenApiClient,
    FeishuOpenApiOrganAdapter,
    build_deterministic_feishu_adapter,
)
from examples._archive.retail_o2c.domain.retail_o2c_domain import FeishuApprovalBot
from examples._archive.retail_o2c.runtime.retail_runtime import build_runtime as build_base_runtime
from openontology.runtime import OntologyRuntime

_ENV_PATHS = (
    Path(__file__).resolve().parent.parent / ".env",
    Path(__file__).resolve().parents[4] / ".env",
)

# Keys we are willing to hydrate from the local .env (never overrides the ambient env).
_DOTENV_KEYS = (
    "FEISHU_APP_ID",
    "FEISHU_APP_SECRET",
    "FEISHU_APPROVER_OPEN_ID",
    "NO_PROXY",
    "no_proxy",
)


def _load_dotenv() -> None:
    """Hydrate Feishu settings from ontology-local or repo-local ``.env`` without overriding env vars.

    The file is parsed locally (no third-party dependency) and only the known credential keys are
    copied; missing file or unreadable file degrades silently to "no credentials configured".
    """
    for env_path in _ENV_PATHS:
        try:
            raw_lines = env_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for raw in raw_lines:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if key in _DOTENV_KEYS:
                os.environ.setdefault(key, value.strip())
        return


def build_runtime(
    *,
    real_send: bool | None = None,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """Assemble the retail Runtime with the real Feishu approval organ.

    Args:
        real_send: ``True`` forces the real Feishu organ; ``False`` forces the deterministic fake
            (offline unit tests); ``None`` (default, the zero-arg factory used by AI-FDE MCP)
            auto-detects: real when both credentials and the approver open_id are configured.
        db_url: Optional persistent SQLite/DB URL for M0 live sessions.
        adapter_state_dir: Optional directory for adapter-private persistent state.
    """
    _load_dotenv()
    runtime = build_base_runtime(db_url=db_url, adapter_state_dir=adapter_state_dir)

    client = FeishuOpenApiClient()
    if real_send is None:
        real_send = bool(client.configured and os.environ.get("FEISHU_APPROVER_OPEN_ID"))

    if real_send and client.configured:
        organ = FeishuOpenApiOrganAdapter(client)
    else:
        organ = build_deterministic_feishu_adapter()
    # Rebinding is allowed by design: ``bind()`` overwrites the handler for a PIM target, and the
    # trust boundary is re-checked on the new organ (organ adapter for an organ target).
    runtime.bind(FeishuApprovalBot, organ)
    return runtime


def build_sandbox_runtime(
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """MCP/offline friendly factory name (real Feishu organ when configured; supports persistent/sandbox db_url)."""
    return build_runtime(db_url=db_url, adapter_state_dir=adapter_state_dir)


__all__ = ["build_runtime", "build_sandbox_runtime"]
