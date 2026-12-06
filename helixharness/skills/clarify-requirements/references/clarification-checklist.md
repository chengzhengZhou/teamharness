# Clarification Checklist

Use this checklist to find missing, contradictory, or risky requirement information. Classify each issue as P0, P1, P2, or P3 before deciding whether to ask the user.

## P0 Blocking

Ask before producing the final document when any of these are unclear:

- Business goal: what problem must be solved and what outcome counts as success.
- Core actor: who or what triggers the requirement.
- Core object: what business object is created, changed, queried, approved, paid, shipped, canceled, or notified.
- Main flow: the normal successful path from trigger to result.
- Success result: the visible business result after completion.
- Acceptance criteria: how completion can be verified.
- Contradictory source statements that cannot both be true.

## P1 Key Design-Impacting

Ask before producing the final document when any of these affect requirement decomposition or later design:

- System or business ownership is unclear.
- Data source, data owner, or data freshness is unclear.
- State transitions are incomplete or contradictory.
- Critical business rules have missing conditions or priorities.
- Failure, cancelation, retry, timeout, or compensation behavior affects business correctness.
- Permission or role boundaries affect who can perform the operation.
- Historical data, compatibility, or migration behavior changes the requirement scope.
- Consistency, idempotency, concurrency, or duplicate-submission behavior affects correctness.

## P2 Follow-Up

Record in the final document instead of blocking when the issue can wait until system or technical design:

- Detailed UI behavior or low-risk copy.
- Analytics or logging fields that do not affect core behavior.
- Non-critical notification format.
- Performance target that does not affect the requirement's business meaning yet.
- Optional configuration details.
- Test data details.

## P3 Low-Risk Detail

Record only if useful:

- Display wording.
- Minor sorting or formatting preference.
- Non-blocking admin convenience behavior.
- Cosmetic validation message details.

## Requirement Extraction Checklist

Extract and inspect:

- Trigger conditions.
- Preconditions.
- Postconditions.
- Actors and roles.
- Business objects.
- Main flow.
- Branch flows.
- Exception flows.
- Business rules.
- Time rules.
- Boundary values.
- Data inputs.
- Data outputs.
- Stored data.
- External dependencies.
- State transitions.
- Permissions.
- Audit requirements.
- Notifications.
- Non-functional requirements.
- Acceptance criteria.
