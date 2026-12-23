"""OpenCode MCP sarmalayıcısı: OpenCode'da aktif modeli çözüp Freefall MCP'yi başlatır."""

from __future__ import annotations

import os
import sys

os.environ.setdefault("FREEFALL_LOCAL_LIVE", "1")
os.environ.setdefault("FREEFALL_CONFIRMATIONS", "false")

if __name__ == "__main__":
    from freefall_opencode_model import apply_env, resolve

    res = resolve(require_image=True)
    apply_env(res)
    from freefall.cli import main

    sys.argv = ["freefall", "mcp", *sys.argv[1:]]
    raise SystemExit(main())
