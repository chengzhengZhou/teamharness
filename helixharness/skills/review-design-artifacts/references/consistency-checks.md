# Consistency Checks (High Confidence)

Run these first. They are mechanically verifiable: the answer is determined by comparing artifact contents, not by semantic judgment. Findings here may be blocking.

## 1. Full-Chain Requirement Traceability

Goal: every requirement point travels intact from clarification → decomposition → design; nothing is lost or invented.

- Collect the requirement IDs (R-01, R-02, …, or existing upstream IDs) from the clarification input.
- In the decomposition document section 2 (traceability matrix), confirm every R-id appears with an owner. Flag any R-id missing from the matrix (lost) and any R-id in the matrix that is not in the clarification (invented).
- In each design document section 1 (关联需求点), confirm the cited R-ids exist and match. Flag design that cites no requirement, and a decomposition change point that has no design covering it (lost in design).

Blocking: an R-id is lost between two adjacent stages, or a design introduces work with no requirement backing.

## 2. Cross-Document Consistency

Goal: the decomposition and the design agree at every shared boundary. Check each pair.

- **Touchpoint vs capability contract**: for each row in decomposition section 7 (interaction touchpoints: caller, callee, sync/async/event, purpose), find the matching capability in design section 3. Mismatch on caller/callee, on sync-vs-async, or a touchpoint with no corresponding capability → blocking.
- **Data ownership vs table writer**: for each row in decomposition section 6 (data object → owner → writer), the design's table design (section 5) must not let a non-owner system write that data. A design table whose writer contradicts the owner → blocking.
- **Change points vs design coverage**: for each change point in decomposition section 8, confirm the design covers it. An uncovered change point → suggestion (or blocking if it is a core capability). Design work beyond the change-point list (scope creep) → suggestion.
- **Cross-system flow vs internal flow**: decomposition section 5 is link-level (step + system + action). If it contains field-level sequences or payloads, that is a boundary violation — see check 4.

## 3. Confidence-Label Accuracy

Goal: labels in the artifacts match their evidence. Semi-mechanical: compare each label to its stated source.

- In decomposition decision records (section 4) and the design convention snapshot (section 2): every `confirmed` must be backed by user confirmation, an authoritative doc, or real code. A `confirmed` whose source is "inferred from one code path" or blank → blocking (a mislabel inflates trust downstream).
- In knowledge items referenced by the decomposition: an item used as the sole firm basis for an essential decision while its status or evidence is uncertain (for example `inferred`, `disputed`, `candidate-deprecated`, `unknown`, or low confidence) → blocking. (The decomposition's own sufficiency gate should have caught this; flag it as a gate failure.)

## 4. Boundary Compliance

Goal: each artifact stays within its layer.

- Decomposition must stay link-level. Field-level sequences, payloads, or API signatures in a decomposition artifact → blocking.
- Design must not contain implementation logic, pseudo-code, or test code. Test strategy and handoff points are allowed; they are not implementations.
- Design must not redesign cross-system orchestration; that belongs to decomposition. Internal flows (design section 7) must be system-internal only.

## Recording

Record each finding with: the check id, the exact locations on both sides, why they conflict, and the suggested disposition. Use the report template's mechanical-findings table.
