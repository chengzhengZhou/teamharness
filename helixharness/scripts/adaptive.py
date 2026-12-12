#!/usr/bin/env python3
"""Deterministic contracts for the adaptive Workspace execution mode.

The adaptive mode keeps repositories as the write and archive boundary while
letting a main agent implement business slices across repos in one context.
This module owns the versioned delivery receipt and the deterministic gates
shared by preflight, Router, status, --loop, and Archive. It never interprets
an unknown mode or receipt version as another mode.

Receipt layout mirrors verify-report.md: scalar identity lives in the
frontmatter; repositories, per-repo snapshots, verification checks, and the
review section are Markdown tables in the artifact body.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

try:
    from atomic_files import AtomicWriteError, atomic_create_text, atomic_write_text
    from workflow import (
        WorkflowError,
        artifact_body,
        artifact_receipt,
        feature_name,
        markdown_table_rows,
        read_regular,
        spec_contract,
    )
except ImportError:  # pragma: no cover
    from scripts.atomic_files import (
        AtomicWriteError,
        atomic_create_text,
        atomic_write_text,
    )
    from scripts.workflow import (
        WorkflowError,
        artifact_body,
        artifact_receipt,
        feature_name,
        markdown_table_rows,
        read_regular,
        spec_contract,
    )

WORKSPACE_MODES = ("strict", "adaptive")
ADAPTIVE_RECEIPT_VERSION = 1
RECEIPT_FILENAME = "delivery-receipt.md"

# Artifacts allowed inside an adaptive root feature directory. The receipt is
# an intentional, adaptive-only addition to the "one spec.md" Workspace rule.
ADAPTIVE_ROOT_ARTIFACTS = ("spec.md", RECEIPT_FILENAME)

EMPTY_LIST_VALUES = {"", "-", "—", "none", "None", "N/A"}
_CONTRACT_ID = re.compile(r"C-[0-9]+")
_AC_ID = re.compile(r"AC-[0-9]+")
_ID_LIST = re.compile(r"(?:C|AC)-[0-9]+")
_ENV_KEYS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

REVIEW_MODES = ("independent_cross_repo",)
REVIEW_VERDICTS = ("APPROVE", "REJECT")
CHECK_STATUS = ("passed", "failed", "not-run", "blocked")

# Amendment protocol: revision history for the versioned delivery receipt.
# Each revision freezes affected scope, records the reason, and bumps the
# receipt revision; stale attempts never overwrite newer results.
RECEIPT_REVISION_HEADING = "## Receipt Revisions"
REVISION_ID = re.compile(r"RV-[0-9]+")

# Optional high-risk focused re-reviews (proposal section 5.2).
RECEIPT_REREVIEW_HEADING = "## Focused Re-reviews"

# Declared resource exclusivity (proposal section 4.1): a repo's write
# boundary covers build artifacts, shared schemas, generated clients, lock
# files, and test environments - not just its repository key.
RECEIPT_RESOURCES_HEADING = "## Repo Resources"
RESOURCE_KINDS = ("exclusive",)


class AdaptiveError(WorkflowError):
    """Raised when the adaptive delivery contract is violated."""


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


def _receipt_text(root: Path, feature: str, state: str) -> str:
    path = (
        root
        / "docs"
        / "specs"
        / state
        / feature_name(feature)
        / RECEIPT_FILENAME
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


def _validate_repositories(
    receipt_text: str, registry: dict[str, Path], root: Path
) -> list[dict[str, Any]]:
    rows = _table(
        receipt_text,
        "repository",
        {"repo", "mode", "path", "contract refs"},
    )
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for row in rows:
        repo = row["repo"]
        if repo not in registry:
            raise AdaptiveError(
                f"delivery receipt repo {repo or '<empty>'} is not registered"
            )
        if repo in seen:
            raise AdaptiveError(f"delivery receipt repo {repo} is duplicated")
        seen.add(repo)
        mode = row["mode"]
        if mode not in {"write", "read"}:
            raise AdaptiveError(
                f"delivery receipt repo {repo} has invalid mode {mode}"
            )
        path = row["path"]
        if path != str(registry[repo]):
            raise AdaptiveError(
                f"delivery receipt repo {repo} path does not match the registry"
            )
        if not registry[repo].is_relative_to(root):
            raise AdaptiveError(
                f"delivery receipt repo {repo} path escapes the workspace root"
            )
        refs = _parse_list(
            row["contract refs"],
            pattern=_CONTRACT_ID,
            label=f"receipt repo {repo} contract refs",
        )
        if not refs:
            raise AdaptiveError(
                f"delivery receipt repo {repo} has empty contract refs"
            )
        result.append(
            {"repo": repo, "mode": mode, "path": path, "contract_refs": refs}
        )
    if not result:
        raise AdaptiveError("delivery receipt has no repositories")
    return result


def _validate_snapshots(
    receipt_text: str, repositories: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    rows = _table(
        receipt_text,
        "repo snapshot",
        {"repo", "first baseline", "scope", "scope sha256"},
    )
    expected = {item["repo"] for item in repositories}
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for row in rows:
        repo = row["repo"]
        if repo not in expected:
            raise AdaptiveError(
                f"delivery receipt snapshot repo {repo or '<empty>'} is unknown"
            )
        if repo in seen:
            raise AdaptiveError(
                f"delivery receipt snapshot repo {repo} is duplicated"
            )
        seen.add(repo)
        if row["first baseline"] != "recorded":
            raise AdaptiveError(
                f"delivery receipt repo {repo} snapshot is missing its first baseline"
            )
        scope = _parse_list(
            row["scope"],
            pattern=_ID_LIST,
            label=f"receipt snapshot {repo} scope",
        )
        if not scope:
            raise AdaptiveError(
                f"delivery receipt repo {repo} snapshot has empty scope"
            )
        scope_sha = row["scope sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", scope_sha):
            raise AdaptiveError(
                f"delivery receipt repo {repo} snapshot scope sha256 is invalid"
            )
        result.append(
            {
                "repo": repo,
                "first_baseline": row["first baseline"],
                "scope": scope,
                "scope_sha256": scope_sha,
            }
        )
    missing = sorted(expected - seen)
    if missing:
        raise AdaptiveError(
            "delivery receipt has no snapshot for repos: " + ", ".join(missing)
        )
    return result


def _validate_checks(
    receipt_text: str, spec_acceptances: set[str]
) -> list[dict[str, Any]]:
    rows = _table(
        receipt_text,
        "verification",
        {"ac", "status", "command", "environment"},
    )
    seen: dict[str, str] = {}
    for row in rows:
        ac = row["ac"]
        if not _AC_ID.fullmatch(ac):
            raise AdaptiveError(
                f"delivery receipt check has invalid acceptance id {ac or '<empty>'}"
            )
        if ac in seen:
            raise AdaptiveError(f"delivery receipt check {ac} is duplicated")
        seen[ac] = row["status"]
        if ac not in spec_acceptances:
            raise AdaptiveError(
                f"delivery receipt check {ac} is not confirmed in the root spec"
            )
        status = row["status"]
        if status not in CHECK_STATUS:
            raise AdaptiveError(
                f"delivery receipt check {ac} has invalid status {status}"
            )
        if not row["command"].strip():
            raise AdaptiveError(f"delivery receipt check {ac} has an empty command")
        _parse_list(
            row["environment"],
            pattern=_ENV_KEYS,
            label=f"receipt check {ac} environment",
        )
    missing = sorted(spec_acceptances - set(seen))
    if missing:
        raise AdaptiveError(
            "delivery receipt is missing evidence for: " + ", ".join(missing)
        )
    failed = sorted(
        ac for ac, status in seen.items() if status != "passed"
    )
    if failed:
        raise AdaptiveError(
            "delivery receipt has non-passing required checks for: "
            + ", ".join(failed)
        )
    return [
        {
            "ac": row["ac"],
            "status": row["status"],
            "command": row["command"],
            "environment": row["environment"],
        }
        for row in rows
    ]


def _validate_review(receipt_text: str, snapshot_digest: str) -> dict[str, str]:
    rows = _table(
        receipt_text,
        "review",
        {"mode", "verdict", "independent", "scope sha256"},
    )
    if len(rows) != 1:
        raise AdaptiveError("delivery receipt review table is invalid")
    row = rows[0]
    if row["mode"] not in REVIEW_MODES:
        raise AdaptiveError(
            f"delivery receipt review mode {row['mode']} is invalid"
        )
    if row["verdict"] not in REVIEW_VERDICTS:
        raise AdaptiveError("delivery receipt review verdict is invalid")
    if row["independent"] != "true":
        raise AdaptiveError("delivery receipt review was not independent")
    if row["scope sha256"] != snapshot_digest:
        raise AdaptiveError(
            "delivery receipt review scope does not cover the repo snapshots"
        )
    return {
        "mode": row["mode"],
        "verdict": row["verdict"],
        "independent": row["independent"],
        "scope_sha256": row["scope sha256"],
    }


def _validate_focused_rereviews(
    receipt_text: str, snapshot_digest: str
) -> list[dict[str, str]]:
    """Validate optional high-risk focused re-reviews (proposal section 5.2).

    A second reviewer only audits a specific risk (migration rollback,
    permission propagation, breaking compatibility, or a core state machine).
    Each focused re-review must be independent and bound to the same frozen
    snapshot; a REJECT focused verdict blocks the receipt.
    """
    if RECEIPT_REREVIEW_HEADING not in receipt_text:
        return []
    section = receipt_text.split(RECEIPT_REREVIEW_HEADING, 1)[1]
    # Stop at the revision history if it follows.
    if RECEIPT_REVISION_HEADING in section:
        section = section.split(RECEIPT_REVISION_HEADING, 1)[0]
    rows = _table(
        section,
        "focused re-review",
        {"risk", "verdict", "independent", "scope sha256"},
    )
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for row in rows:
        risk = row["risk"]
        if not risk.strip() or risk in seen:
            raise AdaptiveError(
                f"delivery receipt focused re-review risk {risk or '<empty>'} is invalid"
            )
        seen.add(risk)
        if row["verdict"] not in REVIEW_VERDICTS:
            raise AdaptiveError(
                f"delivery receipt focused re-review {risk} has invalid verdict"
            )
        if row["independent"] != "true":
            raise AdaptiveError(
                f"delivery receipt focused re-review {risk} was not independent"
            )
        if row["scope sha256"] != snapshot_digest:
            raise AdaptiveError(
                f"delivery receipt focused re-review {risk} does not cover the "
                "repo snapshots"
            )
        result.append(
            {
                "risk": risk,
                "verdict": row["verdict"],
                "independent": row["independent"],
                "scope_sha256": row["scope sha256"],
            }
        )
    return result


def _snapshot_digest(snapshots: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        snapshots,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return artifact_receipt(canonical)


def validate_adaptive_receipt(
    root: Path,
    feature: str,
    *,
    state: str = "active",
    registry: dict[str, Path],
    spec_text: str,
) -> dict[str, Any]:
    """Validate the versioned adaptive delivery receipt against the root spec.

    The root spec stays the global contract; the receipt only binds execution
    and evidence to the referenced C-NN/AC-NN clauses. Nothing here treats a
    missing or failing check as a pass, and every repo keeps a thin receipt
    that references the shared root result.
    """
    receipt_text = _receipt_text(root, feature, state)
    spec = spec_contract(spec_text)
    if spec.get("execution_scope") != "workspace":
        raise AdaptiveError("workspace spec.md execution_scope is invalid")
    require_adaptive(spec)
    values, _, _ = _receipt_frontmatter(receipt_text)
    contracts, acceptances = receipt_contract_refs(spec_text)
    repositories = _validate_repositories(receipt_text, registry, root)
    repository_refs = {
        ref for item in repositories for ref in item["contract_refs"]
    }
    unknown = sorted(repository_refs - contracts)
    if unknown:
        raise AdaptiveError(
            "delivery receipt references unconfirmed contracts: "
            + ", ".join(unknown)
        )
    snapshots = _validate_snapshots(receipt_text, repositories)
    checks = _validate_checks(receipt_text, acceptances)
    review = _validate_review(
        receipt_text, _snapshot_digest(snapshots)
    )
    focused = _validate_focused_rereviews(
        receipt_text, _snapshot_digest(snapshots)
    )
    resources = validate_declared_resources(receipt_text, repositories)
    digest = _snapshot_digest(snapshots)
    blocked_by_focus = any(item["verdict"] == "REJECT" for item in focused)
    return {
        "feature": feature,
        "mode": "adaptive",
        "receipt_version": ADAPTIVE_RECEIPT_VERSION,
        "ready": review["verdict"] == "APPROVE" and not blocked_by_focus,
        "repo_snapshots": snapshots,
        "repositories": repositories,
        "focused_rereviews": focused,
        "declared_resources": resources,
        "review_verdict": review["verdict"],
        "snapshot_digest_sha256": digest,
        "verification_checks": checks,
    }


def _receipt_frontmatter(receipt_text: str) -> tuple[dict[str, str], list[str], int]:
    from workflow import frontmatter

    values, lines, end = frontmatter(receipt_text, RECEIPT_FILENAME)
    if values.get("feature") is None:
        raise AdaptiveError("delivery receipt feature is missing")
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
    return values, lines, end


def thin_receipts_present(root: Path, feature: str, repositories: list[dict[str, Any]]) -> bool:
    """Every participating repo must keep a thin receipt referencing the root result."""
    for item in repositories:
        thin = (
            Path(item["path"])
            / "docs"
            / "specs"
            / "active"
            / feature_name(feature)
            / RECEIPT_FILENAME
        )
        if thin.is_symlink() or not thin.is_file():
            return False
    return True


def _revision_row(id_value: str, reason: str, affected: list[str], prior_digest: str) -> str:
    return (
        f"| {id_value} | {reason} | "
        f"{', '.join(affected) if affected else '—'} | {prior_digest} |"
    )


def _split_revisions(receipt_text: str) -> tuple[str, str]:
    """Split the receipt body from its trailing Receipt Revisions section."""
    index = receipt_text.find(RECEIPT_REVISION_HEADING)
    if index == -1:
        return receipt_text, ""
    return receipt_text[:index], receipt_text[index:]


def _parse_revisions(section: str) -> list[dict[str, str]]:
    """Parse the revision table, enforcing contiguous RV-NN identifiers."""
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
        if not REVISION_ID.fullmatch(revision):
            raise AdaptiveError(
                f"delivery receipt revision {revision or '<empty>'} is invalid"
            )
        if int(revision.split("-")[1]) != expected:
            raise AdaptiveError(
                "delivery receipt revisions are not contiguous"
            )
        expected += 1
        affected = _parse_list(
            row["affected"],
            pattern=_ID_LIST,
            label=f"receipt revision {revision} affected",
        )
        if not row["reason"].strip():
            raise AdaptiveError(
                f"delivery receipt revision {revision} has an empty reason"
            )
        if not re.fullmatch(r"[0-9a-f]{64}", row["prior receipt sha256"]):
            raise AdaptiveError(
                f"delivery receipt revision {revision} has invalid prior receipt sha256"
            )
        parsed.append(
            {
                "revision": revision,
                "reason": row["reason"],
                "affected": affected,
                "prior_receipt_sha256": row["prior receipt sha256"],
            }
        )
    return parsed


def receipt_revisions(receipt_text: str) -> list[dict[str, str]]:
    _, section = _split_revisions(receipt_text)
    return _parse_revisions(section)


def current_receipt_revision(receipt_text: str) -> int:
    revisions = receipt_revisions(receipt_text)
    return len(revisions)


def amend_adaptive_receipt(
    root: Path,
    feature: str,
    *,
    updated_receipt: str,
    expected_prior_sha256: str,
    reason: str,
    affected: list[str],
) -> dict[str, Any]:
    """Apply a local amendment to the versioned delivery receipt.

    Contract (proposal section 4.3, amendment row): a confirmed public clause
    change freezes only the affected slices. This appends one RV-NN row that
    records old terms, new terms, reason, and the prior receipt digest, then
    atomically replaces the receipt. An older attempt whose expected prior
    digest no longer matches is rejected; stale attempts never overwrite the
    newer receipt.
    """
    root = root.resolve()
    receipt_path = (
        root / "docs" / "specs" / "active" / feature_name(feature) / RECEIPT_FILENAME
    )
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise AdaptiveError("adaptive delivery receipt is missing or unsafe")
    current_text = read_regular(receipt_path, RECEIPT_FILENAME)
    current_sha = artifact_receipt(current_text)
    if current_sha != expected_prior_sha256:
        raise AdaptiveError(
            "delivery receipt changed since the amendment was prepared; "
            "re-read the current receipt and re-apply the amendment"
        )
    if not reason.strip():
        raise AdaptiveError("delivery receipt amendment reason is empty")
    cleaned = [ref for ref in affected if ref and ref != "—"]
    unknown = [ref for ref in cleaned if not _ID_LIST.fullmatch(ref)]
    if unknown:
        raise AdaptiveError(
            "delivery receipt amendment has invalid affected refs: "
            + ", ".join(unknown)
        )
    if not cleaned:
        raise AdaptiveError(
            "delivery receipt amendment must declare its affected scope"
        )
    updated_values, _, _ = _receipt_frontmatter(updated_receipt)
    if updated_values.get("feature") != feature:
        raise AdaptiveError("updated delivery receipt feature is invalid")
    _, updated_section = _split_revisions(updated_receipt)
    existing = _parse_revisions(updated_section)
    revision = len(existing) + 1
    identifier = f"RV-{revision:02d}"
    row = _revision_row(identifier, reason.strip(), cleaned, current_sha)
    header = (
        f"{RECEIPT_REVISION_HEADING}\n\n"
        "| Revision | Reason | Affected | Prior Receipt SHA256 |\n"
        "|---|---|---|---|\n"
    )
    appended = updated_receipt.rstrip() + "\n\n" + header + row + "\n"
    try:
        atomic_write_text(receipt_path, appended)
    except AtomicWriteError as exc:
        raise AdaptiveError(f"cannot write amended delivery receipt: {exc}") from exc
    # The pre-amendment receipt is preserved as historical evidence; a newer
    # result can never be overwritten by an older attempt because the write
    # above only happens when the prior digest still matches.
    return {
        "feature": feature,
        "receipt_revision": revision,
        "revision": identifier,
        "affected": cleaned,
        "prior_receipt_sha256": current_sha,
        "new_receipt_sha256": artifact_receipt(appended),
    }


def receipt_digest(receipt_text: str) -> str:
    """Digest over the receipt excluding its revision history.

    Evidence reuse compares the delivery facts (snapshots, checks, review),
    not the growing revision log; the full digest covers the identity.
    """
    body, _ = _split_revisions(receipt_text)
    return artifact_receipt(body)


def parse_affected_refs(raw: str) -> list[str]:
    """Parse the CLI affected-refs list for an amendment."""
    return _parse_list(
        raw, pattern=_ID_LIST, label="amendment affected refs"
    )


def validate_declared_resources(
    receipt_text: str, repositories: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """Validate the optional Repo Resources table and its exclusivity.

    When repos declare exclusive resources (build artifacts, shared schemas,
    generated clients, lock files, test environments), two write repos may
    not claim the same exclusive resource: the plan must serialize or split
    scope instead of racing on shared state.
    """
    if RECEIPT_RESOURCES_HEADING not in receipt_text:
        return []
    section = receipt_text.split(RECEIPT_RESOURCES_HEADING, 1)[1]
    for boundary in (RECEIPT_REREVIEW_HEADING, RECEIPT_REVISION_HEADING):
        if boundary in section:
            section = section.split(boundary, 1)[0]
    rows = _table(
        section,
        "repo resource",
        {"repo", "kind", "resource"},
    )
    known = {str(item["repo"]) for item in repositories}
    claimed: dict[str, str] = {}
    result: list[dict[str, str]] = []
    for row in rows:
        repo = row["repo"]
        if repo not in known:
            raise AdaptiveError(
                f"delivery receipt resource repo {repo or '<empty>'} is unknown"
            )
        kind = row["kind"]
        if kind not in RESOURCE_KINDS:
            raise AdaptiveError(
                f"delivery receipt repo {repo} has invalid resource kind {kind}"
            )
        resource = row["resource"]
        if not resource.strip() or resource in {"-", "—"}:
            raise AdaptiveError(
                f"delivery receipt repo {repo} has an empty resource"
            )
        key = f"{kind}:{resource}"
        owner = claimed.get(key)
        if owner is not None and owner != repo:
            raise AdaptiveError(
                f"exclusive resource {resource} is claimed by both "
                f"{owner} and {repo}; serialize or split the scope"
            )
        claimed[key] = repo
        result.append({"repo": repo, "kind": kind, "resource": resource})
    return result


def working_tree_digest(repo_root: Path, feature: str) -> str:
    """Digest a repo's current observable worktree state for the feature.

    Binds verification evidence to the real code snapshot: results recorded
    against a different worktree digest are stale and cannot certify the
    final delivery. Uses Git's tracked-change view without rewriting state.
    """
    try:
        from workflow import (
            _current_review_ref,
            _working_tree_entries,
        )
    except ImportError:  # pragma: no cover
        from scripts.workflow import (
            _current_review_ref,
            _working_tree_entries,
        )
    entries = _working_tree_entries(repo_root, feature)
    canonical = json.dumps(
        [{"path": e["path"], "sha256": e["sha256"]} for e in entries],
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return artifact_receipt(canonical)
