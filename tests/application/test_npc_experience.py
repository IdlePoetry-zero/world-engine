from __future__ import annotations

from uuid import uuid4

from world_engine.application.npc_experience import build_npc_experience
from world_engine.domain.components import (
    GoalCondition,
    GoalRecord,
    KnowledgeRecord,
    NarrativeArtifactComponent,
    ProvenanceReference,
)
from world_engine.domain.investigation import EvidenceDisclosureReceipt
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.domain.travel_journeys import TravelJourney


def _action_record(
    actor_id,
    event_id,
    claim,
    summary,
    *,
    outcome="succeeded",
    received_tick=10,
    subject_id=None,
):
    return KnowledgeRecord(
        id=uuid4(),
        owner_id=actor_id,
        subject_id=subject_id or actor_id,
        kind="observation",
        claim=claim,
        summary=summary,
        action_outcome=outcome,
        source_event_id=event_id,
        source_refs=[event_id],
        received_tick=received_tick,
        visibility={"policy": "private"},
    )


def _speech_record(speaker_id, holder_id, claim, audience):
    return KnowledgeRecord(
        id=uuid4(),
        owner_id=speaker_id,
        holder_id=holder_id,
        subject_id=speaker_id,
        kind="memory",
        claim=claim,
        received_tick=8,
        visibility={"policy": "subject_ids", "subject_ids": sorted(audience, key=str)},
    )


def test_projection_keeps_realized_actions_reports_and_intentions_separate_and_safe():
    actor_id, listener_id, third_party_id, place_id, secret_place_id = [uuid4() for _ in range(5)]
    item_id, hidden_item_id, target_id = [uuid4() for _ in range(3)]
    state = WorldState(
        current_tick=200 * 86_400,
        entities={
            place_id: WorldEntity(id=place_id, kind="place", name="湖岸"),
            secret_place_id: WorldEntity(
                id=secret_place_id, kind="place", name="SECRET_CAVE",
                components={"hidden": True},
            ),
            actor_id: WorldEntity(
                id=actor_id, kind="character", name="Cirno", location_id=place_id,
                components={"known_places": [place_id]},
            ),
            listener_id: WorldEntity(
                id=listener_id, kind="character", name="Player", location_id=place_id,
                components={"known_places": [place_id]},
            ),
            third_party_id: WorldEntity(id=third_party_id, kind="character", name="Rae", location_id=place_id),
            target_id: WorldEntity(
                id=target_id, kind="character", name="Secret Keeper", location_id=secret_place_id,
                components={"hidden": True},
            ),
            item_id: WorldEntity(
                id=item_id, kind="item", name="Hand-drawn map", location_id=place_id,
                components={
                    "narrative_artifact": NarrativeArtifactComponent(
                        holder_id=actor_id,
                        origin_event_id=uuid4(),
                        created_tick=1,
                        last_transfer_event_id=uuid4(),
                        updated_tick=7,
                        tracking_version="held_item_location.v1",
                    ).model_dump(mode="json"),
                    "public_description": "Map depicts a narrow path beside the lake.",
                },
            ),
            hidden_item_id: WorldEntity(
                id=hidden_item_id, kind="item", name="SECRET BLUEPRINT", location_id=place_id,
                components={
                    "hidden": True,
                    "narrative_artifact": NarrativeArtifactComponent(
                        holder_id=actor_id, created_tick=1,
                        tracking_version="held_item_location.v1",
                    ).model_dump(mode="json"),
                },
            ),
        },
    )

    freeze_event, failed_event, echo_event, quoted_event = [uuid4() for _ in range(4)]
    freeze_claim = "I pressed cold air into the shallow water and made one firm patch of ice."
    knowledge = [
        _action_record(
            actor_id, freeze_event, freeze_claim,
            "Planned to freeze a large arena, invite Meiling, and arrange a duel.",
            received_tick=18,
        ),
        _action_record(
            actor_id, failed_event, "My first ice patch cracked underfoot.",
            "Planned to freeze a thick and unbroken field and ask Secret Keeper to inspect it.",
            outcome="failed", received_tick=9,
        ),
        # The action actually observed belonged to another person, not Cirno.
        _action_record(
            actor_id, uuid4(), "Rae examined the lake shore.", "Rae planned an inspection.",
            received_tick=17, subject_id=third_party_id,
        ),
        _action_record(
            actor_id, quoted_event, "I heard someone say 「SECRET_CODE」.", "A private exchange happened.",
            received_tick=17,
        ),
        # Legacy engine closure receipt for the same action is not new evidence.
        _action_record(
            actor_id, echo_event, "The arena and duel date were agreed.",
            "已办结：The arena and duel date were agreed.", received_tick=18,
        ).model_copy(update={"source_event_id": freeze_event, "source_refs": [freeze_event]}),
        _speech_record(
            listener_id, actor_id,
            "Player privately said to Cirno: 「I walked the west bank myself; the cave route is still unverified.」",
            {actor_id, listener_id},
        ),
        _speech_record(
            actor_id, listener_id,
            "Cirno privately said to Player: 「Try making a stable ice patch」",
            {actor_id, listener_id},
        ),
        _speech_record(
            third_party_id, actor_id,
            "Rae privately said to Cirno: 「SECRET_CAVE is the hidden entrance.」",
            {actor_id, third_party_id},
        ),
        # An ownerless legacy private memory cannot prove that these were the
        # listener's own words, even when the subject points at the listener.
        KnowledgeRecord(
            id=uuid4(), owner_id=None, holder_id=actor_id, subject_id=listener_id,
            kind="memory", claim="The listener privately discussed a hidden cave.",
            received_tick=8, visibility={"policy": "private"},
        ),
    ]

    safe_goal_id, hidden_goal_id, private_goal_id = uuid4(), uuid4(), uuid4()
    goals = [
        GoalRecord(
            id=safe_goal_id, owner_id=actor_id, title="Try making a stable ice patch",
            created_tick=4, updated_tick=12, status="active",
        ),
        GoalRecord(
            id=hidden_goal_id, owner_id=actor_id, title="Ask Secret Keeper about the cave",
            conditions=[GoalCondition(
                kind="entity_status", subject_id=actor_id, target_id=target_id, status="active",
            )],
            created_tick=4, updated_tick=12, status="active",
        ),
        GoalRecord(
            id=private_goal_id, owner_id=actor_id, title="Hide a letter from my friend",
            created_tick=4, updated_tick=12, status="active",
        ),
    ]
    npc_plans = [NpcPlan(
        plan_id=uuid4(), actor_id=actor_id, goal_ids=[safe_goal_id], revision=1,
        status="ready", created_tick=15, updated_tick=15, next_review_tick=state.current_tick + 5,
        steps=[NpcPlanStep(
            capability_id="world.action.explore.v1", arguments={"place_id": str(secret_place_id)},
        )],
        current_step=0, reason="Secret Keeper is waiting inside the cave.",
    )]
    # A separate visible origin/destination gives a typed, settled travel receipt.
    destination_id = uuid4()
    entities = dict(state.entities)
    entities[destination_id] = WorldEntity(id=destination_id, kind="place", name="Village")
    entities[actor_id] = state.entities[actor_id].model_copy(update={
        "components": {"known_places": [place_id, destination_id]},
    })
    entities[listener_id] = state.entities[listener_id].model_copy(update={
        "components": {"known_places": [place_id, destination_id]},
    })
    state = state.model_copy(update={
        "entities": entities,
        "knowledge": knowledge,
        "goals": goals,
        "npc_plans": npc_plans,
        "travel_journeys": [TravelJourney(
            journey_id=uuid4(), actor_id=actor_id, route_id=uuid4(),
            from_place_id=place_id, to_place_id=destination_id,
            departed_tick=2, arrival_tick=3, resolved_tick=3, status="arrived",
        )],
    })

    experience = build_npc_experience(state, actor_id, listener_id)
    text = str(experience)

    settled_by_event = {row["event_id"]: row for row in experience["settled_actions"] if row["event_id"]}
    assert str(freeze_event) in settled_by_event
    assert settled_by_event[str(freeze_event)]["outcome"] == "succeeded"
    assert settled_by_event[str(freeze_event)]["text"] == freeze_claim
    assert str(failed_event) in settled_by_event
    assert settled_by_event[str(failed_event)]["outcome"] == "failed"
    assert settled_by_event[str(freeze_event)]["at_tick"] == 18
    assert "planned to freeze a large arena" not in text
    assert "arena and duel date were agreed" not in text
    assert "SECRET_CODE" not in text
    assert "Hide a letter from my friend" not in text
    assert all(row["basis"] != "actor_action_receipt" or row["event_id"] != str(echo_event)
               for row in experience["settled_actions"])
    assert any(row["basis"] == "settled_travel_journey" and row["outcome"] == "succeeded"
               for row in experience["settled_actions"])

    assert len(experience["heard_claims"]) == 1
    heard = experience["heard_claims"][0]
    assert heard["speaker_id"] == str(listener_id)
    assert heard["basis"] == "heard_from_listener"
    assert "I walked the west bank myself" in heard["text"]
    assert "SECRET_CAVE" not in text
    assert "Secret Keeper" not in text

    assert {row["basis"] for row in experience["intentions"]} == {"active_goal", "current_plan_step"}
    assert all(row.get("goal_id") != str(hidden_goal_id) for row in experience["intentions"])
    assert all(str(secret_place_id) not in str(row) for row in experience["intentions"])

    assert len(experience["artifacts"]) == 2
    artifact = next(row for row in experience["artifacts"] if row["semantic_type"] == "artifact_custody")
    assert artifact["holder_id"] == str(actor_id)
    assert artifact["last_transfer_event_id"] is not None
    assert artifact["previous_holder_id"] is None
    assert artifact["tracking_version"] == "held_item_location.v1"
    assert artifact["content_version"] is None
    assert artifact["content_edit_status"] == "not_tracked"
    description = next(row for row in experience["artifacts"] if row["semantic_type"] == "artifact_description")
    assert description["evidence_ref"] != artifact["evidence_ref"]
    assert description["basis"] == "visible_artifact_public_description"
    assert description["text"] == "Map depicts a narrow path beside the lake."


def test_artifact_location_is_omitted_when_the_place_is_hidden():
    actor_id, listener_id, place_id, item_id = [uuid4() for _ in range(4)]
    state = WorldState(current_tick=5, entities={
        place_id: WorldEntity(
            id=place_id, kind="place", name="Unrevealed room", components={"hidden": True},
        ),
        actor_id: WorldEntity(id=actor_id, kind="character", name="Mara", location_id=place_id),
        listener_id: WorldEntity(id=listener_id, kind="character", name="Morgan", location_id=place_id),
        item_id: WorldEntity(
            id=item_id, kind="item", name="Folded map", location_id=place_id,
            components={"narrative_artifact": NarrativeArtifactComponent(
                holder_id=actor_id, origin_event_id=uuid4(), created_tick=2,
                tracking_version="held_item_location.v1",
            ).model_dump(mode="json")},
        ),
    })

    experience = build_npc_experience(state, actor_id, listener_id)

    assert len(experience["artifacts"]) == 1
    assert experience["artifacts"][0]["location_id"] is None


def test_missing_or_hidden_listener_context_fails_closed():
    actor_id, listener_id, place_id = uuid4(), uuid4(), uuid4()
    state = WorldState(entities={
        place_id: WorldEntity(id=place_id, kind="place", name="A place"),
        actor_id: WorldEntity(
            id=actor_id, kind="character", name="Hidden actor", location_id=place_id,
            components={"hidden": True},
        ),
        listener_id: WorldEntity(id=listener_id, kind="character", name="Player", location_id=place_id),
    })

    assert build_npc_experience(state, actor_id, listener_id) == {
        "settled_actions": [], "heard_claims": [], "intentions": [], "artifacts": [],
    }
    assert build_npc_experience(state, actor_id, uuid4())["settled_actions"] == []


def test_shared_typed_disclosure_keeps_a_third_party_attribution():
    actor_id, listener_id, speaker_id, place_id, bridge_id = [uuid4() for _ in range(5)]
    tick = 5 * 86_400
    claim_text = "Tariq reports that the North Bridge is closed."
    fact = {"predicate": "entity_status", "value": "closed", "effective_tick": tick - 10}
    source_id, event_id = uuid4(), uuid4()
    source = KnowledgeRecord(
        id=source_id, holder_id=speaker_id, subject_id=bridge_id, kind="claim",
        claim=claim_text, fact=fact, confidence="0.7", disclosure_policy="if_asked",
        received_tick=tick - 20, visibility={"policy": "private"},
    )
    shared_claim = KnowledgeRecord(
        id=uuid4(), owner_id=listener_id, subject_id=bridge_id, kind="claim",
        claim=claim_text, fact=fact, confidence="0.7", source_refs=[source_id],
        source_event_id=event_id, received_tick=tick, disclosure={
            "source_record_id": str(source_id), "speaker_id": str(speaker_id),
            "recipient_id": str(listener_id), "location_id": str(place_id),
            "disclosed_tick": tick,
        },
        visibility={"policy": "public"},
    )
    state = WorldState(
        current_tick=tick,
        entities={
            place_id: WorldEntity(id=place_id, kind="place", name="Station Square"),
            bridge_id: WorldEntity(id=bridge_id, kind="place", name="North Bridge", location_id=place_id),
            actor_id: WorldEntity(id=actor_id, kind="character", name="Mara", location_id=place_id),
            listener_id: WorldEntity(id=listener_id, kind="character", name="Morgan", location_id=place_id),
            speaker_id: WorldEntity(id=speaker_id, kind="character", name="Tariq", location_id=place_id),
        },
        knowledge=[source, shared_claim],
    )

    experience = build_npc_experience(state, actor_id, listener_id)

    assert len(experience["heard_claims"]) == 1
    report = experience["heard_claims"][0]
    assert report["semantic_type"] == "reported_claim"
    assert report["basis"] == "shared_public_report"
    assert report["speaker_id"] == str(speaker_id)
    assert report["speaker_name"] == "Tariq"
    assert report["text"] == claim_text
    assert report["epistemic_status"] == "claim"


def test_pack_memory_cannot_supply_a_speaker_for_a_shared_report():
    actor_id, listener_id, speaker_id, recipient_id, place_id = [uuid4() for _ in range(5)]
    tick = 2 * 86_400
    source_id = uuid4()
    source = KnowledgeRecord(
        id=source_id, owner_id=speaker_id, holder_id=recipient_id, subject_id=speaker_id,
        kind="memory", claim="Tariq privately said to Morgan: 「The bridge is closed.」",
        received_tick=tick - 1,
        # A pack fact may have an observation reference and a plausible speech
        # sentence, but it lacks the provenance emitted by the speech rule.
        provenance=[ProvenanceReference(
            kind="observation", reference_id="pack:initial", notes="Initial pack fact.",
        )],
        visibility={"policy": "subject_ids", "subject_ids": [
            actor_id, listener_id, speaker_id, recipient_id,
        ]},
    )
    shared_claim = KnowledgeRecord(
        id=uuid4(), owner_id=listener_id, subject_id=place_id, kind="claim",
        claim="Someone reports that the bridge is closed.", fact={
            "predicate": "entity_status", "value": "closed", "effective_tick": tick,
        },
        source_refs=[source_id], received_tick=tick, visibility={"policy": "public"},
    )
    state = WorldState(
        current_tick=tick,
        entities={
            place_id: WorldEntity(id=place_id, kind="place", name="Town Square"),
            actor_id: WorldEntity(id=actor_id, kind="character", name="Mara", location_id=place_id),
            listener_id: WorldEntity(id=listener_id, kind="character", name="Morgan", location_id=place_id),
            speaker_id: WorldEntity(id=speaker_id, kind="character", name="Tariq", location_id=place_id),
            recipient_id: WorldEntity(id=recipient_id, kind="character", name="Morgan", location_id=place_id),
        },
        knowledge=[source, shared_claim],
    )

    experience = build_npc_experience(state, actor_id, listener_id)

    assert len(experience["heard_claims"]) == 1
    assert experience["heard_claims"][0]["speaker_id"] is None
    assert experience["heard_claims"][0]["speaker_name"] == "Unknown source"

def test_meeting_attendance_is_scoped_to_same_meeting_pair_and_as_of_tick():
    from world_engine.domain.relationship_invitations import (
        InvitationMeeting, InvitationMeetingAttendance, RelationshipInvitation,
    )

    speaker, listener, other, place = [uuid4() for _ in range(4)]
    state = WorldState(current_tick=50, entities={
        place: WorldEntity(id=place, kind="place", name="Station"),
        **{person: WorldEntity(id=person, kind="person", location_id=place, name=name)
           for person, name in [(speaker, "Sam"), (listener, "Lee"), (other, "Kim")]},
    })

    def meeting(partner, attendance):
        return RelationshipInvitation(
            invitation_id=uuid4(), proposer_id=speaker, invitee_id=partner,
            status="accepted", revision=2, proposed_tick=1, updated_tick=2,
            meeting=InvitationMeeting(start_tick=10, end_tick=70),
            meeting_attendance=[InvitationMeetingAttendance(actor_id=person, attended_tick=tick)
                                for person, tick in attendance],
        )

    accepted_only = meeting(listener, [])
    paired = meeting(listener, [(speaker, 20), (listener, 30)])
    speaker_only = meeting(listener, [(speaker, 40), (listener, 60)])
    private = meeting(other, [(speaker, 15), (other, 15)])
    state = state.model_copy(update={"relationship_invitations": [accepted_only, paired, speaker_only, private]})
    rows = build_npc_experience(state, speaker, listener)["settled_actions"]
    by_meeting = {row["invitation_id"]: row for row in rows}
    assert set(by_meeting) == {str(paired.invitation_id), str(speaker_only.invitation_id)}
    assert by_meeting[str(paired.invitation_id)]["registrations"] == {str(speaker): 20, str(listener): 30}
    assert by_meeting[str(speaker_only.invitation_id)]["registrations"] == {str(speaker): 40}
    assert "also registered" not in by_meeting[str(speaker_only.invitation_id)]["text"]

def test_shared_eyewitness_receipt_identifies_the_actual_actor_and_preserves_failure():
    from world_engine.domain.components import VisibilityScope

    speaker, listener, performer, place = [uuid4() for _ in range(4)]
    event = uuid4()
    witnessed = _action_record(
        speaker, event, "Kim tried to open the cabinet. The lock held.",
        "Kim planned to replace its handle.", outcome="failed", subject_id=performer,
    )
    state = WorldState(current_tick=30, calendar={"day_seconds": 15}, entities={
        place: WorldEntity(id=place, kind="place", name="Store"),
        **{person: WorldEntity(id=person, kind="person", location_id=place, name=name)
           for person, name in [(speaker, "Sam"), (listener, "Lee"), (performer, "Kim")]},
    }, knowledge=[witnessed])
    assert not build_npc_experience(state, speaker, listener).get("witnessed_actions")

    shared = witnessed.model_copy(update={
        "visibility": VisibilityScope(policy="subject_ids", subject_ids=[speaker, listener]),
    })
    state = state.model_copy(update={"knowledge": [shared, shared]})
    result = build_npc_experience(state, speaker, listener)
    assert not result["settled_actions"]
    row, = result["witnessed_actions"]
    assert row["days_before_current_date"] == 2
    assert row["subject_id"] == str(performer)
    assert row["outcome"] == "failed"
    assert row["text"] == witnessed.claim
    assert row["evidence_ref"] == f"witness:{event}"


def test_personal_question_can_recall_a_bounded_older_action_without_widening_permissions():
    from world_engine.domain.relationship_invitations import (
        InvitationMeeting, InvitationMeetingAttendance, RelationshipInvitation,
    )

    actor_id, listener_id, place_id, secret_place_id, hidden_id = [uuid4() for _ in range(5)]
    recent_event_ids = [uuid4() for _ in range(8)]
    target_event_id, unrelated_event_id, hidden_event_id, quoted_event_id = [uuid4() for _ in range(4)]
    tied_event_ids = [uuid4() for _ in range(5)]
    knowledge = [
        _action_record(
            actor_id, event_id, f"I inspected the fence panel number {index}.",
            "Inspected a fence panel.", received_tick=9_999 - index,
        )
        for index, event_id in enumerate(recent_event_ids)
    ]
    knowledge.extend([
        _action_record(
            actor_id, target_event_id, "I repaired the brass lantern beside the mill.",
            "Repaired a brass lantern.", received_tick=8_050,
        ),
        _action_record(
            actor_id, unrelated_event_id, "I planted beans in the eastern garden.",
            "Planted beans.", received_tick=8_060,
        ),
        _action_record(
            actor_id, hidden_event_id, "I returned the brass lantern to Secret Keeper.",
            "Returned a brass lantern.", received_tick=8_070,
        ),
        _action_record(
            actor_id, quoted_event_id, 'I whispered, "the brass lantern is missing."',
            "Shared a private message.", received_tick=8_080,
        ),
        *[
            _action_record(
                actor_id, event_id, f"I carried the brass lantern near marker {index}.",
                "Carried a brass lantern.", received_tick=8_049 - index,
            )
            for index, event_id in enumerate(tied_event_ids)
        ],
    ])
    recent_meetings = [RelationshipInvitation(
        invitation_id=uuid4(), proposer_id=actor_id, invitee_id=listener_id,
        status="accepted", revision=2, proposed_tick=1, updated_tick=2,
        meeting=InvitationMeeting(start_tick=9_900, end_tick=10_000),
        meeting_attendance=[InvitationMeetingAttendance(actor_id=actor_id, attended_tick=9_990 - index)],
    ) for index in range(4)]
    state = WorldState(current_tick=10_000, calendar={"day_seconds": 100}, entities={
        place_id: WorldEntity(id=place_id, kind="place", name="Market"),
        secret_place_id: WorldEntity(
            id=secret_place_id, kind="place", name="Sealed wing", components={"hidden": True},
        ),
        actor_id: WorldEntity(id=actor_id, kind="person", name="Mara", location_id=place_id),
        listener_id: WorldEntity(id=listener_id, kind="person", name="Morgan", location_id=place_id),
        hidden_id: WorldEntity(
            id=hidden_id, kind="person", name="Secret Keeper", location_id=secret_place_id,
            components={"hidden": True},
        ),
    }, knowledge=knowledge, relationship_invitations=recent_meetings)

    default_rows = build_npc_experience(state, actor_id, listener_id)["settled_actions"]
    generic_question_rows = build_npc_experience(
        state, actor_id, listener_id, question="What did you do?",
    )["settled_actions"]
    recalled_rows = build_npc_experience(
        state, actor_id, listener_id, question="What did you do with the brass lantern?",
    )["settled_actions"]
    last_reply = KnowledgeRecord(
        id=uuid4(), holder_id=listener_id, subject_id=actor_id, owner_id=actor_id,
        kind="memory", claim="I was talking about the brass lantern.",
        received_tick=state.current_tick, speech_reply_to=uuid4(),
        visibility={"policy": "subject_ids", "subject_ids": [actor_id, listener_id]},
        provenance=[ProvenanceReference(kind="observation", reference_id=str(uuid4()))],
    )
    followup = "Which part of what you just mentioned did you personally do?"
    for record, expected in ((last_reply, True),
                             (last_reply.model_copy(update={"received_tick": state.current_tick - 1}), False)):
        updated = state.model_copy(update={"knowledge": [*state.knowledge, record]})
        grounded = build_npc_experience(updated, actor_id, listener_id, question=followup)["settled_actions"]
        assert (str(target_event_id) in {row["event_id"] for row in grounded}) is expected
        assert all(row["text"] != last_reply.claim for row in grounded)

    default_event_ids = {row["event_id"] for row in default_rows if row["event_id"]}
    generic_question_event_ids = {row["event_id"] for row in generic_question_rows if row["event_id"]}
    recalled_event_ids = {row["event_id"] for row in recalled_rows}
    default_refs = {row["evidence_ref"] for row in default_rows}
    recalled_refs = {row["evidence_ref"] for row in recalled_rows}

    assert len(default_rows) == len(generic_question_rows) == len(recalled_rows) == 12
    assert default_event_ids == generic_question_event_ids == {
        str(event_id) for event_id in recent_event_ids
    }
    assert str(target_event_id) not in default_event_ids
    assert str(target_event_id) in recalled_event_ids
    assert len(recalled_event_ids & {str(event_id) for event_id in tied_event_ids + [target_event_id]}) == 2
    assert str(unrelated_event_id) not in recalled_event_ids
    assert str(hidden_event_id) not in recalled_event_ids
    assert str(quoted_event_id) not in recalled_event_ids
    assert {f"event:{event_id}" for event_id in recent_event_ids[:6]}.issubset(recalled_refs)
    assert {row["evidence_ref"] for row in default_rows if row["basis"] == "pair_meeting_attendance"} <= recalled_refs
    assert len(default_refs & recalled_refs) == 10
    target = next(row for row in recalled_rows if row["event_id"] == str(target_event_id))
    assert target["days_before_current_date"] == 20
