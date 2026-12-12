#!/usr/bin/env python3
"""Deterministic guards and coordinator plans for federated Lite workspaces."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from cli_stdio import configure_utf8_stdio

try:
    import workflow as lifecycle
    import adaptive
    from workflow import (
        WorkflowError,
        ReviewScopeDrift,
        archive_preflight,
        artifact_receipt,
        completed_archive_preflight,
        feature_name,
        markdown_table_rows,
        read_regular,
        spec_contract,
        spec_receipt,
        validate_tasks,
    )
except ImportError:  # pragma: no cover
    from scripts import workflow as lifecycle
    from scripts import adaptive
    from scripts.workflow import (
        WorkflowError,
        ReviewScopeDrift,
        archive_preflight,
        artifact_receipt,
        completed_archive_preflight,
        feature_name,
        markdown_table_rows,
        read_regular,
        spec_contract,
        spec_receipt,
        validate_tasks,
    )


REPO_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
EMPTY_LIST_VALUES = {"", "-", "—", "none", "None", "N/A"}
OVERVIEW_HEADINGS = (
    "背景、目标与范围",
    "总体架构",
    "仓库职责与依赖",
    "跨仓接口与数据契约",
    "端到端业务流程",
    "状态、数据归属与一致性",
    "兼容、发布与回滚",
    "稳定性、安全与可观测性",
    "跨仓验收标准",
    "Repo Handoff",
    "已确认决策与非目标",
)


class WorkspaceError(ValueError):
    """Raised when a Lite workspace violates its public contract."""


def workspace_root(value: str | Path) -> Path:
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        raise WorkspaceError("workspace root is not a directory")
    marker = root / "helixharness.workspace.yaml"
    if marker.is_symlink() or not marker.is_file():
        raise WorkspaceError("helixharness.workspace.yaml is missing or unsafe")
    return root


def _path_without_symlinks(base: Path | None, value: Path, label: str) -> Path:
    """Resolve an explicit path while rejecting every traversed symlink."""
    if value.is_absolute():
        current = Path(value.anchor)
        parts = value.parts[1:]
    else:
        if base is None:
            raise WorkspaceError(f"{label} has no base directory")
        current = base
        parts = value.parts
    for part in parts:
        if part in {"", "."}:
            continue
        if part == "..":
            current = current.parent
            continue
        current /= part
        if os.path.lexists(current) and current.is_symlink():
            raise WorkspaceError(f"{label} traverses a symlink")
    return current


def _yaml_scalar(value: str) -> str:
    value = value.split(" #", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def load_registry(root: str | Path) -> dict[str, Path]:
    """Load the bounded repos.<key>.path contract without a YAML dependency."""
    root = workspace_root(root)
    text = read_regular(root / "helixharness.workspace.yaml", "helixharness.workspace.yaml")
    repos: dict[str, Path] = {}
    seen_keys: set[str] = set()
    in_repos = False
    current: str | None = None
    current_path: str | None = None

    def finish_current() -> None:
        nonlocal current, current_path
        if current is None:
            return
        if current_path is None:
            raise WorkspaceError(f"repo {current} has no path")
        raw_path = Path(current_path).expanduser()
        candidate = _path_without_symlinks(
            None if raw_path.is_absolute() else root,
            raw_path,
            f"repo {current} path",
        )
        target = candidate.resolve()
        if not target.is_dir():
            raise WorkspaceError(f"repo {current} path is missing or unsafe")
        if target == root:
            raise WorkspaceError(
                f"repo {current} path cannot be the workspace root"
            )
        if target in repos.values():
            raise WorkspaceError(f"repo {current} duplicates another repo path")
        repos[current] = target
        current = None
        current_path = None

    for raw in text.splitlines():
        if not in_repos:
            if re.fullmatch(r"repos:\s*(?:#.*)?", raw):
                in_repos = True
            continue
        if raw and not raw.startswith((" ", "\t", "#")):
            finish_current()
            break
        key_match = re.match(r"^  ([^\s:#][^:]*):\s*(?:#.*)?$", raw)
        if key_match:
            finish_current()
            key = _yaml_scalar(key_match.group(1))
            if not REPO_KEY.fullmatch(key):
                raise WorkspaceError(f"invalid repo key {key or '<empty>'}")
            if key in seen_keys:
                raise WorkspaceError(f"duplicate repo key {key}")
            seen_keys.add(key)
            current = key
            continue
        path_match = re.match(r"^    path:\s*(.*?)\s*$", raw)
        if path_match and current is not None:
            if current_path is not None:
                raise WorkspaceError(f"repo {current} has duplicate path")
            current_path = _yaml_scalar(path_match.group(1))
            if not current_path:
                raise WorkspaceError(f"repo {current} has empty path")
    else:
        if in_repos:
            finish_current()

    if not in_repos:
        raise WorkspaceError("helixharness.workspace.yaml has no repos mapping")
    if not repos:
        raise WorkspaceError("helixharness.workspace.yaml has no repos")
    return repos


def _feature_directory(root: Path, feature: str, state: str = "active") -> Path:
    directory = _path_without_symlinks(
        root,
        Path("docs") / "specs" / state / feature_name(feature),
        f"workspace {state} feature directory",
    )
    if not directory.is_dir():
        raise WorkspaceError(
            f"workspace {state} feature directory is missing or unsafe"
        )
    return directory


def _list_values(value: str, *, pattern: str, label: str) -> list[str]:
    if value in EMPTY_LIST_VALUES:
        return []
    values = re.findall(pattern, value)
    residue = re.sub(pattern, "", value)
    if re.sub(r"[\s,，、;；]", "", residue):
        raise WorkspaceError(f"{label} is invalid")
    return values


def _validate_repo_dag(repositories: list[dict[str, Any]]) -> None:
    names = {str(item["repo"]) for item in repositories}
    dependencies = {
        str(item["repo"]): [str(value) for value in item["depends_on"]]
        for item in repositories
    }
    for repo, required in dependencies.items():
        if repo in required:
            raise WorkspaceError(f"repo {repo} cannot depend on itself")
        unknown = sorted(set(required) - names)
        if unknown:
            raise WorkspaceError(
                f"repo {repo} depends on unknown repos: {', '.join(unknown)}"
            )

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(repo: str) -> None:
        if repo in visiting:
            raise WorkspaceError("workspace repository dependency graph has a cycle")
        if repo in visited:
            return
        visiting.add(repo)
        for dependency in dependencies[repo]:
            visit(dependency)
        visiting.remove(repo)
        visited.add(repo)

    for repo in sorted(names):
        visit(repo)


def validate_workspace_overview(
    root: str | Path,
    feature: str,
    stage: str,
    *,
    state: str = "active",
) -> dict[str, Any]:
    """Validate the one-file Workspace contract and return its static repo DAG."""
    root = workspace_root(root)
    registry = load_registry(root)
    directory = _feature_directory(root, feature, state)
    try:
        entries = sorted(path.name for path in directory.iterdir())
    except OSError as exc:
        raise WorkspaceError("workspace feature directory is unreadable") from exc
    spec_text = read_regular(directory / "spec.md", "workspace spec.md")
    spec = spec_contract(spec_text)
    try:
        mode = adaptive.workspace_mode(spec)
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc
    if mode == "adaptive":
        # The versioned delivery receipt is an intentional, adaptive-only
        # companion artifact; strict roots keep the one-spec.md rule.
        allowed = list(adaptive.ADAPTIVE_ROOT_ARTIFACTS)
        unexpected = sorted(set(entries) - set(allowed))
        if unexpected:
            raise WorkspaceError(
                "adaptive Workspace feature directory contains unexpected "
                "artifacts: " + ", ".join(unexpected)
            )
    elif entries != ["spec.md"]:
        raise WorkspaceError(
            "Workspace Lite feature directory must contain only spec.md"
        )
    expected = {
        "feature": feature,
        "execution_scope": "workspace",
        "testing_seam_confirmed": "true",
    }
    for field, value in expected.items():
        if spec.get(field) != value:
            raise WorkspaceError(f"workspace spec.md has invalid {field}")
    statuses = {
        "propose": {"planning", "ready"},
        "apply": {"ready", "applying", "implemented"},
        "archive": {"implemented", "completed"},
        "completed": {"completed"},
    }
    if stage not in statuses:
        raise WorkspaceError("workspace validation stage is invalid")
    if spec.get("status") not in statuses[stage]:
        raise WorkspaceError(f"workspace spec.md status is invalid for {stage}")

    for heading in OVERVIEW_HEADINGS:
        if not re.search(
            rf"(?m)^##[ \t]+(?:\d+\.[ \t]+)?{re.escape(heading)}[ \t]*$",
            spec_text,
        ):
            raise WorkspaceError(
                f"workspace spec.md is missing required section {heading}"
            )
    mermaid_blocks = re.findall(
        r"```mermaid\s*\n(.*?)```", spec_text, flags=re.DOTALL | re.IGNORECASE
    )
    if not any(
        re.search(r"(?m)^\s*(?:flowchart|graph)\b", block)
        for block in mermaid_blocks
    ):
        raise WorkspaceError(
            "workspace spec.md is missing a Mermaid architecture diagram"
        )
    if not any(
        re.search(r"(?m)^\s*sequenceDiagram\b", block)
        for block in mermaid_blocks
    ):
        raise WorkspaceError(
            "workspace spec.md is missing a Mermaid sequence diagram"
        )
    contract_ids = sorted(
        set(re.findall(r"(?m)^###[ \t]+(C-[0-9]+)\b", spec_text))
    )
    if not contract_ids:
        raise WorkspaceError("workspace spec.md has no cross-repo contract IDs")

    try:
        _, rows = markdown_table_rows(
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
        raise WorkspaceError(str(exc)) from exc
    repositories: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        repo = row["repo"]
        if repo not in registry:
            raise WorkspaceError(
                f"workspace repository {repo or '<empty>'} "
                "is not in helixharness.workspace.yaml"
            )
        if repo in seen:
            raise WorkspaceError(f"workspace repository {repo} is duplicated")
        seen.add(repo)
        repo_mode = row["mode"]
        if repo_mode not in {"write", "read"}:
            raise WorkspaceError(f"workspace repository {repo} has invalid mode")
        if not row["responsibility"]:
            raise WorkspaceError(
                f"workspace repository {repo} has empty responsibility"
            )
        depends_on = _list_values(
            row["depends on"],
            pattern=r"[A-Za-z0-9][A-Za-z0-9._-]*",
            label=f"repo {repo} dependencies",
        )
        refs = _list_values(
            row["contract refs"],
            pattern=r"C-[0-9]+",
            label=f"repo {repo} contract refs",
        )
        if not refs or not set(refs).issubset(contract_ids):
            raise WorkspaceError(
                f"repo {repo} has unknown or empty contract refs"
            )
        if not re.search(
            rf"(?m)^###[ \t]+{re.escape(repo)}[ \t]*$", spec_text
        ):
            raise WorkspaceError(
                f"workspace spec.md has no Repo Handoff for {repo}"
            )
        repositories.append(
            {
                "contract_refs": refs,
                "depends_on": depends_on,
                "mode": repo_mode,
                "path": str(registry[repo]),
                "repo": repo,
                "responsibility": row["responsibility"],
            }
        )
    _validate_repo_dag(repositories)
    return {
        "feature": feature,
        "repositories": repositories,
        "repos": [str(item["repo"]) for item in repositories],
        "spec_receipt_sha256": spec_receipt(spec_text),
        "stage": stage,
        "status": spec.get("status"),
        "workspace_mode": mode,
    }


def _execution_batches(repositories: list[dict[str, Any]]) -> list[list[str]]:
    remaining = {
        str(item["repo"]): set(item["depends_on"]) for item in repositories
    }
    batches: list[list[str]] = []
    completed: set[str] = set()
    order = [str(item["repo"]) for item in repositories]
    while remaining:
        batch = [
            repo
            for repo in order
            if repo in remaining and remaining[repo] <= completed
        ]
        if not batch:
            raise WorkspaceError(
                "workspace repository dependency graph has a cycle"
            )
        batches.append(batch)
        completed.update(batch)
        for repo in batch:
            remaining.pop(repo)
    return batches


def _repo_job_id(command: str, repo: str) -> str:
    """Return a stable Codex-safe identity without trusting registry spelling."""
    prefix = f"workspace_{command}_"
    digest = hashlib.sha256(repo.encode("ascii")).hexdigest()[:10]
    slug = re.sub(r"[^a-z0-9]+", "_", repo.lower()).strip("_") or "repo"
    slug = slug[: 64 - len(prefix) - len(digest) - 1].rstrip("_") or "repo"
    return f"{prefix}{slug}_{digest}"


def _validate_repo_identity(
    repo_root: Path,
    feature: str,
    expected_repo: str,
    workspace_receipt: str,
    *,
    state: str = "active",
) -> None:
    if state not in {"active", "completed"}:
        raise WorkspaceError("repo identity state is invalid")
    directory = _path_without_symlinks(
        repo_root,
        Path("docs") / "specs" / state / feature_name(feature),
        f"repo {expected_repo} {state} feature directory",
    )
    spec = spec_contract(
        read_regular(directory / "spec.md", f"repo {expected_repo} spec.md")
    )
    if spec.get("execution_scope") != "single":
        raise WorkspaceError(
            f"repo {expected_repo} spec.md must declare execution_scope: single"
        )
    if spec.get("workspace_repo") != expected_repo:
        raise WorkspaceError(
            f"repo {expected_repo} spec.md has invalid workspace_repo"
        )
    if spec.get("workspace_contract_sha256") != workspace_receipt:
        raise WorkspaceError(
            f"repo {expected_repo} spec.md workspace contract receipt is stale"
        )


def workspace_revision_context(
    repo_root: Path, feature: str, source: str
) -> dict[str, Any] | None:
    """Recognize only an explicit, registry-owned Workspace source for this child."""
    source_path = Path(os.path.abspath(repo_root / Path(source).expanduser()))
    if tuple(source_path.parts[-5:]) != (
        "docs", "specs", "active", feature_name(feature), "spec.md"
    ):
        return None
    root = source_path.parents[4]
    if not os.path.lexists(root / "helixharness.workspace.yaml"):
        return None
    overview = validate_workspace_overview(root, feature, "propose")
    owners = [
        item for item in overview["repositories"]
        if Path(str(item["path"])) == repo_root.resolve()
    ]
    if len(owners) != 1:
        raise WorkspaceError("Workspace source does not own this repository")
    owner = str(owners[0]["repo"])
    completed = _path_without_symlinks(
        repo_root, Path("docs/specs/completed") / feature, "completed child feature"
    )
    if os.path.lexists(completed):
        raise WorkspaceError("Workspace revision cannot reopen an archived child")
    directory = _path_without_symlinks(
        repo_root, Path("docs/specs/active") / feature, "active child feature"
    )
    if not (directory / "spec.md").exists():
        return None
    spec = spec_contract(read_regular(directory / "spec.md", "spec.md"))
    if (
        spec.get("feature") != feature
        or spec.get("execution_scope") != "single"
        or spec.get("workspace_repo") != owner
        or not re.fullmatch(r"[0-9a-f]{64}", spec.get("workspace_contract_sha256", ""))
    ):
        raise WorkspaceError("Workspace revision child identity is invalid")
    if spec.get("status") not in {"planning", "ready", "applying", "implemented"}:
        raise WorkspaceError("Workspace revision child stage is invalid")
    receipt = str(overview["spec_receipt_sha256"])
    key = hashlib.sha256(
        f"workspace-contract-revision\n{feature}\n{owner}\n{receipt}".encode("utf-8")
    ).hexdigest()
    repair = lifecycle._repair_state(repo_root, feature)
    unfinished = repair is not None and repair["status"] == "in_progress"
    if unfinished and repair["repair_key"] != key:
        raise WorkspaceError("another child revision is already in progress")
    apply_path = lifecycle._state_path(repo_root, feature, "apply-state.json")
    required = (
        spec["workspace_contract_sha256"] != receipt
        or unfinished
        or (spec["status"] == "planning" and os.path.lexists(apply_path))
    )
    return {
        "required": required,
        "workspace_root": str(root),
        "repo": owner,
        "source": str(source_path),
        "source_sha256": receipt,
        "repair_key": key,
        "repair_kind": "contract_amendment",
        "child_status": spec["status"],
    }


def begin_repo_revision(
    root: str | Path, feature: str, repo: str, expected_workspace_receipt: str
) -> dict[str, Any]:
    """Lock a child revision using the current root contract, preserving Apply state."""
    root = workspace_root(root)
    registry = load_registry(root)
    if repo not in registry:
        raise WorkspaceError("Workspace revision repository is not registered")
    source = root / "docs/specs/active" / feature_name(feature) / "spec.md"
    context = workspace_revision_context(registry[repo], feature, str(source))
    if context is None or context["source_sha256"] != expected_workspace_receipt:
        raise WorkspaceError("Workspace revision source receipt changed")
    old_repair = lifecycle._repair_state(registry[repo], feature)
    if not context["required"] and (
        old_repair is None or old_repair["repair_key"] != context["repair_key"]
    ):
        raise WorkspaceError("Workspace contract is already bound")
    facts = lifecycle._repair_preflight(registry[repo], feature)
    result = lifecycle.begin_repair(
        registry[repo], feature,
        repair_key=context["repair_key"],
        source_sha256=context["source_sha256"],
        repair_kind="contract_amendment",
        expected_spec_receipt=facts["spec_receipt_sha256"],
        expected_tasks_receipt=facts["tasks_receipt_sha256"] or "absent",
        workspace_contract={"repo": repo, "sha256": context["source_sha256"]},
    )
    return {**context, **result}


def workspace_execution_plan(
    root: str | Path, feature: str, command: str, *, commit_option: str | None = None,
    allow_review_choice: bool = False
) -> dict[str, Any]:
    """Build jobs that invoke each repo's complete Single Lite command."""
    if command not in {"propose", "apply", "archive"}:
        raise WorkspaceError("workspace command is invalid")
    if commit_option not in {None, "--commit", "--no-commit"}:
        raise WorkspaceError("archive commit option is invalid")
    if commit_option is not None and command != "archive":
        raise WorkspaceError("commit options require archive")
    if allow_review_choice and command != "archive":
        raise WorkspaceError("review choice requires archive")
    overview = validate_workspace_overview(root, feature, command)
    resolved_root = Path(str(root)).resolve()
    workspace_feature_root = (
        resolved_root
        / "docs"
        / "specs"
        / "active"
        / feature_name(feature)
    )
    plugin_root = Path(__file__).resolve().parents[1]
    quoted_feature = shlex.quote(feature)
    if overview.get("workspace_mode") == "adaptive":
        return _adaptive_execution_plan(
            overview, resolved_root, feature, command,
            commit_option=commit_option,
        )
    repo_results: dict[str, Any] = {}
    jobs: list[dict[str, Any]] = []
    for item in overview["repositories"]:
        repo = str(item["repo"])
        repo_root = Path(str(item["path"]))
        revision = None
        if command == "propose":
            revision = workspace_revision_context(
                repo_root, feature, str(workspace_feature_root / "spec.md")
            )
            if revision is not None and not revision["required"] and revision["child_status"] != "planning":
                repo_results[repo] = validate_tasks(repo_root, feature, "apply")
                continue
        if command == "apply":
            try:
                _validate_repo_identity(
                    repo_root,
                    feature,
                    repo,
                    str(overview["spec_receipt_sha256"]),
                )
                repo_results[repo] = validate_tasks(repo_root, feature, "apply")
                child_spec = spec_contract(read_regular(
                    repo_root / "docs/specs/active" / feature_name(feature) / "spec.md",
                    f"repo {repo} spec.md",
                ))
                if child_spec.get("status") in {"implemented", "completed"}:
                    try:
                        completed_result = archive_preflight(
                            repo_root, feature, allow_review_acceptance=False
                        )
                    except (WorkflowError, OSError):
                        # Single Apply owns recovery of invalid/missing Evidence.
                        # Identity, Tasks and the original baseline passed above.
                        pass
                    else:
                        repo_results[repo] = completed_result
                        continue
            except (WorkflowError, OSError) as exc:
                raise WorkspaceError(
                    f"repo {repo} Single Lite artifacts are invalid: {exc}"
                ) from exc
        elif command == "archive":
            active = (
                repo_root / "docs" / "specs" / "active" / feature_name(feature)
            )
            completed = (
                repo_root
                / "docs"
                / "specs"
                / "completed"
                / feature_name(feature)
            )
            try:
                if (
                    active.is_dir()
                    and not active.is_symlink()
                    and not os.path.lexists(completed)
                ):
                    _validate_repo_identity(
                        repo_root,
                        feature,
                        repo,
                        str(overview["spec_receipt_sha256"]),
                    )
                    try:
                        repo_results[repo] = archive_preflight(
                            repo_root, feature, allow_review_acceptance=allow_review_choice
                        )
                    except ReviewScopeDrift as exc:
                        if not allow_review_choice or exc.finalizing or overview["status"] == "completed":
                            raise
                        repo_results[repo] = exc.choice
                elif (
                    completed.is_dir()
                    and not completed.is_symlink()
                    and not os.path.lexists(active)
                ):
                    _validate_repo_identity(
                        repo_root,
                        feature,
                        repo,
                        str(overview["spec_receipt_sha256"]),
                        state="completed",
                    )
                    repo_results[repo] = completed_archive_preflight(
                        repo_root, feature
                    )
                    continue
                else:
                    raise WorkflowError(
                        "active/completed feature location is ambiguous"
                    )
            except (WorkflowError, OSError) as exc:
                raise WorkspaceError(
                    f"repo {repo} Single Lite archive is invalid: {exc}"
                ) from exc
        arguments = shlex.join([feature, *([commit_option] if commit_option else [])])
        completion_check: dict[str, Any]
        if command == "propose":
            completion_check = {
                "command": "validate-tasks",
                "stage": "apply" if revision is not None and revision["required"] else "propose",
            }
        elif command == "apply":
            completion_check = {"command": "archive-preflight"}
        else:
            completion_check = {
                "command": "archive-code-scope",
                "completed": True,
            }
        artifact_state = "completed" if command == "archive" else "active"
        artifact_root = (
            repo_root
            / "docs"
            / "specs"
            / artifact_state
            / feature_name(feature)
        )
        expected_artifacts = [
            str(artifact_root / name)
            for name in ("spec.md", "tasks.md", "verify-report.md")
            if command != "propose" or name != "verify-report.md"
        ]
        job_id = _repo_job_id(command, repo)
        job: dict[str, Any] = {
            "arguments": arguments,
            "command": f"/helix:{command} {arguments}",
            "completion_check": completion_check,
            "cwd": str(repo_root),
            "delegation_policy": "may_delegate" if command == "apply" else "leaf",
            "depends_on": list(item["depends_on"]),
            "expected_artifacts": expected_artifacts,
            "expected_execution_scope": "single",
            "expected_result": {
                "job_id": job_id,
                "repo": repo,
                "stage": command,
                "status": "completed",
                "workflow": f"workflows/single/{command}.md",
            },
            "expected_workflow": f"workflows/single/{command}.md",
            "forbidden_scope": [
                str(workspace_feature_root),
                *[
                    str(Path(str(other["path"])))
                    for other in overview["repositories"]
                    if str(other["repo"]) != repo
                ],
            ],
            "interaction_mode": "host_native",
            "job_id": job_id,
            "mode": str(item["mode"]),
            "ownership_root": str(repo_root),
            "prompt_source": f"commands/{command}.md",
            "read_scope": [
                str(plugin_root),
                str(resolved_root / "helixharness.workspace.yaml"),
                str(workspace_feature_root / "spec.md"),
                str(repo_root),
                *[
                    str(Path(str(dependency["path"])))
                    for dependency in overview["repositories"]
                    if command in {"apply", "archive"}
                    and dependency["repo"] in item["depends_on"]
                ],
            ],
            "repo": repo,
            "stage": command,
            "unavailable_fallback": "serial_inline_same_command_contract",
            "validation": completion_check,
            "write_scope": [str(repo_root)],
        }
        if command == "propose":
            if revision is not None and revision["required"]:
                job["workspace_revision"] = revision
            source = (
                resolved_root
                / "docs"
                / "specs"
                / "active"
                / feature_name(feature)
                / "spec.md"
            )
            arguments = (
                f"{quoted_feature} {shlex.quote(str(source))}"
            )
            job.update(
                {
                    "arguments": arguments,
                    "command": f"/helix:propose {arguments}",
                    "source": str(source),
                    "workspace_contract_sha256": str(
                        overview["spec_receipt_sha256"]
                    ),
                }
            )
        jobs.append(job)
    batches = _execution_batches(overview["repositories"])
    if command == "archive":
        batches = list(reversed(batches))
    pending_repos = {job["repo"] for job in jobs}
    batches = [pending for batch in batches
               if (pending := [repo for repo in batch if repo in pending_repos])]
    return {
        **overview,
        "batches": batches,
        "command": command,
        "jobs": jobs,
        "repo_results": repo_results,
    }


def _adaptive_execution_plan(
    overview: dict[str, Any],
    resolved_root: Path,
    feature: str,
    command: str,
    *,
    commit_option: str | None = None,
) -> dict[str, Any]:
    """Plan adaptive execution without dispatching per-repo Single Apply.

    Repositories stay the write and archive boundary; the main agent works
    across repos in one context. Propose generates each repo's clause-bound
    spec/tasks. Apply and Archive both consume the single read-only
    delivery verdict so every entry point agrees on the next step.
    """
    if command == "propose":
        return _adaptive_propose_plan(overview, resolved_root, feature)
    verdict = adaptive.delivery_verdict(resolved_root, feature)
    repo_results = {
        repo: {key: value for key, value in child.items()}
        for repo, child in verdict["children"].items()
    }
    common: dict[str, Any] = {
        **overview,
        "command": command,
        "execution": "adaptive_main_agent",
        "jobs": [],
        "repo_results": repo_results,
        "delivery_phase": verdict["phase"],
        "issues": verdict["issues"],
        "ready": bool(verdict["ready"]),
        **({"delivery_receipt": verdict["delivery_receipt"]} if verdict.get("delivery_receipt") else {}),
    }
    if command == "apply":
        # Apply owns the receipt. It may resume while some children are
        # already archived: those keep their frozen evidence and are not
        # reopened; only pending scope is revalidated.
        lease = adaptive.writer_lease_state(resolved_root, feature)
        return {
            **common,
            "batches": [],
            "writer_lease": lease,
            "stale_snapshot_repos": verdict.get("stale_snapshot_repos", []),
            "pending_repos": verdict.get("pending_repos", []),
            "may_write": verdict["phase"] in {adaptive.NEEDS_APPLY, adaptive.NEEDS_REVALIDATION}
            and lease.get("status") != "held",
        }
    # Archive: per-repo moves are allowed while evidence is valid; the root
    # move requires ROOT_ARCHIVABLE.
    batches = _execution_batches(overview["repositories"])
    batches = list(reversed(batches))
    pending = set(verdict.get("pending_repos", []))
    batches = [
        [repo for repo in batch if repo in pending]
        for batch in batches
    ]
    batches = [batch for batch in batches if batch]
    return {
        **common,
        "batches": batches,
        "pending_repos": verdict.get("pending_repos", []),
        "unanswered_delivery_repos": verdict.get("unanswered_delivery_repos", []),
        "root_movable": verdict["phase"] == adaptive.ROOT_ARCHIVABLE,
        **({"commit_option": commit_option} if commit_option else {}),
    }


def _adaptive_propose_plan(
    overview: dict[str, Any], resolved_root: Path, feature: str
) -> dict[str, Any]:
    """Propose keeps one bound Single Propose per repo.

    The binding is clause-level (assessment P1-3): each child stores the
    digest of the root clauses it references plus the global-constraint
    digest, so a change exclusive to one repo does not force unrelated
    repos back through Propose.
    """
    workspace_feature_root = (
        resolved_root / "docs" / "specs" / "active" / feature_name(feature)
    )
    spec_text = read_regular(
        workspace_feature_root / "spec.md", "workspace spec.md"
    )
    clauses = adaptive.spec_clauses(spec_text)
    global_digest = _global_constraint_digest(spec_text)
    repo_results: dict[str, Any] = {}
    jobs: list[dict[str, Any]] = []
    for item in overview["repositories"]:
        repo = str(item["repo"])
        repo_root = Path(str(item["path"]))
        clause_set = adaptive.clause_digest(clauses, list(item["contract_refs"]))
        revision = _adaptive_child_revision(
            repo_root, feature, repo, clause_set, global_digest
        )
        if not revision["required"]:
            repo_results[repo] = {
                "binding": "current",
                "clause_sha256": clause_set,
                "global_sha256": global_digest,
                **_adaptive_child_status(repo_root, feature),
            }
            continue
        arguments = f"{shlex.quote(feature)} {shlex.quote(str(workspace_feature_root / 'spec.md'))}"
        job_id = _repo_job_id("propose", repo)
        completion_check = {
            "command": "validate-adaptive-child",
            "stage": "apply" if revision["started"] else "propose",
            "repo_path": str(repo_root),
        }
        job: dict[str, Any] = {
            "arguments": arguments,
            "command": f"/helix:propose {arguments}",
            "completion_check": completion_check,
            "cwd": str(repo_root),
            "delegation_policy": "leaf",
            "depends_on": list(item["depends_on"]),
            "adaptive_binding_reason": revision["reason"],
            "expected_execution_scope": "adaptive_child",
            "expected_result": {
                "job_id": job_id,
                "repo": repo,
                "stage": "propose",
                "status": "completed",
                "workflow": "workflows/single/propose.md",
            },
            "expected_workflow": "workflows/single/propose.md",
            "forbidden_scope": [
                str(workspace_feature_root),
                *[
                    str(Path(str(other["path"])))
                    for other in overview["repositories"]
                    if str(other["repo"]) != repo
                ],
            ],
            "interaction_mode": "host_native",
            "job_id": job_id,
            "mode": str(item["mode"]),
            "ownership_root": str(repo_root),
            "prompt_source": "commands/propose.md",
            "read_scope": [
                str(resolved_root / "helixharness.workspace.yaml"),
                str(workspace_feature_root / "spec.md"),
                str(repo_root),
            ],
            "repo": repo,
            "stage": "propose",
            "unavailable_fallback": "serial_inline_same_command_contract",
            "validation": completion_check,
            "write_scope": [str(repo_root)],
            "adaptive_binding": {
                "clause_sha256": clause_set,
                "global_sha256": global_digest,
                "contract_refs": list(item["contract_refs"]),
                "workspace_root": str(resolved_root),
            },
        }
        jobs.append(job)
    batches = _execution_batches(overview["repositories"])
    pending_repos = {job["repo"] for job in jobs}
    batches = [pending for batch in batches
               if (pending := [repo for repo in batch if repo in pending_repos])]
    return {
        **overview,
        "batches": batches,
        "command": "propose",
        "jobs": jobs,
        "repo_results": repo_results,
    }


def _global_constraint_digest(spec_text: str) -> str:
    """Digest of the root sections that bind every participating repo.

    Compatibility/rollback, state ownership, stability/security and the
    acceptance table are global constraints (proposal section 4.3): a
    change there widens the impact to all repos.
    """
    sections: list[str] = []
    for heading in (
        "状态、数据归属与一致性",
        "兼容、发布与回滚",
        "稳定性、安全与可观测性",
        "跨仓验收标准",
        "已确认决策与非目标",
    ):
        match = re.search(
            rf"(?ms)^##[ \t]+{re.escape(heading)}[ \t]*\n(.*?)(?=^##[ \t]+|\Z)",
            spec_text,
        )
        if match:
            sections.append(f"## {heading}\n{match.group(1).strip()}\n")
    return artifact_receipt("\n".join(sections))


def _adaptive_child_status(repo_root: Path, feature: str) -> dict[str, Any]:
    spec_path = (
        repo_root / "docs" / "specs" / "active" / feature_name(feature) / "spec.md"
    )
    if not spec_path.is_file():
        return {"child_status": "missing"}
    spec = spec_contract(read_regular(spec_path, "spec.md"))
    return {"child_status": spec.get("status")}


def _adaptive_child_revision(
    repo_root: Path,
    feature: str,
    repo: str,
    clause_set: str,
    global_digest: str,
) -> dict[str, Any]:
    """Decide whether a child must rebind, on clause-level terms only.

    ``required`` is true when the child has never been bound, or when the
    clauses it references (or a global constraint) actually changed. A
    sibling repo's exclusive clause change leaves this child untouched.
    """
    active = repo_root / "docs" / "specs" / "active" / feature_name(feature)
    completed = repo_root / "docs" / "specs" / "completed" / feature_name(feature)
    if os.path.lexists(completed) and not os.path.lexists(active):
        raise WorkspaceError(
            f"repo {repo} adaptive revision cannot reopen an archived child"
        )
    spec_path = active / "spec.md"
    if not spec_path.is_file():
        return {"required": True, "started": False, "reason": "child is unbound"}
    spec = spec_contract(read_regular(spec_path, "spec.md"))
    if (
        spec.get("feature") != feature
        or spec.get("execution_scope") not in {"single", "adaptive_child"}
        or spec.get("workspace_repo") != repo
    ):
        raise WorkspaceError(f"repo {repo} adaptive child identity is invalid")
    if spec.get("status") not in {"planning", "ready", "applying", "implemented"}:
        raise WorkspaceError(f"repo {repo} adaptive child stage is invalid")
    bound_clause = spec.get("workspace_clause_sha256", "")
    bound_global = spec.get("workspace_global_sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", bound_clause) or not re.fullmatch(
        r"[0-9a-f]{64}", bound_global
    ):
        return {"required": True, "started": False, "reason": "binding is absent or malformed"}
    if bound_clause == clause_set and bound_global == global_digest:
        return {"required": False, "started": False, "reason": "binding is current"}
    started = spec.get("status") in {"applying", "implemented"} or os.path.lexists(
        repo_root / ".helixharness" / "workflow" / feature_name(feature) / "apply-state.json"
    )
    return {
        "required": True,
        "started": started,
        "reason": "referenced clauses changed"
        if bound_clause != clause_set
        else "global constraints changed",
    }


def _reject_frozen_child_plugins(repo_root: Path, feature: str) -> None:
    """Reject adaptive Apply when a child has frozen single-repo plugin flows.

    The first version takes the strict path explicitly instead of silently
    skipping plugin gates.
    """
    lock = (
        repo_root
        / ".helixharness"
        / "workflow-plugins"
        / "features"
        / feature_name(feature)
        / "plan.json"
    )
    if lock.is_file():
        raise WorkspaceError(
            "adaptive Apply cannot run over a frozen single-repo plugin "
            "workflow; use strict mode for this requirement"
        )


def workspace_archive_preflight(
    root: str | Path, feature: str, *, allow_review_choice: bool = False
) -> dict[str, Any]:
    root = workspace_root(root)
    completed = _path_without_symlinks(
        root,
        Path("docs") / "specs" / "completed" / feature_name(feature),
        "workspace completed feature destination",
    )
    if not completed.parent.is_dir():
        raise WorkspaceError(
            "workspace completed feature parent is missing or unsafe"
        )
    if os.path.lexists(completed):
        raise WorkspaceError("workspace completed feature already exists")
    result = workspace_execution_plan(
        root, feature, "archive", allow_review_choice=allow_review_choice
    )
    if result.get("workspace_mode") == "adaptive":
        # The adaptive plan already carries the single delivery verdict. Do
        # not overwrite it with the strict pending_review_repos computation:
        # "may start per-repo archiving" and "may move the root" differ.
        phase = result["delivery_phase"]
        return {
            **result,
            "archive_state": "ready" if result.get("root_movable") else "finalizing",
            "ready": phase in {adaptive.ARCHIVE_IN_PROGRESS, adaptive.ROOT_ARCHIVABLE},
            "root_movable": result.get("root_movable", False),
        }
    pending = sorted(repo for repo, check in result["repo_results"].items()
                     if check.get("decision_needed") == "review_scope_changed")
    return {
        **result,
        "archive_state": (
            "ready" if result["status"] == "implemented" else "finalizing"
        ),
        "ready": not pending,
        "pending_review_repos": pending,
        **({"decision_needed": "review_scope_changed"} if pending else {}),
    }


def workspace_completed_preflight(
    root: str | Path, feature: str
) -> dict[str, Any]:
    root = workspace_root(root)
    active = _path_without_symlinks(
        root,
        Path("docs") / "specs" / "active" / feature_name(feature),
        "workspace active feature location",
    )
    if os.path.lexists(active):
        raise WorkspaceError("workspace active feature still exists")
    overview = validate_workspace_overview(
        root, feature, "completed", state="completed"
    )
    if overview.get("workspace_mode") == "adaptive":
        # Respect the inner verdict: a REJECT review or a missing required
        # focus makes the archived root invalid, never ready=true.
        verdict = adaptive.delivery_verdict(root, feature, state="completed")
        if verdict["phase"] != adaptive.ARCHIVED:
            raise WorkspaceError(
                "archived adaptive delivery is invalid: "
                + ("; ".join(verdict["issues"]) or "evidence is not ready")
            )
        return {
            **overview,
            "archive_state": "completed",
            "ready": True,
            "repo_results": {
                repo: dict(child) for repo, child in verdict["children"].items()
            },
            "delivery_phase": verdict["phase"],
            "delivery_receipt": verdict["delivery_receipt"],
        }
    repo_results: dict[str, Any] = {}
    for item in overview["repositories"]:
        repo = str(item["repo"])
        try:
            _validate_repo_identity(
                Path(str(item["path"])),
                feature,
                repo,
                str(overview["spec_receipt_sha256"]),
                state="completed",
            )
            repo_results[repo] = completed_archive_preflight(
                Path(str(item["path"])), feature
            )
        except WorkflowError as exc:
            raise WorkspaceError(
                f"repo {repo} completed Single Lite archive is invalid: {exc}"
            ) from exc
    return {
        **overview,
        "archive_state": "completed",
        "ready": True,
        "repo_results": repo_results,
    }



def _command_validate(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    if args.stage == "propose":
        return validate_workspace_overview(root, args.feature, "propose")
    if args.stage == "apply":
        return workspace_execution_plan(root, args.feature, "apply")
    if args.stage == "archive":
        return workspace_archive_preflight(root, args.feature)
    return workspace_completed_preflight(root, args.feature)


def _command_plan(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    return workspace_execution_plan(
        root, args.feature, args.command_name, commit_option=args.commit_option,
        allow_review_choice=args.review_choice,
    )


def _command_archive(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    return workspace_archive_preflight(root, args.feature, allow_review_choice=args.review_choice)


def _command_completed(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    return workspace_completed_preflight(root, args.feature)


def _command_begin_revision(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    return begin_repo_revision(root, args.feature, args.repo, args.expected_workspace_receipt)


def _adaptive_overview(root: Path, feature: str, stage: str = "apply") -> dict[str, Any]:
    overview = validate_workspace_overview(root, feature, stage)
    if overview.get("workspace_mode") != "adaptive":
        raise WorkspaceError("this command requires adaptive mode")
    return overview


def _command_verdict(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    _adaptive_overview(root, args.feature, "completed" if args.completed else "archive")
    try:
        return adaptive.delivery_verdict(
            root, args.feature, state="completed" if args.completed else "active"
        )
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_begin_apply(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    overview = _adaptive_overview(root, args.feature)
    for item in overview["repositories"]:
        _reject_frozen_child_plugins(Path(str(item["path"])), args.feature)
    try:
        return adaptive.begin_apply(root, args.feature, overview["repositories"])
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_release_writer(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    _adaptive_overview(root, args.feature)
    try:
        return adaptive.release_writer(root, args.feature, confirm=args.confirm)
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_record_check(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    overview = _adaptive_overview(root, args.feature)
    repo = next(
        (item for item in overview["repositories"] if str(item["repo"]) == args.repo),
        None,
    )
    if repo is None:
        raise WorkspaceError(f"repo {args.repo} is not part of this Workspace")
    try:
        return adaptive.record_check(
            root, args.feature,
            ac=args.ac, repo=args.repo,
            command=list(args.command), cwd=Path(str(repo["path"])),
            environment=[part for part in (args.environment or "").split(",") if part.strip()],
            evidence=args.evidence,
            repositories=overview["repositories"],
        )
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_validate_child(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Public entry point for the minimal adaptive child handoff check."""
    validate_workspace_overview(root, args.feature, "propose")
    try:
        return adaptive.validate_adaptive_child(
            Path(args.repo_path), args.feature, workspace_root=root
        )
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_record_manual_check(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    overview = _adaptive_overview(root, args.feature)
    try:
        return adaptive.record_manual_check(
            root, args.feature,
            ac=args.ac, confirmed_by=args.confirmed_by, summary=args.summary,
            repositories=overview["repositories"],
        )
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_record_review(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    overview = _adaptive_overview(root, args.feature)
    snapshots, missing = adaptive.collect_snapshots(
        root, args.feature, overview["repositories"]
    )
    if missing:
        raise WorkspaceError(
            "cannot record a review before first baselines exist for: "
            + ", ".join(sorted(missing))
        )
    try:
        return adaptive.record_review(
            root, args.feature,
            mode=args.mode, verdict=args.verdict,
            snapshots=snapshots, reviewer=args.reviewer,
            reviewed_scope_sha256=args.reviewed_scope_sha256,
            source=args.source, risk=args.risk,
        )
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_seal_receipt(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Render the receipt from ledger facts; the agent cannot type verdicts.

    The receipt body is generated from the sealed ledger records and the
    current snapshots, so the Markdown can never claim more than the ledger
    proves. Re-sealing re-derives the same document from the same facts.
    """
    overview = _adaptive_overview(root, args.feature)
    try:
        return adaptive.seal_receipt(root, args.feature, overview["repositories"])
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_amend_receipt(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    overview = _adaptive_overview(root, args.feature)
    spec_text = read_regular(
        root / "docs" / "specs" / "active" / feature_name(args.feature) / "spec.md",
        "workspace spec.md",
    )
    contracts, acceptances = adaptive.receipt_contract_refs(spec_text)
    try:
        updated = read_regular(Path(args.updated_receipt), "updated delivery receipt")
    except WorkflowError as exc:
        raise WorkspaceError(str(exc)) from exc
    try:
        return adaptive.amend_adaptive_receipt(
            root, args.feature,
            updated_receipt=updated,
            expected_prior_sha256=args.expected_receipt_sha256,
            reason=args.reason,
            affected=adaptive.parse_affected_refs(args.affected),
            contracts=contracts,
            acceptances=acceptances,
        )
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_child_archived(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    overview = _adaptive_overview(root, args.feature, "archive")
    repo = next(
        (item for item in overview["repositories"] if str(item["repo"]) == args.repo),
        None,
    )
    if repo is None:
        raise WorkspaceError(f"repo {args.repo} is not part of this Workspace")
    try:
        return adaptive.record_child_archived(
            Path(str(repo["path"])), args.feature,
            receipt_sha256=args.receipt_sha256,
        )
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def _command_delivery_choice(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    overview = _adaptive_overview(root, args.feature, "archive")
    repo = next(
        (item for item in overview["repositories"] if str(item["repo"]) == args.repo),
        None,
    )
    if repo is None:
        raise WorkspaceError(f"repo {args.repo} is not part of this Workspace")
    try:
        return adaptive.record_delivery_choice(
            Path(str(repo["path"])), args.feature, choice=args.choice
        )
    except adaptive.AdaptiveError as exc:
        raise WorkspaceError(str(exc)) from exc


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--workspace-root", required=True)
    commands = root.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("workspace-validate")
    validate.add_argument("--feature", required=True)
    validate.add_argument(
        "--stage",
        choices=("propose", "apply", "archive", "completed"),
        required=True,
    )
    validate.set_defaults(handler=_command_validate)

    plan = commands.add_parser("workspace-plan")
    plan.add_argument("--feature", required=True)
    plan.add_argument(
        "--command",
        dest="command_name",
        choices=("propose", "apply", "archive"),
        required=True,
    )
    commit = plan.add_mutually_exclusive_group()
    commit.add_argument("--commit", dest="commit_option", action="store_const", const="--commit")
    commit.add_argument("--no-commit", dest="commit_option", action="store_const", const="--no-commit")
    plan.add_argument("--review-choice", action="store_true")
    plan.set_defaults(handler=_command_plan)

    revision = commands.add_parser("workspace-begin-revision")
    revision.add_argument("--feature", required=True)
    revision.add_argument("--repo", required=True)
    revision.add_argument("--expected-workspace-receipt", required=True)
    revision.set_defaults(handler=_command_begin_revision)

    verdict = commands.add_parser("workspace-delivery-verdict")
    verdict.add_argument("--feature", required=True)
    verdict.add_argument("--completed", action="store_true")
    verdict.set_defaults(handler=_command_verdict)

    begin_apply = commands.add_parser("workspace-begin-apply")
    begin_apply.add_argument("--feature", required=True)
    begin_apply.set_defaults(handler=_command_begin_apply)

    release = commands.add_parser("workspace-release-writer")
    release.add_argument("--feature", required=True)
    release.add_argument("--confirm", action="store_true")
    release.set_defaults(handler=_command_release_writer)

    check = commands.add_parser("workspace-record-check")
    check.add_argument("--feature", required=True)
    check.add_argument("--ac", required=True)
    check.add_argument("--repo", required=True)
    check.add_argument("--environment", default="")
    check.add_argument("--evidence", default="machine")
    check.add_argument("--command", nargs=argparse.REMAINDER, required=True,
                       metavar="COMMAND")
    check.set_defaults(handler=_command_record_check)

    manual = commands.add_parser("workspace-record-manual-check")
    manual.add_argument("--feature", required=True)
    manual.add_argument("--ac", required=True)
    manual.add_argument("--confirmed-by", required=True)
    manual.add_argument("--summary", required=True)
    manual.set_defaults(handler=_command_record_manual_check)

    review = commands.add_parser("workspace-record-review")
    review.add_argument("--feature", required=True)
    review.add_argument("--mode", default="independent_cross_repo")
    review.add_argument("--verdict", required=True, choices=("APPROVE", "REJECT"))
    review.add_argument("--reviewer", required=True)
    review.add_argument("--reviewed-scope-sha256", required=True)
    review.add_argument("--source", default="host", choices=("host", "human"))
    review.add_argument("--risk", default=None)
    review.set_defaults(handler=_command_record_review)

    child = commands.add_parser("validate-adaptive-child")
    child.add_argument("--feature", required=True)
    child.add_argument("--repo-path", required=True)
    child.set_defaults(handler=_command_validate_child)

    seal = commands.add_parser("workspace-seal-receipt")
    seal.add_argument("--feature", required=True)
    seal.set_defaults(handler=_command_seal_receipt)

    amend = commands.add_parser("workspace-amend-receipt")
    amend.add_argument("--feature", required=True)
    amend.add_argument("--updated-receipt", required=True)
    amend.add_argument("--expected-receipt-sha256", required=True)
    amend.add_argument("--reason", required=True)
    amend.add_argument("--affected", required=True)
    amend.set_defaults(handler=_command_amend_receipt)

    child_archived = commands.add_parser("workspace-child-archived")
    child_archived.add_argument("--feature", required=True)
    child_archived.add_argument("--repo", required=True)
    child_archived.add_argument("--receipt-sha256", required=True)
    child_archived.set_defaults(handler=_command_child_archived)

    delivery = commands.add_parser("workspace-delivery-choice")
    delivery.add_argument("--feature", required=True)
    delivery.add_argument("--repo", required=True)
    delivery.add_argument("--choice", required=True,
                         choices=("delivered", "deferred", "cancelled"))
    delivery.set_defaults(handler=_command_delivery_choice)

    archive = commands.add_parser("workspace-archive-preflight")
    archive.add_argument("--feature", required=True)
    archive.add_argument("--review-choice", action="store_true")
    archive.set_defaults(handler=_command_archive)

    completed = commands.add_parser("workspace-completed-preflight")
    completed.add_argument("--feature", required=True)
    completed.set_defaults(handler=_command_completed)
    return root


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    args = parser().parse_args(argv)
    try:
        payload = args.handler(workspace_root(args.workspace_root), args)
    except (WorkspaceError, WorkflowError) as exc:
        print(f"invalid Lite workspace: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
