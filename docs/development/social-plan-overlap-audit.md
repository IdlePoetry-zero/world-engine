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

## Interrupted-run prefix checks

Two interrupted runs were independently replayed from genesis through their stored heads; the replayed hashes matched the branch state hashes. These are prefix diagnostics and do not replace the planned full-duration retest.

| Prefix | Stored head | Plan lifecycles | Exact request-revision overlap pairs | Same-actor/tick ready-review groups | Repeated-effect result |
| --- | --- | ---: | ---: | ---: | --- |
| Modern city #2849 | seq 2,849 / tick 1,000,800 / `6a886c95bae9de6c9b96b8ab0be44f4368a69b1afddbb0ca91680674a3ffab3b` | 279 | 216, across 19 request revisions and 94 plan IDs | 32; 23 same-revision groups, of which 19 had an active overlap at a ready-review event | 1 pair of duplicate accepted gift transfers; 0 duplicate replies; 0 verified reports |
| Gensokyo #8067 | seq 8,067 / tick 9,262,802 / `4b026a14767c1061750745eb0f7ec66912d9cfa064b10e7069ebfad1ad09ec25` | 319 | 0 | 0 | 0 duplicate replies, accepted gifts, or verified reports |

In #2849, the 216 overlap pairs break down into 146 plan-only pairs, 69 pairs with at least one linked effect, and one pair linked to duplicate accepted gifts. The gift case belongs to request `6b14e0da-e34b-5ae8-98ea-0a08fbdf0901`, revision 1. Two offer plans (`22375dec-85cd-50eb-bd26-6363383ef626` and `30754391-958f-5f39-b7a2-1c2d1a0a651b`) overlapped at seq 2,645–2,664, tick 1,000,800. The same giver and recipient then had two accepted transfers of 15 `modern.food`: gift `27b6bdb9-1c2b-5f1c-b7cc-a93f4cea201d` at seq 2,670 and gift `f1122403-dea5-5a58-9b0f-5c1c38828945` at seq 2,797. The second offer and transfer followed the overlap interval, so the evidence links the duplicate transfers to plans that overlapped; it does not claim both transfers occurred during that interval.

A separate #2849 answer example shows why a plan overlap is not automatically a duplicate delivery. Two answer plans for request `676923fc-a9fa-5e2e-af22-4674ee453582`, revision 1, overlapped at seq 927–943 and tick 482,400. One reply was delivered at seq 943 and linked to plan `5a6d54b9-bd03-589a-a3d4-d3d07a8f0cfd`; the other plan, `a58297b7-bc42-5549-9e49-fa16ecf05dd6`, was blocked at seq 962 after the request advanced to revision 2 and `answered`. No second reply was observed. The audit also kept two same-actor reviews at tick 345,602 separate because their request IDs were `3422dee7-e4c0-56a7-8aff-ca876253894d` and `49bc435b-4bdb-5a24-97b6-2a3a7454d149`.

The Gensokyo prefix covers 107.2 world days. Its first three linked replies include seq 26 / tick 6,300 for request `b3db97c9-7205-5db8-9b69-ed0995a0e544`, seq 52 / tick 9,000 for request `62e2f04b-7f58-573b-85d2-24e7e7c41934`, and seq 71 / tick 9,900 for request `0713d7e8-fdea-515d-aaee-28d1fef77421`. The latter two run in opposite directions between the same participants, but they have distinct request IDs and reply anchors and each links to one response plan. They are not merged into one exchange.

## Limits

This is a causal audit of saved events, not a simulation test or replay check. It reports event IDs, stable entity IDs, sequences, ticks, capabilities, resource terms, and plan bindings; it omits speech claims, goal text, plan reasons, and descriptions. A missing link means the event evidence does not prove the relationship through this head. It is not evidence that an action was refused, absent from the world, or impossible.
