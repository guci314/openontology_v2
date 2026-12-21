"""Antigravity MCP Apps (SEP-1865) UI constants and HTML loader for OpenOntology M0."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

M0_APP_URI = "ui://openontology/m0-cards.html"
M0_APP_MIME_TYPE = "text/html;profile=mcp-app"
M0_APP_HTML_ENV = "OO_M0_APP_HTML"

INLINE_UI_META: dict[str, Any] = {
    "ui": {
        "resourceUri": M0_APP_URI,
    }
}

WORKBENCH_UI_META: dict[str, Any] = {
    "ui": {
        "resourceUri": M0_APP_URI,
    },
    "com.google.antigravity/ui": {
        "entrypoints": [
            {
                "type": "aux_pane",
                "title": "OpenOntology M0",
                "hideFloatingComposer": True,
            },
            {
                "type": "global",
                "title": "OpenOntology M0",
            },
        ]
    },
}

APP_ONLY_META: dict[str, Any] = {
    "ui": {
        "visibility": ["app"],
    }
}

RESOURCE_UI_META: dict[str, Any] = {
    "ui": {
        "prefersBorder": False,
    },
    "com.google.antigravity/ui": {
        "scrollable": False,
    },
}

_DEFAULT_HTML_PATH = Path(__file__).resolve().parent / "assets" / "m0_cards_app.html"


def load_m0_app_html() -> str:
    """Load the self-contained single-file MCP App HTML document.

    Supports live UI iteration by setting ``OO_M0_APP_HTML`` to a custom HTML path.
    """
    override = os.environ.get(M0_APP_HTML_ENV)
    target = Path(override).expanduser() if override else _DEFAULT_HTML_PATH
    if not target.is_file():
        raise FileNotFoundError(
            f"OpenOntology M0 MCP App bundle not found at {target}. "
            "Run `npm run build` in plugins/antigravity-openontology/ui/."
        )
    return target.read_text(encoding="utf-8")
