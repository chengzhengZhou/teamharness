#!/usr/bin/env python3
"""Generate WorkBuddy Code CLI entrypoints without importing other hosts' hooks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

HOST = Path(__file__).resolve().parent
ROOT = HOST.parents[1]


def _entry(name: str, canonical: Path, kind: str) -> str:
    contents = canonical.read_text(encoding="utf-8")
    header = contents.split("---", 2)[1].splitlines()
    description = next(line for line in header if line.startswith("description: "))
    visibility = "disable-model-invocation: true\n" if kind == "command" else ""
    return (
        f"---\nname: {name}\n{description}\n{visibility}---\n\n"
        f"# CodeBuddy {kind} projection: {name}\n\n"
        "本入口的安装根是宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或实际加载的本文件向上四级。"
        "不能验证时停止，不寻找其他版本。\n"
        f"完整执行该根下 `hosts/codebuddy/skill-entry.md`，入口类型 `{kind}`、名称 `{name}`，"
        f"目标为 `{canonical.relative_to(ROOT).as_posix()}`。本入口不定义业务步骤。\n\n"
        "## User Input\n\n```text\n$ARGUMENTS\n```\n"
    )


def projection() -> dict[Path, str]:
    files = {}
    entrypoints = {}
    for command in sorted((ROOT / "commands").glob("*.md")):
        name = command.stem
        entry = HOST / "skills" / name / "SKILL.md"
        entrypoints[name] = [entry.relative_to(ROOT).as_posix(), command.relative_to(ROOT).as_posix()]
        files[entry] = _entry(name, command, "command")
    for skill in sorted((ROOT / "skills").glob("*/SKILL.md")):
        name = skill.parent.name
        if name == "d-d2c":
            continue
        entry = HOST / "skills" / name / "SKILL.md"
        if entry in files:
            raise ValueError(f"Colliding CodeBuddy command and method: {name}")
        files[entry] = _entry(name, skill, "method")
    files[HOST / "command-projection.json"] = json.dumps(
        {"projection_version": "1.0", "surface": "skill", "entrypoints": entrypoints}, indent=2
    ) + "\n"
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--write", action="store_true")
    action.add_argument("--check", action="store_true")
    args = parser.parse_args()
    files = projection()
    drift = []
    for path, expected in files.items():
        if args.write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(expected, encoding="utf-8", newline="\n")
        elif not path.is_file() or path.read_text(encoding="utf-8") != expected:
            drift.append(path)
    drift.extend(set((HOST / "skills").glob("*/SKILL.md")) - files.keys())
    for path in sorted(drift):
        print(f"CodeBuddy projection drift: {path.relative_to(ROOT).as_posix()}")
    return int(bool(drift))


if __name__ == "__main__":
    raise SystemExit(main())
