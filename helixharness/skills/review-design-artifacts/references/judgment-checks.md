# Judgment Checks (Low Confidence)

Run these after the mechanical checks. They require semantic judgment and share the producer model's blind spots, so default their findings to **note** or **suggestion**. Promote to blocking only when backed by concrete evidence (e.g., contradicting code), never by suspicion alone.

## 5. Responsibility-Placement Re-Audit

Re-examine the decomposition's decision records and responsibilities against the anti-patterns below. For the full checklist, see the bundled [responsibility rules](../../decompose-requirements-to-systems/references/responsibility-rules.md).

- Flow orchestration placed in a participating system instead of the outcome owner.
- Shared database presented as "integration".
- Reversed responsibility: downstream deciding upstream, or a utility system holding domain rules.
- Capability duplication: a new capability that already exists.
- Hidden coupling: a placement forcing synchronous cross-system calls on a path that should be async.

The producer was supposed to flag these. The reviewer's job is to catch ones it missed. Because this is semantic, a suspected anti-pattern is a **note** unless the decomposition's own text clearly states the violation.

## 6. Reality-Anchor Sampling

Only when reviewing the design layer. Sample — do not exhaustively check — the design against real code/schema.

- Pick the most risk-bearing items: the core table, the main interface, the migration with the largest impact.
- For each sampled item, open the real code/schema and verify: do the fields, types, constraints, and indexes the design assumes actually exist or extend cleanly? Does the proposed migration respect the system's real DDL constraints?
- Does the convention snapshot (design section 2) match what the code actually does, for the sampled items?

Findings with code evidence may be **blocking** (a design field that contradicts the real schema) or **suggestion** (a migration that is risky but feasible). Findings based on "the design did not seem to read enough code" are **note**.

**Method limit — state in report**: which items were sampled, which were not, and that "no mismatch found" on sampled items does not certify the unsampled ones. This check reduces undetected drift; it does not eliminate it.

## 7. Clarification-Sufficiency Hindsight

Stand at the end of the chain and look back at the requirement clarification:

- Did later design expose a question that the clarification should have answered (a state transition, a failure/retry/compensation behavior, a permission boundary, an idempotency rule)?
- Are there clarification document items still marked "需后续确认" (section 10) that the design quietly depended on without resolving?

These are **note** or **suggestion**. If a core capability was designed on an unresolved P1-class question, that is **blocking** and refers back to `clarify-requirements`.

## Recording

Record each finding with: the check id, the location, the reasoning, the confidence level (low), and the suggested severity. Keep these clearly separated from mechanical findings in the report so the reader knows which to trust as fact and which to weigh as hints.
