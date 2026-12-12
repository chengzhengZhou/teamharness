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

import hashlib
import json
import os
import re
import stat
import subprocess
from contextlib import contextmanager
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
ADAPTIVE_RECEIPT_VERSION = 2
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

REVIEW_VERDICTS = ("APPROVE", "REJECT")
CHECK_STATUS = ("passed", "failed", "not-run", "blocked")
EVIDENCE_KINDS = ("machine", "manual")
REVIEW_MODES = ("independent_cross_repo",)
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
    contracts = set(_CONTRACT_ID.findall(spec_text))
    acceptances = set(_AC_ID.findall(spec_text))
    if not contracts or not acceptances:
        raise AdaptiveError(
            "workspace spec.md has no cross-repo contract or acceptance IDs"
        )
    return contracts, acceptances


# ---------------------------------------------------------------------------
# Root Spec clause map: which repo owns or consumes which clause
# ---------------------------------------------------------------------------


def spec_clauses(spec_text: str) -> dict[str, dict[str, Any]]:
    """Map each confirmed C-NN to the repo matrix rows that reference it.

    This is the clause-level binding input (assessment P1-3): a child repo
    is bound to the clauses it actually references, not to the digest of
    the whole root document, so a change exclusive to one repo does not
    force unrelated repos back through Propose.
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
        clauses[clause] = {"repos": sorted(owners[clause])}
    return clauses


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


def clause_digest(clauses: dict[str, dict[str, Any]], refs: list[str]) -> str:
    """Digest of the clause subset a single repo is bound to."""
    selected = {ref: clauses[ref] for ref in sorted(refs) if ref in clauses}
    return artifact_receipt(
        json.dumps(selected, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    )


# ---------------------------------------------------------------------------
# Repository snapshots bound to the first baseline
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str, input_data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    environment = dict(os.environ)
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
    """Digest of HEAD plus the full content manifest relative to ``base_ref``."""
    head = current_head(repo)
    if head is None:
        raise AdaptiveError(f"repo {repo.name} has no usable Git HEAD")
    canonical = json.dumps(
        {"base": base_ref, "head": head, "entries": manifest_entries(repo, feature, base_ref)},
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return artifact_receipt(canonical)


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
                current.mkdir(mode=0o700)
            except OSError as exc:
                raise AdaptiveError("cannot create adaptive private state") from exc
    return current


def _read_ledger(root: Path, feature: str) -> dict[str, Any]:
    path = private_root(root, feature) / "ledger.json"
    if path.is_symlink() or not path.is_file():
        return {"schema_version": 1, "feature": feature_name(feature), "records": {}}
    try:
        value = json.loads(read_regular(path, "adaptive ledger"))
    except json.JSONDecodeError as exc:
        raise AdaptiveError("adaptive ledger is invalid JSON") from exc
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
    """Serialize read -> verify -> update on the private Workspace ledger.

    Assessment P1-3: atomic replace only protects a single file write. The
    compare-and-update sequence as a whole needs a lock, otherwise two
    concurrent amendments can both report success and one is lost.
    """
    directory = private_root(root, feature, create=True)
    path = directory / "ledger.lock"
    if path.is_symlink():
        raise AdaptiveError("adaptive ledger lock is unsafe")
    try:
        handle = path.open("a+b")
    except OSError as exc:
        raise AdaptiveError("cannot open adaptive ledger lock") from exc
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


def _seal(value: dict[str, Any]) -> str:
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
    return record


def _record(ledger: dict[str, Any], identifier: str, kind: str) -> dict[str, Any]:
    record = ledger["records"].get(identifier)
    if not isinstance(record, dict) or record.get("kind") != kind:
        raise AdaptiveError(f"ledger record {identifier} of kind {kind} is missing")
    sealed = record.get("seal")
    body = {key: value for key, value in record.items() if key != "seal"}
    if sealed != _seal(body):
        raise AdaptiveError(f"ledger record {identifier} has an invalid seal")
    return record


# ---------------------------------------------------------------------------
# Controlled entry points
# ---------------------------------------------------------------------------


def begin_apply(root: Path, feature: str, repositories: list[dict[str, Any]]) -> dict[str, Any]:
    """Record first baselines and take the writer lease before any write.

    Assessment P2-1: the first baseline must be recorded before the first
    write action, reused on resume, and never rebuilt when missing. A
    second writer for the same write domain is rejected while the lease is
    held; an abandoned lease blocks until it is explicitly released.
    """
    root = root.resolve()
    with ledger_lock(root, feature):
        ledger = _read_ledger(root, feature)
        baselines: dict[str, Any] = {}
        for item in repositories:
            repo = str(item["repo"])
            repo_root = Path(str(item["path"]))
            state_path = (
                repo_root / ".helixharness" / "workflow" / feature_name(feature)
                / "apply-state.json"
            )
            if state_path.is_symlink():
                raise AdaptiveError(f"repo {repo} first baseline is unsafe")
            if state_path.is_file():
                baselines[repo] = {"first_baseline": "reused"}
                continue
            head = current_head(repo_root)
            if head is None:
                raise AdaptiveError(f"repo {repo} has no usable Git HEAD")
            baselines[repo] = {"first_baseline": "recorded", "head": head}
        lease = ledger.get("writer_lease")
        if isinstance(lease, dict) and lease.get("status") == "held":
            if lease.get("owner") != os.environ.get("HELIXHARNESS_WRITER_ID", ""):
                raise AdaptiveError(
                    "another writer holds this Workspace write domain; "
                    "confirm the previous writer released it before resuming"
                )
        baselines_record = _put_record(
            ledger, "apply_start", "A", {"repos": baselines}
        )
        owner = os.environ.get("HELIXHARNESS_WRITER_ID") or f"session-{os.getpid()}"
        ledger["writer_lease"] = {
            "status": "held",
            "owner": owner,
            "started": baselines_record["id"],
        }
        _write_ledger(root, feature, ledger)
    # Materialize each repo's first baseline only after the ledger commit.
    for item in repositories:
        repo = str(item["repo"])
        if baselines.get(repo, {}).get("first_baseline") != "recorded":
            continue
        repo_root = Path(str(item["path"]))
        spec_path = (
            repo_root / "docs" / "specs" / "active" / feature_name(feature) / "spec.md"
        )
        try:
            spec_text = read_regular(spec_path, f"repo {repo} spec.md")
            receipt = artifact_receipt(
                json.dumps(
                    spec_contract(spec_text),
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
            )
        except WorkflowError:
            receipt = _ADAPTIVE_BASELINE_MARKER
        _materialize_baseline(repo_root, feature, baselines[repo]["head"], receipt)
    return {"feature": feature_name(feature), "baselines": baselines,
            "writer_lease": "held", "owner": owner}


def _materialize_baseline(
    repo_root: Path, feature: str, head: str, spec_receipt_sha256: str
) -> None:
    """Write the repo-private first baseline without touching business files."""
    from workflow import _write_json_state

    entries = manifest_entries(repo_root, feature, head)
    canonical = json.dumps(entries, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    _write_json_state(
        repo_root,
        feature,
        "apply-state.json",
        {
            "apply_baseline_head": head,
            "apply_baseline_manifest": entries,
            "apply_baseline_sha256": artifact_receipt(canonical),
            "apply_spec_receipt_sha256": spec_receipt_sha256,
            "feature": feature_name(feature),
            "schema_version": 1,
        },
        "Apply state",
    )


_ADAPTIVE_BASELINE_MARKER = "0" * 64


def release_writer(root: Path, feature: str, *, confirm: bool = False) -> dict[str, Any]:
    """Release the writer lease after the owner confirms it has stopped."""
    root = root.resolve()
    with ledger_lock(root, feature):
        ledger = _read_ledger(root, feature)
        lease = ledger.get("writer_lease")
        if not isinstance(lease, dict) or lease.get("status") != "held":
            return {"feature": feature_name(feature), "writer_lease": "free"}
        owner = os.environ.get("HELIXHARNESS_WRITER_ID", "")
        if lease.get("owner") != owner and not confirm:
            raise AdaptiveError(
                "writer lease is held by another owner; an explicit confirmed "
                "release is required after verifying that writer has stopped"
            )
        lease["status"] = "released"
        ledger["writer_lease"] = lease
        _write_ledger(root, feature, ledger)
    return {"feature": feature_name(feature), "writer_lease": "released"}


def writer_lease_state(root: Path, feature: str) -> dict[str, Any]:
    root = root.resolve()
    ledger = _read_ledger(root, feature)
    lease = ledger.get("writer_lease")
    if not isinstance(lease, dict):
        return {"status": "free"}
    return {"status": lease.get("status"), "owner": lease.get("owner")}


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
) -> dict[str, Any]:
    """Run a required check and seal its real result into the ledger.

    The command is executed by this controlled entry point, not described by
    the agent, so the exit status, the participating repo snapshots and the
    environment labels are facts rather than prose. Snapshots are taken
    before and after the run: if code changed while the check ran, the
    result is recorded but marked unusable for archiving.
    """
    root = root.resolve()
    if not _AC_ID.fullmatch(ac):
        raise AdaptiveError(f"check acceptance id {ac or '<empty>'} is invalid")
    if not command:
        raise AdaptiveError("check command is empty")
    if evidence not in EVIDENCE_KINDS:
        raise AdaptiveError(f"check evidence kind {evidence} is invalid")
    labels = _parse_list(", ".join(environment), pattern=_LABEL, label="environment")
    before, missing = collect_snapshots(root, feature, repositories or [])
    if repositories is not None and missing:
        raise AdaptiveError(
            "cannot record a check before first baselines exist for: "
            + ", ".join(sorted(missing))
        )
    scope_before = snapshot_digest(before) if before else None
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            timeout=3600,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        completed = None
        failure = str(exc)
    else:
        failure = None
    after, _ = collect_snapshots(root, feature, repositories or [])
    scope_after = snapshot_digest(after) if after else None
    status = (
        "passed"
        if completed is not None and completed.returncode == 0
        else "failed" if completed is not None else "not-run"
    )
    stable = scope_before is not None and scope_before == scope_after
    body = {
        "ac": ac,
        "repo": repo,
        "command": _redact(command),
        "environment": labels,
        "evidence": evidence,
        "exit_code": completed.returncode if completed is not None else None,
        "result": status,
        "snapshot_stable": stable,
        "scope_sha256": scope_after,
        "failure": failure,
        "output_sha256": hashlib.sha256(
            (completed.stdout + completed.stderr) if completed is not None else b""
        ).hexdigest(),
        "output_summary": _summary(completed),
    }
    with ledger_lock(root, feature):
        ledger = _read_ledger(root, feature)
        record = _put_record(ledger, "check", "K", body)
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
    snapshots, missing = collect_snapshots(root, feature, repositories or [])
    if repositories is not None and missing:
        raise AdaptiveError(
            "cannot record a manual check before first baselines exist for: "
            + ", ".join(sorted(missing))
        )
    body = {
        "ac": ac,
        "confirmed_by": confirmed_by.strip(),
        "summary": summary.strip(),
        "result": "passed",
        "snapshot_stable": True,
        "scope_sha256": snapshot_digest(snapshots) if snapshots else None,
    }
    with ledger_lock(root, feature):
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
    risk: str | None = None,
) -> dict[str, Any]:
    """Record an independent review result bound to the frozen snapshots.

    Assessment P1-2: the implementer is never an independent reviewer. The
    reviewer identity must differ from the writer lease owner, and the
    recorded scope digest must match the snapshot combination the review
    actually consumed.
    """
    root = root.resolve()
    if mode not in REVIEW_MODES:
        raise AdaptiveError(f"review mode {mode} is invalid")
    if verdict not in REVIEW_VERDICTS:
        raise AdaptiveError("review verdict is invalid")
    if not reviewer.strip():
        raise AdaptiveError("review requires an independent reviewer identity")
    lease = writer_lease_state(root, feature)
    if lease.get("status") == "held" and lease.get("owner") == reviewer.strip():
        raise AdaptiveError(
            "the implementer cannot act as the independent reviewer"
        )
    body: dict[str, Any] = {
        "mode": mode,
        "verdict": verdict,
        "reviewer": reviewer.strip(),
        "scope_sha256": snapshot_digest(snapshots),
    }
    if risk is not None:
        if risk not in FOCUSED_RISKS:
            raise AdaptiveError(f"focused review risk {risk} is not recognized")
        body["risk"] = risk
    with ledger_lock(root, feature):
        ledger = _read_ledger(root, feature)
        record = _put_record(ledger, "review", "R", body)
        _write_ledger(root, feature, ledger)
    return record


def _redact(command: list[str]) -> list[str]:
    def clean(token: str) -> str:
        if re.search(r"(?i)(token|secret|password|api[_-]?key)=", token):
            key, _, _ = token.partition("=")
            return key + "=<redacted>"
        return token

    return [clean(token) for token in command]


def _summary(completed: subprocess.CompletedProcess[bytes] | None) -> str:
    if completed is None:
        return ""
    tail = (completed.stdout + completed.stderr).decode("utf-8", "backslashreplace")
    lines = [line for line in tail.splitlines() if line.strip()]
    return "\n".join(lines[-5:])


def snapshot_digest(snapshots: list[dict[str, Any]]) -> str:
    """Digest over the ordered repo snapshot combination."""
    canonical = json.dumps(
        [
            {
                "repo": item["repo"],
                "base": item["base"],
                "digest": item["digest"],
            }
            for item in snapshots
        ],
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return artifact_receipt(canonical)


def _repo_first_baseline(repo_root: Path, feature: str) -> str | None:
    path = (
        repo_root / ".helixharness" / "workflow" / feature_name(feature)
        / "apply-state.json"
    )
    if path.is_symlink() or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    head = value.get("apply_baseline_head")
    if not isinstance(head, str) or not _OID.fullmatch(head):
        return None
    return head


def collect_snapshots(
    root: Path, feature: str, repositories: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return (snapshots, repos_without_baseline) for the participating repos."""
    snapshots: list[dict[str, Any]] = []
    missing: list[str] = []
    for item in repositories:
        repo = str(item["repo"])
        repo_root = Path(str(item["path"]))
        base = _repo_first_baseline(repo_root, feature)
        if base is None:
            missing.append(repo)
            continue
        snapshots.append(
            {
                "repo": repo,
                "base": base,
                "digest": repo_snapshot_digest(repo_root, feature, base),
            }
        )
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


def _receipt_frontmatter(receipt_text: str) -> dict[str, str]:
    values, _, _ = frontmatter(receipt_text, RECEIPT_FILENAME)
    if values.get("execution_scope") != "workspace":
        raise AdaptiveError("delivery receipt execution_scope is invalid")
    if values.get("workspace_mode") != "adaptive":
        raise AdaptiveError("delivery receipt workspace_mode is invalid")
    version = values.get("receipt_version")
    if not re.fullmatch(r"[1-9][0-9]*", version or ""):
        raise AdaptiveError("delivery receipt receipt_version is invalid")
    if int(version) != ADAPTIVE_RECEIPT_VERSION:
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
        if not _SHA256.fullmatch(row["snapshot sha256"]):
            raise AdaptiveError(
                f"delivery receipt repo {repo} snapshot sha256 is invalid"
            )
        result.append(
            {
                "repo": repo,
                "base": row["first baseline"],
                "digest": row["snapshot sha256"],
            }
        )
    return result


def _validate_checks(
    receipt_text: str, acceptances: set[str], ledger: dict[str, Any]
) -> list[dict[str, Any]]:
    """Every AC needs a ledger-sealed check whose result actually passed."""
    rows = _table(
        receipt_text,
        "verification",
        {"ac", "evidence", "record"},
    )
    covered: dict[str, dict[str, Any]] = {}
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
        if ac in covered:
            raise AdaptiveError(f"delivery receipt check {ac} is duplicated")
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
        covered[ac] = record
    missing = sorted(acceptances - set(covered))
    if missing:
        raise AdaptiveError(
            "delivery receipt is missing passing evidence for: " + ", ".join(missing)
        )
    return [
        {
            "ac": row["ac"],
            "evidence": row["evidence"],
            "record": row["record"],
            "command": covered[row["ac"]].get("command"),
            "exit_code": covered[row["ac"]].get("exit_code"),
            "confirmed_by": covered[row["ac"]].get("confirmed_by"),
        }
        for row in rows
    ]


def _validate_review(
    receipt_text: str, snapshot_digest_value: str, ledger: dict[str, Any],
    required_risks: set[str],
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
        {"revision", "reason", "affected", "prior receipt sha256", "ledger record"},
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
    values = _receipt_frontmatter(receipt_text)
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
    checks = _validate_checks(receipt_text, acceptances, ledger)
    required_risks = required_focus_risks(spec_text)
    review, focused = _validate_review(
        receipt_text, snapshot_value, ledger, required_risks
    )
    resources = validate_declared_resources(receipt_text, repositories)
    blocked = [item["verdict"] for item in focused if item["verdict"] == "REJECT"]
    reasons: list[str] = []
    if review["verdict"] != "APPROVE":
        reasons.append("primary review is not APPROVE")
    if blocked:
        reasons.append("focused re-review returned REJECT")
    return {
        "feature": feature,
        "mode": "adaptive",
        "receipt_version": ADAPTIVE_RECEIPT_VERSION,
        "receipt_sha256": artifact_receipt(receipt_text),
        "evidence_ready": not reasons,
        "reasons": reasons,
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


def required_focus_risks(spec_text: str) -> set[str]:
    """Risks the root Spec declares as requiring a focused re-review.

    Recognized spellings (case-insensitive, Markdown emphasis ignored):

    - ``Focused-review: migration rollback, permission propagation``
    - ``专项评审：core state machine``
    """
    declared: set[str] = set()
    flattened = re.sub(r"[*_`]", "", spec_text)
    for match in re.finditer(r"(?i)focused[- ]review\s*[:：]\s*([^\n]+)", flattened):
        for token in re.split(r"[,，、;；|]", match.group(1)):
            token = token.strip().lower().rstrip("。.")
            if token in FOCUSED_RISKS:
                declared.add(token)
    for match in re.finditer(r"专项(?:评审|加审|复审)?\s*[:：]\s*([^\n]+)", flattened):
        for token in re.split(r"[,，、;；|]", match.group(1)):
            token = token.strip().lower().rstrip("。.")
            if token in FOCUSED_RISKS:
                declared.add(token)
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
    """Apply a confirmed clause amendment under the ledger lock.

    The affected scope is checked against real clause IDs from the root
    Spec; an unknown identifier is rejected instead of silently leaving the
    old receipt passing. Revision numbering is derived from the persisted
    ledger, never from caller-supplied text, and the compare-and-swap runs
    inside one critical section so two writers on the same old version
    cannot both succeed.
    """
    root = root.resolve()
    if not reason.strip():
        raise AdaptiveError("delivery receipt amendment reason is empty")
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
    receipt_path = (
        root / "docs" / "specs" / "active" / feature_name(feature) / RECEIPT_FILENAME
    )
    with ledger_lock(root, feature):
        if receipt_path.is_symlink() or not receipt_path.is_file():
            raise AdaptiveError("adaptive delivery receipt is missing or unsafe")
        current_text = read_regular(receipt_path, RECEIPT_FILENAME)
        if artifact_receipt(current_text) != expected_prior_sha256:
            raise AdaptiveError(
                "delivery receipt changed since the amendment was prepared; "
                "re-read the current receipt and re-apply the amendment"
            )
        ledger = _read_ledger(root, feature)
        # Revision identity comes from the persisted ledger, not from any text
        # the caller supplied, so history can never be lost, duplicated, or
        # rewritten by a stale attempt.
        history = ledger.setdefault("receipt_revisions", [])
        body, _ = _split_revisions(updated_receipt)
        record = _put_record(
            ledger, "receipt_revision", "RV",
            {"reason": reason.strip(), "affected": sorted(set(affected)),
             "prior_receipt_sha256": expected_prior_sha256},
        )
        identifier = record["id"]
        history.append(
            {
                "revision": identifier,
                "reason": reason.strip(),
                "affected": sorted(set(affected)),
                "prior_receipt_sha256": expected_prior_sha256,
            }
        )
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
        amended = body.rstrip() + "\n\n" + table
        try:
            atomic_write_text(receipt_path, amended)
        except AtomicWriteError as exc:
            raise AdaptiveError(f"cannot write amended delivery receipt: {exc}") from exc
        _write_ledger(root, feature, ledger)
    return {
        "feature": feature_name(feature),
        "revision": identifier,
        "affected": sorted(set(affected)),
        "prior_receipt_sha256": expected_prior_sha256,
        "new_receipt_sha256": artifact_receipt(amended),
    }


# ---------------------------------------------------------------------------
# The single read-only delivery verdict (assessment P1-1)
# ---------------------------------------------------------------------------


def child_delivery_state(
    repo_root: Path, feature: str, receipt_sha256: str
) -> dict[str, Any]:
    """Classify one child repo without inferring completion from a directory.

    Distinguishes three facts the assessment separates: artifacts moved,
    the delivery choice answered, and identity/thin-receipt validity.
    """
    active = repo_root / "docs" / "specs" / "active" / feature_name(feature)
    completed = repo_root / "docs" / "specs" / "completed" / feature_name(feature)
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
            spec = spec_contract(read_regular(spec_path, "spec.md"))
            validate_thin_receipt(
                active / RECEIPT_FILENAME, feature_name(feature),
                str(spec.get("workspace_repo", "")), receipt_sha256,
            )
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
        try:
            spec = spec_contract(read_regular(spec_path, "spec.md"))
            if spec.get("status") != "completed":
                return {"state": "invalid",
                        "reason": "archived child spec.md is not status: completed"}
            validate_thin_receipt(
                completed / RECEIPT_FILENAME, feature_name(feature),
                str(spec.get("workspace_repo", "")), receipt_sha256,
            )
        except WorkflowError as exc:
            return {"state": "invalid", "reason": str(exc)}
        choice = _child_delivery_choice(repo_root, feature)
        return {
            "state": "completed",
            "repo": spec.get("workspace_repo"),
            "archive_recorded": _child_archive_recorded(repo_root, feature),
            "delivery_choice": choice,
        }
    return {"state": "missing", "reason": "feature is in neither active nor completed"}


def _child_state_dir(repo_root: Path, feature: str) -> Path:
    return repo_root / ".helixharness" / "workspace-archive" / feature_name(feature)


def _child_archive_recorded(repo_root: Path, feature: str) -> bool:
    """The move is only complete once it was recorded, not when a dir exists."""
    path = _child_state_dir(repo_root, feature) / "archive.json"
    if path.is_symlink() or not path.is_file():
        return False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(value, dict)
        and value.get("feature") == feature_name(feature)
        and value.get("status") == "moved"
    )


def _child_delivery_choice(repo_root: Path, feature: str) -> str:
    path = _child_state_dir(repo_root, feature) / "delivery.json"
    if path.is_symlink() or not path.is_file():
        return "pending"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "pending"
    if not isinstance(value, dict) or value.get("feature") != feature_name(feature):
        return "pending"
    return str(value.get("status", "pending"))


def record_child_archived(
    repo_root: Path, feature: str, *, receipt_sha256: str
) -> dict[str, Any]:
    """Record that one child's artifacts were moved under the current receipt."""
    directory = _child_state_dir(repo_root, feature)
    if directory.is_symlink():
        raise AdaptiveError("child archive state directory is unsafe")
    try:
        directory.mkdir(parents=True, mode=0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise AdaptiveError("cannot create child archive state") from exc
    completed = (
        repo_root / "docs" / "specs" / "completed" / feature_name(feature) / "spec.md"
    )
    if completed.is_symlink() or not completed.is_file():
        raise AdaptiveError(
            "cannot record archive before the child artifacts are moved"
        )
    value = {
        "feature": feature_name(feature),
        "repo": str(repo_root.resolve()),
        "root_receipt_sha256": receipt_sha256,
        "status": "moved",
    }
    try:
        atomic_write_text(
            directory / "archive.json",
            json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            mode=0o600,
        )
    except AtomicWriteError as exc:
        raise AdaptiveError("cannot record child archive state") from exc
    return value


def record_delivery_choice(
    repo_root: Path, feature: str, *, choice: str
) -> dict[str, Any]:
    """Record the user's final delivery choice for one archived child."""
    if choice not in {"delivered", "deferred", "cancelled"}:
        raise AdaptiveError(f"delivery choice {choice} is invalid")
    directory = _child_state_dir(repo_root, feature)
    if not _child_archive_recorded(repo_root, feature):
        raise AdaptiveError(
            "delivery choice can only be recorded after the child archive"
        )
    value = {
        "feature": feature_name(feature),
        "repo": str(repo_root.resolve()),
        "choice": choice,
        "status": choice,
    }
    try:
        atomic_write_text(
            directory / "delivery.json",
            json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            mode=0o600,
        )
    except AtomicWriteError as exc:
        raise AdaptiveError("cannot record delivery choice") from exc
    return value


def delivery_verdict(root: Path, feature: str, *, state: str = "active") -> dict[str, Any]:
    """The one read-only verdict every entry point consumes.

    Never raises for evidence problems and never writes state. ``phase``:

    - ``needs_apply``: no valid receipt yet, or root is not implemented.
    - ``needs_revalidation``: receipt exists but snapshots drifted, a check
      or review is not passing, or a required focus is missing.
    - ``archive_in_progress``: evidence is valid and some repos still need
      archiving; per-repo archiving may start or resume, the root may not move.
    - ``root_archivable``: all children archived with delivery choices
      answered; only the root move remains.
    - ``archived``: the root itself is archived and its frozen receipt holds.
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
    elif root_status in {"planning", "ready", "applying"}:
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
    for item in overview["repositories"]:
        repo = str(item["repo"])
        child = child_delivery_state(Path(str(item["path"])), feature, receipt_sha256 or "")
        children[repo] = child

    if state == "completed":
        invalid = {
            repo: child["reason"]
            for repo, child in children.items() if child["state"] != "completed"
        }
        if receipt is None:
            return {"phase": "invalid", "issues": issues, "children": children,
                    "ready": False}
        if not receipt["evidence_ready"]:
            return {"phase": "invalid",
                    "issues": receipt["reasons"] or issues,
                    "children": children, "ready": False}
        if invalid:
            return {"phase": "invalid",
                    "issues": [f"{repo}: {reason}" for repo, reason in sorted(invalid.items())],
                    "children": children, "ready": False}
        return {"phase": ARCHIVED, "issues": [], "children": children,
                "ready": True, "delivery_receipt": receipt}

    if root_status not in {"implemented"} or receipt is None:
        return {"phase": NEEDS_APPLY, "issues": issues, "children": children,
                "ready": False}
    reasons = list(receipt["reasons"])
    current, missing = collect_snapshots(root, feature, overview["repositories"])
    if missing:
        reasons.append(
            "repos without a first baseline: " + ", ".join(sorted(missing))
        )
    recorded = {item["repo"]: item for item in receipt["repo_snapshots"]}
    stale = sorted(
        item["repo"] for item in current
        if item["repo"] not in recorded
        or recorded[item["repo"]]["digest"] != item["digest"]
    )
    if stale:
        reasons.append("snapshots drifted since evidence was recorded: " + ", ".join(stale))
    invalid = {
        repo: child["reason"]
        for repo, child in children.items() if child["state"] == "invalid"
    }
    if invalid:
        reasons.extend(
            f"{repo}: {reason}" for repo, reason in sorted(invalid.items())
        )
    if reasons:
        return {"phase": NEEDS_REVALIDATION, "issues": reasons, "children": children,
                "ready": False, "stale_snapshot_repos": stale,
                "delivery_receipt": receipt}
    pending = sorted(
        repo for repo, child in children.items() if child["state"] != "completed"
    )
    if pending:
        return {"phase": ARCHIVE_IN_PROGRESS, "issues": [], "children": children,
                "ready": True, "pending_repos": pending, "delivery_receipt": receipt}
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


# ---------------------------------------------------------------------------
# Receipt sealing: the document is derived from ledger facts
# ---------------------------------------------------------------------------


def _latest(ledger: dict[str, Any], kind: str, **match: Any) -> dict[str, Any] | None:
    """Latest sealed record of a kind matching every field, by numeric id."""
    candidates: list[tuple[int, dict[str, Any]]] = []
    for key, record in ledger["records"].items():
        if not isinstance(record, dict) or record.get("kind") != kind:
            continue
        if any(record.get(field) != value for field, value in match.items()):
            continue
        try:
            candidates.append((int(key.split("-", 1)[1]), record))
        except (IndexError, ValueError):
            continue
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def _latest_review(
    ledger: dict[str, Any], *, risk: str | None
) -> dict[str, Any] | None:
    """Latest review record; ``risk=None`` selects only the primary review."""
    candidates: list[tuple[int, dict[str, Any]]] = []
    for key, record in ledger["records"].items():
        if not isinstance(record, dict) or record.get("kind") != "review":
            continue
        if risk is None and record.get("risk") is not None:
            continue
        if risk is not None and record.get("risk") != risk:
            continue
        try:
            candidates.append((int(key.split("-", 1)[1]), record))
        except (IndexError, ValueError):
            continue
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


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
    spec_text = read_regular(
        root / "docs" / "specs" / "active" / feature / "spec.md", "workspace spec.md"
    )
    contracts, acceptances = receipt_contract_refs(spec_text)
    with ledger_lock(root, feature):
        ledger = _read_ledger(root, feature)
        snapshots, missing = collect_snapshots(root, feature, repositories)
        if missing:
            raise AdaptiveError(
                "cannot seal the receipt before first baselines exist for: "
                + ", ".join(sorted(missing))
            )
        scope = snapshot_digest(snapshots)
        gaps: list[str] = []
        # Checks: the latest record per AC must have passed on this snapshot.
        check_rows: list[tuple[str, dict[str, Any]]] = []
        for ac in sorted(acceptances):
            record = _latest(ledger, "check", ac=ac) or _latest(
                ledger, "manual_check", ac=ac
            )
            if record is None:
                gaps.append(f"{ac}: no recorded check")
                continue
            if record.get("result") != "passed":
                gaps.append(f"{ac}: latest recorded result is {record.get('result')}")
                continue
            if record.get("snapshot_stable") is False:
                gaps.append(
                    f"{ac}: code changed while the check ran; rerun it on a stable snapshot"
                )
                continue
            if record.get("scope_sha256") not in (None, scope):
                gaps.append(f"{ac}: evidence was recorded against an older snapshot")
                continue
            check_rows.append((ac, record))
        primary = _latest_review(ledger, risk=None)
        if primary is None:
            gaps.append("no independent review recorded")
        elif primary.get("scope_sha256") != scope:
            gaps.append("independent review does not cover the current snapshot")
        elif primary.get("verdict") != "APPROVE":
            gaps.append(f"independent review verdict is {primary.get('verdict')}")
        required = required_focus_risks(spec_text)
        focused_rows: list[dict[str, Any]] = []
        for risk in sorted(required):
            record = _latest_review(ledger, risk=risk)
            if record is None:
                gaps.append(f"required focused re-review missing: {risk}")
            elif record.get("scope_sha256") != scope:
                gaps.append(f"focused re-review {risk} covers an older snapshot")
            elif record.get("verdict") != "APPROVE":
                gaps.append(f"focused re-review {risk} verdict is {record.get('verdict')}")
            else:
                focused_rows.append(record)
        for record in sorted(
            (value for value in ledger["records"].values()
             if isinstance(value, dict) and value.get("kind") == "review" and value.get("risk")),
            key=lambda item: item["id"],
        ):
            if record.get("scope_sha256") == scope and record["risk"] not in required:
                focused_rows.append(record)
        if gaps:
            return {"feature": feature, "sealed": False, "gaps": gaps,
                    "snapshot_digest_sha256": scope}
        lines: list[str] = [
            "---",
            f"feature: {feature}",
            "execution_scope: workspace",
            "workspace_mode: adaptive",
            f"receipt_version: {ADAPTIVE_RECEIPT_VERSION}",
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
            "| Repo | First Baseline | Snapshot SHA256 |",
            "|---|---|---|",
        ]
        for item in snapshots:
            lines.append(
                f"| {item['repo']} | {item['base']} | {item['digest']} |"
            )
        lines += [
            "",
            "## Verification",
            "",
            "| AC | Evidence | Record |",
            "|---|---|---|",
        ]
        for ac, record in check_rows:
            kind = "manual" if record["kind"] == "manual_check" else "machine"
            lines.append(f"| {ac} | {kind} | {record['id']} |")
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
        history = ledger.get("receipt_revisions", [])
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
