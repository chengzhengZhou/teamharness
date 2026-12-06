# Global Knowledge Source Design

[中文](global-knowledge-design.zh-CN.md)

> Status: **P0–P4 are implemented.** The authoritative contract is `helixharness/reference/domain-knowledge-protocol.md`; this document keeps the design rationale, and the protocol wins wherever details such as subcommand arguments differ.

## 0. Background and goals

HelixHarness knowledge currently lives only in `docs/knowledge/` of a single repository or a Workspace root:

- `/helix:init --workspace` generates a service catalog, service graph and integration boundaries at the Workspace root (see [`init-workspace-bootstrap.md`](../helixharness/agents/init-workspace-bootstrap.md)), but the Workspace root need not be a Git repository, so this knowledge cannot be versioned or shared;
- Workspace Archive updates only each child repository's knowledge, so cross-repository knowledge is never maintained after generation;
- The [loading protocol](../helixharness/reference/loading-protocol.md) covers only `docs/harness/` and `docs/knowledge/` under the current root and has no way to reference external knowledge.

This design introduces a **global knowledge source**: a dedicated Git knowledge repository is the single source of truth for cross-system facts. Projects register it and pin a version, load it read-only and on demand, and on archive write knowledge suggestions to a new branch in the local knowledge repository for maintainers to review and merge.

**Goals**

1. One authoritative copy of global knowledge; projects reference it instead of copying it;
2. The knowledge version read for each feature is reproducible and covered by the Spec receipt;
3. Global knowledge evolves with features through a write-back loop;
4. Work continues in degraded mode when global knowledge is unavailable;
5. Projects without a registered source behave exactly as today.

**Non-goals**

- No new public commands (still nine);
- No automatic fetch, network access, commit, push or merge of the knowledge repository;
- The first release covers global knowledge only, not global harness constraints;
- The first release supports exactly one knowledge source;
- Telemetry and feedback never include knowledge content, item text or local paths.

## 1. Confirmed decisions

| # | Decision | Outcome | Rejected alternative and reason |
|---|---|---|---|
| 1 | Number of knowledge repositories | One for now; the manifest keeps a list shape, the script allows at most one | One per business domain: higher governance cost, can be added later |
| 2 | Include global harness constraints | Not yet; the repository reserves `harness/` but it is not read | Include now: requires Code Review and exception changes, too large for the first release |
| 3 | Default for `required` | `false`; degrade and continue when unavailable | Block by default: permission or network issues would block development |
| 4 | Write-back destination | After user confirmation, the script creates a branch in the local knowledge repository and writes files, without staging, committing or pushing | Patch only: maintainers must apply manually; `git worktree`: creates an extra directory users rarely find |
| 5 | Design document | This document, in English and Chinese | — |

## 2. Architecture

```text
┌──────── Global knowledge repository domain-knowledge (Git, owners, PR review) ────────┐
│ knowledge/  systems, flows, data ownership, glossary, ADRs (with index.md)            │
│ harness/    reserved, not read in the first release                                   │
└──────────▲───────────────────────────────────────┬────────────────────────────────────┘
 Archive    │ new branch + written files (no commit) │ read-only: git show <pinned>:<path>
 write-back │                                        │
┌──────────┴────────────────────────────────────────▼───────────────────────────────────┐
│                         scripts/knowledge_sources.py                                   │
│           resolve / index / read / pin / outbox / writeback / lint                     │
└──────────▲─────────────────────────────────────────────────────────────────────────────┘
┌──────────┴──────────── Business repository / Workspace root ────────────────────────────┐
│ docs/knowledge/external-sources.yaml  source registration and pin (in Git)             │
│ docs/harness/, docs/knowledge/         repository constraints and knowledge (unchanged) │
│ docs/specs/active/<f>/spec.md          "Knowledge references" section, receipt-covered  │
└─────────────────────────────────────────────────────────────────────────────────────────┘
Local: ~/.helixharness/knowledge/config.json (source → local path)
       ~/.helixharness/knowledge/outbox/     (write-back records and patches)
```

## 3. Layering and ownership

Rule: **knowledge lives where the fact is owned and changes.** Each fact has one authoritative body; everywhere else references it.

| Layer | Location | Content | Item IDs |
|---|---|---|---|
| Global knowledge | Knowledge repository `knowledge/` | System catalog and responsibilities, cross-system flows, data ownership, shared glossary, cross-system ADRs | `GK-<category>-NNN` |
| Repository constraints and knowledge | Business repository `docs/harness`, `docs/knowledge` | The repository's APIs, schema, domain model, internal flows, engineering rules | Unchanged |
| Workspace view | Workspace root `docs/knowledge` | Systems in this Workspace, referenced version, service-graph snapshot (derived) | No authoritative content |
| Feature | `docs/specs/active/<f>` | Contracts and decisions for this change | `AC-` / `D-` / `C-` |

- API contract bodies belong to the provider repository; global knowledge records only who calls whom, sync or async, and data ownership.
- Organization-wide engineering rules stay in each repository's `docs/harness` for the first release.

## 4. Knowledge repository specification

### 4.1 Layout

```text
domain-knowledge/
├── KNOWLEDGE.md            # schema_version, owners, layout, contribution guide
├── CODEOWNERS              # owners per directory
├── knowledge/
│   ├── index.md            # three-column index, same format as repository index.md
│   ├── system-catalog.yaml # system IDs, responsibilities, teams, repository identifiers (no local paths)
│   ├── systems/<system>.md
│   ├── flows/<flow>.md
│   ├── data/ownership.md
│   ├── glossary.md
│   └── decisions/ADR-NNNN-*.md
├── harness/                # reserved, not read in the first release
├── source-index.md         # SRC-NNN → repository identifier, relative path, commit
└── changelog.md            # added, corrected and deprecated items per merge
```

`knowledge/index.md` reuses the three-column format from §5 of the [loading protocol](../helixharness/reference/loading-protocol.md); load conditions read like "when order/order-service/fulfillment is involved".

### 4.2 Item format

```markdown
## GK-DATA-003 order-service exclusively writes order status
- Status: active        # active | inferred | disputed | candidate-deprecated | deprecated | superseded
- Confidence: high      # high | medium | low
- Systems: order-service, payment-service
- Sources: SRC-012, ADR-0007
- First recorded: 2026-03-02
- Last verified: 2026-11-18 (SRC-012@9c1e4b2)
- Owner: order-team
- Superseded by: —

Only order-service writes order.status; other systems subscribe to `OrderStatusChanged` and must not update it directly.
```

### 4.3 Quality gate

The knowledge repository CI runs `knowledge_sources.py lint --kb-root .`:

- Index format is valid, indexed files exist, and no leaf is left unindexed;
- Item IDs are unique, status and confidence use the defined enums, and `superseded` items point to their replacement;
- Source IDs resolve in `source-index.md`;
- No absolute local paths, credential-bearing URLs or broken relative links;
- Optional `--stale-days 180` lists items not verified within the period.

## 5. Project configuration

### 5.1 Registration (in Git): `docs/knowledge/external-sources.yaml`

Single repositories and Workspace roots use the same format. The file sits under `docs/knowledge/` as configuration, not an index leaf, and requires no change to the registry parser in `workspace.py`.

```yaml
version: 1
sources:
  - id: domain-kb
    remote: git@git.example.com:arch/domain-knowledge.git   # identity check only; no credentials
    ref: main
    pinned_commit: 9c1e4b2…          # full 40-character commit; empty means unpinned
    scope:                            # optional: load only the relevant subset
      systems: [order-service, payment-service]
    required: false                   # default false
```

In the first release, more than one entry in `sources` yields `invalid_manifest`.

### 5.2 Local mapping (not in Git): `~/.helixharness/knowledge/config.json`

```json
{ "sources": { "domain-kb": { "path": "/Users/me/src/domain-knowledge" } } }
```

- Set with `/helix:config --knowledge-source-path domain-kb=<path>`, consistent with telemetry and feedback configuration;
- The script compares the normalized remote of the local repository with the registered `remote` to prevent pointing at the wrong repository;
- Local paths are used only within the session and never written to repository files.

### 5.3 Initialization

`/helix:init` and `/helix:init --workspace` gain an optional `--knowledge-source id=<remote>[@ref]` parameter that generates the registration file. Without it nothing is generated and behavior is unchanged.

## 6. Runtime script: `scripts/knowledge_sources.py`

All reads use `git -C <local-path> show <commit>:<path>`, so they always read the pinned version and neither depend on nor modify the local working tree.

| Subcommand | Purpose |
|---|---|
| `resolve --repo-root R` | Source status, pinned commit, latest commit of `ref`, commits behind |
| `index --repo-root R [--commit C]` | Parsed rows of `knowledge/index.md` |
| `read --repo-root R --path P [--commit C]` | Reads only files indexed at that commit; per-read size limit, truncation flagged |
| `pin --repo-root R [--to <ref>]` | Updates `pinned_commit` only on user request; an ordinary business file change committed by the user |
| `spec-refs --repo-root R --spec S` | Parses the Spec "Knowledge references" so Apply and Archive read the recorded commit |
| `outbox --repo-root R --suggestions -` | Writes the write-back record and patch (§10.2); the suggestion JSON arrives on stdin |
| `writeback --repo-root R --suggestions - --confirmed` | Creates a branch in the local knowledge repository and writes files (§10.3) |
| `lint --kb-root K` | Knowledge repository quality checks (§4.3) |

`resolve` statuses:

| Status | Meaning | Handling |
|---|---|---|
| `ready` | Available | Load normally |
| `not_declared` | No registration file | Identical to current behavior |
| `not_configured` | No local path configured | Degrade, show the configuration command |
| `unavailable` | Local path missing or not a Git repository | Degrade |
| `identity_mismatch` | Local remote differs from the registration | Degrade and do not read the repository |
| `commit_missing` | Pinned commit absent locally | Degrade, suggest `git -C <path> fetch` |
| `unpinned` | No pin | Propose uses the latest `ref` commit and records the exact commit in the Spec |
| `invalid_manifest` | Malformed file or more than one source | Treated as unavailable; blocks when `required: true` |

Degraded mode means: declare "global knowledge unavailable: <reason>", continue with repository facts only, and mark cross-system facts as pending confirmation in the decision tree. Propose ends with `blocked + prerequisite_missing` only when a `required: true` source is unavailable.

## 7. Loading protocol changes

Changes to [`loading-protocol.md`](../helixharness/reference/loading-protocol.md):

**§1 General flow**: after reading the repository indexes, run `resolve`; for a `ready` source, read `knowledge/index.md` at the pinned commit and select leaves with the same three-column rules and `scope`. The load declaration becomes:

```text
Loaded: CLAUDE.md; docs/harness/index.md, docs/knowledge/index.md, api/index.md;
External: domain-kb@9c1e4b2 (knowledge/index.md, systems/order-service.md, data/ownership.md)
```

**§2 Stages**:

| Stage | Use of global knowledge |
|---|---|
| propose | Load by the systems and domains involved; record used items in the Spec "Knowledge references"; if the pin is behind `ref`, show a one-line notice without asking |
| apply | Load only items listed in the Spec "Knowledge references", at the commit recorded in the Spec rather than the current pin |
| archive | Load referenced items and those related to the implementation for comparison and write-back candidates |

**§4 Cache**: external sources use "source ID + commit" as the cache key.

**§6 Boundaries**: `external-sources.yaml` is configuration, not an index leaf; external sources may also be read only through their index.

## 8. Conflicts and precedence

- **Facts about this repository**: code > repository knowledge > global knowledge. When global knowledge contradicts code, code wins and a `corrected` write-back candidate is produced.
- **Facts about other systems**: global knowledge wins. Items marked `inferred`, `disputed` or `candidate-deprecated` cannot be the sole basis of a decision; the decision tree must state "based on low-confidence global knowledge".
- When global and repository knowledge conflict and code cannot settle it, present it as a user decision; the agent does not choose.

## 9. Spec binding

`templates/spec.md.tpl` and `templates/workspace-spec.md.tpl` gain, under Further Notes:

```markdown
### Knowledge references
| Source@commit | Item/file | Purpose |
|---|---|---|
| domain-kb@9c1e4b2… | GK-DATA-003 (knowledge/data/ownership.md) | D-02 data write ownership |
```

- **The Spec states every decision itself; knowledge references only cite provenance.** If global knowledge is unavailable during Apply, it warns but does not block.
- The commit is in the Spec body and covered by `apply_spec_receipt_sha256`; changing it during Apply triggers the existing `BLOCKED:lite_spec_drift` with no new gate.
- Apply reads the commit recorded in the Spec, so running `pin` mid-feature does not affect in-progress work.

## 10. Write-back loop

### 10.1 New Archive §3.2 "Global knowledge write-back"

Inserted after §3 "prepare knowledge candidates" in [`workflows/single/archive.md`](../helixharness/workflows/single/archive.md); candidate preparation is read-only.

Triggers:

- An item in the Spec "Knowledge references" is contradicted by the implementation → `corrected` / `candidate-deprecated`;
- New cross-system facts from this feature (new API or event dependency, data ownership change) → `added`;
- An `inferred` item confirmed by code and tests → `reinforced`.

After showing candidates, the user chooses:

1. Create a branch in the local knowledge repository and write the files (recommended when the source is `ready` and the working tree is clean);
2. Generate an outbox patch only;
3. Skip.

Options 1 and 2 both write an outbox record. Write-back happens outside the business repository, so it is not part of the Review Scope, needs no `authorize-knowledge` and does not affect `finalize-preflight`. Failure or skipping never blocks archiving; telemetry records only the suggestion count and choice, never content.

### 10.2 Suggestion format and outbox

The agent submits suggestion JSON giving the **full new content** of each target file at the base commit; the script computes the diff deterministically:

```json
{
  "base_commit": "9c1e4b2…",
  "origin_repo": "order-service",
  "origin_feature": "cancel-order-refund",
  "changes": [
    {
      "path": "knowledge/data/ownership.md",
      "op": "update",
      "items": [{"id": "GK-DATA-003", "change": "corrected", "confidence": "high",
                 "evidence": ["order-service@5d7a:src/refund/RefundPolicy.java", "verify-report AC-03"]}],
      "content": "<full new file content>"
    }
  ],
  "changelog_entry": "<section appended to changelog.md>"
}
```

`outbox` writes `writeback.md` (suggestion table, template `templates/knowledge/writeback.md.tpl`) and `writeback.patch` relative to `base_commit` under `~/.helixharness/knowledge/outbox/<source>/<origin_repo>-<feature>-<date>/`.

### 10.3 Branch write-back: `writeback`

**Preconditions** (any failure rejects and falls back to the outbox patch):

1. Source status is `ready` with matching remote identity;
2. The command carries `--confirmed`, and the user explicitly chose it in this Archive;
3. The knowledge repository working tree is clean: `git status --porcelain` is empty and no merge, rebase, cherry-pick, revert or bisect is in progress;
4. The base commit is the one recorded in the Spec "Knowledge references", or `pinned_commit` when there is none, and exists locally;
5. The branch `helix/writeback/<origin_repo>/<feature>-<yyyymmdd>` does not exist; if it exists with identical content the call succeeds idempotently, otherwise it is rejected.

**Actions**:

1. Record the original branch or HEAD;
2. `git switch -c <branch> <base-commit>`;
3. Write only files under `knowledge/` and `changelog.md`; reject path traversal, symlinks and other paths;
4. Run `lint` on the working tree and report the result without rolling back;
5. Never run `git add`, `commit`, `push`, `stash` or `reset`; on failure, leave the state as is and report it without automatic recovery.

**Result**: branch name, original branch, changed files, lint result, and follow-up commands for the user:

```bash
git -C <kb-path> diff
git -C <kb-path> add knowledge changelog.md && git -C <kb-path> commit -m "knowledge: <feature> writeback"
git -C <kb-path> push -u origin <branch>   # then open a PR
git -C <kb-path> switch <original-branch>
```

A host sandbox may forbid writing to a knowledge repository outside the workspace; when denied, ask the user to grant access or use the outbox patch instead, without bypassing the restriction.

### 10.4 Knowledge maintenance Skill

A new auxiliary Skill `domain-knowledge` (standalone like brainstorming and git-diff-impact: creates no feature and advances no stage) runs inside the knowledge repository: it reads outbox records or write-back branches, detects conflicts, advances item status, updates `changelog.md` and `source-index.md`, and runs `lint`. Rules: never silently overwrite conflicts, never delete stale knowledge (mark it `deprecated` / `superseded`), and ask before changes that affect responsibility boundaries or data ownership.

## 11. Workspace integration

1. **Init**: when the root registers a global source, each service in `service-catalog.yaml` gains a `system_id`; relations confirmed in global knowledge cite their item in `service-graph.md`, while missing or conflicting relations go to `uncertain_edges` and produce write-back candidates; root knowledge files state "Workspace view; domain-kb is authoritative".
2. **Propose**: the Coordinator sets the root Spec "Knowledge references", covered by `workspace_contract_sha256`; child repositories inherit the root Spec commit through the RepoJob. If a child's own pin differs, the root Spec wins for this feature and a warning is shown.
3. **Archive**: the Coordinator aggregates child candidates and deduplicates by item ID; contradictory suggestions for one item are marked `disputed`. A single branch is created: `helix/writeback/workspace-<workspace>/<feature>-<yyyymmdd>`.

## 12. Security and privacy

- No automatic network access; `commit_missing` only suggests a fetch command;
- `remote` and local mappings must not contain credentials;
- Reads reject path traversal and symlinks, read only indexed files and enforce a size limit;
- Write-back touches only `knowledge/` and `changelog.md` in the knowledge repository, never commits or pushes;
- Telemetry and feedback exclude knowledge content, item text and local paths;
- Users without access get `not_configured` / `unavailable` and keep using HelixHarness in degraded mode.

## 13. Change list

**New**

- `scripts/knowledge_sources.py`, `scripts/tests/test_knowledge_sources.py`
- `reference/domain-knowledge-protocol.md` (protocol body)
- `templates/knowledge/external-sources.yaml.tpl`, `templates/knowledge/writeback.md.tpl`
- `templates/domain-kb/` (repository skeleton: `KNOWLEDGE.md`, `knowledge/index.md`, item examples)
- `skills/domain-knowledge/SKILL.md` with Codex and Cursor entry projections; Claude Code, Qoder and OpenCode discover the root `skills/` directly

**Modified**

- `reference/loading-protocol.md`: §1, §2, §4, §6
- `workflows/single/propose.md`: load declaration; Spec "Knowledge references"
- `workflows/single/apply.md`: §2 load by Spec references
- `workflows/single/archive.md`: new §3.2
- `workflows/workspace/propose.md`, `workflows/workspace/archive.md`
- `agents/init-workspace-bootstrap.md`, `commands/init.md` (`--knowledge-source`)
- `commands/config.md`, `scripts/user_config.py` (`--knowledge-source-path`)
- `templates/spec.md.tpl`, `templates/workspace-spec.md.tpl`, `templates/project-entry.md.tpl`, `templates/workspace-entry.md.tpl`
- `README.md`, `docs/user-guide.md`, `docs/user-guide.zh-CN.md`, `docs/workflow-architecture.md` (after implementation, kept in sync across languages)

## 14. Test plan

- **Script unit tests**: manifest parsing (malformed, multiple sources); each status (temporary Git repositories with missing pins, mismatched remotes, etc.); `read` rejects unindexed files, traversal and symlinks; size limit; `pin` changes only the target field; `outbox` patches apply cleanly to `base_commit`; every `lint` rule.
- **writeback unit tests**: dirty working tree, in-progress operations, existing branch (idempotent vs. conflicting), out-of-bounds paths and symlinks rejected; on success the branch starts at the base commit, only target files change, no new commit exists and the original branch is reported.
- **Compatibility regression**: without `external-sources.yaml`, `test_workflow.py`, `test_workspace.py`, `test_reference_contracts.py` and others pass unchanged.
- **Contract tests**: `test_reference_contracts.py` asserts the new key rules in the loading protocol, Spec templates and workflows.
- **Receipt regression**: changing the commit in the Spec "Knowledge references" during Apply triggers `lite_spec_drift`.
- **Hosts**: entry projection tests for the new Skill on every host plus `opencode/tests`.

## 15. Phased delivery

| Phase | Scope | Impact on existing workflow | Progress |
|---|---|---|---|
| P0 | Repository specification, skeleton templates, `lint`; migrate the first global knowledge from existing architecture documents | None | Implemented (`scaffold`, `lint`); each team migrates its first knowledge in its own knowledge repository |
| P1 | Registration file, local mapping, `resolve` / `index` / `read` / `pin`; loading protocol and Propose integration; Spec "Knowledge references" | Only when registered | Implemented |
| P2 | Apply loads by Spec references | Only when registered | Implemented |
| P3 | Archive write-back: `outbox`, `writeback`; `domain-knowledge` maintenance Skill | Never blocks archiving | Implemented |
| P4 | Workspace Init / Propose / Archive integration | Only when registered | Implemented |

P1 delivers most of the value: Propose sees cross-system facts and the version it reads is reproducible.
