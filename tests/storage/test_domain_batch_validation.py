from types import SimpleNamespace
from uuid import uuid4

from world_engine.storage import domain_batch_validation as dispatch
from world_engine.storage.domain_batch_validation import DomainBatchContext


def _context(*, command_type="action.resolve", events=()):
    return DomainBatchContext(
        events=events,
        world_id=uuid4(),
        branch_id=uuid4(),
        command_id=uuid4(),
        actor_id=uuid4(),
        ruleset_version="test.rules.v1",
        command_type=command_type,
        command_payload={"requested": True},
    )


def _capture(monkeypatch, names):
    calls = []
    for name in names:
        monkeypatch.setattr(
            dispatch,
            name,
            lambda *args, _name=name, **kwargs: calls.append((_name, args, kwargs)),
        )
    return calls


def test_commit_preflight_dispatch_preserves_domain_order_and_meeting_exception(monkeypatch):
    calls = _capture(monkeypatch, (
        "validate_kinship_batch",
        "validate_occupation_batch",
        "validate_relationship_invitation_batch",
        "validate_meeting_reflection_batch",
        "validate_relationship_partnership_batch",
        "validate_shipment_relief_batch",
        "validate_leadership_ballot_batch",
        "validate_safe_conduct_batch",
    ))
    context = _context(events=())

    dispatch.validate_commit_preflight_batches(context, skip_relationship_invitation=True)

    assert [name for name, _, _ in calls] == [
        "validate_kinship_batch",
        "validate_occupation_batch",
        "validate_meeting_reflection_batch",
        "validate_relationship_partnership_batch",
        "validate_shipment_relief_batch",
        "validate_leadership_ballot_batch",
        "validate_safe_conduct_batch",
    ]
    assert all(kwargs["world_id"] == context.world_id for _, _, kwargs in calls)
    assert all(kwargs["branch_id"] == context.branch_id for _, _, kwargs in calls)
    assert all(kwargs["command_id"] == context.command_id for _, _, kwargs in calls)
    invitation_missing = "validate_relationship_invitation_batch" not in [name for name, _, _ in calls]
    assert invitation_missing


def test_replay_dispatch_keeps_relationship_governance_validation_order(monkeypatch):
    calls = _capture(monkeypatch, (
        "validate_waypoint_opportunity_batch",
        "validate_npc_meeting_attendance_decision_batch",
        "validate_relationship_invitation_batch",
        "validate_private_gift_batch",
        "validate_received_supply_goal_receipts",
        "validate_meeting_reflection_batch",
        "validate_relationship_partnership_batch",
        "validate_relationship_disclosure_batch",
        "validate_shipment_relief_batch",
        "validate_travel_journey_scope",
        "validate_leadership_ballot_batch",
        "validate_safe_conduct_batch",
        "validate_kinship_batch",
        "validate_occupation_batch",
        "validate_completed_work_shift",
    ))
    context = _context(events=())
    state = SimpleNamespace(calendar=SimpleNamespace(day_seconds=86_400))

    dispatch.validate_replay_relationship_batches(context, state=state, state_version=17)

    assert [name for name, _, _ in calls] == [
        "validate_waypoint_opportunity_batch",
        "validate_relationship_invitation_batch",
        "validate_private_gift_batch",
        "validate_received_supply_goal_receipts",
        "validate_meeting_reflection_batch",
        "validate_relationship_partnership_batch",
        "validate_relationship_disclosure_batch",
        "validate_shipment_relief_batch",
        "validate_travel_journey_scope",
        "validate_leadership_ballot_batch",
        "validate_safe_conduct_batch",
        "validate_kinship_batch",
        "validate_occupation_batch",
        "validate_completed_work_shift",
    ]
    assert calls[0][2]["state_version"] == 17
    assert calls[2][2]["day_seconds"] == state.calendar.day_seconds


def test_replay_dispatch_uses_meeting_attendance_validator_for_its_command(monkeypatch):
    calls = _capture(monkeypatch, (
        "validate_waypoint_opportunity_batch",
        "validate_npc_meeting_attendance_decision_batch",
        "validate_relationship_invitation_batch",
        "validate_private_gift_batch",
        "validate_received_supply_goal_receipts",
        "validate_meeting_reflection_batch",
        "validate_relationship_partnership_batch",
        "validate_relationship_disclosure_batch",
        "validate_shipment_relief_batch",
        "validate_travel_journey_scope",
        "validate_leadership_ballot_batch",
        "validate_safe_conduct_batch",
        "validate_kinship_batch",
        "validate_occupation_batch",
        "validate_completed_work_shift",
    ))
    context = _context(command_type=dispatch.NPC_MEETING_ATTENDANCE_COMMAND, events=())

    state = SimpleNamespace(calendar=SimpleNamespace(day_seconds=86_400))
    dispatch.validate_replay_relationship_batches(context, state=state, state_version=3)

    assert [name for name, _, _ in calls][1] == "validate_npc_meeting_attendance_decision_batch"
