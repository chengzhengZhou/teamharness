#!/usr/bin/env python3
"""Bind WorkBuddy Code CLI's installed HelixHarness source on SessionStart."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from cli_stdio import configure_utf8_stdio  # noqa: E402
from host_runtime import HostContractError, HostRegistry  # noqa: E402
from lifecycle_service import startup_context  # noqa: E402


def main() -> int:
    configure_utf8_stdio()
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "SessionStart":
        return 0
    try:
        manifest = HostRegistry.discover(ROOT / "hosts").require("codebuddy")
    except HostContractError:
        result = {"systemMessage": "HelixHarness: invalid CodeBuddy Host Kit; check the installed plugin."}
    else:
        result = startup_context(manifest, command_shell="bash")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
