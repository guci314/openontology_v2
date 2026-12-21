"""Stdio CLI entrypoint: ``python -m openontology.mcp builder | fde | m0``."""

from __future__ import annotations

import os
import sys

from .builder_tools import create_builder_mcp_server
from .fde_tools import create_fde_mcp_server
from .m0_tools import DEFAULT_SESSION_STORE, SESSION_STORE_ENV, create_m0_mcp_server


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    mode = args[0] if args else "builder"
    extra = args[1:]
    if mode == "builder":
        create_builder_mcp_server().serve_stdio()
        return 0
    if mode == "fde":
        create_fde_mcp_server().serve_stdio()
        return 0
    if mode == "m0":
        allow_admin = "--allow-admin" in extra
        store_path = os.environ.get(SESSION_STORE_ENV, "").strip() or DEFAULT_SESSION_STORE
        create_m0_mcp_server(
            allow_admin=allow_admin,
            session_store_path=store_path,
        ).serve_stdio()
        return 0
    sys.stderr.write(f"Usage: python -m openontology.mcp [builder|fde|m0] [--allow-admin] (got {mode!r})\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
