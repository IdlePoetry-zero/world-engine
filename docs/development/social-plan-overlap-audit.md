# Social plan overlap audit

Use [the read-only overlap auditor](../../scripts/audit-social-plan-overlaps.py) to check a pinned ledger for NPC plans that are simultaneously ready or running against the same private request revision, repeated inspection reports, accepted gift transfers, and observed resource transfers. The tool does not start a simulation, call a model, change the database, or emit private message text.

## Run

Run only after the branch has a complete `evidence.json` boundary. The evidence file must contain `world_id`, `branch_id`, `last_seq`, and `final_hash` matching the database head.

```powershell
.runtime/venv313/Scripts/python.exe scripts/audit-social-plan-overlaps.py <pinned-ledger-directory> --output .runtime/social-plan-overlap-audit.json
```

The tool shares the branch lineage, committed-prefix, sidecar, and stored-head validation in [the institutional opportunity auditor](../../scripts/audit-institution-opportunity-chains.py). It reads the branch's visible event prefix through the evidence head. It does not replay the ledger or independently recompute `state_hash`.

## Reading the output

- `same_tick_ready_review_groups` groups multiple ready review outcomes by actor and world tick. It then lists only subgroups with the same proven social request ID and revision. The plan IDs under `unknown_or_unbound_plan_ids` remain separate from exact groups.
- `overlapping_exact_request_plans` requires two different plan IDs to be `ready` or `running` at the same point in event sequence while the same request revision is open, owned by that actor, and within its response, deferral, and due-time window. Its classification separates plan-only overlap, one or more linked effects, duplicate replies, and duplicate accepted gifts.
- `other_overlapping_plans` retains exact report scopes (actor, topic record, recipient), gift resolution scopes (actor, gift ID, gift revision), and unbound reply anchors. These records do not claim an unknown request revision.
- `repeated_effect_groups` distinguishes duplicate replies and reports, accepted gift transfers, and repeated generic transfer signatures. Reply, report, and gift classifications use exact linked plans and show whether they overlapped. Generic `ResourceTransferredEvent` signatures remain unattributed to plans and request revisions because this audit has no direct NPC-plan transfer capability contract; a repeated signature is not itself proof of a duplicate transfer.
- `stale_active_response_plans` identifies a response plan still ready/running at the evidence head after its bound request revision has advanced, settled, or left its response window. `stale_response_plan_events` also captures ready/running/blocked plan revisions recorded after settlement or outside the response window, including a blocked stale attempt. `unknown_reply_like_plans` preserves reply-shaped plans whose request and revision could not be proven.
- `due_blocked_retries` calls a retry reasonable only if the prior plan is blocked with a recorded failure and future `next_review_tick`, a later plan is created at or after that tick while the same request revision remains open, and no active overlap is present.

An exact request binding requires an observed `SocialRequestChangedEvent` revision plus one of: the plan's explicit `social_response_request_id`/`social_response_revision`; a matching deterministic `npc.social_response_goal.v1` goal UUID; or a unique current request whose response owner, counterpart, and private message anchor match the plan's goal or reply step. The schedule's `expected_schedule_revision` is never used as a social request revision. If the request ID/revision is missing or ambiguous, the auditor keeps the result unknown and does not merge it with another recipient or topic.

Reply and report effects are linked only when a later plan revision includes that event ID in `evidence_refs`, has consumed the matching step, and the step's actor/recipient/action identifiers fit the event. A private gift offer alone is not a transfer; the tool requires an accepted gift event with transfer evidence. Generic `ResourceTransferredEvent` rows are listed as actual saved transfers, but their plan link remains unknown. A repeated reply or report with no proven overlapping linked plans is not labeled a concurrent duplicate.

## Old ledger check

The script was run read-only against the earlier pinned Gensokyo 1.9.0 ledger at head `seq=14290`, state hash `67d02743c0e1adf3c94822d408349f12c66f38457d1cf43f3ce71c39cc420ab4`. It found 587 plan lifecycles and 111 pair-private reply deliveries, with zero same-actor/same-tick multiple ready-review groups, zero exact request-revision plan overlaps, and zero verified report deliveries. That run is a compatibility check on an older ledger, not a finding about the current retest branches.

## Limits

This is a causal audit of saved events, not a simulation test or replay check. It reports event IDs, stable entity IDs, sequences, ticks, capabilities, resource terms, and plan bindings; it omits speech claims, goal text, plan reasons, and descriptions. A missing link means the event evidence does not prove the relationship through this head. It is not evidence that an action was refused, absent from the world, or impossible.
