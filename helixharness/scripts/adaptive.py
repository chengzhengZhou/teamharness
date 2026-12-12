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
    digest = _snapshot_digest(snapshots)
    return {
        "feature": feature,
        "mode": "adaptive",
        "receipt_version": ADAPTIVE_RECEIPT_VERSION,
        "ready": review["verdict"] == "APPROVE",
        "repo_snapshots": snapshots,
        "repositories": repositories,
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
