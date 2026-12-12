#!/usr/bin/env python3
"""Deterministic contracts for the adaptive Workspace execution mode.

The adaptive mode keeps repositories as the write and archive boundary while
letting a main agent implement business slices across repos in one context.

Evidence model (assessment P1-2): a Markdown receipt alone can only prove
that its tables are self-consistent. Machine-executable checks and the
independent review are therefore recorded through controlled entry points
into a private, digest-sealed ledger under the Workspace root; the receipt
references those record IDs and the validators recompute the binding. The
main agent's own prose is never accepted as an independent review.

Delivery phases (assessment P1-1): one read-only function decides whether a
feature needs Apply, needs revalidation, may start or resume per-repo
archiving, may move the root, or is archived. Apply, Archive, Router,
--loop and status all consume that same verdict instead of inferring
success from the absence of an exception.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

try:
    from atomic_files import AtomicWriteError, atomic_write_text
    from workflow import (
        WorkflowError,
        artifact_body,
        artifact_receipt,
        feature_name,
        frontmatter,
        markdown_table_rows,
        read_regular,
        spec_contract,
    )
except ImportError:  # pragma: no cover
    from scripts.atomic_files import AtomicWriteError, atomic_write_text
    from scripts.workflow import (
        WorkflowError,
        artifact_body,
        artifact_receipt,
        feature_name,
        frontmatter,
        markdown_table_rows,
        read_regular,
        spec_contract,
    )

WORKSPACE_MODES = ("strict", "adaptive")
ADAPTIVE_RECEIPT_VERSION = 3
_LEGACY_RECEIPT_VERSION = 2
RECEIPT_FILENAME = "delivery-receipt.md"

# Artifacts allowed inside an adaptive root feature directory. The receipt is
# an intentional, adaptive-only addition to the "one spec.md" Workspace rule.
ADAPTIVE_ROOT_ARTIFACTS = ("spec.md", RECEIPT_FILENAME)

# Read-only delivery phases shared by every entry point.
NEEDS_APPLY = "needs_apply"
NEEDS_REVALIDATION = "needs_revalidation"
ARCHIVE_IN_PROGRESS = "archive_in_progress"
ROOT_ARCHIVABLE = "root_archivable"
ARCHIVED = "archived"

EMPTY_LIST_VALUES = {"", "-", "—", "none", "None", "N/A"}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_CONTRACT_ID = re.compile(r"C-[0-9]+")
_AC_ID = re.compile(r"AC-[0-9]+")
_ID_LIST = re.compile(r"(?:C|AC)-[0-9]+")
_CHECK_ID = re.compile(r"K-[0-9]+")
_REVIEW_ID = re.compile(r"R-[0-9]+")
_REVISION_ID = re.compile(r"RV-[0-9]+")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
_REPO_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

REVIEW_VERDICTS = ("APPROVE", "REJECT")
CHECK_STATUS = ("passed", "failed", "not-run", "blocked")
EVIDENCE_KINDS = ("machine", "manual")
REVIEW_MODES = ("independent_cross_repo",)
# Where an independent verdict may come from. A main-agent self report is not
# an accepted source (reassessment P1-2).
REVIEW_SOURCES = ("host", "human")
FOCUSED_RISKS = (
    "migration rollback",
    "permission propagation",
    "breaking compatibility",
    "core state machine",
)

RECEIPT_REREVIEW_HEADING = "## Focused Re-reviews"
RECEIPT_RESOURCES_HEADING = "## Repo Resources"
RECEIPT_REVISION_HEADING = "## Receipt Revisions"
RESOURCE_KINDS = ("exclusive",)


class AdaptiveError(WorkflowError):
    """Raised when the adaptive delivery contract is violated."""


# ---------------------------------------------------------------------------
# Mode
# ---------------------------------------------------------------------------


def workspace_mode(spec: dict[str, str]) -> str:
    """Classify a Workspace root spec into its fixed execution mode.

    Legacy specs without a mode marker are strictly interpreted; unknown
    values are rejected instead of being mapped onto a known mode.
    """
    declared = spec.get("workspace_mode")
    if declared is None:
        return "strict"
    if declared not in WORKSPACE_MODES:
        raise AdaptiveError(
            "workspace spec.md has unsupported workspace_mode; "
            "supported modes: " + ", ".join(WORKSPACE_MODES)
        )
    return declared


def require_adaptive(spec: dict[str, str]) -> str:
    mode = workspace_mode(spec)
    if mode != "adaptive":
        raise AdaptiveError(
            "workspace feature is not in adaptive mode; use the strict path"
        )
    return mode


def _parse_list(value: str, *, pattern: re.Pattern[str], label: str) -> list[str]:
    value = value.strip()
    if value in EMPTY_LIST_VALUES:
        return []
    values = pattern.findall(value)
    residue = re.sub(pattern, "", value)
    if re.sub(r"[\s,，、;；]", "", residue):
        raise AdaptiveError(f"{label} is invalid")
    if len(values) != len(set(values)):
        raise AdaptiveError(f"{label} has duplicates")
    return values


def receipt_contract_refs(spec_text: str) -> tuple[set[str], set[str]]:
    """Collect the stable contract and acceptance IDs confirmed in the root spec."""
    clause_ids = re.findall(r"(?m)^#{3,}[ \t]+(C-[0-9]+)\b", spec_text)
    contracts = set(clause_ids)
    if len(clause_ids) != len(contracts):
        raise AdaptiveError("root Spec contract IDs are duplicated")
    _, rows = _acceptance_table(spec_text)
    ids = [row["ac"] for row in rows]
    if len(ids) != len(set(ids)) or any(not _AC_ID.fullmatch(identifier) for identifier in ids):
        raise AdaptiveError("root Spec acceptance IDs are invalid or duplicated")
    acceptances = set(ids)
    if not contracts or not acceptances:
        raise AdaptiveError(
            "workspace spec.md has no cross-repo contract or acceptance IDs"
        )
    return contracts, acceptances


# ---------------------------------------------------------------------------
# Root Spec clause map: which repo owns or consumes which clause
# ---------------------------------------------------------------------------


def spec_clauses(spec_text: str) -> dict[str, dict[str, Any]]:
    """Map each confirmed C-NN to its text, ACs, and the repos referencing it.

    Reassessment P1-3: the binding covers clause *content*, not only the ID
    and repo mapping, so changing a clause body or an acceptance criterion
    actually invalidates the repos bound to it.
    """
    _, rows = _spec_table(spec_text)
    owners: dict[str, set[str]] = {}
    for row in rows:
        repo = row["repo"]
        for ref in _parse_list(
            row["contract refs"], pattern=_CONTRACT_ID, label="contract refs"
        ):
            owners.setdefault(ref, set()).add(repo)
    clauses: dict[str, dict[str, Any]] = {}
    for clause in sorted(owners):
        clauses[clause] = {
            "repos": sorted(owners[clause]),
            "text": _clause_text(spec_text, clause),
            "acceptances": _clause_acceptances(spec_text, clause, owners[clause]),
        }
    return clauses


def _clause_text(spec_text: str, clause: str) -> str:
    """Full text of one C-NN contract section (heading body included)."""
    match = re.search(
        rf"(?ms)^#{{3,}}[ \t]+{re.escape(clause)}\b[^\n]*\n(.*?)(?=^#{{1,3}}[ \t]+|\Z)",
        spec_text,
    )
    return match.group(0).strip() if match else ""


def _acceptance_table(spec_text: str) -> tuple[dict[str, int], list[dict[str, str]]]:
    return markdown_table_rows(spec_text, label="workspace spec.md", table_name="acceptance", required_header={"ac"})


def _clause_acceptances(spec_text: str, clause: str, owners: set[str]) -> list[dict[str, Any]]:
    _, rows = _acceptance_table(spec_text)
    selected = []
    for row in rows:
        refs = row.get("contract refs", row.get("条款引用", ""))
        if refs not in EMPTY_LIST_VALUES and clause not in _parse_list(refs, pattern=_CONTRACT_ID, label="acceptance contract refs"):
            continue
        raw = row.get("involved repos", row.get("涉及 repo", ""))
        repos = owners if raw in EMPTY_LIST_VALUES else owners & set(_parse_list(raw, pattern=_REPO_LABEL, label="acceptance involved repos"))
        if repos:
            selected.append({"repos": sorted(repos), "criterion": row})
    return selected


def _spec_table(spec_text: str) -> tuple[dict[str, int], list[dict[str, str]]]:
    try:
        return markdown_table_rows(
            spec_text,
            label="workspace spec.md",
            table_name="repository responsibility",
            required_header={
                "repo",
                "mode",
                "responsibility",
                "depends on",
                "contract refs",
            },
        )
    except WorkflowError as exc:
        raise AdaptiveError(str(exc)) from exc


def clause_digest(clauses: dict[str, dict[str, Any]], refs: list[str], *, repo: str | None = None) -> str:
    """Digest of confirmed clauses and criteria that apply to one repo."""
    selected = {}
    for ref in sorted(refs):
        if ref not in clauses or not clauses[ref]["text"]:
            raise AdaptiveError(f"contract {ref} has no confirmed clause text")
        clause = clauses[ref]
        selected[ref] = {**clause, "acceptances": [item for item in clause["acceptances"]
                                                   if repo is None or repo in item["repos"]]}
    return _seal(selected)


def _assert_child_binding(path: Path, feature: str, repo: str, spec_text: str,
                          refs: list[str], *, legacy: bool = False) -> dict[str, str]:
    from workspace import _global_constraint_digest

    spec = _checked_child_spec(path, feature, repo)
    if legacy and spec.get("execution_scope") == "single":
        return spec
    if spec.get("execution_scope") != "adaptive_child":
        raise AdaptiveError(f"repo {repo} must use an adaptive child handoff")
    if spec.get("workspace_clause_sha256") != clause_digest(spec_clauses(spec_text), refs, repo=repo):
        raise AdaptiveError(f"repo {repo} child clause binding is stale; rebind the affected handoff")
    if spec.get("workspace_global_sha256") != _global_constraint_digest(spec_text):
        raise AdaptiveError(f"repo {repo} child global-constraint binding is stale; rebind the affected handoff")
    return spec


# ---------------------------------------------------------------------------
# Repository snapshots bound to the first baseline
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str, input_data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    environment = {key: value for key, value in os.environ.items()
                   if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"}}
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        return subprocess.run(
            ["git", "-c", f"safe.directory={repo}", "-C", str(repo), *args],
            capture_output=True,
            env=environment,
            input=input_data,
        )
    except OSError as exc:
        raise AdaptiveError("Git snapshot is unavailable") from exc


def _git_bytes(repo: Path, *args: str) -> bytes:
    result = _git(repo, *args)
    if result.returncode:
        raise AdaptiveError("Git snapshot is unavailable")
    return result.stdout


def _empty_tree(repo: Path) -> str:
    """Git knows its empty tree without writing an object, including SHA-256 repos."""
    result = _git(repo, "hash-object", "-t", "tree", "--stdin", input_data=b"")
    if result.returncode:
        raise AdaptiveError("Git snapshot is unavailable")
    return result.stdout.decode("ascii").strip()


def current_head(repo: Path) -> str | None:
    """Return HEAD, the empty tree for an unborn branch, or None if unsafe."""
    result = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if result.returncode == 0:
        return result.stdout.decode("ascii").strip()
    if result.returncode != 1 or result.stderr:
        return None
    target = os.fsdecode(
        _git_bytes(repo, "symbolic-ref", "--quiet", "HEAD").rstrip(b"\r\n")
    )
    if not target.startswith("refs/heads/") or _git_bytes(
        repo, "rev-parse", "--show-prefix"
    ).strip():
        return None
    return _empty_tree(repo)


def _is_lifecycle_path(feature: str, relative: str) -> bool:
    lifecycle = {
        f"docs/specs/{state}/{feature}/{artifact}"
        for state in ("active", "completed")
        for artifact in ("spec.md", "tasks.md", "verify-report.md", RECEIPT_FILENAME)
    }
    return (
        relative in lifecycle
        or relative == ".helixharness"
        or relative.startswith(".helixharness/")
    )


def _entry_payload(path: Path) -> tuple[str, int, bytes]:
    try:
        mode = stat.S_IMODE(path.lstat().st_mode)
        if path.is_symlink():
            return "symlink", mode, os.fsencode(os.readlink(path))
        if path.is_file():
            return "file", mode, path.read_bytes()
        if path.is_dir():
            raise AdaptiveError(
                f"snapshot contains nested repository or directory {path.name}"
            )
        return "other", mode, b""
    except FileNotFoundError:
        return "missing", 0, b""
    except OSError as exc:
        raise AdaptiveError(f"cannot read snapshot path {path}") from exc


def manifest_entries(repo: Path, feature: str, base_ref: str) -> list[dict[str, Any]]:
    """Content manifest of every change relative to ``base_ref``.

    Unlike a bare worktree diff this is anchored on a commit (the first
    baseline or the empty tree), so two clean worktrees at different
    commits never share a digest. Each entry keeps path, kind, mode and
    content digest so type and permission changes are visible.
    """
    changed: set[str] = set()
    for raw in (
        _git_bytes(repo, "diff", "--no-renames", "--name-only", "-z", base_ref, "--"),
        _git_bytes(repo, "ls-files", "--others", "--exclude-standard", "-z"),
    ):
        changed.update(os.fsdecode(item) for item in raw.split(b"\0") if item)
    entries: list[dict[str, Any]] = []
    for relative in sorted(changed):
        parsed = PurePosixPath(relative)
        if (
            not relative
            or parsed.is_absolute()
            or ".." in parsed.parts
            or "\\" in relative
        ):
            raise AdaptiveError("Git snapshot path is unsafe")
        if _is_lifecycle_path(feature, relative):
            continue
        parent = repo
        for part in parsed.parts[:-1]:
            parent /= part
            if parent.is_symlink() or not parent.is_dir():
                kind, mode, payload = "missing", 0, b""
                break
        else:
            kind, mode, payload = _entry_payload(repo / relative)
        entries.append(
            {
                "path": relative,
                "kind": kind,
                "mode": mode,
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    return entries


def repo_snapshot_digest(repo: Path, feature: str, base_ref: str) -> str:
    head = current_head(repo)
    if head is None:
        raise AdaptiveError(f"repo {repo.name} has no usable Git HEAD")
    return _snapshot_at_head(repo, feature, base_ref, head)


def _snapshot_at_head(repo: Path, feature: str, base: str, head: str) -> str:
    digest = _seal({"base": base, "head": head, "entries": manifest_entries(repo, feature, base)})
    return digest


def _lifecycle_successor(repo: Path, feature: str, expected: str, current: str) -> bool:
    if expected == current:
        return True
    unborn = expected == _empty_tree(repo)
    if not unborn and _git(repo, "merge-base", "--is-ancestor", expected, current).returncode:
        return False
    # Inspect each intervening commit, including merge edges: changing business
    # content and then reverting it is not a lifecycle-only transition.
    revision = current if unborn else f"{expected}..{current}"
    commits = _git_bytes(repo, "rev-list", revision).decode("ascii").splitlines()
    changes = _git_bytes(repo, "diff", "--no-renames", "--name-only", "-z", expected, current, "--")
    if not changes:
        return False
    for commit in commits:
        changes += _git_bytes(repo, "diff-tree", "--root", "-m", "-r", "--no-commit-id", "--no-renames", "--name-only", "-z", commit, "--")
    return all(_is_lifecycle_path(feature, os.fsdecode(path)) for path in changes.split(b"\0") if path)


def _matches_snapshot(repo: Path, feature: str, snapshot: dict[str, Any]) -> bool:
    head = current_head(repo)
    expected = snapshot.get("head") or head
    return bool(head and expected and _lifecycle_successor(repo, feature, expected, head)
                and _snapshot_at_head(repo, feature, snapshot["base"], expected) == snapshot["digest"]
                and current_head(repo) == head)


# ---------------------------------------------------------------------------
# Private Workspace ledger: sealed evidence and writer leases
# ---------------------------------------------------------------------------


def private_root(root: Path, feature: str, *, create: bool = False) -> Path:
    current = root.resolve()
    for part in (".helixharness", "workspace", feature_name(feature)):
        current /= part
        if os.path.lexists(current):
            if current.is_symlink() or not current.is_dir():
                raise AdaptiveError("adaptive private state directory is unsafe")
        elif create:
            try:
                current.mkdir(mode=0o700, exist_ok=True)
            except OSError as exc:
                raise AdaptiveError("cannot create adaptive private state") from exc
            if current.is_symlink() or not current.is_dir():
                raise AdaptiveError("adaptive private state directory is unsafe")
    return current


def _read_ledger(root: Path, feature: str) -> dict[str, Any]:
    path = private_root(root, feature) / "ledger.json"
    if not os.path.lexists(path):
        return {"schema_version": 1, "feature": feature_name(feature), "records": {}}
    try:
        value = json.loads(read_regular(path, "adaptive ledger"))
    except (ValueError, WorkflowError) as exc:
        raise AdaptiveError("adaptive ledger is unreadable or invalid") from exc
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != 1
        or value.get("feature") != feature_name(feature)
        or not isinstance(value.get("records"), dict)
    ):
        raise AdaptiveError("adaptive ledger has invalid identity")
    return value


def _write_ledger(root: Path, feature: str, ledger: dict[str, Any]) -> None:
    path = private_root(root, feature, create=True) / "ledger.json"
    text = json.dumps(ledger, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        atomic_write_text(path, text, mode=0o600)
    except AtomicWriteError as exc:
        raise AdaptiveError("cannot write adaptive ledger") from exc


@contextmanager
def ledger_lock(root: Path, feature: str) -> Iterator[None]:
    """Serialize read -> verify -> update on the private Workspace ledger."""
    with _file_lock(private_root(root, feature, create=True) / "ledger.lock"):
        yield


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    if os.path.lexists(path) and (path.is_symlink() or not path.is_file()):
        raise AdaptiveError("adaptive operation lock is unsafe")
    try:
        handle = path.open("a+b")
    except OSError as exc:
        raise AdaptiveError("cannot open adaptive operation lock") from exc
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            deadline = _deadline()
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if _expired(deadline):
                        raise AdaptiveError(
                            "another adaptive operation holds this Workspace"
                        ) from exc
        else:
            import fcntl

            deadline = _deadline()
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if _expired(deadline):
                        raise AdaptiveError(
                            "another adaptive operation holds this Workspace"
                        ) from exc
        yield
    finally:
        handle.close()


def _deadline() -> float:
    import time

    return time.monotonic() + 5.0


def _expired(deadline: float) -> bool:
    import time

    return time.monotonic() >= deadline


def _seal(value: Any) -> str:
    return artifact_receipt(
        json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    )


def _put_record(
    ledger: dict[str, Any], kind: str, prefix: str, body: dict[str, Any]
) -> dict[str, Any]:
    existing = [
        int(key.split("-", 1)[1])
        for key in ledger["records"]
        if key.startswith(prefix + "-")
    ]
    identifier = f"{prefix}-{(max(existing) if existing else 0) + 1:02d}"
    record = {
        "id": identifier,
        "kind": kind,
        **body,
        "seal": _seal({"id": identifier, "kind": kind, **body}),
    }
    ledger["records"][identifier] = record
    if kind in {"check", "manual_check", "review"}:
        # A prior failed move must not leave permission to manually move the
        # root after a new evidence fact is recorded.
        ledger.pop("root_archive", None)
    return record


def _record(ledger: dict[str, Any], identifier: str, kind: str) -> dict[str, Any]:
    record = ledger["records"].get(identifier)
    if not isinstance(record, dict) or record.get("kind") != kind or record.get("id") != identifier:
        raise AdaptiveError(f"ledger record {identifier} of kind {kind} is missing or has invalid identity")
    sealed = record.get("seal")
    body = {key: value for key, value in record.items() if key != "seal"}
    if sealed != _seal(body):
        raise AdaptiveError(f"ledger record {identifier} has an invalid seal")
    return record


# ---------------------------------------------------------------------------
# Controlled entry points
# ---------------------------------------------------------------------------


def _baseline_state(repo_root: Path, feature: str) -> dict[str, Any] | None:
    """A complete, internally consistent first-baseline state, or None."""
    path = _baseline_path(repo_root, feature)
    if path.is_symlink() or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != 1
        or value.get("feature") != feature_name(feature)
        or not isinstance(value.get("apply_baseline_manifest"), list)
        or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", str(value.get("apply_baseline_head", "")))
        or artifact_receipt(json.dumps(
            value["apply_baseline_manifest"], ensure_ascii=True,
            separators=(",", ":"), sort_keys=True,
        )) != value.get("apply_baseline_sha256")
    ):
        # Present but incomplete or inconsistent (reassessment P2-1): a
        # state that only kept HEAD is not a usable first baseline.
        return None
    return value


def _baseline_path(repo_root: Path, feature: str) -> Path:
    current = repo_root
    for part in (".helixharness", "workflow", feature_name(feature)):
        current /= part
        if os.path.lexists(current) and (current.is_symlink() or not current.is_dir()):
            raise AdaptiveError("adaptive baseline directory is unsafe")
    return current / "apply-state.json"


def _repo_write_domain(repo_root: Path) -> Path:
    top = Path(os.fsdecode(_git_bytes(repo_root, "rev-parse", "--show-toplevel").rstrip(b"\n")))
    if top.resolve() != repo_root.resolve():
        raise AdaptiveError(f"repo {repo_root.name} is not its Git worktree root")
    common = Path(os.fsdecode(_git_bytes(
        repo_root, "rev-parse", "--path-format=absolute", "--git-common-dir",
    ).rstrip(b"\n"))).resolve(strict=True)
    if not common.is_dir():
        raise AdaptiveError("physical repository write domain is unavailable")
    return common


def _read_repo_lease(domain: Path) -> dict[str, Any] | None:
    path = domain / "helixharness-writer.json"
    if not os.path.lexists(path):
        return None
    try:
        value = json.loads(read_regular(path, "physical repository writer lease"))
    except (ValueError, WorkflowError) as exc:
        raise AdaptiveError("physical repository writer lease is invalid") from exc
    if (not isinstance(value, dict) or value.get("version") != 1
            or any(not isinstance(value.get(key), str) or not value[key]
                   for key in ("workspace", "feature", "owner"))):
        raise AdaptiveError("physical repository writer lease is invalid")
    return value


def _write_repo_lease(domain: Path, value: dict[str, Any]) -> None:
    try:
        atomic_write_text(domain / "helixharness-writer.json", json.dumps(value) + "\n", mode=0o600)
    except AtomicWriteError as exc:
        raise AdaptiveError("cannot reserve physical repository writer lease") from exc


def _capture_baseline(repo_root: Path, feature: str) -> dict[str, Any]:
    head = current_head(repo_root)
    if head is None:
        raise AdaptiveError(f"repo {repo_root.name} has no usable Git HEAD")
    entries = manifest_entries(repo_root, feature, head)
    spec_path = repo_root / "docs" / "specs" / "active" / feature / "spec.md"
    receipt = "0" * 64
    if os.path.lexists(spec_path):
        spec_text = read_regular(spec_path, "repo spec.md")
        spec_contract(spec_text)
        receipt = contract_binding_digest(spec_text)
    if current_head(repo_root) != head or manifest_entries(repo_root, feature, head) != entries:
        raise AdaptiveError(f"repo {repo_root.name} changed during first baseline capture")
    return {
        "apply_baseline_head": head,
        "apply_baseline_manifest": entries,
        "apply_baseline_sha256": _seal(entries),
        "apply_spec_receipt_sha256": receipt,
        "feature": feature,
        "schema_version": 1,
    }


def _baseline_fact(ledger: dict[str, Any], repo: str, path: Path) -> dict[str, Any] | None:
    fact = ledger.get("first_baselines", {}).get(repo)
    if fact is None:
        return None
    if not isinstance(fact, dict) or not isinstance(fact.get("state"), dict):
        raise AdaptiveError(f"repo {repo} lacks a complete original baseline fact; do not recapture it")
    state = fact["state"]
    if fact.get("path") != str(path.resolve()) or fact.get("seal") != _seal({"state": state, "path": fact.get("path")}):
        raise AdaptiveError(f"repo {repo} immutable baseline fact is invalid or belongs to another worktree")
    return state


def begin_apply(root: Path, feature: str, repositories: list[dict[str, Any]]) -> dict[str, Any]:
    """Reserve physical writer domains and persist whole first-baseline facts before materializing."""
    root, feature = root.resolve(), feature_name(feature)
    owner = os.environ.get("HELIXHARNESS_WRITER_ID") or f"session-{os.getpid()}"
    paths = {str(item["repo"]): Path(str(item["path"])).resolve() for item in repositories}
    # Even a read participant gets repo-local baseline and archive state.
    # Reserve its physical repository too rather than allow those to collide.
    domains = sorted({_repo_write_domain(path) for path in paths.values()})
    identity = {"version": 1, "workspace": str(root), "feature": feature, "owner": owner}
    with ledger_lock(root, feature), ExitStack() as locks:
        for domain in domains:
            locks.enter_context(_file_lock(domain / "helixharness-writer.lock"))
        ledger = _read_ledger(root, feature)
        lease = ledger.get("writer_lease", {})
        if lease.get("status") in {"held", "preparing", "releasing"}:
            if lease.get("owner") != owner or lease.get("status") == "releasing":
                raise AdaptiveError("another writer holds this Workspace write domain; release it before resuming")
            if lease.get("domains") != list(map(str, domains)):
                raise AdaptiveError("recorded writer domain differs; release it before resuming")
        for domain in domains:
            holder = _read_repo_lease(domain)
            if holder is not None and holder != identity:
                raise AdaptiveError(f"another feature or Workspace writer holds the same repositories ({holder['feature']})")
        facts = ledger.setdefault("first_baselines", {})
        if set(facts) - set(paths):
            raise AdaptiveError("participating repositories changed after first baseline capture")
        baselines, materialize = {}, {}
        for repo, path in paths.items():
            fact = _baseline_fact(ledger, repo, path)
            state = _baseline_state(path, feature)
            if fact is None:
                if ledger.get("apply_started") or os.path.lexists(_baseline_path(path, feature)):
                    raise AdaptiveError(f"repo {repo} original baseline is missing; stop instead of re-capturing")
                fact = _capture_baseline(path, feature)
                body = {"path": str(path), "state": fact}
                facts[repo] = {**body, "seal": _seal(body)}
                label = "recorded"
            elif state is None:
                label = "restored"
            elif state == fact:
                label = "reused"
            else:
                raise AdaptiveError(f"repo {repo} first baseline disagrees with the recorded immutable baseline")
            if label != "reused":
                materialize[repo] = fact
            baselines[repo] = {"first_baseline": label, "head": fact["apply_baseline_head"]}
        # Persist intent and all original facts before the first materialization.
        lease = {"status": "preparing", "owner": owner, "domains": list(map(str, domains)),
                 "repos": sorted(map(str, paths.values()))}
        ledger["apply_started"] = True
        ledger["writer_lease"] = lease
        _write_ledger(root, feature, ledger)
        try:
            for domain in domains:
                if _read_repo_lease(domain) is None:
                    _write_repo_lease(domain, identity)
            for repo, fact in materialize.items():
                _materialize_baseline(paths[repo], feature, fact)
        except WorkflowError as exc:
            raise AdaptiveError("Apply not granted; retry begin-apply with the same writer or confirm release") from exc
        _put_record(ledger, "apply_start", "A", {"repos": baselines, "owner": owner})
        lease["status"] = "held"
        _write_ledger(root, feature, ledger)
    return {"feature": feature, "baselines": baselines, "writer_lease": "held", "owner": owner}


def _materialize_baseline(repo_root: Path, feature: str, fact: dict[str, Any]) -> None:
    from workflow import _write_json_state

    _write_json_state(repo_root, feature, "apply-state.json", fact, "Apply state")


def release_writer(root: Path, feature: str, *, confirm: bool = False) -> dict[str, Any]:
    """Release only this feature's reservations; interrupted release can be retried."""
    root, feature = root.resolve(), feature_name(feature)
    with ledger_lock(root, feature), ExitStack() as locks:
        ledger = _read_ledger(root, feature)
        lease = ledger.get("writer_lease", {})
        if lease.get("status") not in {"held", "preparing", "releasing"}:
            return {"feature": feature, "writer_lease": "free"}
        owner = os.environ.get("HELIXHARNESS_WRITER_ID") or f"session-{os.getpid()}"
        if lease.get("owner") != owner and not confirm:
            raise AdaptiveError("writer lease is held by another owner; an explicit confirmed release is required")
        domains = sorted(Path(value) for value in lease.get("domains", []))
        for domain in domains:
            locks.enter_context(_file_lock(domain / "helixharness-writer.lock"))
        lease["status"] = "releasing"
        _write_ledger(root, feature, ledger)
        identity = {"version": 1, "workspace": str(root), "feature": feature, "owner": lease["owner"]}
        for domain in domains:
            if _read_repo_lease(domain) == identity:
                try:
                    (domain / "helixharness-writer.json").unlink()
                except OSError as exc:
                    raise AdaptiveError("writer release incomplete; retry confirmed release") from exc
        lease["status"] = "released"
        _write_ledger(root, feature, ledger)
    return {"feature": feature, "writer_lease": "released"}


def writer_lease_state(root: Path, feature: str) -> dict[str, Any]:
    root = root.resolve()
    ledger = _read_ledger(root, feature)
    lease = ledger.get("writer_lease")
    if not isinstance(lease, dict):
        return {"status": "free"}
    status = lease.get("status")
    if status in {"held", "preparing", "releasing"}:
        return {"status": "held", "owner": lease.get("owner"), "transaction_status": status}
    return {"status": status, "owner": lease.get("owner")}


def _active_evidence_spec(root: Path, feature: str) -> str:
    text = read_regular(root / "docs" / "specs" / "active" / feature_name(feature) / "spec.md", "workspace spec.md")
    spec = spec_contract(text)
    require_adaptive(spec)
    if spec.get("feature") != feature or spec.get("execution_scope") != "workspace":
        raise AdaptiveError("active Workspace Spec identity is invalid")
    return text


def _evidence_binding(spec_text: str) -> dict[str, str]:
    return {"contract_sha256": contract_binding_digest(spec_text),
            "check_plan_sha256": check_plan_digest(spec_text)}


def _evidence_repos(root: Path, spec_text: str, supplied: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    from workspace import load_registry

    registry = load_registry(root)
    _, rows = _spec_table(spec_text)
    try:
        expected = [{"repo": row["repo"], "mode": row["mode"], "path": str(registry[row["repo"]]),
                     "contract_refs": _parse_list(row["contract refs"], pattern=_CONTRACT_ID, label="contract refs")}
                    for row in rows]
    except KeyError as exc:
        raise AdaptiveError("root Spec names an unregistered repository") from exc
    if supplied is not None:
        wanted = {item["repo"]: Path(item["path"]).resolve() for item in expected}
        found = {item["repo"]: Path(item["path"]).resolve() for item in supplied}
        if wanted != found or len(supplied) != len(expected):
            raise AdaptiveError("evidence must cover exactly the registered feature repositories")
    return expected


def review_input(root: Path, feature: str, repositories: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    root, feature = root.resolve(), feature_name(feature)
    spec_text = _active_evidence_spec(root, feature)
    snapshots, missing = collect_snapshots(root, feature, _evidence_repos(root, spec_text, repositories))
    if missing:
        raise AdaptiveError("cannot freeze review input before first baselines exist for: " + ", ".join(sorted(missing)))
    if _evidence_binding(_active_evidence_spec(root, feature)) != _evidence_binding(spec_text):
        raise AdaptiveError("contract changed while freezing evidence input; retry")
    workspace_id = _workspace_identity(root)
    return {"feature": feature, "workspace_sha256": workspace_id, "repo_snapshots": snapshots,
            "scope_sha256": snapshot_digest(snapshots), **_evidence_binding(spec_text)}


def _workspace_identity(root: Path) -> str:
    return _seal({"workspace_root": str(root.resolve())})


def check_attestation_input(root: Path, feature: str, *, ac: str, repo: str,
                            command: list[str], environment: list[str]) -> dict[str, Any]:
    frozen = review_input(root, feature)
    spec_text = _active_evidence_spec(root, feature)
    plan = approved_check_plan(spec_text).get(ac)
    labels = sorted(_parse_list(", ".join(environment), pattern=_LABEL, label="environment"))
    mismatch = check_matches_plan(plan, repo=repo, environment=labels, command=command)
    if not _requires_external_check(plan) or mismatch:
        raise AdaptiveError(mismatch or "acceptance does not require an external integration run")
    if any(frozen[key] != value for key, value in _evidence_binding(spec_text).items()):
        raise AdaptiveError("contract changed while freezing integration input; retry")
    return {"schema_version": 1, "ac": ac, "repo": repo, "command_sha256": _seal(command),
            "environment": labels, **{key: value for key, value in frozen.items() if key != "repo_snapshots"}}


def review_attestation_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _verify_attestation(attestation: dict[str, Any] | None, payload: dict[str, Any], key_variable: str) -> dict[str, Any]:
    if not isinstance(attestation, dict) or set(attestation) != {"payload", "signature"}:
        raise AdaptiveError("missing externally signed attestation")
    if (not isinstance(attestation["payload"], dict)
            or review_attestation_bytes(attestation["payload"]) != review_attestation_bytes(payload)):
        raise AdaptiveError("attestation does not bind the expected evidence facts")
    key = os.environ.get(key_variable)
    if not key:
        raise AdaptiveError(f"trusted evidence verifier is not configured ({key_variable})")
    try:
        signature = base64.b64decode(attestation["signature"], validate=True)
        public_key = Path(key).resolve(strict=True)
        if not signature or len(signature) > 16384 or not public_key.is_file():
            raise ValueError("invalid signature or public key")
        with tempfile.NamedTemporaryFile() as file:
            file.write(signature)
            file.flush()
            verified = subprocess.run(
                ["openssl", "dgst", "-sha256", "-verify", str(public_key), "-signature", file.name],
                input=review_attestation_bytes(payload), capture_output=True, timeout=15,
            )
    except (OSError, ValueError, TypeError, binascii.Error, subprocess.SubprocessError) as exc:
        raise AdaptiveError("cannot verify external evidence attestation") from exc
    if verified.returncode:
        raise AdaptiveError("external evidence attestation signature is invalid")
    return attestation


def _attestation_sequence(proof: dict[str, Any] | None) -> int:
    payload = proof.get("payload") if isinstance(proof, dict) else None
    sequence = payload.get("sequence") if isinstance(payload, dict) else None
    if type(sequence) is not int or not 0 < sequence < 2**63:
        raise AdaptiveError("externally signed attestation requires a positive integer sequence")
    return sequence


def _imported_attestation(ledger: dict[str, Any], kind: str, proof: dict[str, Any]) -> dict[str, Any] | None:
    payload = proof["payload"]
    identity = ["workspace_sha256", "feature", *(["risk"] if kind == "review" else ["ac", "repo"])]
    for identifier, item in ledger["records"].items():
        if not isinstance(item, dict) or item.get("kind") != kind or not isinstance(item.get("attestation"), dict):
            continue
        old = item["attestation"]
        if old == proof:
            return _record(ledger, identifier, kind)
    for item in ledger["records"].values():
        prior = item.get("attestation") if isinstance(item, dict) and item.get("kind") == kind else None
        if not isinstance(prior, dict) or not isinstance(prior.get("payload"), dict):
            continue
        if all(prior["payload"].get(key) == payload.get(key) for key in identity):
            if _attestation_sequence(prior) >= _attestation_sequence(proof):
                raise AdaptiveError("attestation sequence was superseded or conflicts with a recorded proof")
    return None


def _verify_review_attestation(attestation: dict[str, Any] | None, payload: dict[str, Any]) -> dict[str, Any]:
    return _verify_attestation(attestation, payload, "HELIXHARNESS_REVIEW_PUBLIC_KEY")


def record_check(
    root: Path,
    feature: str,
    *,
    ac: str,
    repo: str,
    command: list[str],
    cwd: Path,
    environment: list[str],
    evidence: str,
    repositories: list[dict[str, Any]] | None = None,
    attestation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a local run or import an externally verified integration result."""
    root, feature = root.resolve(), feature_name(feature)
    spec_text = _active_evidence_spec(root, feature)
    _, acceptances = receipt_contract_refs(spec_text)
    if ac not in acceptances:
        raise AdaptiveError(f"check acceptance id {ac or '<empty>'} is not in the root Spec")
    if evidence != "machine" or not command:
        raise AdaptiveError("machine check requires a non-empty command and machine evidence kind")
    items = _evidence_repos(root, spec_text, repositories)
    expected_cwd = next((Path(item["path"]) for item in items if item["repo"] == repo), None)
    if expected_cwd is None or cwd.resolve() != expected_cwd.resolve():
        raise AdaptiveError("check repo and cwd must match the registered feature repository")
    labels = sorted(_parse_list(", ".join(environment), pattern=_LABEL, label="environment"))
    frozen = review_input(root, feature, items)
    binding = _evidence_binding(spec_text)
    if any(frozen[key] != value for key, value in binding.items()):
        raise AdaptiveError("contract changed while preparing the check; retry")
    plan = approved_check_plan(spec_text).get(ac)
    mismatch = check_matches_plan(plan, repo=repo, environment=labels, command=command)
    trusted = False
    exit_code = None
    failure = None
    completed = None
    output_digest = hashlib.sha256(b"").hexdigest()
    requires_external = _requires_external_check(plan)
    run_local = not requires_external or mismatch is not None
    if requires_external and mismatch is None:
        if attestation is None:
            mismatch = "approved integration requires a trusted external run attestation"
        else:
            external = attestation.get("payload") if isinstance(attestation, dict) else None
            if not isinstance(external, dict):
                raise AdaptiveError("integration requires an external attestation payload")
            exit_code, output_digest = external.get("exit_code"), external.get("output_sha256")
            if type(exit_code) is not int or not _SHA256.fullmatch(str(output_digest)):
                raise AdaptiveError("integration attestation lacks a valid exit status or output digest")
            payload = {"schema_version": 1, "sequence": _attestation_sequence(attestation),
                       "feature": feature, "ac": ac, "repo": repo,
                       "command_sha256": _seal(command), "environment": labels,
                       "scope_sha256": frozen["scope_sha256"], "workspace_sha256": frozen["workspace_sha256"],
                       **binding, "exit_code": exit_code, "output_sha256": output_digest}
            _verify_attestation(attestation, payload, "HELIXHARNESS_CHECK_PUBLIC_KEY")
            trusted = True
    if run_local:
        try:
            completed = subprocess.run(command, cwd=str(cwd), capture_output=True, timeout=3600, shell=False)
        except (OSError, subprocess.SubprocessError) as exc:
            failure = type(exc).__name__
        else:
            exit_code = completed.returncode
            output_digest = hashlib.sha256(completed.stdout + completed.stderr).hexdigest()
    with ledger_lock(root, feature):
        after = review_input(root, feature, items)
        stable = all(after[key] == frozen[key] for key in ("scope_sha256", *binding))
        ledger = _read_ledger(root, feature)
        if trusted and (existing := _imported_attestation(ledger, "check", attestation)) is not None:
            return existing
        record = _put_record(ledger, "check", "K", {
            "ac": ac, "repo": repo, "command": _redact(command), "command_sha256": _seal(command),
            "environment": labels, "evidence": evidence, "exit_code": exit_code,
            "result": "passed" if exit_code == 0 else "failed" if exit_code is not None else "not-run",
            "snapshot_stable": stable, "scope_sha256": frozen["scope_sha256"], **binding,
            "plan_mismatch": mismatch, "failure": failure, "output_sha256": output_digest,
            "trusted_run": trusted, **({"attestation": attestation} if trusted else {}),
        })
        _write_ledger(root, feature, ledger)
    return record


def record_manual_check(
    root: Path,
    feature: str,
    *,
    ac: str,
    confirmed_by: str,
    summary: str,
    repositories: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Record a human-confirmed verification with its confirmation source.

    Manual evidence is explicit about who confirmed it and which snapshot it
    confirmed; it never borrows the authority of a machine result.
    """
    root = root.resolve()
    if not _AC_ID.fullmatch(ac):
        raise AdaptiveError(f"check acceptance id {ac or '<empty>'} is invalid")
    if not confirmed_by.strip():
        raise AdaptiveError("manual check requires a confirmation source")
    if not summary.strip():
        raise AdaptiveError("manual check requires a summary of what was confirmed")
    with ledger_lock(root, feature):
        spec_text = _active_evidence_spec(root, feature)
        if ac not in receipt_contract_refs(spec_text)[1]:
            raise AdaptiveError(f"check acceptance id {ac} is not in the root Spec")
        frozen = review_input(root, feature, repositories)
        binding = _evidence_binding(spec_text)
        if any(frozen[key] != value for key, value in binding.items()):
            raise AdaptiveError("contract changed while recording the check; retry")
        body = {"ac": ac, "confirmed_by": confirmed_by.strip(), "summary": summary.strip(),
                "result": "passed", "snapshot_stable": True, "scope_sha256": frozen["scope_sha256"],
                **binding, "plan_mismatch": "approved check requires machine evidence"
                if ac in approved_check_plan(spec_text) else None}
        ledger = _read_ledger(root, feature)
        record = _put_record(ledger, "manual_check", "K", body)
        _write_ledger(root, feature, ledger)
    return record


def record_review(
    root: Path,
    feature: str,
    *,
    mode: str,
    verdict: str,
    snapshots: list[dict[str, Any]],
    reviewer: str,
    reviewed_scope_sha256: str,
    source: str = "host",
    risk: str | None = None,
    attestation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Accept an independent signed review of the exact frozen version.

    A caller-supplied digest or source name is only a claim. The provisioned
    verifier authenticates the reviewer's assertion; it does not itself
    launch a separate host context or observe a human reviewing the inputs.
    """
    root = root.resolve()
    if mode not in REVIEW_MODES:
        raise AdaptiveError(f"review mode {mode} is invalid")
    if verdict not in REVIEW_VERDICTS:
        raise AdaptiveError("review verdict is invalid")
    if not reviewer.strip():
        raise AdaptiveError("review requires an independent reviewer identity")
    if source not in REVIEW_SOURCES:
        raise AdaptiveError(
            f"review source {source} is invalid; independent reviews come from "
            + ", ".join(REVIEW_SOURCES)
        )
    if not re.fullmatch(r"[0-9a-f]{64}", reviewed_scope_sha256):
        raise AdaptiveError("review must declare the consumed snapshot digest")
    lease = writer_lease_state(root, feature)
    if lease.get("status") == "held" and lease.get("owner") == reviewer.strip():
        raise AdaptiveError(
            "the implementer cannot act as the independent reviewer"
        )
    if risk is not None and risk not in FOCUSED_RISKS:
        raise AdaptiveError(f"focused review risk {risk} is not recognized")
    with ledger_lock(root, feature):
        frozen = review_input(root, feature)
        if reviewed_scope_sha256 != frozen["scope_sha256"] or snapshot_digest(snapshots) != reviewed_scope_sha256:
            raise AdaptiveError("the review was recorded against a different snapshot than the current one")
        ledger = _read_ledger(root, feature)
        implementers = {item.get("owner") for item in ledger["records"].values()
                        if isinstance(item, dict) and item.get("kind") == "apply_start"}
        if reviewer.strip() in implementers:
            raise AdaptiveError("the implementer cannot act as the independent reviewer")
        body = {"mode": mode, "verdict": verdict, "reviewer": reviewer.strip(), "source": source,
                **{key: frozen[key] for key in ("scope_sha256", "contract_sha256", "check_plan_sha256")}}
        if attestation is None:
            raise AdaptiveError("missing externally signed attestation")
        proof = _verify_review_attestation(attestation, {"schema_version": 1, "feature": feature, "risk": risk,
                                                         "sequence": _attestation_sequence(attestation),
                                                         "workspace_sha256": frozen["workspace_sha256"], **body})
        if proof is not None and (existing := _imported_attestation(ledger, "review", proof)) is not None:
            return existing
        record = _put_record(ledger, "review", "R", {**body, "attestation": proof,
                             **({"risk": risk} if risk is not None else {})})
        _write_ledger(root, feature, ledger)
    return record


def _redact(command: list[str]) -> list[str]:
    def clean(token: str) -> str:
        if re.search(r"(?i)(token|secret|password|api[_-]?key)=", token):
            key, _, _ = token.partition("=")
            return key + "=<redacted>"
        return token

    return [clean(token) for token in command]


def snapshot_digest(snapshots: list[dict[str, Any]]) -> str:
    """Digest over the ordered repo snapshot combination."""
    canonical = json.dumps(
        [
            {
                "repo": item["repo"],
                "base": item["base"],
                "digest": item["digest"],
                **({"head": item["head"]} if "head" in item else {}),
            }
            for item in snapshots
        ],
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return artifact_receipt(canonical)


def _repo_first_baseline(repo_root: Path, feature: str) -> str | None:
    """The first-baseline commit, only from a complete and consistent state."""
    state = _baseline_state(repo_root, feature)
    return str(state["apply_baseline_head"]) if state is not None else None


def collect_snapshots(
    root: Path, feature: str, repositories: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return (snapshots, repos_without_baseline) for the participating repos."""
    ledger = _read_ledger(root, feature)
    prior = {}
    try:
        prior = {item["repo"]: item for item in _validate_snapshots(_receipt_text(root, feature, "active"))}
    except WorkflowError:
        pass
    snapshots: list[dict[str, Any]] = []
    missing: list[str] = []
    for item in repositories:
        repo = str(item["repo"])
        repo_root = Path(str(item["path"]))
        state = _baseline_state(repo_root, feature)
        fact = _baseline_fact(ledger, repo, repo_root)
        if state is None or fact is None:
            missing.append(repo)
            continue
        if state != fact:
            raise AdaptiveError(f"repo {repo} baseline copy disagrees with the original fact")
        base = fact["apply_baseline_head"]
        head = current_head(repo_root)
        if head is None:
            raise AdaptiveError(f"repo {repo} has no usable Git HEAD")
        frozen = (_child_archive_record(repo_root, feature) or {}).get("snapshot")
        if frozen is None and repo in prior and "head" in prior[repo]:
            frozen = {key: prior[repo][key] for key in ("base", "head", "digest")}
        if isinstance(frozen, dict) and frozen.get("base") == base and _matches_snapshot(repo_root, feature, frozen):
            snapshots.append({"repo": repo, **frozen})
        else:
            snapshots.append({"repo": repo, "base": base, "head": head,
                              "digest": _snapshot_at_head(repo_root, feature, base, head)})
    return snapshots, missing


# ---------------------------------------------------------------------------
# Receipt validation
# ---------------------------------------------------------------------------


def _receipt_text(root: Path, feature: str, state: str) -> str:
    path = (
        root / "docs" / "specs" / state / feature_name(feature) / RECEIPT_FILENAME
    )
    if path.is_symlink() or not path.is_file():
        raise AdaptiveError("adaptive delivery receipt is missing or unsafe")
    return read_regular(path, RECEIPT_FILENAME)


def _table(text: str, table_name: str, required_header: set[str]) -> list[dict[str, str]]:
    try:
        _, rows = markdown_table_rows(
            text,
            label=RECEIPT_FILENAME,
            table_name=table_name,
            required_header=required_header,
        )
    except WorkflowError as exc:
        raise AdaptiveError(str(exc)) from exc
    return rows


def _section(receipt_text: str, heading: str, *boundaries: str) -> str:
    if heading not in receipt_text:
        return ""
    section = receipt_text.split(heading, 1)[1]
    for boundary in boundaries:
        if boundary in section:
            section = section.split(boundary, 1)[0]
    return section


def _receipt_frontmatter(receipt_text: str, *, historical: bool = False) -> dict[str, str]:
    values, _, _ = frontmatter(receipt_text, RECEIPT_FILENAME)
    if values.get("execution_scope") != "workspace":
        raise AdaptiveError("delivery receipt execution_scope is invalid")
    if values.get("workspace_mode") != "adaptive":
        raise AdaptiveError("delivery receipt workspace_mode is invalid")
    version = values.get("receipt_version")
    if not re.fullmatch(r"[1-9][0-9]*", version or ""):
        raise AdaptiveError("delivery receipt receipt_version is invalid")
    if int(version) != ADAPTIVE_RECEIPT_VERSION and not (historical and int(version) == _LEGACY_RECEIPT_VERSION):
        raise AdaptiveError(
            f"delivery receipt version {version} is unsupported; "
            f"expected {ADAPTIVE_RECEIPT_VERSION}"
        )
    if not artifact_body(receipt_text, RECEIPT_FILENAME).strip():
        raise AdaptiveError("delivery receipt body is empty")
    return values


def _validate_repositories(
    receipt_text: str, repositories_spec: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The receipt repo table must match the root Spec matrix row by row."""
    rows = _table(receipt_text, "repository", {"repo", "mode", "path", "contract refs"})
    by_repo = {item["repo"]: item for item in rows}
    result: list[dict[str, Any]] = []
    for expected in repositories_spec:
        repo = str(expected["repo"])
        row = by_repo.pop(repo, None)
        if row is None:
            raise AdaptiveError(
                f"delivery receipt is missing participating repo {repo}"
            )
        if row["mode"] != str(expected["mode"]):
            raise AdaptiveError(
                f"delivery receipt repo {repo} mode does not match the root Spec"
            )
        if row["path"] != str(expected["path"]):
            raise AdaptiveError(
                f"delivery receipt repo {repo} path does not match the registry"
            )
        refs = _parse_list(
            row["contract refs"], pattern=_CONTRACT_ID, label=f"repo {repo} contract refs"
        )
        if refs != list(expected["contract_refs"]):
            raise AdaptiveError(
                f"delivery receipt repo {repo} contract refs do not match the root Spec"
            )
        result.append(
            {"repo": repo, "mode": str(expected["mode"]),
             "path": str(expected["path"]), "contract_refs": refs}
        )
    if by_repo:
        raise AdaptiveError(
            "delivery receipt lists repos outside the root Spec: "
            + ", ".join(sorted(by_repo))
        )
    return result


def _validate_snapshots(receipt_text: str) -> list[dict[str, Any]]:
    rows = _table(
        receipt_text,
        "repo snapshot",
        {"repo", "first baseline", "snapshot sha256"},
    )
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for row in rows:
        repo = row["repo"]
        if repo in seen:
            raise AdaptiveError(f"delivery receipt snapshot repo {repo} is duplicated")
        seen.add(repo)
        if not _OID.fullmatch(row["first baseline"]):
            raise AdaptiveError(
                f"delivery receipt repo {repo} snapshot has no first baseline commit"
            )
        if "sealed head" in row and not _OID.fullmatch(row["sealed head"]):
            raise AdaptiveError(f"delivery receipt repo {repo} sealed HEAD is invalid")
        if not _SHA256.fullmatch(row["snapshot sha256"]):
            raise AdaptiveError(
                f"delivery receipt repo {repo} snapshot sha256 is invalid"
            )
        result.append(
            {
                "repo": repo,
                "base": row["first baseline"],
                "digest": row["snapshot sha256"],
                **({"head": row["sealed head"]} if "sealed head" in row else {}),
            }
        )
    return result


def _validate_checks(
    receipt_text: str, acceptances: set[str], ledger: dict[str, Any], *,
    scope: str, spec_text: str, historical: bool,
) -> list[dict[str, Any]]:
    """Every AC needs a ledger-sealed check whose result actually passed."""
    rows = _table(
        receipt_text,
        "verification",
        {"ac", "evidence", "record"},
    )
    covered: dict[tuple[str, str | None], dict[str, Any]] = {}
    plan = {} if historical else approved_check_plan(spec_text)
    binding = {} if historical else _evidence_binding(spec_text)
    result = []
    for row in rows:
        ac = row["ac"]
        if not _AC_ID.fullmatch(ac):
            raise AdaptiveError(
                f"delivery receipt check has invalid acceptance id {ac or '<empty>'}"
            )
        if ac not in acceptances:
            raise AdaptiveError(
                f"delivery receipt check {ac} is not confirmed in the root spec"
            )
        if row["evidence"] not in EVIDENCE_KINDS:
            raise AdaptiveError(
                f"delivery receipt check {ac} has invalid evidence kind"
            )
        identifier = row["record"]
        if not _CHECK_ID.fullmatch(identifier):
            raise AdaptiveError(
                f"delivery receipt check {ac} must reference a K-NN ledger record"
            )
        record = _record(ledger, identifier, "check" if row["evidence"] == "machine" else "manual_check")
        if record.get("ac") != ac:
            raise AdaptiveError(
                f"ledger record {identifier} does not prove {ac}"
            )
        if record.get("result") != "passed":
            raise AdaptiveError(
                f"required check {ac} has a non-passing recorded result "
                f"({record.get('result')}); revalidation is required"
            )
        legacy = historical and "contract_sha256" not in record
        repo = record.get("repo") if ac in plan and not legacy else None
        if row.get("check repo", repo or "—") != (repo or "—"):
            raise AdaptiveError(f"delivery receipt check {ac} repo disagrees with its ledger record")
        key = (ac, repo)
        if key in covered:
            raise AdaptiveError(f"delivery receipt check {ac} is duplicated")
        if not legacy:
            issue = _check_issue(record, scope=scope, binding=binding, plan=plan.get(ac))
            if issue:
                raise AdaptiveError(f"delivery receipt check {ac}: {issue}")
        covered[key] = record
        result.append({"ac": ac, "repo": repo, "evidence": row["evidence"], "record": identifier,
                       **{name: record.get(name) for name in ("command", "exit_code", "confirmed_by")}})
    expected = {(ac, repo) for ac in acceptances for repo in plan.get(ac, {}).get("repos", [None])}
    if historical:
        expected = {(ac, repo) for ac, repo in expected if not ((ac, None) in covered and
                    "contract_sha256" not in covered[ac, None])}
        expected |= {key for key, value in covered.items() if "contract_sha256" not in value}
    if set(covered) != expected:
        raise AdaptiveError("delivery receipt verification rows do not cover exactly the approved checks")
    return result


def _validate_review(
    receipt_text: str, snapshot_digest_value: str, ledger: dict[str, Any],
    required_risks: set[str], *, spec_text: str, historical: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows = _table(
        receipt_text, "review", {"mode", "verdict", "record", "scope sha256"}
    )
    if len(rows) != 1:
        raise AdaptiveError("delivery receipt review table must have exactly one row")
    row = rows[0]
    if row["mode"] not in REVIEW_MODES:
        raise AdaptiveError(f"delivery receipt review mode {row['mode']} is invalid")
    if not _REVIEW_ID.fullmatch(row["record"]):
        raise AdaptiveError("delivery receipt review must reference an R-NN ledger record")
    review = _record(ledger, row["record"], "review")
    if review.get("mode") != row["mode"] or review.get("verdict") != row["verdict"]:
        raise AdaptiveError(
            "delivery receipt review disagrees with its sealed ledger record"
        )
    if "risk" in review:
        raise AdaptiveError(
            f"ledger record {row['record']} is a focused review, not the primary review"
        )
    binding = {} if historical else _evidence_binding(spec_text)
    legacy = historical and "contract_sha256" not in review
    if review.get("source") not in REVIEW_SOURCES or (not legacy and not review.get("attestation")):
        raise AdaptiveError("independent review has no verifiable source")
    if not legacy and (issue := _evidence_record_issue(review, scope=snapshot_digest_value, binding=binding)):
        raise AdaptiveError(f"independent review: {issue}")
    if review.get("scope_sha256") != snapshot_digest_value or row["scope sha256"] != snapshot_digest_value:
        raise AdaptiveError(
            "delivery receipt review does not cover the current repo snapshots"
        )

    focused: list[dict[str, Any]] = []
    section = _section(
        receipt_text, RECEIPT_REREVIEW_HEADING,
        RECEIPT_RESOURCES_HEADING, RECEIPT_REVISION_HEADING,
    )
    seen_risks: set[str] = set()
    if section.strip():
        for frow in _table(
            section, "focused re-review",
            {"risk", "verdict", "record", "scope sha256"},
        ):
            risk = frow["risk"]
            if risk not in FOCUSED_RISKS:
                raise AdaptiveError(f"focused re-review risk {risk} is not recognized")
            if risk in seen_risks:
                raise AdaptiveError(f"focused re-review {risk} is duplicated")
            seen_risks.add(risk)
            if not _REVIEW_ID.fullmatch(frow["record"]):
                raise AdaptiveError(
                    f"focused re-review {risk} must reference an R-NN ledger record"
                )
            record = _record(ledger, frow["record"], "review")
            if record.get("risk") != risk or record.get("verdict") != frow["verdict"]:
                raise AdaptiveError(
                    f"focused re-review {risk} disagrees with its ledger record"
                )
            if record.get("scope_sha256") != snapshot_digest_value or frow["scope sha256"] != snapshot_digest_value:
                raise AdaptiveError(
                    f"focused re-review {risk} does not cover the current repo snapshots"
                )
            legacy = historical and "contract_sha256" not in record
            if record.get("source") not in REVIEW_SOURCES or (not legacy and not record.get("attestation")):
                raise AdaptiveError(f"focused re-review {risk} has no verifiable source")
            if not legacy and (issue := _evidence_record_issue(record, scope=snapshot_digest_value, binding=binding)):
                raise AdaptiveError(f"focused re-review {risk}: {issue}")
            focused.append(record)
    missing_risks = sorted(required_risks - seen_risks)
    if missing_risks:
        raise AdaptiveError(
            "required focused re-reviews are missing: " + ", ".join(missing_risks)
        )
    return review, focused


def validate_declared_resources(
    receipt_text: str, repositories: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """Validate the optional Repo Resources table and its exclusivity."""
    section = _section(
        receipt_text, RECEIPT_RESOURCES_HEADING, RECEIPT_REVISION_HEADING
    )
    if not section.strip():
        return []
    rows = _table(section, "repo resource", {"repo", "kind", "resource"})
    known = {str(item["repo"]) for item in repositories}
    claimed: dict[str, str] = {}
    result: list[dict[str, str]] = []
    for row in rows:
        repo = row["repo"]
        if repo not in known:
            raise AdaptiveError(
                f"delivery receipt resource repo {repo or '<empty>'} is unknown"
            )
        if row["kind"] not in RESOURCE_KINDS:
            raise AdaptiveError(
                f"delivery receipt repo {repo} has invalid resource kind {row['kind']}"
            )
        resource = row["resource"]
        if not resource.strip() or resource in {"-", "—"}:
            raise AdaptiveError(f"delivery receipt repo {repo} has an empty resource")
        key = f"{row['kind']}:{resource}"
        owner = claimed.get(key)
        if owner is not None and owner != repo:
            raise AdaptiveError(
                f"exclusive resource {resource} is claimed by both {owner} and "
                f"{repo}; serialize or split the scope"
            )
        claimed[key] = repo
        result.append({"repo": repo, "kind": row["kind"], "resource": resource})
    return result


def _split_revisions(receipt_text: str) -> tuple[str, str]:
    index = receipt_text.find(RECEIPT_REVISION_HEADING)
    if index == -1:
        return receipt_text, ""
    return receipt_text[:index], receipt_text[index:]


def _parse_revisions(section: str) -> list[dict[str, str]]:
    if not section.strip():
        return []
    rows = _table(
        section,
        "receipt revision",
        {"revision", "reason", "affected", "prior receipt sha256"},
    )
    expected = 1
    parsed: list[dict[str, str]] = []
    for row in rows:
        revision = row["revision"]
        if not _REVISION_ID.fullmatch(revision) or int(revision.split("-")[1]) != expected:
            raise AdaptiveError("delivery receipt revisions are not contiguous")
        expected += 1
        if not row["reason"].strip():
            raise AdaptiveError(f"delivery receipt revision {revision} has an empty reason")
        if not _SHA256.fullmatch(row["prior receipt sha256"]):
            raise AdaptiveError(
                f"delivery receipt revision {revision} has invalid prior receipt sha256"
            )
        parsed.append(
            {
                "revision": revision,
                "reason": row["reason"],
                "affected": _parse_list(
                    row["affected"], pattern=_ID_LIST,
                    label=f"receipt revision {revision} affected",
                ),
                "prior_receipt_sha256": row["prior receipt sha256"],
            }
        )
    return parsed


def receipt_revisions(receipt_text: str) -> list[dict[str, str]]:
    _, section = _split_revisions(receipt_text)
    return _parse_revisions(section)


def validate_adaptive_receipt(
    root: Path,
    feature: str,
    *,
    state: str = "active",
    registry: dict[str, Path],
    spec_text: str,
    repositories_spec: list[dict[str, Any]],
) -> dict[str, Any]:
    """Validate the receipt against the root Spec and the sealed ledger.

    Structural problems (malformed receipt, unknown version, repo mismatch)
    raise. Evidence problems (stale snapshot, REJECT verdict, missing
    required focus) are returned as ``ready=False`` with reasons so that
    every entry point reports the same next step.
    """
    receipt_text = _receipt_text(root, feature, state)
    spec = spec_contract(spec_text)
    if spec.get("execution_scope") != "workspace":
        raise AdaptiveError("workspace spec.md execution_scope is invalid")
    require_adaptive(spec)
    values = _receipt_frontmatter(receipt_text, historical=state == "completed")
    receipt_version = int(values["receipt_version"])
    if values.get("feature") != feature:
        raise AdaptiveError("delivery receipt feature does not match")
    contracts, acceptances = receipt_contract_refs(spec_text)
    repositories = _validate_repositories(receipt_text, repositories_spec)
    unknown = sorted(
        {ref for item in repositories for ref in item["contract_refs"]} - contracts
    )
    if unknown:
        raise AdaptiveError(
            "delivery receipt references unconfirmed contracts: " + ", ".join(unknown)
        )
    ledger = _read_ledger(root, feature)
    recorded = _validate_snapshots(receipt_text)
    snapshot_value = snapshot_digest(recorded)
    current_contract = contract_binding_digest(spec_text)
    archived_legacy = receipt_version == _LEGACY_RECEIPT_VERSION
    if archived_legacy and any("head" in item for item in recorded):
        raise AdaptiveError("legacy archive contains an unexpected snapshot format")
    if not archived_legacy and any("head" not in item for item in recorded):
        raise AdaptiveError("delivery receipt is missing sealed repository HEADs")
    if archived_legacy:
        if values.get("contract_sha256") != _legacy_contract_binding_digest(spec_text):
            raise AdaptiveError("legacy archived receipt does not match its frozen contract")
    elif values.get("contract_sha256") != current_contract or values.get("check_plan_sha256") != check_plan_digest(spec_text):
        raise AdaptiveError("confirmed contract content changed or approved check plan changed; revalidate the receipt")
    if [item["repo"] for item in recorded] != [item["repo"] for item in repositories]:
        raise AdaptiveError("delivery receipt snapshot scope does not match the participating repositories")
    checks = _validate_checks(receipt_text, acceptances, ledger, scope=snapshot_value,
                              spec_text=spec_text, historical=archived_legacy)
    required_risks = required_focus_risks(spec_text)
    review, focused = _validate_review(
        receipt_text, snapshot_value, ledger, required_risks, spec_text=spec_text, historical=archived_legacy,
    )
    resources = validate_declared_resources(receipt_text, repositories)
    blocked = [item["verdict"] for item in focused if item["verdict"] == "REJECT"]
    reasons: list[str] = []
    if review["verdict"] != "APPROVE":
        reasons.append("primary review is not APPROVE")
    if blocked:
        reasons.append("focused re-review returned REJECT")
    # Contract binding (reassessment P1-3): the evidence was sealed against
    # a specific version of the confirmed clauses and global constraints.
    # A later change to that content invalidates it even with no code drift.
    if not archived_legacy:
        history = [item for item in ledger.get("receipt_revisions", []) if item.get("status") == "committed"]
        stored_revisions = [{key: item[key] for key in ("revision", "reason", "affected", "prior_receipt_sha256")}
                            for item in history]
        if receipt_revisions(receipt_text) != stored_revisions:
            raise AdaptiveError("delivery receipt revision history disagrees with the ledger")
    return {
        "feature": feature,
        "mode": "adaptive",
        "receipt_version": receipt_version,
        "receipt_sha256": artifact_receipt(receipt_text),
        "evidence_ready": not reasons,
        "reasons": reasons,
        "contract_sha256": current_contract,
        "repo_snapshots": recorded,
        "snapshot_digest_sha256": snapshot_value,
        "repositories": repositories,
        "verification_checks": checks,
        "review": {key: review.get(key) for key in ("id", "mode", "verdict", "reviewer", "scope_sha256")},
        "focused_rereviews": [
            {key: item.get(key) for key in ("id", "risk", "verdict", "reviewer", "scope_sha256")}
            for item in focused
        ],
        "declared_resources": resources,
    }


def approved_check_plan(spec_text: str) -> dict[str, dict[str, Any]]:
    """Per-AC approved verification items declared in the root Spec.

    Reassessment P1-2: exit status alone cannot tell the agreed integration
    run from a stub that replaced it. The acceptance table may declare an
    ``Approved Check`` cell binding the AC to the repos that must take
    part, the environment labels it needs, and the command prefix it must
    run::

        | AC-01 | ... | api, web | ... | repos=api,web; env=integration; cmd=e2e-runner |

    A check recorded for a planned AC must match all three or it is not
    accepted as evidence for that AC.
    """
    plan: dict[str, dict[str, Any]] = {}
    indexes, rows = _acceptance_table(spec_text)
    _, repo_rows = _spec_table(spec_text)
    known = {row["repo"] for row in repo_rows}
    column = next(
        (name for name in indexes if name.casefold() in {"approved check", "批准的验证"}),
        None,
    )
    if column is None:
        return plan
    for row in rows:
        ac = row["ac"].strip()
        raw = row[column].strip()
        if raw in EMPTY_LIST_VALUES:
            continue
        entry: dict[str, Any] = {}
        for part in re.split(r"[;；]", raw):
            key, sep, value = part.partition("=")
            key = key.strip().casefold()
            value = value.strip()
            target = {"repos": "repos", "env": "environment", "cmd": "command_prefix"}.get(key)
            if not sep or target is None or target in entry or not value:
                raise AdaptiveError(f"{ac} approved check has an invalid or duplicate field")
            try:
                entry[target] = (shlex.split(value) if key == "cmd" else
                                 sorted(_parse_list(value, pattern=_REPO_LABEL if key == "repos" else _LABEL,
                                                    label=f"{ac} approved check {key}")))
            except ValueError as exc:
                raise AdaptiveError(f"{ac} approved check command is invalid") from exc
        if not entry.get("command_prefix") or not entry.get("repos"):
            raise AdaptiveError(f"{ac} approved check requires non-empty repos and cmd")
        if set(entry["repos"]) - known:
            raise AdaptiveError(f"{ac} approved check references a repo outside the root Spec")
        raw_repos = row.get("involved repos", row.get("涉及 repo", ""))
        if raw_repos not in EMPTY_LIST_VALUES and set(entry["repos"]) != set(
            _parse_list(raw_repos, pattern=_REPO_LABEL, label=f"{ac} involved repos")
        ):
            raise AdaptiveError(f"{ac} approved check must cover every involved repo")
        plan[ac] = entry
    return plan


def check_plan_digest(spec_text: str) -> str:
    return _seal(approved_check_plan(spec_text))


def _requires_external_check(plan: dict[str, Any] | None) -> bool:
    return bool(plan and (plan.get("environment") or len(plan["repos"]) > 1))


def check_matches_plan(
    plan: dict[str, Any] | None, *, repo: str, environment: list[str],
    command: list[str],
) -> str | None:
    """Return why a check does not satisfy its approved plan, or None."""
    if not plan:
        return None
    repos = plan.get("repos", [])
    if repos and repo not in repos:
        return f"check ran in repo {repo}, approved repos are {', '.join(repos)}"
    needed = plan.get("environment", [])
    missing = [label for label in needed if label not in environment]
    if missing:
        return "check lacks the approved environment: " + ", ".join(missing)
    prefix = plan.get("command_prefix", [])
    if prefix and command[: len(prefix)] != prefix:
        return "check command does not start with the approved command"
    return None


def contract_binding_digest(spec_text: str) -> str:
    """Digest all confirmed root metadata and business text except lifecycle status."""
    meta, _, _ = frontmatter(spec_text, "workspace spec.md")
    # All confirmed business text is conservatively versioned together. A
    # lifecycle status transition must not change the binding.
    return _seal({"metadata": {key: value for key, value in meta.items() if key != "status"},
                  "body": artifact_body(spec_text, "workspace spec.md").strip()})


def _legacy_contract_binding_digest(spec_text: str) -> str:
    # v2 archived documents remain readable with the original digest algorithm.
    _, rows = _acceptance_table(spec_text)
    legacy_acceptances = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    _, repo_rows = _spec_table(spec_text)
    owners: dict[str, set[str]] = {}
    for row in repo_rows:
        for ref in _parse_list(row["contract refs"], pattern=_CONTRACT_ID, label="contract refs"):
            owners.setdefault(ref, set()).add(row["repo"])
    clauses = {ref: {"repos": sorted(repos), "text": _clause_text(spec_text, ref),
                     "acceptances": legacy_acceptances} for ref, repos in owners.items()}
    parts = [json.dumps(clauses, ensure_ascii=False, sort_keys=True)]
    for heading in ("状态、数据归属与一致性", "兼容、发布与回滚", "稳定性、安全与可观测性", "已确认决策与非目标"):
        match = re.search(rf"(?ms)^##[ \t]+{re.escape(heading)}[ \t]*\n(.*?)(?=^##[ \t]+|\Z)", spec_text)
        if match:
            parts.append(f"## {heading}\\n{match.group(1).strip()}\\n")
    return artifact_receipt("\\n".join(parts))


def required_focus_risks(spec_text: str) -> set[str]:
    """Risks the root Spec declares as requiring a focused re-review.

    Reassessment P1-2: an unrecognized declaration is an error, never
    silently ignored, so a typo cannot quietly drop a required gate.

    Recognized spellings (case-insensitive, Markdown emphasis ignored):

    - ``Focused-review: migration rollback, permission propagation``
    - ``专项评审：core state machine``
    """
    declared: set[str] = set()
    flattened = re.sub(r"[*_`]", "", spec_text)
    unknown: list[str] = []
    for pattern in (
        r"(?i)focused[- ]review\s*[:：]\s*([^\n]+)",
        r"专项(?:评审|加审|复审)?\s*[:：]\s*([^\n]+)",
    ):
        for match in re.finditer(pattern, flattened):
            for token in re.split(r"[,，、;；|]", match.group(1)):
                token = token.strip().lower().rstrip("。.")
                if not token:
                    continue
                if token in FOCUSED_RISKS:
                    declared.add(token)
                else:
                    unknown.append(token)
    if unknown:
        raise AdaptiveError(
            "focused re-review declaration is not recognized: "
            + ", ".join(sorted(set(unknown)))
            + "; recognized risks: "
            + ", ".join(FOCUSED_RISKS)
        )
    return declared


# ---------------------------------------------------------------------------
# Thin receipts
# ---------------------------------------------------------------------------


def thin_receipt_text(feature: str, repo: str, receipt_sha256: str) -> str:
    return (
        "---\n"
        f"feature: {feature}\n"
        "execution_scope: workspace\n"
        "workspace_mode: adaptive\n"
        f"workspace_repo: {repo}\n"
        f"root_receipt_sha256: {receipt_sha256}\n"
        "---\n"
        f"# {repo} thin delivery receipt\n\n"
        "References the shared Workspace root delivery receipt; per-repo results\n"
        "and cross-repo review live there.\n"
    )


def validate_thin_receipt(
    path: Path, feature: str, repo: str, receipt_sha256: str
) -> None:
    """A thin receipt must bind the repo identity to the current root receipt."""
    if path.is_symlink() or not path.is_file():
        raise AdaptiveError(f"repo {repo} thin delivery receipt is missing")
    values, _, _ = frontmatter(read_regular(path, RECEIPT_FILENAME), RECEIPT_FILENAME)
    if values.get("feature") != feature:
        raise AdaptiveError(f"repo {repo} thin receipt feature is invalid")
    if values.get("execution_scope") != "workspace":
        raise AdaptiveError(f"repo {repo} thin receipt execution_scope is invalid")
    if values.get("workspace_mode") != "adaptive":
        raise AdaptiveError(f"repo {repo} thin receipt mode is invalid")
    if values.get("workspace_repo") != repo:
        raise AdaptiveError(f"repo {repo} thin receipt identity is invalid")
    if values.get("root_receipt_sha256") != receipt_sha256:
        raise AdaptiveError(
            f"repo {repo} thin receipt is not bound to the current root receipt"
        )


# ---------------------------------------------------------------------------
# Amendment (assessment P1-3)
# ---------------------------------------------------------------------------


def parse_affected_refs(raw: str) -> list[str]:
    return _parse_list(raw, pattern=_ID_LIST, label="amendment affected refs")


def amend_adaptive_receipt(
    root: Path,
    feature: str,
    *,
    updated_receipt: str,
    expected_prior_sha256: str,
    reason: str,
    affected: list[str],
    contracts: set[str],
    acceptances: set[str],
) -> dict[str, Any]:
    """Apply a confirmed clause amendment with a recoverable two-phase write.

    Reassessment P1-3: the receipt and its revision history must be
    recoverable from a single committed record. The ledger is committed
    first carrying the full amended receipt text and the new revision row
    (status ``prepared``); only then is the receipt file replaced and the
    record marked ``committed``. A crash between the two writes is repaired
    on the next call by replaying the prepared text, so history is never
    lost and never duplicated. The whole sequence runs under the ledger
    lock with a compare-and-swap on the prior receipt digest.
    """
    root = root.resolve()
    if not reason.strip() or "\n" in reason or "\r" in reason or "|" in reason:
        raise AdaptiveError("delivery receipt amendment requires a non-empty single-line reason without table delimiters")
    if not affected:
        raise AdaptiveError(
            "delivery receipt amendment must declare its affected scope"
        )
    unknown = sorted(set(affected) - contracts - acceptances)
    if unknown:
        raise AdaptiveError(
            "amendment affects clauses that are not confirmed in the root Spec: "
            + ", ".join(unknown)
        )
    receipt_path = root / "docs" / "specs" / "active" / feature_name(feature) / RECEIPT_FILENAME
    body, _ = _split_revisions(updated_receipt)
    body_digest = artifact_receipt(body.rstrip())
    with ledger_lock(root, feature):
        active_spec = _active_evidence_spec(root, feature)
        current_contracts, current_acceptances = receipt_contract_refs(active_spec)
        if set(affected) - current_contracts - current_acceptances:
            raise AdaptiveError("amendment affected refs are no longer present in the current root Spec")
        ledger = _read_ledger(root, feature)
        history = ledger.setdefault("receipt_revisions", [])
        # Repair any interrupted amendment before accepting a new one.
        recovered = _recover_prepared_revision(root, feature, ledger, receipt_path, history)
        if recovered is not None and (
            recovered.get("prior_receipt_sha256") == expected_prior_sha256
            and recovered.get("reason") == reason.strip()
            and recovered.get("affected") == sorted(set(affected))
            and recovered.get("body_sha256", body_digest) == body_digest
        ):
            # Idempotent retry of the amendment whose publish was repaired
            # just now: it already landed, so do not create a second revision.
            return {
                "feature": feature_name(feature),
                "revision": recovered["revision"],
                "affected": sorted(set(affected)),
                "prior_receipt_sha256": expected_prior_sha256,
                "new_receipt_sha256": recovered["receipt_sha256"],
                "recovered": True,
            }
        if receipt_path.is_symlink() or not receipt_path.is_file():
            raise AdaptiveError("adaptive delivery receipt is missing or unsafe")
        current_text = read_regular(receipt_path, RECEIPT_FILENAME)
        if artifact_receipt(current_text) != expected_prior_sha256:
            raise AdaptiveError(
                "delivery receipt changed since the amendment was prepared; "
                "re-read the current receipt and re-apply the amendment"
            )
        ledger.pop("root_archive", None)
        affected_sorted = sorted(set(affected))
        entry = {
            "revision": f"RV-{len(history) + 1:02d}",
            "reason": reason.strip(),
            "affected": affected_sorted,
            "prior_receipt_sha256": expected_prior_sha256,
            "body_sha256": body_digest,
            "status": "prepared",
        }
        amended = _render_receipt_with_history(body, history + [entry])
        entry["receipt_text"] = amended
        entry["receipt_sha256"] = artifact_receipt(amended)
        history.append(entry)
        # Phase 1: commit the ledger with the prepared amendment.
        _write_ledger(root, feature, ledger)
        # Phase 2: publish the receipt, then mark the record committed.
        try:
            atomic_write_text(receipt_path, amended)
        except AtomicWriteError as exc:
            raise AdaptiveError(f"cannot write amended delivery receipt: {exc}") from exc
        entry["status"] = "committed"
        entry.pop("receipt_text", None)
        _write_ledger(root, feature, ledger)
        new_sha = str(entry["receipt_sha256"])
    return {
        "feature": feature_name(feature),
        "revision": entry["revision"],
        "affected": affected_sorted,
        "prior_receipt_sha256": expected_prior_sha256,
        "new_receipt_sha256": new_sha,
    }


def _render_receipt_with_history(body: str, history: list[dict[str, Any]]) -> str:
    rows = "".join(
        f"| {item['revision']} | {item['reason']} | "
        f"{', '.join(item['affected'])} | {item['prior_receipt_sha256']} |\n"
        for item in history
    )
    table = (
        f"{RECEIPT_REVISION_HEADING}\n\n"
        "| Revision | Reason | Affected | Prior Receipt SHA256 |\n"
        "|---|---|---|---|\n" + rows
    )
    return body.rstrip() + "\n\n" + table


def _recover_prepared_revision(
    root: Path,
    feature: str,
    ledger: dict[str, Any],
    receipt_path: Path,
    history: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Replay an amendment whose ledger commit landed but whose file did not.

    Runs inside the ledger lock. Idempotent: once the receipt carries the
    prepared text the record is marked committed and the text is dropped.
    Returns the last repaired entry so the caller can recognise an
    idempotent retry of the same amendment.
    """
    repaired: dict[str, Any] | None = None
    for entry in history:
        if entry.get("status") != "prepared":
            continue
        text = entry.get("receipt_text")
        if not isinstance(text, str) or artifact_receipt(text) != entry.get("receipt_sha256"):
            raise AdaptiveError("prepared receipt revision has no verifiable replay content")
        current = artifact_receipt(read_regular(receipt_path, RECEIPT_FILENAME)) if os.path.lexists(receipt_path) else None
        if current not in {None, entry.get("prior_receipt_sha256"), entry.get("receipt_sha256")}:
            raise AdaptiveError("prepared revision conflicts with the current receipt; resolve before retrying")
        if current != entry.get("receipt_sha256"):
            try:
                atomic_write_text(receipt_path, text)
            except AtomicWriteError as exc:
                raise AdaptiveError("cannot replay prepared receipt revision; retry after restoring the destination") from exc
        entry["status"] = "committed"
        entry.pop("receipt_text", None)
        repaired = entry
    if repaired is not None:
        _write_ledger(root, feature, ledger)
    return repaired


def child_delivery_state(
    repo_root: Path, feature: str, receipt_sha256: str, *, repo: str | None = None,
    historical: bool = False, expected_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify one child repo without inferring completion from a directory.

    Distinguishes three facts the assessment separates: artifacts moved,
    the delivery choice answered, and identity/thin-receipt validity.

    Reassessment P1-4: an already-moved child is validated against the
    frozen receipt it was archived under (recorded at move time), not
    against the current root receipt. Later revalidation of sibling scope
    re-seals the root receipt and must not invalidate this child's history.
    The child reports whether its own content still matches that frozen
    snapshot so the caller can decide whether reuse is safe.
    """
    feature = feature_name(feature)
    active = repo_root / "docs" / "specs" / "active" / feature
    completed = repo_root / "docs" / "specs" / "completed" / feature
    active_exists = os.path.lexists(active)
    completed_exists = os.path.lexists(completed)
    if active_exists and completed_exists:
        return {"state": "invalid", "reason": "feature exists in both active and completed"}
    if active_exists:
        if active.is_symlink() or not active.is_dir():
            return {"state": "invalid", "reason": "active feature location is unsafe"}
        spec_path = active / "spec.md"
        if spec_path.is_symlink() or not spec_path.is_file():
            return {"state": "invalid", "reason": "active spec.md is missing or unsafe"}
        try:
            spec = _checked_child_spec(spec_path, feature, repo)
            if receipt_sha256:
                validate_thin_receipt(active / RECEIPT_FILENAME, feature, str(spec["workspace_repo"]), receipt_sha256)
        except WorkflowError as exc:
            return {"state": "invalid", "reason": str(exc)}
        return {
            "state": "active",
            "repo": spec.get("workspace_repo"),
            "archive_recorded": _child_archive_recorded(repo_root, feature),
        }
    if completed_exists:
        if completed.is_symlink() or not completed.is_dir():
            return {"state": "invalid", "reason": "completed feature location is unsafe"}
        spec_path = completed / "spec.md"
        if spec_path.is_symlink() or not spec_path.is_file():
            return {"state": "invalid", "reason": "completed spec.md is missing or unsafe"}
        archive = _child_archive_record(repo_root, feature)
        if archive is None:
            result = {"state": "invalid", "reason": "artifacts were moved but the archive was never recorded"}
            if (not historical and expected_snapshot and receipt_sha256 and repo
                    and not os.path.lexists(_child_state_dir(repo_root, feature) / "archive.json")):
                try:
                    spec = _checked_child_spec(spec_path, feature, repo)
                    validate_thin_receipt(completed / RECEIPT_FILENAME, feature, repo, receipt_sha256)
                    if spec["status"] == "completed" and _matches_snapshot(repo_root, feature, expected_snapshot):
                        result["archive_recoverable"] = True
                except WorkflowError:
                    pass
            return result
        try:
            spec = _checked_child_spec(spec_path, feature, repo)
            if spec.get("status") != "completed":
                return {"state": "invalid",
                        "reason": "archived child spec.md is not status: completed"}
            # Bind to the frozen receipt this child was archived under.
            validate_thin_receipt(
                completed / RECEIPT_FILENAME, feature,
                str(spec.get("workspace_repo", "")), str(archive["root_receipt_sha256"]),
            )
        except WorkflowError as exc:
            return {"state": "invalid", "reason": str(exc)}
        return {
            "state": "completed",
            "repo": spec.get("workspace_repo"),
            "archive_recorded": True,
            "frozen_receipt_sha256": str(archive["root_receipt_sha256"]),
            "frozen_snapshot": archive.get("snapshot_sha256"),
            "content_unchanged": None if historical else _child_content_matches(repo_root, feature, archive),
            "delivery_choice": _child_delivery_choice(repo_root, feature, archive["root_receipt_sha256"]),
        }
    return {"state": "missing", "reason": "feature is in neither active nor completed"}


def _checked_child_spec(path: Path, feature: str, repo: str | None) -> dict[str, str]:
    for parent in path.parents[:4]:
        if parent.is_symlink():
            raise AdaptiveError("child spec.md is under an unsafe symlink")
    spec = spec_contract(read_regular(path, "spec.md"))
    if (spec.get("feature") != feature or spec.get("execution_scope") not in {"adaptive_child", "single"}
            or (spec.get("workspace_mode") != "adaptive" and spec.get("execution_scope") != "single")
            or not spec.get("workspace_repo") or (repo is not None and spec.get("workspace_repo") != repo)):
        raise AdaptiveError("child spec.md has invalid Workspace identity")
    return spec


def _child_content_matches(repo_root: Path, feature: str, archive: dict[str, Any]) -> bool:
    try:
        snapshot = archive.get("snapshot")
        if isinstance(snapshot, dict):
            return _matches_snapshot(repo_root, feature, snapshot)
        base = _repo_first_baseline(repo_root, feature)
        return bool(base and repo_snapshot_digest(repo_root, feature, base) == archive.get("snapshot_sha256"))
    except WorkflowError:
        return False


def _child_state_dir(repo_root: Path, feature: str) -> Path:
    current = repo_root
    for part in (".helixharness", "workspace-archive", feature_name(feature)):
        current /= part
        if os.path.lexists(current) and (current.is_symlink() or not current.is_dir()):
            raise AdaptiveError("child archive state directory is unsafe")
    return current


def _child_archive_record(repo_root: Path, feature: str) -> dict[str, Any] | None:
    """The move is only complete once it was recorded, not when a dir exists."""
    path = _child_state_dir(repo_root, feature) / "archive.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("feature") != feature_name(feature)
        or value.get("status") != "moved"
        or value.get("repo") != str(repo_root.resolve())
        or not _SHA256.fullmatch(str(value.get("root_receipt_sha256", "")))
    ):
        return None
    if "snapshot" in value:
        snapshot = value["snapshot"]
        if not isinstance(snapshot, dict) or set(snapshot) != {"base", "head", "digest"}:
            return None
        if not (_OID.fullmatch(str(snapshot["base"])) and _OID.fullmatch(str(snapshot["head"]))
                and _SHA256.fullmatch(str(snapshot["digest"]))):
            return None
    return value


def _child_archive_recorded(repo_root: Path, feature: str) -> bool:
    return _child_archive_record(repo_root, feature) is not None


DELIVERY_CHOICES = {"delivered", "deferred", "cancelled"}


def _child_delivery_choice(repo_root: Path, feature: str, receipt: str) -> str:
    path = _child_state_dir(repo_root, feature) / "delivery.json"
    if path.is_symlink() or not path.is_file():
        return "pending"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "pending"
    if (not isinstance(value, dict) or value.get("feature") != feature_name(feature)
            or value.get("repo") != str(repo_root.resolve())
            or value.get("root_receipt_sha256", receipt) != receipt
            or value.get("status") != value.get("choice") or value.get("status") not in DELIVERY_CHOICES):
        return "pending"
    return value["status"]


def _archive_repositories(workspace_root: Path, feature: str, repo: str, repo_root: Path) -> tuple[str, list[dict[str, Any]]]:
    text = _active_evidence_spec(workspace_root, feature)
    if spec_contract(text)["status"] not in {"implemented", "completed"}:
        raise AdaptiveError("Workspace Spec is not ready for archive")
    repositories = _evidence_repos(workspace_root, text, None)
    if not any(item["repo"] == repo and Path(item["path"]).resolve() == repo_root.resolve() for item in repositories):
        raise AdaptiveError("child does not belong to this Workspace feature")
    return text, repositories


def _write_archive_state(path: Path, value: dict[str, Any]) -> None:
    try:
        atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", mode=0o600)
    except AtomicWriteError as exc:
        raise AdaptiveError("cannot record archive state") from exc


def record_child_archived(repo_root: Path, feature: str, *, receipt_sha256: str,
                          workspace_root: Path, repo: str) -> dict[str, Any]:
    """Register a move only against the snapshot proved by the current receipt."""
    from workspace import load_registry

    repo_root, workspace_root, feature = repo_root.resolve(), workspace_root.resolve(), feature_name(feature)
    with ledger_lock(workspace_root, feature):
        spec_text, repositories = _archive_repositories(workspace_root, feature, repo, repo_root)
        directory = _child_state_dir(repo_root, feature)
        prior = _child_archive_record(repo_root, feature)
        if prior is not None:
            if prior["root_receipt_sha256"] != receipt_sha256:
                raise AdaptiveError("child is already archived under a different receipt; history is immutable")
            return prior
        if os.path.lexists(directory / "archive.json"):
            raise AdaptiveError("child archive history is invalid; refusing to overwrite it")
        receipt = validate_adaptive_receipt(workspace_root, feature, registry=load_registry(workspace_root),
                                           spec_text=spec_text, repositories_spec=repositories)
        if not receipt["evidence_ready"] or receipt["receipt_sha256"] != receipt_sha256:
            raise AdaptiveError("child archive must use the valid current sealed root receipt")
        status = _current_receipt_evidence(workspace_root, feature, spec_text, _read_ledger(workspace_root, feature), receipt)
        if not status["ok"]:
            raise AdaptiveError("child archive evidence is stale: " + "; ".join(status["gaps"] + status["superseded"]))
        completed = repo_root / "docs" / "specs" / "completed" / feature
        active = repo_root / "docs" / "specs" / "active" / feature
        if os.path.lexists(active) or completed.is_symlink() or not completed.is_dir():
            raise AdaptiveError("cannot record archive before the child artifacts are moved")
        item = next(item for item in repositories if item["repo"] == repo)
        spec = _assert_child_binding(completed / "spec.md", feature, repo, spec_text, item["contract_refs"])
        if spec["status"] != "completed":
            raise AdaptiveError("child spec.md must say completed before recording archive")
        validate_thin_receipt(completed / RECEIPT_FILENAME, feature, repo, receipt_sha256)
        snapshot = next(item for item in receipt["repo_snapshots"] if item["repo"] == repo)
        if "head" not in snapshot or not _matches_snapshot(repo_root, feature, snapshot):
            raise AdaptiveError("child content differs from the sealed snapshot; refusing to freeze current drift")
        value = {"feature": feature, "repo": str(repo_root), "status": "moved",
                 "root_receipt_sha256": receipt_sha256, "snapshot_sha256": snapshot["digest"],
                 "snapshot": {key: snapshot[key] for key in ("base", "head", "digest")}}
        try:
            directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        except OSError as exc:
            raise AdaptiveError("cannot create child archive state") from exc
        _write_archive_state(directory / "archive.json", value)
        return value


def record_delivery_choice(repo_root: Path, feature: str, *, choice: str,
                           workspace_root: Path, repo: str) -> dict[str, Any]:
    """Record the user's terminal delivery choice without rewriting history."""
    if choice not in DELIVERY_CHOICES:
        raise AdaptiveError(f"delivery choice {choice} is invalid")
    repo_root, workspace_root, feature = repo_root.resolve(), workspace_root.resolve(), feature_name(feature)
    with ledger_lock(workspace_root, feature):
        _archive_repositories(workspace_root, feature, repo, repo_root)
        state = child_delivery_state(repo_root, feature, "", repo=repo)
        if state["state"] != "completed" or not state["content_unchanged"]:
            raise AdaptiveError("delivery choice can only be recorded after the child archive with unchanged content")
        previous = state["delivery_choice"]
        if previous != "pending" and previous != choice:
            raise AdaptiveError("child already has a terminal delivery choice; history is immutable")
        value = {"feature": feature, "repo": str(repo_root), "choice": choice, "status": choice,
                 "root_receipt_sha256": state["frozen_receipt_sha256"]}
        if previous == "pending":
            _write_archive_state(_child_state_dir(repo_root, feature) / "delivery.json", value)
        return value


def delivery_verdict(root: Path, feature: str, *, state: str = "active") -> dict[str, Any]:
    """The one read-only verdict every entry point consumes.

    Never raises for evidence problems and never writes state. ``phase``:

    - ``needs_apply``: no valid receipt yet, or root is not implemented.
    - ``needs_revalidation``: receipt exists but snapshots drifted, evidence
      was superseded by a newer failing result, or a required focus is missing.
    - ``archive_in_progress``: evidence is valid and some repos still need
      archiving; per-repo archiving may start or resume, the root may not move.
    - ``root_archivable``: all children archived with delivery choices
      answered; only the root move remains.
    - ``archived``: the root itself is archived and its frozen receipt holds.

    Until the root moves, every child must agree with the current receipt's
    frozen scope; completed children additionally retain their original
    archive binding. A root whose active Spec already says ``completed``
    is an interrupted move, not a reason to bypass the latest evidence.
    """
    root = root.resolve()
    from workspace import load_registry, validate_workspace_overview

    feature = feature_name(feature)
    spec_path = (
        root / "docs" / "specs" / state / feature / "spec.md"
    )
    spec_text = read_regular(spec_path, "workspace spec.md")
    spec = spec_contract(spec_text)
    require_adaptive(spec)
    root_status = str(spec.get("status"))
    if state == "completed":
        stage = "completed"
    elif root_status == "planning":
        stage = "propose"
    elif root_status in {"ready", "applying"}:
        stage = "apply"
    else:
        stage = "archive"
    overview = validate_workspace_overview(root, feature, stage, state=state)
    registry = load_registry(root)
    issues: list[str] = []
    receipt: dict[str, Any] | None = None
    receipt_sha256: str | None = None
    if root_status in {"implemented", "completed"} or state == "completed":
        try:
            receipt = validate_adaptive_receipt(
                root, feature, state=state, registry=registry, spec_text=spec_text,
                repositories_spec=overview["repositories"],
            )
            receipt_sha256 = str(receipt["receipt_sha256"])
        except WorkflowError as exc:
            issues.append(str(exc))

    children: dict[str, Any] = {}
    expected_snapshots = {} if receipt is None else {item["repo"]: item for item in receipt["repo_snapshots"]}
    for item in overview["repositories"]:
        repo = str(item["repo"])
        repo_root = Path(str(item["path"]))
        child = child_delivery_state(repo_root, feature, receipt_sha256 or "", repo=repo,
                                    historical=state == "completed", expected_snapshot=expected_snapshots.get(repo))
        if state != "completed" and receipt is not None and (child["state"] == "active" or child.get("archive_recoverable")):
            child_state = "completed" if child.get("archive_recoverable") else "active"
            try:
                child_spec = _assert_child_binding(repo_root / "docs" / "specs" / child_state / feature / "spec.md",
                                                  feature, repo, spec_text, item["contract_refs"])
                if child_spec["status"] not in {"implemented", "completed"}:
                    raise AdaptiveError("child handoff is present but implementation is not completed")
            except WorkflowError as exc:
                child = {"state": "invalid", "reason": str(exc)}
        children[repo] = child
    invalid = {
        repo: child["reason"]
        for repo, child in children.items() if child["state"] in {"invalid", "missing"}
        and not child.get("archive_recoverable")
    }

    if state == "completed":
        for repo, child in children.items():
            if child["state"] != "completed" or child.get("delivery_choice") not in DELIVERY_CHOICES:
                issues.append(f"{repo}: {child.get('reason') or 'requires a valid completed archive and terminal delivery choice'}")
        if receipt is not None:
            issues.extend(receipt["reasons"])
            if receipt["receipt_version"] == ADAPTIVE_RECEIPT_VERSION:
                authorization = _read_ledger(root, feature).get("root_archive", {})
                expected = {"status": "committed", **_root_archive_facts(receipt, children)}
                if authorization != expected:
                    issues.append("root archive was not atomically authorized with these children and choices")
        if receipt is None or issues:
            return {"phase": "invalid", "issues": issues, "children": children, "ready": False,
                    "delivery_receipt": receipt}
        return {"phase": ARCHIVED, "issues": [], "children": children,
                "ready": True, "delivery_receipt": receipt}

    if root_status not in {"implemented", "completed"} or receipt is None:
        has_receipt = os.path.lexists(spec_path.with_name(RECEIPT_FILENAME))
        phase = NEEDS_REVALIDATION if root_status in {"implemented", "completed"} and has_receipt else NEEDS_APPLY
        return {"phase": phase, "issues": issues, "children": children, "ready": False}

    # An archived child whose own content drifted can no longer reuse its
    # frozen evidence: block explicitly instead of silently moving on.
    moved = sorted(
        repo for repo, child in children.items()
        if child["state"] == "completed" and child.get("content_unchanged") is False
    )
    reasons = list(receipt["reasons"])
    if moved:
        reasons.append(
            "archived children changed after their archive and cannot reuse "
            "frozen evidence; explicit disposition required: " + ", ".join(moved)
        )
    pending_repos = sorted(
        repo for repo, child in children.items() if child["state"] != "completed"
    )
    stale = []
    if not moved:
        current, missing = collect_snapshots(root, feature, overview["repositories"])
        if missing:
            reasons.append("repos without a first baseline: " + ", ".join(sorted(missing)))
        recorded = {item["repo"]: item for item in receipt["repo_snapshots"]}
        for item in current:
            repo = item["repo"]
            path = registry[repo]
            if item["base"] != recorded[repo]["base"] or not _matches_snapshot(path, feature, recorded[repo]):
                stale.append(repo)
        if stale:
            reasons.append("snapshots drifted since evidence was recorded: " + ", ".join(sorted(stale)))
    # An active root always has a remaining approval boundary, even if only
    # the root move or a delivery choice remains.
    status = _current_receipt_evidence(root, feature, spec_text, _read_ledger(root, feature), receipt)
    reasons.extend(status["superseded"] + status["gaps"])
    if invalid:
        reasons.extend(
            f"{repo}: {reason}" for repo, reason in sorted(invalid.items())
        )
    if reasons:
        return {"phase": NEEDS_REVALIDATION, "issues": reasons, "children": children,
                "ready": False, "stale_snapshot_repos": stale,
                "delivery_receipt": receipt}
    if pending_repos:
        return {"phase": ARCHIVE_IN_PROGRESS, "issues": [], "children": children,
                "ready": True, "pending_repos": pending_repos,
                "delivery_receipt": receipt}
    unanswered = sorted(
        repo for repo, child in children.items()
        if child.get("delivery_choice", "pending") == "pending"
    )
    if unanswered:
        return {"phase": ARCHIVE_IN_PROGRESS, "issues": [],
                "children": children, "ready": True, "pending_repos": [],
                "unanswered_delivery_repos": unanswered,
                "delivery_receipt": receipt}
    return {"phase": ROOT_ARCHIVABLE, "issues": [], "children": children,
            "ready": True, "pending_repos": [], "delivery_receipt": receipt}


def _root_archive_facts(receipt: dict[str, Any], children: dict[str, Any]) -> dict[str, Any]:
    return {"receipt_sha256": receipt["receipt_sha256"],
            "children": {repo: {key: child.get(key) for key in
                         ("frozen_receipt_sha256", "frozen_snapshot", "delivery_choice")}
                         for repo, child in children.items()}}


def finalize_root_archive(root: Path, feature: str) -> dict[str, Any]:
    """Authorize and move the root under the lock shared by evidence writers."""
    root, feature = root.resolve(), feature_name(feature)
    active = root / "docs" / "specs" / "active" / feature
    completed = active.parent.parent / "completed" / feature
    with ledger_lock(root, feature):
        if os.path.lexists(completed):
            if os.path.lexists(active):
                raise AdaptiveError("Workspace root exists in both active and completed")
            verdict = delivery_verdict(root, feature, state="completed")
            if verdict["phase"] == ARCHIVED:
                return verdict
            message = "root archive was not atomically authorized with these children and choices"
            if verdict["issues"] == [message] and verdict.get("delivery_receipt"):
                ledger = _read_ledger(root, feature)
                receipt = verdict["delivery_receipt"]
                facts = _root_archive_facts(receipt, verdict["children"])
                if ledger.get("root_archive") == {"status": "prepared", **facts}:
                    spec_text = read_regular(completed / "spec.md", "workspace spec.md")
                    evidence = _current_receipt_evidence(root, feature, spec_text, ledger, receipt)
                    if evidence["ok"] and all(
                        _matches_snapshot(Path(item["path"]), feature, snapshot)
                        for item, snapshot in zip(receipt["repositories"], receipt["repo_snapshots"])
                    ):
                        ledger["root_archive"]["status"] = "committed"
                        _write_ledger(root, feature, ledger)
                        return delivery_verdict(root, feature, state="completed")
            raise AdaptiveError("invalid completed Workspace archive: " + "; ".join(verdict["issues"]))
        verdict = delivery_verdict(root, feature)
        if verdict["phase"] != ROOT_ARCHIVABLE:
            raise AdaptiveError("Workspace root cannot move: " + ("; ".join(verdict["issues"]) or verdict["phase"]))
        if completed.parent.is_symlink() or not completed.parent.is_dir():
            raise AdaptiveError("completed Workspace destination is unsafe or missing")
        spec_path = active / "spec.md"
        current = read_regular(spec_path, "workspace spec.md")
        _, lines, end = frontmatter(current, "workspace spec.md")
        for index in range(1, end):
            if re.match(r"^status\s*:", lines[index]):
                lines[index] = "status: completed\n"
                break
        ledger = _read_ledger(root, feature)
        try:
            atomic_write_text(spec_path, "".join(lines))
        except AtomicWriteError as exc:
            raise AdaptiveError("cannot record Workspace root completed status") from exc
        authorization = _root_archive_facts(verdict["delivery_receipt"], verdict["children"])
        ledger["root_archive"] = {"status": "prepared", **authorization}
        _write_ledger(root, feature, ledger)
        try:
            active.rename(completed)
        except OSError as exc:
            raise AdaptiveError("Workspace root move was interrupted; retry workspace-finalize-archive") from exc
        ledger["root_archive"]["status"] = "committed"
        _write_ledger(root, feature, ledger)
        return delivery_verdict(root, feature, state="completed")


def _current_receipt_evidence(root: Path, feature: str, spec_text: str, ledger: dict[str, Any], receipt: dict[str, Any]) -> dict[str, Any]:
    status = evidence_status(acceptances=receipt_contract_refs(spec_text)[1],
                             required_risks=required_focus_risks(spec_text), ledger=ledger,
                             scope=receipt["snapshot_digest_sha256"], spec_text=spec_text,
                             root=root, feature=feature)
    if status["ok"]:
        current_ids = {item["id"] for records in status["checks"].values() for item in records}
        current_ids.update([status["primary"]["id"], *(item["id"] for item in status["focused"].values())])
        referenced_ids = {item["record"] for item in receipt["verification_checks"]}
        referenced_ids.update([receipt["review"]["id"], *(item["id"] for item in receipt["focused_rereviews"])])
        if current_ids != referenced_ids:
            status["ok"] = False
            status["superseded"].append("receipt does not reference the latest passing evidence; re-seal it")
    return status


# ---------------------------------------------------------------------------
# Receipt sealing: the document is derived from ledger facts
# ---------------------------------------------------------------------------


def _latest(ledger: dict[str, Any], kind: str, **match: Any) -> dict[str, Any] | None:
    """Latest sealed record of a kind matching every field, by numeric id."""
    candidates: list[tuple[int, str]] = []
    for key, record in ledger["records"].items():
        if not isinstance(record, dict) or record.get("kind") != kind:
            continue
        if any(record.get(field) != value for field, value in match.items()):
            continue
        try:
            candidates.append((int(key.split("-", 1)[1]), key))
        except (IndexError, ValueError):
            raise AdaptiveError(f"invalid {kind} identifier in the adaptive ledger") from None
    if not candidates:
        return None
    identifier = max(candidates, key=lambda item: item[0])[1]
    return _record(ledger, identifier, kind)


def _latest_check(ledger: dict[str, Any], **match: Any) -> dict[str, Any] | None:
    machine = _latest(ledger, "check", **match)
    manual = _latest(ledger, "manual_check", **match)
    candidates = [item for item in (machine, manual) if item is not None]
    return max(candidates, default=None, key=lambda item: int(item["id"].split("-", 1)[1]))


def _evidence_record_issue(record: dict[str, Any], *, scope: str, binding: dict[str, str]) -> str | None:
    if record.get("scope_sha256") != scope or any(record.get(key) != value for key, value in binding.items()):
        return "evidence was recorded against a different snapshot or contract/check plan version"
    return None


def _proof_issue(root: Path, feature: str, record: dict[str, Any]) -> str | None:
    proof = record.get("attestation")
    try:
        payload = {"schema_version": 1, "feature": feature, "workspace_sha256": _workspace_identity(root),
                   "sequence": _attestation_sequence(proof), **{key: record.get(key) for key in
                   ("scope_sha256", "contract_sha256", "check_plan_sha256")}}
        if record["kind"] == "review":
            payload.update({key: record.get(key) for key in ("mode", "verdict", "reviewer", "source", "risk")})
            _verify_review_attestation(proof, payload)
        else:
            payload.update({key: record.get(key) for key in
                            ("ac", "repo", "command_sha256", "environment", "exit_code", "output_sha256")})
            _verify_attestation(proof, payload, "HELIXHARNESS_CHECK_PUBLIC_KEY")
    except AdaptiveError as exc:
        return str(exc)
    return None


def _check_issue(record: dict[str, Any], *, scope: str, binding: dict[str, str], plan: dict[str, Any] | None) -> str | None:
    problem = _evidence_record_issue(record, scope=scope, binding=binding)
    if problem:
        return problem
    if record.get("plan_mismatch"):
        return str(record["plan_mismatch"])
    if record.get("snapshot_stable") is not True:
        return "code or contract changed while the check ran; rerun on a stable snapshot"
    if record.get("result") != "passed":
        return f"latest recorded result is {record.get('result')}"
    if plan and record.get("kind") != "check":
        return "approved check requires machine evidence"
    if _requires_external_check(plan) and not record.get("trusted_run"):
        return "approved integration requires a trusted external run attestation"
    return None


def _review_issue(record: dict[str, Any], *, scope: str, binding: dict[str, str]) -> str | None:
    return (_evidence_record_issue(record, scope=scope, binding=binding)
            or (None if record.get("verdict") == "APPROVE" else f"verdict is {record.get('verdict')}"))


def evidence_status(
    *,
    acceptances: set[str],
    required_risks: set[str],
    ledger: dict[str, Any],
    scope: str,
    spec_text: str,
    root: Path,
    feature: str,
) -> dict[str, Any]:
    """One rule for latest evidence at each requirement of a frozen input."""
    gaps, superseded = [], []
    checks: dict[str, list[dict[str, Any]]] = {}
    binding = _evidence_binding(spec_text)
    version = {"scope_sha256": scope, **binding}
    plans = approved_check_plan(spec_text)
    for ac in sorted(acceptances):
        plan = plans.get(ac)
        checks[ac] = []
        for repo in plan["repos"] if plan else [None]:
            label = f"{ac}/{repo}" if repo else ac
            match = {"ac": ac, **version, **({"repo": repo} if repo else {})}
            record = _latest_check(ledger, **match)
            if record is None:
                manual = _latest(ledger, "manual_check", ac=ac, **version)
                prior = _latest_check(ledger, ac=ac, **binding, **({"repo": repo} if repo else {}))
                if prior is not None and prior.get("snapshot_stable") is False:
                    gap = "code changed while the check ran; rerun on a stable snapshot"
                elif manual and plan:
                    gap = "approved check requires machine evidence"
                else:
                    gap = "no recorded check for the current snapshot and contract/check plan version"
                gaps.append(f"{label}: {gap}")
                continue
            issue = _check_issue(record, scope=scope, binding=binding, plan=plan)
            if not issue and _requires_external_check(plan):
                issue = _proof_issue(root, feature, record)
            if issue:
                superseded.append(f"{label}: {issue}")
            else:
                checks[ac].append(record)
    primary = _latest(ledger, "review", risk=None, **version)
    if primary is None:
        gaps.append("no independent review recorded for the current snapshot and contract/check plan version")
    elif (issue := _proof_issue(root, feature, primary) or _review_issue(primary, scope=scope, binding=binding)) is not None:
        superseded.append(f"independent review {issue}")
    focused = {}
    for risk in sorted(FOCUSED_RISKS):
        record = _latest(ledger, "review", risk=risk, **version)
        if record is None:
            if risk in required_risks:
                gaps.append(f"required focused re-review missing: {risk}")
        elif (issue := _proof_issue(root, feature, record) or _review_issue(record, scope=scope, binding=binding)) is not None:
            superseded.append(f"focused re-review {risk} {issue}")
        else:
            focused[risk] = record
    return {"ok": not gaps and not superseded, "gaps": gaps, "superseded": superseded,
            "checks": checks, "primary": primary, "focused": focused}


def seal_receipt(
    root: Path, feature: str, repositories: list[dict[str, Any]]
) -> dict[str, Any]:
    """Render the root delivery receipt from sealed facts, or report gaps.

    The agent supplies no verdicts here: every row is looked up in the
    ledger and bound to the freshly recomputed repo snapshots. Missing or
    stale evidence is reported as a gap and nothing is written, so a
    receipt that exists always reflects facts that were true when sealed.
    """
    root = root.resolve()
    feature = feature_name(feature)
    with ledger_lock(root, feature):
        ledger = _read_ledger(root, feature)
        # Repair an interrupted amendment before deriving anything.
        _recover_prepared_revision(
            root, feature, ledger,
            root / "docs" / "specs" / "active" / feature / RECEIPT_FILENAME,
            ledger.setdefault("receipt_revisions", []),
        )
        spec_text = _active_evidence_spec(root, feature)
        repositories = _evidence_repos(root, spec_text, repositories)
        contracts, acceptances = receipt_contract_refs(spec_text)
        snapshots, missing = collect_snapshots(root, feature, repositories)
        if missing:
            raise AdaptiveError(
                "cannot seal the receipt before first baselines exist for: "
                + ", ".join(sorted(missing))
            )
        for item in repositories:
            path = Path(item["path"])
            archive = _child_archive_record(path, feature)
            if archive is not None and not _child_content_matches(path, feature, archive):
                return {"feature": feature, "sealed": False,
                        "gaps": [f"{item['repo']}: archived child changed; explicit disposition required"]}
            if archive is None:
                try:
                    _assert_child_binding(path / "docs" / "specs" / "active" / feature / "spec.md", feature,
                                          item["repo"], spec_text, item["contract_refs"])
                except WorkflowError as exc:
                    return {"feature": feature, "sealed": False, "gaps": [str(exc)]}
        scope = snapshot_digest(snapshots)
        required = required_focus_risks(spec_text)
        # Same rule as every delivery entry point (reassessment P1-1): the
        # latest record per required item decides, so a newer REJECT or
        # failing check on this snapshot blocks an older pass.
        status = evidence_status(
            acceptances=acceptances, required_risks=required,
            ledger=ledger, scope=scope, spec_text=spec_text, root=root, feature=feature,
        )
        gaps = list(status["gaps"]) + list(status["superseded"])
        if gaps:
            return {"feature": feature, "sealed": False, "gaps": gaps,
                    "superseded": list(status["superseded"]),
                    "snapshot_digest_sha256": scope}
        check_rows = [(ac, record) for ac, records in sorted(status["checks"].items()) for record in records]
        plans = approved_check_plan(spec_text)
        primary = status["primary"]
        focused_rows = list(status["focused"].values())
        lines: list[str] = [
            "---",
            f"feature: {feature}",
            "execution_scope: workspace",
            "workspace_mode: adaptive",
            f"receipt_version: {ADAPTIVE_RECEIPT_VERSION}",
            f"contract_sha256: {contract_binding_digest(spec_text)}",
            f"check_plan_sha256: {check_plan_digest(spec_text)}",
            "---",
            "# Workspace delivery receipt",
            "",
            "Generated from the sealed Workspace ledger. Do not edit by hand.",
            "",
            "## Repositories",
            "",
            "| Repo | Mode | Path | Contract Refs |",
            "|---|---|---|---|",
        ]
        for item in repositories:
            lines.append(
                f"| {item['repo']} | {item['mode']} | {item['path']} | "
                f"{', '.join(item['contract_refs'])} |"
            )
        lines += [
            "",
            "## Repo Snapshots",
            "",
            "| Repo | First Baseline | Sealed HEAD | Snapshot SHA256 |",
            "|---|---|---|---|",
        ]
        for item in snapshots:
            lines.append(
                f"| {item['repo']} | {item['base']} | {item['head']} | {item['digest']} |"
            )
        lines += [
            "",
            "## Verification",
            "",
            "| AC | Check Repo | Evidence | Record |",
            "|---|---|---|---|",
        ]
        for ac, record in check_rows:
            kind = "manual" if record["kind"] == "manual_check" else "machine"
            repo = record["repo"] if ac in plans else "—"
            lines.append(f"| {ac} | {repo} | {kind} | {record['id']} |")
        lines += [
            "",
            "## Review",
            "",
            "| Mode | Verdict | Record | Scope SHA256 |",
            "|---|---|---|---|",
            f"| {primary['mode']} | {primary['verdict']} | {primary['id']} | {scope} |",
        ]
        if focused_rows:
            lines += [
                "",
                "## Focused Re-reviews",
                "",
                "| Risk | Verdict | Record | Scope SHA256 |",
                "|---|---|---|---|",
            ]
            for record in focused_rows:
                lines.append(
                    f"| {record['risk']} | {record['verdict']} | {record['id']} | {scope} |"
                )
        # Preserve the persisted revision history; it is ledger-derived.
        history = [
            item for item in ledger.get("receipt_revisions", [])
            if item.get("status") == "committed"
        ]
        if history:
            lines += [
                "",
                RECEIPT_REVISION_HEADING,
                "",
                "| Revision | Reason | Affected | Prior Receipt SHA256 |",
                "|---|---|---|---|",
            ]
            for item in history:
                lines.append(
                    f"| {item['revision']} | {item['reason']} | "
                    f"{', '.join(item['affected'])} | {item['prior_receipt_sha256']} |"
                )
        text = "\n".join(lines) + "\n"
        receipt_path = (
            root / "docs" / "specs" / "active" / feature / RECEIPT_FILENAME
        )
        try:
            atomic_write_text(receipt_path, text)
        except AtomicWriteError as exc:
            raise AdaptiveError(f"cannot write delivery receipt: {exc}") from exc
        receipt_sha = artifact_receipt(text)
        # Refresh thin receipts so each child binds to this root receipt.
        for item in repositories:
            repo_root = Path(str(item["path"]))
            thin = (
                repo_root / "docs" / "specs" / "active" / feature / RECEIPT_FILENAME
            )
            if os.path.lexists(repo_root / "docs" / "specs" / "completed" / feature):
                continue
            try:
                atomic_write_text(
                    thin, thin_receipt_text(feature, str(item["repo"]), receipt_sha)
                )
            except AtomicWriteError as exc:
                raise AdaptiveError(
                    f"cannot write thin receipt for {item['repo']}: {exc}"
                ) from exc
        _write_ledger(root, feature, ledger)
    return {
        "feature": feature,
        "sealed": True,
        "receipt_sha256": receipt_sha,
        "snapshot_digest_sha256": scope,
        "checks": [{"ac": ac, "record": record["id"]} for ac, record in check_rows],
        "review": primary["id"],
        "focused": [record["id"] for record in focused_rows],
    }


# ---------------------------------------------------------------------------
# Minimal child handoff validation (reassessment: public entry point)
# ---------------------------------------------------------------------------


def validate_adaptive_child(
    repo_root: Path, feature: str, *, workspace_root: Path
) -> dict[str, Any]:
    """Validate a child's minimal clause-level handoff against the root Spec.

    A child bound to an adaptive Workspace carries ``execution_scope:
    adaptive_child`` plus clause-level digests. This entry point proves the
    handoff is complete and current without running the Single Apply gate
    chain: identity, the referenced-clause digest and the global-constraint
    digest must all match the root Spec as it stands now.
    """
    repo_root = repo_root.resolve()
    workspace_root = workspace_root.resolve()
    feature = feature_name(feature)
    from workspace import load_registry

    registry = load_registry(workspace_root)
    owners = [
        (repo, path) for repo, path in registry.items() if path == repo_root
    ]
    if len(owners) != 1:
        raise AdaptiveError("child repository is not registered in this Workspace")
    repo = str(owners[0][0])
    spec_path = (
        repo_root / "docs" / "specs" / "active" / feature / "spec.md"
    )
    if spec_path.is_symlink() or not spec_path.is_file():
        raise AdaptiveError("child spec.md is missing or unsafe")
    spec = spec_contract(read_regular(spec_path, "spec.md"))
    if spec.get("feature") != feature:
        raise AdaptiveError("child spec.md feature does not match")
    if spec.get("execution_scope") != "adaptive_child":
        raise AdaptiveError("child spec.md must declare execution_scope: adaptive_child")
    if spec.get("workspace_repo") != repo:
        raise AdaptiveError("child spec.md has invalid workspace_repo")
    if spec.get("workspace_mode") != "adaptive":
        raise AdaptiveError("child spec.md must declare workspace_mode: adaptive")
    tasks_path = spec_path.with_name("tasks.md")
    if tasks_path.is_symlink() or not tasks_path.is_file():
        raise AdaptiveError("child tasks.md is missing or unsafe")
    tasks, _, _ = frontmatter(read_regular(tasks_path, "tasks.md"), "tasks.md")
    if tasks.get("feature") != feature:
        raise AdaptiveError("child tasks.md feature does not match")
    root_spec_text = read_regular(
        workspace_root / "docs" / "specs" / "active" / feature / "spec.md",
        "workspace spec.md",
    )
    root_spec = spec_contract(root_spec_text)
    if root_spec.get("execution_scope") != "workspace":
        raise AdaptiveError("workspace spec.md execution_scope is invalid")
    require_adaptive(root_spec)
    _, rows = _spec_table(root_spec_text)
    row = next((item for item in rows if item["repo"] == repo), None)
    if row is None:
        raise AdaptiveError(f"repo {repo} is not in the root Spec repository matrix")
    refs = _parse_list(
        row["contract refs"], pattern=_CONTRACT_ID, label=f"repo {repo} contract refs"
    )
    from workspace import _global_constraint_digest

    expected_clause = clause_digest(spec_clauses(root_spec_text), refs, repo=repo)
    expected_global = _global_constraint_digest(root_spec_text)
    if spec.get("workspace_clause_sha256") != expected_clause:
        raise AdaptiveError(
            "child clause binding is stale; the referenced clauses changed"
        )
    if spec.get("workspace_global_sha256") != expected_global:
        raise AdaptiveError(
            "child global-constraint binding is stale; global constraints changed"
        )
    return {
        "feature": feature,
        "repo": repo,
        "execution_scope": "adaptive_child",
        "status": spec.get("status"),
        "contract_refs": refs,
        "clause_sha256": expected_clause,
        "global_sha256": expected_global,
    }
