#!/usr/bin/env python3
"""Read-only global knowledge source: registration, resolution, reads and lint.

A project registers one shared Git knowledge repository in
``docs/knowledge/external-sources.yaml`` and maps it to a local checkout in
``~/.helixharness/knowledge/config.json``. Every read goes through
``git show <commit>:<path>`` so the pinned version is reproducible and the local
working tree is neither required to match nor modified. See
``reference/domain-knowledge-protocol.md`` for the contract.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from atomic_files import atomic_write_text
from cli_stdio import configure_utf8_stdio

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = PurePosixPath("docs/knowledge/external-sources.yaml")
MANIFEST_TEMPLATE = PLUGIN_ROOT / "templates" / "knowledge" / "external-sources.yaml.tpl"
SKELETON = PLUGIN_ROOT / "templates" / "domain-kb"
KB_TREE = "knowledge"
KB_INDEX = f"{KB_TREE}/index.md"
INDEX_HEADER = ("文件/目录", "定位", "加载时机")
DEFAULT_MAX_BYTES = 200_000
MAX_SOURCES = 1

SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
SYSTEM_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
ITEM_ID = re.compile(r"GK-[A-Z][A-Z0-9]*-\d{3,}")
ITEM_HEADING = re.compile(r"^#{2,4}\s+(GK-\S+)")
SRC_ID = re.compile(r"SRC-\d{3,}")
ADR_ID = re.compile(r"ADR-\d{4}")
STATUSES = ("active", "inferred", "disputed", "candidate-deprecated", "deprecated", "superseded")
CONFIDENCES = ("high", "medium", "low")
FIELD_KEYS = {
    "status": ("状态", "Status"),
    "confidence": ("置信度", "Confidence"),
    "sources": ("来源", "Sources"),
    "verified": ("最近核验", "Last verified"),
    "superseded_by": ("替代", "Superseded by"),
}
REQUIRED_FIELDS = ("status", "confidence", "sources", "verified")
EMPTY_VALUES = {"", "—", "-", "无", "none", "None"}
USABLE = ("ready", "unpinned")


class KnowledgeError(ValueError):
    """A request cannot be served safely; ``code`` is a stable reason."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- paths


def _safe_relative(value: str, label: str) -> PurePosixPath:
    raw = str(value or "").strip()
    path = PurePosixPath(raw)
    if (not raw or "\\" in raw or raw.startswith("/") or ":" in raw
            or path.is_absolute() or any(part in {"", ".", ".."} for part in raw.split("/"))):
        raise KnowledgeError("unsafe_path", f"{label} must be a safe relative POSIX path")
    return path


def _no_symlinks(base: Path, relative: PurePosixPath) -> Path:
    current = base
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise KnowledgeError("unsafe_path", f"{relative} traverses a symlink")
    return current


def _repo_root(value: str) -> Path:
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        raise KnowledgeError("repo_root_invalid", "repo root is not a directory")
    return root


def manifest_path(repo: Path) -> Path:
    return _no_symlinks(repo, MANIFEST)


# ---------------------------------------------------------------- local mapping


def knowledge_home() -> Path:
    override = os.environ.get("HELIXHARNESS_KNOWLEDGE_HOME")
    return Path(override).expanduser().absolute() if override else Path.home() / ".helixharness" / "knowledge"


def _config_file() -> Path:
    path = knowledge_home() / "config.json"
    for current in (*reversed(path.parents), path):
        if current.is_symlink():
            raise KnowledgeError("local_config_invalid", "knowledge configuration path must not traverse a symlink")
    if path.exists() and not path.is_file():
        raise KnowledgeError("local_config_invalid", "knowledge configuration target must be a regular file")
    return path


def load_local_config() -> dict[str, Any]:
    path = _config_file()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise KnowledgeError("local_config_invalid", "knowledge configuration is unreadable or invalid JSON; original preserved") from exc
    if not isinstance(value, dict) or not isinstance(value.get("sources", {}), dict):
        raise KnowledgeError("local_config_invalid", "knowledge configuration must be an object with a sources mapping")
    return value


def local_path(source_id: str) -> Path | None:
    entry = load_local_config().get("sources", {}).get(source_id)
    if entry is None:
        return None
    raw = entry.get("path") if isinstance(entry, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        raise KnowledgeError("local_config_invalid", f"knowledge source {source_id} has no valid path")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise KnowledgeError("local_config_invalid", f"knowledge source {source_id} path must be absolute")
    return path


def describe_local_config() -> dict[str, Any]:
    """Read-only view for ``/helix:config``; never creates files."""
    try:
        sources = load_local_config().get("sources", {})
    except KnowledgeError as exc:
        return {"ready": False, "reason": exc.code, "error": str(exc),
                "config_file": str(knowledge_home() / "config.json")}
    described = {}
    for source_id, entry in sorted(sources.items()):
        raw = entry.get("path") if isinstance(entry, dict) else None
        path = Path(raw).expanduser() if isinstance(raw, str) and raw.strip() else None
        described[source_id] = {"path": str(path) if path else None,
                                "exists": bool(path and path.is_dir())}
    return {"ready": True, "config_file": str(knowledge_home() / "config.json"), "sources": described}


def set_local_path(assignment: str | None, *, reset: str | None = None, user_confirmed: bool) -> dict[str, Any]:
    """Merge one ``id=<path>`` mapping into the private config, preserving other fields."""
    if not user_confirmed:
        raise KnowledgeError("confirmation_required", "configuration change requires an explicit user request or selection")
    config = load_local_config()
    sources = dict(config.get("sources", {}))
    if reset is not None:
        source_id = reset.strip()
        if not SOURCE_ID.fullmatch(source_id):
            raise KnowledgeError("source_id_invalid", "knowledge source id is invalid")
        sources.pop(source_id, None)
    else:
        source_id, separator, raw = (assignment or "").partition("=")
        source_id, raw = source_id.strip(), raw.strip()
        if not separator or not SOURCE_ID.fullmatch(source_id):
            raise KnowledgeError("source_id_invalid", "expected <id>=<absolute-path> with a valid source id")
        path = Path(raw).expanduser()
        if not raw or not path.is_absolute() or not path.is_dir():
            raise KnowledgeError("local_path_invalid", "knowledge source path must be an existing absolute directory")
        sources[source_id] = {"path": str(path.resolve())}
    config["sources"] = sources
    path = _config_file()
    if reset is None or path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write_text(path, json.dumps(config, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return {"updated": True, "source": source_id, **describe_local_config()}


# ---------------------------------------------------------------- manifest


def _strip_comment(raw: str) -> str:
    if raw.lstrip().startswith("#"):
        return ""
    return re.split(r"\s#", raw, maxsplit=1)[0].rstrip()


def _scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _split_key(content: str, lineno: int) -> tuple[str, str]:
    key, separator, value = content.partition(":")
    if not separator or not key.strip() or " " in key.strip():
        raise KnowledgeError("invalid_manifest", f"line {lineno}: expected key: value")
    return key.strip(), value.strip()


def parse_manifest(text: str) -> dict[str, Any]:
    """Parse the bounded registration format without a YAML dependency."""
    result: dict[str, Any] = {"sources": []}
    seen_top: set[str] = set()
    current: dict[str, Any] | None = None
    in_scope = in_systems_block = False
    for lineno, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw:
            raise KnowledgeError("invalid_manifest", f"line {lineno}: tabs are not allowed")
        line = _strip_comment(raw)
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        content = line.strip()
        if indent == 0:
            key, value = _split_key(content, lineno)
            if key in seen_top or key not in {"version", "sources"}:
                raise KnowledgeError("invalid_manifest", f"line {lineno}: unexpected or duplicate key {key}")
            seen_top.add(key)
            if key == "version":
                result["version"] = _scalar(value)
            elif value not in {"", "[]"}:
                raise KnowledgeError("invalid_manifest", f"line {lineno}: sources must be a block list")
            current, in_scope, in_systems_block = None, False, False
        elif indent == 2 and content.startswith("- "):
            if "sources" not in seen_top:
                raise KnowledgeError("invalid_manifest", f"line {lineno}: list item outside sources")
            current = {}
            result["sources"].append(current)
            key, value = _split_key(content[2:].strip(), lineno)
            _assign(current, key, value, lineno)
            in_scope = in_systems_block = False
        elif indent == 4 and current is not None and not content.startswith("- "):
            key, value = _split_key(content, lineno)
            in_systems_block = False
            if key == "scope":
                if value or "scope" in current:
                    raise KnowledgeError("invalid_manifest", f"line {lineno}: scope must be a mapping")
                current["scope"] = {}
                in_scope = True
            else:
                _assign(current, key, value, lineno)
                in_scope = False
        elif indent == 6 and in_scope and current is not None:
            key, value = _split_key(content, lineno)
            if key != "systems" or "systems" in current["scope"]:
                raise KnowledgeError("invalid_manifest", f"line {lineno}: scope supports only systems")
            if value:
                if not (value.startswith("[") and value.endswith("]")):
                    raise KnowledgeError("invalid_manifest", f"line {lineno}: systems must be a list")
                inner = value[1:-1].strip()
                current["scope"]["systems"] = [_scalar(item) for item in inner.split(",")] if inner else []
            else:
                current["scope"]["systems"] = []
                in_systems_block = True
        elif indent == 8 and in_systems_block and content.startswith("- ") and current is not None:
            current["scope"]["systems"].append(_scalar(content[2:]))
        else:
            raise KnowledgeError("invalid_manifest", f"line {lineno}: unexpected indentation or content")
    return result


def _assign(target: dict[str, Any], key: str, value: str, lineno: int) -> None:
    if key not in {"id", "remote", "ref", "pinned_commit", "required"}:
        raise KnowledgeError("invalid_manifest", f"line {lineno}: unknown source key {key}")
    if key in target:
        raise KnowledgeError("invalid_manifest", f"line {lineno}: duplicate source key {key}")
    target[key] = _scalar(value)


def valid_remote(remote: str) -> bool:
    """A shared repository URL: no credentials, query, fragment or local path."""
    if not remote or len(remote) > 512 or any(char.isspace() for char in remote):
        return False
    if remote.startswith(("/", "~", ".", "\\")) or re.match(r"^[A-Za-z]:[\\/]", remote):
        return False
    if "://" in remote:
        try:
            parts = urlsplit(remote)
        except ValueError:
            return False
        if parts.scheme not in {"https", "http", "ssh", "git"} or not parts.hostname:
            return False
        if parts.password or parts.query or parts.fragment:
            return False
        if parts.scheme in {"https", "http"} and parts.username:
            return False
        return bool(parts.path.strip("/"))
    return bool(re.fullmatch(r"(?:[^@:/\s]+@)?[A-Za-z0-9.-]+:(?!/)[^\s]+", remote))


def normalize_remote(remote: str) -> str:
    value = remote.strip()
    if "://" in value:
        parts = urlsplit(value)
        host, path = (parts.hostname or "").lower(), parts.path
    else:
        match = re.fullmatch(r"(?:[^@:/\s]+@)?([^:/\s]+):(.+)", value)
        if not match:
            return value.rstrip("/")
        host, path = match.group(1).lower(), match.group(2)
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return f"{host}/{path}"


def validate_manifest(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    if parsed.get("version") != "1":
        raise KnowledgeError("invalid_manifest", "version must be 1")
    sources = parsed.get("sources", [])
    if not sources:
        raise KnowledgeError("invalid_manifest", "at least one source is required")
    if len(sources) > MAX_SOURCES:
        raise KnowledgeError("invalid_manifest", "only one knowledge source is supported in this version")
    validated = []
    for source in sources:
        source_id = source.get("id", "")
        if not SOURCE_ID.fullmatch(source_id):
            raise KnowledgeError("invalid_manifest", "source id is missing or invalid")
        if not valid_remote(source.get("remote", "")):
            raise KnowledgeError("invalid_manifest", f"source {source_id} remote must be a shared URL without credentials")
        ref = source.get("ref") or "main"
        if not REF.fullmatch(ref) or ".." in ref or ref.endswith(("/", ".lock")):
            raise KnowledgeError("invalid_manifest", f"source {source_id} ref is invalid")
        pinned = source.get("pinned_commit", "")
        if pinned and not COMMIT.fullmatch(pinned):
            raise KnowledgeError("invalid_manifest", f"source {source_id} pinned_commit must be a full commit id")
        required_raw = source.get("required", "false").lower()
        if required_raw not in {"true", "false"}:
            raise KnowledgeError("invalid_manifest", f"source {source_id} required must be true or false")
        systems = source.get("scope", {}).get("systems")
        if systems is not None and (not all(SYSTEM_ID.fullmatch(item) for item in systems)
                                    or len(set(systems)) != len(systems)):
            raise KnowledgeError("invalid_manifest", f"source {source_id} scope.systems is invalid")
        validated.append({"id": source_id, "remote": source["remote"], "ref": ref,
                          "pinned_commit": pinned or None, "required": required_raw == "true",
                          "scope": {"systems": systems} if systems is not None else {}})
    return validated


def read_manifest(repo: Path) -> list[dict[str, Any]] | None:
    path = manifest_path(repo)
    if not os.path.lexists(path):
        return None
    if path.is_symlink() or not path.is_file():
        raise KnowledgeError("invalid_manifest", "registration must be a regular file")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise KnowledgeError("invalid_manifest", "registration is unreadable") from exc
    return validate_manifest(parse_manifest(text))


# ---------------------------------------------------------------- git


def _git(repo: Path, *args: str, binary: bool = False) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env,
                          text=not binary, **({} if binary else {"encoding": "utf-8", "errors": "replace"}))


def _git_value(repo: Path, *args: str) -> str | None:
    result = _git(repo, *args)
    return result.stdout.strip() if result.returncode == 0 else None


def _commit_exists(repo: Path, commit: str) -> bool:
    return _git(repo, "cat-file", "-e", f"{commit}^{{commit}}").returncode == 0


def _tree_entry(repo: Path, commit: str, path: str) -> tuple[str, str, str] | None:
    result = _git(repo, "ls-tree", "-z", commit, "--", path)
    if result.returncode != 0 or not result.stdout:
        return None
    meta, _, name = result.stdout.rstrip("\0").partition("\t")
    if name != path:
        return None
    mode, kind, obj = meta.split(" ")
    return mode, kind, obj


def _matched_remote(repo: Path, remote: str) -> str | None:
    listing = _git_value(repo, "config", "--get-regexp", r"^remote\..*\.url$") or ""
    wanted = normalize_remote(remote)
    for line in listing.splitlines():
        key, _, url = line.partition(" ")
        if normalize_remote(url) == wanted:
            return key[len("remote."):-len(".url")]
    return None


def _ref_commit(repo: Path, remote_name: str, ref: str) -> str | None:
    for candidate in (f"refs/remotes/{remote_name}/{ref}", f"refs/heads/{ref}", f"refs/tags/{ref}"):
        commit = _git_value(repo, "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}")
        if commit:
            return commit
    return None


# ---------------------------------------------------------------- resolve


def _resolve_source(source: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {key: source[key] for key in ("id", "remote", "ref", "pinned_commit", "required", "scope")}
    try:
        path = local_path(source["id"])
    except KnowledgeError as exc:
        return {**entry, "status": "not_configured", "reason": exc.code, "message": str(exc)}
    if path is None:
        return {**entry, "status": "not_configured",
                "hint": f"/helix:config --knowledge-source-path {source['id']}=<absolute-path>"}
    entry["local_path"] = str(path)
    top = _git_value(path, "rev-parse", "--show-toplevel") if path.is_dir() else None
    if not top or Path(top).resolve() != path.resolve():
        return {**entry, "status": "unavailable", "message": "local path is not the root of a Git repository"}
    remote_name = _matched_remote(path, source["remote"])
    if remote_name is None:
        return {**entry, "status": "identity_mismatch",
                "message": "no remote of the local repository matches the registered remote"}
    ref_commit = _ref_commit(path, remote_name, source["ref"])
    entry["ref_commit"] = ref_commit
    fetch_hint = f'git -C "{path}" fetch {remote_name}'
    if source["pinned_commit"]:
        if not _commit_exists(path, source["pinned_commit"]):
            return {**entry, "status": "commit_missing", "hint": fetch_hint}
        status, commit = "ready", source["pinned_commit"]
    else:
        if ref_commit is None:
            return {**entry, "status": "commit_missing", "message": f"ref {source['ref']} not found locally",
                    "hint": fetch_hint}
        status, commit = "unpinned", ref_commit
    entry.update({"effective_commit": commit, "commit_source": "pinned" if status == "ready" else "ref"})
    if _tree_entry(path, commit, KB_INDEX) is None:
        return {**entry, "status": "index_missing", "message": f"{KB_INDEX} is missing at {commit}"}
    if status == "ready" and ref_commit and ref_commit != commit:
        ahead = _git_value(path, "rev-list", "--count", f"{commit}..{ref_commit}")
        entry["behind"] = int(ahead) if ahead and ahead.isdigit() else None
        entry["diverged"] = _git(path, "merge-base", "--is-ancestor", commit, ref_commit).returncode != 0
    else:
        entry["behind"] = 0
    return {**entry, "status": status}


def resolve(repo: Path) -> dict[str, Any]:
    try:
        sources = read_manifest(repo)
    except KnowledgeError as exc:
        return {"declared": True, "status": "invalid_manifest", "reason": exc.code, "error": str(exc),
                "usable": False, "blocking": False, "manifest": str(MANIFEST)}
    if sources is None:
        return {"declared": False, "status": "not_declared", "usable": False, "blocking": False}
    resolved = [_resolve_source(source) for source in sources]
    primary = resolved[0]
    usable = primary["status"] in USABLE
    return {"declared": True, "manifest": str(MANIFEST), "status": primary["status"], "usable": usable,
            "blocking": bool(primary["required"] and not usable), "sources": resolved}


def _usable_source(repo: Path, source_id: str | None) -> dict[str, Any]:
    result = resolve(repo)
    if result["status"] == "not_declared":
        raise KnowledgeError("not_declared", "no global knowledge source is registered")
    if result["status"] == "invalid_manifest":
        raise KnowledgeError("invalid_manifest", result["error"])
    source = result["sources"][0]
    if source_id is not None and source_id != source["id"]:
        raise KnowledgeError("source_unknown", f"source {source_id} is not registered")
    if source["status"] not in USABLE:
        raise KnowledgeError(source["status"], f"source {source['id']} is {source['status']}")
    return source


def _commit_for(source: dict[str, Any], explicit: str | None) -> tuple[Path, str, str]:
    path = Path(source["local_path"])
    if explicit is None:
        return path, source["effective_commit"], source["commit_source"]
    if not COMMIT.fullmatch(explicit):
        raise KnowledgeError("commit_invalid", "commit must be a full commit id")
    if not _commit_exists(path, explicit):
        raise KnowledgeError("commit_missing", f"commit {explicit} is not available locally")
    if _tree_entry(path, explicit, KB_INDEX) is None:
        raise KnowledgeError("index_missing", f"{KB_INDEX} is missing at {explicit}")
    return path, explicit, "explicit"


# ---------------------------------------------------------------- index


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _entry_target(cell: str) -> str:
    link = re.fullmatch(r"\[[^\]]*\]\(([^)\s]+)\)", cell)
    if link:
        return link.group(1)
    return cell.strip("`").strip()


def parse_index(text: str) -> list[dict[str, Any]]:
    """Rows of the three-column index; paths are relative to ``knowledge/``."""
    rows: list[dict[str, Any]] = []
    in_table = header_seen = False
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip().startswith("|"):
            if header_seen:
                in_table = False
            continue
        cells = _cells(line)
        if tuple(cells) == INDEX_HEADER:
            in_table = header_seen = True
            continue
        if not in_table or all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        if len(cells) != 3:
            raise KnowledgeError("index_invalid", f"index line {lineno} must have three columns")
        target = _entry_target(cells[0])
        directory = target.endswith("/")
        relative = _safe_relative(target.rstrip("/"), f"index line {lineno} entry")
        rows.append({"entry": target, "path": f"{KB_TREE}/{relative.as_posix()}" + ("/" if directory else ""),
                     "kind": "directory" if directory else "file",
                     "purpose": cells[1], "load_when": cells[2], "line": lineno})
    if not header_seen:
        raise KnowledgeError("index_invalid", "index has no | 文件/目录 | 定位 | 加载时机 | table")
    return rows


def _in_scope(row: dict[str, Any], systems: list[str] | None) -> bool:
    if systems is None:
        return True
    parts = PurePosixPath(row["path"].rstrip("/")).parts
    if len(parts) < 3 or parts[1] != "systems":
        return True
    name = parts[2][:-3] if parts[2].endswith(".md") and len(parts) == 3 else parts[2]
    return name in systems


def _read_blob(path: Path, commit: str, relative: str, max_bytes: int) -> tuple[str, int, bool]:
    entry = _tree_entry(path, commit, relative)
    if entry is None:
        raise KnowledgeError("file_missing", f"{relative} does not exist at {commit}")
    mode, kind, obj = entry
    if kind != "blob" or mode not in {"100644", "100755"}:
        raise KnowledgeError("unsafe_path", f"{relative} is not a regular file")
    size_text = _git_value(path, "cat-file", "-s", obj)
    size = int(size_text) if size_text and size_text.isdigit() else 0
    blob = _git(path, "cat-file", "blob", obj, binary=True)
    if blob.returncode != 0:
        raise KnowledgeError("read_failed", f"cannot read {relative}")
    data: bytes = blob.stdout
    truncated = len(data) > max_bytes
    return data[:max_bytes].decode("utf-8", errors="replace"), size, truncated


def index(repo: Path, source_id: str | None, commit: str | None) -> dict[str, Any]:
    source = _usable_source(repo, source_id)
    path, commit, commit_source = _commit_for(source, commit)
    text, _, _ = _read_blob(path, commit, KB_INDEX, DEFAULT_MAX_BYTES)
    systems = source["scope"].get("systems")
    rows, filtered = [], []
    for row in parse_index(text):
        exists = _tree_entry(path, commit, row["path"].rstrip("/")) is not None
        (rows if _in_scope(row, systems) else filtered).append({**row, "exists": exists})
    return {"source": source["id"], "commit": commit, "commit_source": commit_source,
            "index": KB_INDEX, "rows": rows, "filtered_out": [row["path"] for row in filtered]}


def read(repo: Path, source_id: str | None, relative: str, commit: str | None,
         max_bytes: int = DEFAULT_MAX_BYTES) -> dict[str, Any]:
    if max_bytes <= 0:
        raise KnowledgeError("argument_invalid", "max-bytes must be positive")
    target = _safe_relative(relative, "path").as_posix()
    if target != KB_INDEX:
        if not target.startswith(f"{KB_TREE}/"):
            raise KnowledgeError("not_indexed", f"only files under {KB_TREE}/ can be read")
        listing = index(repo, source_id, commit)
        covered = any(row["path"] == target or (row["kind"] == "directory" and target.startswith(row["path"]))
                      for row in listing["rows"])
        if not covered:
            raise KnowledgeError("not_indexed", f"{target} is not listed by {KB_INDEX} (or is outside scope)")
    source = _usable_source(repo, source_id)
    path, commit, commit_source = _commit_for(source, commit)
    content, size, truncated = _read_blob(path, commit, target, max_bytes)
    return {"source": source["id"], "commit": commit, "commit_source": commit_source, "path": target,
            "bytes": size, "truncated": truncated, "content": content}


# ---------------------------------------------------------------- registration writes


def parse_source_spec(spec: str) -> tuple[str, str, str]:
    """``<id>=<remote>[@<ref>]``; a suffix containing ``:`` belongs to the remote."""
    source_id, separator, rest = spec.partition("=")
    source_id, rest = source_id.strip(), rest.strip()
    if not separator or not SOURCE_ID.fullmatch(source_id) or not rest:
        raise KnowledgeError("source_spec_invalid", "expected <id>=<remote>[@<ref>]")
    remote, ref = rest, "main"
    at_index = rest.rfind("@")
    if 0 < at_index < len(rest) - 1:
        if "://" in rest:
            path_start = rest.find("/", rest.index("://") + 3)
            splittable = path_start != -1 and at_index > path_start
        else:
            colon = rest.find(":")
            splittable = colon != -1 and at_index > colon
        if splittable and ":" not in rest[at_index + 1:]:
            remote, ref = rest[:at_index], rest[at_index + 1:]
    return source_id, remote, ref


def declare(repo: Path, spec: str, *, required: bool, user_confirmed: bool) -> dict[str, Any]:
    if not user_confirmed:
        raise KnowledgeError("confirmation_required", "registration requires an explicit user request")
    if (repo / "helixharness.workspace.yaml").exists():
        raise KnowledgeError("workspace_unsupported", "Workspace roots cannot register a knowledge source in this version")
    source_id, remote, ref = parse_source_spec(spec)
    if not valid_remote(remote):
        raise KnowledgeError("source_spec_invalid", "remote must be a shared URL without credentials")
    if not REF.fullmatch(ref) or ".." in ref:
        raise KnowledgeError("source_spec_invalid", "ref is invalid")
    index_path = _no_symlinks(repo, PurePosixPath("docs/knowledge/index.md"))
    if not index_path.is_file():
        raise KnowledgeError("knowledge_index_missing", "run /helix:init first; docs/knowledge/index.md is missing")
    target = manifest_path(repo)
    if os.path.lexists(target):
        raise KnowledgeError("already_declared", f"{MANIFEST} already exists; edit it or use pin")
    text = MANIFEST_TEMPLATE.read_text(encoding="utf-8")
    for key, value in (("id", source_id), ("remote", remote), ("ref", ref),
                       ("required", "true" if required else "false")):
        text = text.replace("{" + key + "}", value)
    validate_manifest(parse_manifest(text))
    atomic_write_text(target, text)
    return {"declared": True, "manifest": str(MANIFEST), "source": source_id, "remote": remote, "ref": ref,
            "required": required, "resolution": resolve(repo)}


def pin(repo: Path, source_id: str | None, to: str | None, *, user_confirmed: bool) -> dict[str, Any]:
    if not user_confirmed:
        raise KnowledgeError("confirmation_required", "pinning requires an explicit user request")
    sources = read_manifest(repo)
    if sources is None:
        raise KnowledgeError("not_declared", "no global knowledge source is registered")
    resolved = _resolve_source(sources[0])
    if source_id is not None and source_id != resolved["id"]:
        raise KnowledgeError("source_unknown", f"source {source_id} is not registered")
    if resolved["status"] in {"not_configured", "unavailable", "identity_mismatch"}:
        raise KnowledgeError(resolved["status"], f"source {resolved['id']} is {resolved['status']}")
    path = Path(resolved["local_path"])
    if to:
        if to.startswith("-"):
            raise KnowledgeError("argument_invalid", "target must be a commit or ref")
        commit = _git_value(path, "rev-parse", "--verify", "--quiet", f"{to}^{{commit}}")
    else:
        commit = resolved.get("ref_commit")
    if not commit:
        raise KnowledgeError("commit_missing", "target commit is not available locally; fetch first")
    if _tree_entry(path, commit, KB_INDEX) is None:
        raise KnowledgeError("index_missing", f"{KB_INDEX} is missing at {commit}")
    target = manifest_path(repo)
    lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
    pattern = re.compile(r"^(    pinned_commit:)[ \t]*([^#\r\n]*?)([ \t]+#[^\r\n]*)?(\r?\n)?$")
    matches = [i for i, line in enumerate(lines) if pattern.match(line)]
    if len(matches) > 1:
        raise KnowledgeError("invalid_manifest", "registration has more than one pinned_commit")
    previous = resolved["pinned_commit"]
    if matches:
        match = pattern.match(lines[matches[0]])
        assert match
        lines[matches[0]] = f"{match.group(1)} {commit}{match.group(3) or ''}{match.group(4) or ''}"
    else:
        anchor = next((i for i, line in enumerate(lines) if re.match(r"^    ref:", line)), None)
        anchor = anchor if anchor is not None else next(i for i, line in enumerate(lines) if line.startswith("  - "))
        newline = "\r\n" if lines[anchor].endswith("\r\n") else "\n"
        lines.insert(anchor + 1, f"    pinned_commit: {commit}{newline}")
    text = "".join(lines)
    validate_manifest(parse_manifest(text))
    atomic_write_text(target, text)
    return {"updated": previous != commit, "source": resolved["id"], "previous": previous, "pinned_commit": commit,
            "manifest": str(MANIFEST)}


# ---------------------------------------------------------------- knowledge repository lint


def _fields(lines: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in lines:
        match = re.match(r"^\s*-\s*([^:：]+?)\s*[:：]\s*(.*)$", line)
        if not match:
            continue
        label, value = match.group(1).strip(), _strip_comment(match.group(2)).strip()
        for field, labels in FIELD_KEYS.items():
            if label in labels:
                found[field] = value
    return found


def _outside_fences(text: str) -> list[tuple[int, str]]:
    visible, fenced = [], False
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if not fenced:
            visible.append((lineno, line))
    return visible


LOCAL_PATH = re.compile(r"(?<![\w./:-])(?:/Users/|/home/|/root/|[A-Za-z]:\\|file://)")
CREDENTIAL_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@", re.I)
MD_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")


def lint(kb_root: Path, stale_days: int | None = None, today: _dt.date | None = None) -> dict[str, Any]:
    root = kb_root.expanduser().resolve()
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def error(code: str, path: str, message: str, line: int | None = None) -> None:
        errors.append({"code": code, "path": path, "line": line, "message": message})

    if not root.is_dir():
        raise KnowledgeError("kb_root_invalid", "knowledge repository root is not a directory")
    manifest = root / "KNOWLEDGE.md"
    if not manifest.is_file() or manifest.is_symlink():
        error("manifest_missing", "KNOWLEDGE.md", "KNOWLEDGE.md is missing")
    elif not re.search(r"^schema_version:\s*1\s*$", manifest.read_text(encoding="utf-8"), re.M):
        error("schema_version_invalid", "KNOWLEDGE.md", "schema_version: 1 is required")

    tree = root / KB_TREE
    files: list[Path] = []
    if not tree.is_dir() or tree.is_symlink():
        error("tree_missing", KB_TREE, f"{KB_TREE}/ directory is missing")
    else:
        for current, directories, names in os.walk(tree):
            base = Path(current)
            for name in list(directories):
                if (base / name).is_symlink():
                    error("symlink", (base / name).relative_to(root).as_posix(), "symlinks are not allowed")
                    directories.remove(name)
            for name in names:
                candidate = base / name
                relative = candidate.relative_to(root).as_posix()
                if candidate.is_symlink():
                    error("symlink", relative, "symlinks are not allowed")
                elif not name.startswith("."):
                    files.append(candidate)

    rows: list[dict[str, Any]] = []
    index_file = root / KB_INDEX
    if not index_file.is_file():
        error("index_missing", KB_INDEX, f"{KB_INDEX} is missing")
    else:
        try:
            rows = parse_index(index_file.read_text(encoding="utf-8"))
        except KnowledgeError as exc:
            error(exc.code, KB_INDEX, str(exc))
    covered_files: set[str] = set()
    covered_dirs: list[str] = []
    for row in rows:
        target = root / row["path"].rstrip("/")
        if row["kind"] == "directory":
            covered_dirs.append(row["path"])
            if not target.is_dir():
                error("index_target_missing", KB_INDEX, f"{row['entry']} does not exist", row["line"])
        else:
            covered_files.add(row["path"])
            if not target.is_file():
                error("index_target_missing", KB_INDEX, f"{row['entry']} does not exist", row["line"])
    for candidate in files:
        relative = candidate.relative_to(root).as_posix()
        if relative == KB_INDEX or relative in covered_files or any(relative.startswith(d) for d in covered_dirs):
            continue
        error("unindexed_leaf", relative, f"{relative} is not listed in {KB_INDEX}")

    source_ids: set[str] = set()
    source_index = root / "source-index.md"
    if source_index.is_file():
        for lineno, line in _outside_fences(source_index.read_text(encoding="utf-8")):
            if not line.strip().startswith("|"):
                continue
            first = _cells(line)[0].strip("`")
            if SRC_ID.fullmatch(first):
                if first in source_ids:
                    error("duplicate_source_id", "source-index.md", f"{first} is duplicated", lineno)
                source_ids.add(first)
    else:
        error("source_index_missing", "source-index.md", "source-index.md is missing")
    decisions = root / KB_TREE / "decisions"
    adr_ids = {match.group(0) for path in decisions.glob("ADR-*.md")
               for match in [ADR_ID.match(path.name)] if match} if decisions.is_dir() else set()

    items: dict[str, dict[str, Any]] = {}
    for candidate in files:
        if candidate.suffix != ".md":
            continue
        relative = candidate.relative_to(root).as_posix()
        visible = _outside_fences(candidate.read_text(encoding="utf-8"))
        headings = [(i, lineno, ITEM_HEADING.match(line)) for i, (lineno, line) in enumerate(visible)]
        headings = [(i, lineno, match.group(1)) for i, lineno, match in headings if match]
        for position, (start, lineno, item_id) in enumerate(headings):
            if not ITEM_ID.fullmatch(item_id):
                error("item_id_invalid", relative, f"{item_id} must match GK-<CATEGORY>-NNN", lineno)
                continue
            if item_id in items:
                error("duplicate_item_id", relative, f"{item_id} is defined more than once", lineno)
                continue
            end = next((later for later in range(start + 1, len(visible))
                        if re.match(r"^#{1,4}\s", visible[later][1])), len(visible))
            fields = _fields([line for _, line in visible[start + 1:end]])
            items[item_id] = {"path": relative, "line": lineno, **fields}

    for item_id, item in items.items():
        path, line = item["path"], item["line"]
        for field in REQUIRED_FIELDS:
            if not item.get(field):
                error("item_field_missing", path, f"{item_id} is missing {FIELD_KEYS[field][0]}", line)
        status = item.get("status")
        if status and status not in STATUSES:
            error("item_status_invalid", path, f"{item_id} status {status} is not allowed", line)
        confidence = item.get("confidence")
        if confidence and confidence not in CONFIDENCES:
            error("item_confidence_invalid", path, f"{item_id} confidence {confidence} is not allowed", line)
        for token in re.split(r"[,，、\s]+", item.get("sources", "")):
            if token in EMPTY_VALUES:
                continue
            if SRC_ID.fullmatch(token):
                if token not in source_ids:
                    error("source_unknown", path, f"{item_id} cites unregistered {token}", line)
            elif ADR_ID.fullmatch(token):
                if token not in adr_ids:
                    error("decision_unknown", path, f"{item_id} cites missing {token}", line)
            else:
                error("source_ref_invalid", path, f"{item_id} source {token} must be SRC-NNN or ADR-NNNN", line)
        replacement = (item.get("superseded_by") or "").strip()
        if status == "superseded" and replacement in EMPTY_VALUES:
            error("superseded_target_missing", path, f"{item_id} is superseded without a replacement", line)
        if replacement not in EMPTY_VALUES and (replacement not in items or replacement == item_id):
            error("superseded_target_unknown", path, f"{item_id} replacement {replacement} is not a known item", line)
        if stale_days is not None and item.get("verified"):
            match = re.match(r"(\d{4}-\d{2}-\d{2})", item["verified"])
            if match:
                verified = _dt.date.fromisoformat(match.group(1))
                if ((today or _dt.date.today()) - verified).days > stale_days:
                    warnings.append({"code": "item_stale", "path": path, "line": line,
                                     "message": f"{item_id} last verified {verified.isoformat()}"})
            else:
                error("item_verified_invalid", path, f"{item_id} last verified must start with YYYY-MM-DD", line)

    text_files = [manifest, source_index, root / "changelog.md", *[p for p in files if p.suffix in {".md", ".yaml", ".yml"}]]
    for candidate in text_files:
        if not candidate.is_file() or candidate.is_symlink():
            continue
        relative = candidate.relative_to(root).as_posix()
        text = candidate.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if LOCAL_PATH.search(line):
                error("local_path", relative, "machine-specific absolute path", lineno)
            if CREDENTIAL_URL.search(line):
                error("credential_url", relative, "URL contains credentials", lineno)
        if candidate.suffix != ".md":
            continue
        for lineno, line in _outside_fences(text):
            for link in MD_LINK.findall(line):
                if re.match(r"^[a-z][a-z0-9+.-]*:", link, re.I) or link.startswith("#"):
                    continue
                destination = (candidate.parent / link.split("#", 1)[0]).resolve()
                if not destination.is_relative_to(root) or not destination.exists():
                    error("broken_link", relative, f"link {link} does not resolve inside the repository", lineno)

    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "counts": {"items": len(items), "sources": len(source_ids), "indexed": len(rows), "files": len(files)}}


def scaffold(kb_root: Path) -> dict[str, Any]:
    target = kb_root.expanduser().absolute()
    if target.is_symlink() or (target.exists() and (not target.is_dir() or any(target.iterdir()))):
        raise KnowledgeError("kb_root_not_empty", "target must be a new or empty directory")
    created = []
    target.mkdir(parents=True, exist_ok=True)
    for source in sorted(SKELETON.rglob("*")):
        relative = source.relative_to(SKELETON)
        destination = target / relative
        if source.is_dir():
            destination.mkdir(exist_ok=True)
        else:
            shutil.copyfile(source, destination)
            created.append(relative.as_posix())
    return {"created": created, "kb_root": str(target), "lint": lint(target)}


# ---------------------------------------------------------------- CLI


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    resolve_parser = commands.add_parser("resolve")
    resolve_parser.add_argument("--repo-root", required=True)
    for name in ("index", "read"):
        sub = commands.add_parser(name)
        sub.add_argument("--repo-root", required=True)
        sub.add_argument("--source")
        sub.add_argument("--commit")
        if name == "read":
            sub.add_argument("--path", required=True)
            sub.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    declare_parser = commands.add_parser("declare")
    declare_parser.add_argument("--repo-root", required=True)
    declare_parser.add_argument("--source-spec", required=True, help="<id>=<remote>[@<ref>]")
    declare_parser.add_argument("--required", action="store_true")
    declare_parser.add_argument("--user-confirmed", action="store_true")
    pin_parser = commands.add_parser("pin")
    pin_parser.add_argument("--repo-root", required=True)
    pin_parser.add_argument("--source")
    pin_parser.add_argument("--to")
    pin_parser.add_argument("--user-confirmed", action="store_true")
    lint_parser = commands.add_parser("lint")
    lint_parser.add_argument("--kb-root", required=True)
    lint_parser.add_argument("--stale-days", type=int)
    lint_parser.add_argument("--today", help="YYYY-MM-DD; defaults to the current date")
    scaffold_parser = commands.add_parser("scaffold")
    scaffold_parser.add_argument("--kb-root", required=True)
    return root


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    args = parser().parse_args(argv)
    code = 0
    try:
        if args.command == "resolve":
            result = resolve(_repo_root(args.repo_root))
        elif args.command == "index":
            result = index(_repo_root(args.repo_root), args.source, args.commit)
        elif args.command == "read":
            result = read(_repo_root(args.repo_root), args.source, args.path, args.commit, args.max_bytes)
        elif args.command == "declare":
            result = declare(_repo_root(args.repo_root), args.source_spec, required=args.required,
                             user_confirmed=args.user_confirmed)
        elif args.command == "pin":
            result = pin(_repo_root(args.repo_root), args.source, args.to, user_confirmed=args.user_confirmed)
        elif args.command == "lint":
            today = _dt.date.fromisoformat(args.today) if args.today else None
            result = lint(Path(args.kb_root), args.stale_days, today)
            code = 0 if result["ok"] else 1
        else:
            result = scaffold(Path(args.kb_root))
    except KnowledgeError as exc:
        result, code = {"error": str(exc), "reason": exc.code}, 2
    except (OSError, ValueError) as exc:
        result, code = {"error": str(exc), "reason": "unexpected"}, 2
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
