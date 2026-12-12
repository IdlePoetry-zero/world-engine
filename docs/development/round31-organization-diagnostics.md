# Round 31 organization diagnostics

## Purpose

Author world views expose a read-only, derived `organization_strategy_diagnostics` object at the response root. It is keyed by organization UUID and contains only organizations with a registered organizational strategy. Worlds without strategy profiles return `{}`. The data is not added to `state`, persisted, emitted as an event, or included in player views.

The application layer reads a verified world snapshot after author access is checked. `evaluate_organizational_strategy_current_state` reports today's conditions, authorization, and action availability without selecting or applying an action. Formal scheduled reviews retain their exact-tick check and consume the same evaluator before building their existing receipt.

## Data contract

Each entry includes the organization and strategy identifiers, display names, and `as_of_tick`, plus:

- `schedule`: first tick, interval, maximum reviews, completed count, next tick, and whether that tick is due from the snapshot's current tick.
- `recorded_previous_review`: `null` or `{source: "persisted_review_receipt", record: ...}` with the stored review receipt. It is not rewritten using current values.
- `current_assessment`: `{source: "current_state_re_evaluation", as_of_tick, organization_active, authority, findings, goals}`.
- Each goal includes its authored `title`, action kind, current condition/action availability booleans, raw current evaluation, and goal-level findings. The same findings are aggregated on `current_assessment.findings` for simpler clients.
- Each finding uses `code`, a `title` taken from the goal or strategy mission, and evidence tied to its source.

The finding codes are `authority_blocked`, `funding_blocked`, `no_registered_business`, `capability_satisfied`, `qualified_beneficiary_missing`, `invitation_pending`, `timing_mismatch`, `previous_review_feedback`, `currently_feasible`, and `unknown`. `currently_feasible` means the current condition, authorization, and action checks pass; it does not mean a review is due or an action was executed. When the current state cannot support a specific explanation, the projection reports `unknown` rather than inventing a cause.

For previous-review feedback, evidence is labeled `persisted_review_receipt` and references the stored review index, tick, reason, and selected goal. If no review receipt exists, evidence says `current_state_snapshot_no_persisted_receipt`. Current condition values are labeled as a current-state re-evaluation and kept separate from that receipt.

## Boundaries and verification

The projection does not add tasks or roles, change strategy scheduling, update a world state, create a receipt, run a paid decision, or alter a state hash. The author API test checks that the root field survives `/view`, is absent from the player response and state payload, and leaves the state hash equal. Application tests cover persisted-versus-current evidence, authority and funding blocks, reserve-only profiles, skill capability satisfied/missing, pending invitations, and cooldown timing. Existing strategy domain tests cover the formal review/replay path after extracting the pure evaluator.