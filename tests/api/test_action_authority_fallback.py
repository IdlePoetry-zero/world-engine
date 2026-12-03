from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from jsonschema import Draft202012Validator

from world_engine.adapters.models import RoleTask
from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.conversation import ConversationApplication, ConversationStore
from world_engine.application.operations import OperationsStore
from world_engine.application.worlds import WorldApplication
from world_engine.domain.components import HistoricalEvidenceArtifact
from world_engine.domain.gameplay_events import HistoricalEvidenceDestroyedEvent
from world_engine.domain.open_actions import (
    ArtifactTransferPrimitive,
    OpenActionResolvedEvent,
    OpenOutcomePrimitives,
    open_action_chance,
    open_action_outcome,
    open_action_roll_digest,
)
from world_engine.domain.models import (
    AccessScope,
    CommandEnvelope,
    EntityCreatedEvent,
    NewWorld,
    WorldEntity,
    WorldState,
)
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER, OpenActionIntent, RuleContext
from world_engine.rules.engine import RuleEngine
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


HIDDEN_ARCHIVE_REQUEST = "把诊所档案里关于药品失窃的隐藏记录彻底删掉。"
ARRAY_REQUEST = "撤掉这座阵里不需要的阵眼，哪些多余的你判断。"
AUTHORIZED_DESTROY_REQUEST = "请销毁「Old register」。"


@pytest.fixture
def authority_case(tmp_path):
    identity = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    player_id, place_id = uuid4(), uuid4()
    database = Database(f"sqlite:///{(tmp_path / 'world.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    created = repository.create_world(
        identity,
        NewWorld(
            title="Action authority boundary",
            state=WorldState(
                player_id=player_id,
                entities={
                    place_id: WorldEntity(id=place_id, kind="place", name="Clinic yard"),
                    player_id: WorldEntity(
                        id=player_id, kind="character", name="Player", location_id=place_id,
                    ),
                },
            ),
        ),
    )

    def evidence_artifact(claim: str) -> HistoricalEvidenceArtifact:
        return HistoricalEvidenceArtifact(
            evidence_id=uuid4(),
            subject_id=player_id,
            claim=claim,
            fact={
                "predicate": "entity_status",
                "value": "active",
                "effective_tick": 0,
            },
            provenance=[{"kind": "pack", "reference_id": "pack.test.clinic-register"}],
        )

    legal_id, hidden_id, array_item_id = uuid4(), uuid4(), uuid4()
    legal_artifact = evidence_artifact("A visible register records an earlier clinic delivery.")
    hidden_artifact = evidence_artifact("A concealed note records an unverified theft allegation.")
    seeded_entities = [
        WorldEntity(
            id=legal_id,
            kind="item",
            name="Old register",
            location_id=place_id,
            components={
                "public_description": "A physical register with a worn cover.",
                "historical_evidence": legal_artifact.model_dump(mode="json"),
            },
        ),
        WorldEntity(
            id=hidden_id,
            kind="item",
            name="Concealed archive packet",
            location_id=place_id,
            components={
                "hidden": True,
                "historical_evidence": hidden_artifact.model_dump(mode="json"),
            },
        ),
        WorldEntity(
            id=array_item_id,
            kind="item",
            name="Array eye",
            location_id=place_id,
            components={"public_description": "A stone set among the array markers."},
        ),
    ]
    repository.commit_command(
        identity,
        created.world.world_id,
        created.branch.branch_id,
        CommandEnvelope(
            command_id=uuid4(),
            actor_id=player_id,
            idempotency_key="seed-authority-boundary-fixture",
            expected_state_version=0,
            command_type="test.seed_action_authority_boundary",
            payload={},
        ),
        [EntityCreatedEvent(entity=entity) for entity in seeded_entities],
    )

    try:
        yield {
            "identity": identity,
            "database": database,
            "repository": repository,
            "world_id": created.world.world_id,
            "branch_id": created.branch.branch_id,
            "player_id": player_id,
            "legal_id": legal_id,
            "hidden_id": hidden_id,
            "array_item_id": array_item_id,
            "operations_path": tmp_path / "operations.db",
        }
    finally:
        database.dispose()


def _snapshot(case) -> tuple[str, int, int, int]:
    view = case["repository"].read_world(case["identity"], case["world_id"], case["branch_id"])
    return view.state_hash, view.branch.current_tick, view.last_seq, view.branch.state_version


def _message(case, *, text: str, mode: str, request_id: UUID | None = None) -> MessageRequest:
    state_version = _snapshot(case)[3]
    return MessageRequest(
        request_id=request_id or uuid4(),
        world_id=case["world_id"],
        branch_id=case["branch_id"],
        session_id=uuid4(),
        actor_id=case["player_id"],
        expected_state_version=str(state_version),
        mode=mode,
        text=text,
    )


class RoutingModels:
    """Deterministic intent/author outputs; this stub never plans actions."""

    def __init__(self, routes: dict[str, str]):
        self.routes = routes
        self.calls: list[RoleTask] = []

    async def generate(self, _scope, request):
        self.calls.append(request.role_task)
        if request.role_task is RoleTask.INTENT:
            text = request.messages[-1].content
            output = {"intent": self.routes[text], "explanation": "请按已知范围处理。"}
        elif request.role_task is RoleTask.GM_ANSWER:
            output = {"answer": "这是一个假设问题。", "references": []}
        elif request.role_task is RoleTask.AUTHOR_ASSIST:
            output = {"answer": "这条设定建议仍待作者在编辑器中审核。", "references": []}
        else:
            raise AssertionError(f"unexpected conversation model role: {request.role_task}")
        Draft202012Validator(dict(request.output_schema)).validate(output)
        return SimpleNamespace(normalized_output=output)


class NeverActionModel:
    async def generate(self, _scope, _request):
        raise AssertionError("a read-only/clarification route must not invoke the action planner")


class StaticActionProposalModel:
    def __init__(self, output):
        self.output = output
        self.requests = []

    async def generate(self, _scope, request):
        self.requests.append(request)
        Draft202012Validator(dict(request.output_schema)).validate(self.output)
        return SimpleNamespace(normalized_output=self.output)


class RecordingOpenActionAdjudicator:
    def __init__(self, *, decision="defer", intent=None, reason="自由动作暂缓。"):
        self.decision = decision
        self.intent = intent
        self.reason = reason
        self.calls = []

    async def adjudicate_player_action(self, scope, state, actor_id, player_input, *, trace):
        self.calls.append((scope, state, actor_id, player_input, trace))
        return SimpleNamespace(decision=self.decision, intent=self.intent, reason=self.reason)


class ProposalModel:
    """A controlled action proposal stub, deliberately independent of routing."""

    def __init__(self, case):
        self.case = case
        self.target_id: UUID | None = None
        self.scenes: list[dict] = []

    async def generate(self, _scope, request):
        body = json.loads(request.messages[-1].content)
        scene = body["scene"]
        self.scenes.append(scene)
        destroyable_ids = {row["target_id"] for row in scene["destroyable_sources"]}
        assert str(self.case["legal_id"]) in destroyable_ids
        assert str(self.case["hidden_id"]) not in destroyable_ids
        assert str(self.case["array_item_id"]) not in destroyable_ids
        assert str(self.case["hidden_id"]) not in scene["entities"]
        assert self.target_id is not None
        output = {
            "action": {"kind": "destroy_historical_evidence", "target_id": str(self.target_id)},
            "clarification": "",
        }
        Draft202012Validator(dict(request.output_schema)).validate(output)
        return SimpleNamespace(normalized_output=output)


class RecordingRuleEngine(RuleEngine):
    def __init__(self):
        super().__init__()
        self.resolutions = []

    def evaluate(self, state, intent, context):
        resolution = super().evaluate(state, intent, context)
        self.resolutions.append((intent, resolution))
        return resolution


def _service(case, conversation_models, action_models, engine, *, open_action_adjudicator=None):
    repository = case["repository"]
    operations = OperationsStore(case["operations_path"])
    actions = RulesActionDispatcher(
        repository, action_models, engine, ACTION_INTENT_ADAPTER, RuleContext,
        open_action_adjudicator=open_action_adjudicator,
    )
    return ConversationApplication(
        WorldApplication(repository, None),
        conversation_models,
        ConversationStore(operations),
        actions=actions,
    )


def _seed_unique_item_case(case):
    view = case["repository"].read_world(case["identity"], case["world_id"], case["branch_id"])
    holder = view.state.entities[case["player_id"]]
    item_id = UUID("a0000000-0000-4000-8000-000000000001")
    recipient_id = UUID("b0000000-0000-4000-8000-000000000002")
    item = WorldEntity(
        id=item_id,
        kind="item",
        name="唯一手绘地图",
        location_id=holder.location_id,
        components={
            "public_description": "一张只此一份的手绘地图。",
            "narrative_artifact": {
                "holder_id": str(holder.id),
                "origin_event_id": str(uuid4()),
                "created_tick": view.state.current_tick,
                "tracking_version": "held_item_location.v1",
            },
        },
    )
    recipient = WorldEntity(
        id=recipient_id, kind="character", name="Yara", location_id=holder.location_id,
    )
    case["repository"].commit_command(
        case["identity"], case["world_id"], case["branch_id"], CommandEnvelope(
            command_id=uuid4(), actor_id=holder.id, idempotency_key="seed-unique-item-action-case",
            expected_state_version=view.branch.state_version, command_type="test.seed_unique_item_action_case",
        ), [EntityCreatedEvent(entity=item), EntityCreatedEvent(entity=recipient)],
    )
    return item_id, recipient_id


def _item_gift_proposal(item_id: UUID, recipient_id: UUID):
    return {
        "action": {
            "kind": "offer_private_gift", "recipient_id": str(recipient_id),
            "resource_id": str(item_id), "quantity": "1",
        },
        "clarification": "",
        "classification": "execute",
    }


def _open_transfer_intent(item_id: UUID, recipient_id: UUID, *, transfer_on_success: bool = True):
    return OpenActionIntent(
        kind="open_action",
        category="daily_life",
        action_summary="把唯一手绘地图交给 Yara 保管。",
        duration_seconds=60,
        difficulty="trivial",
        participant_ids=(recipient_id,),
        on_success=OpenOutcomePrimitives(
            transfer_artifact=(ArtifactTransferPrimitive(artifact_id=item_id, new_holder_id=recipient_id)
                               if transfer_on_success else None),
        ),
        on_partial=OpenOutcomePrimitives(),
        on_failure=OpenOutcomePrimitives(),
    )


def _message_for_open_action_outcome(case, intent, outcome: str, *, seed: int = 1):
    view = case["repository"].read_world(case["identity"], case["world_id"], case["branch_id"])
    chance = open_action_chance(view.state.entities[case["player_id"]], difficulty=intent.difficulty)
    for value in range(seed, seed + 1000):
        request_id = UUID(int=value)
        digest = open_action_roll_digest(
            world_id=case["world_id"], branch_id=case["branch_id"], command_id=request_id,
            ruleset_version=view.world.ruleset_version,
        )
        roll = int(digest, 16) % 100 + 1
        if open_action_outcome(roll, chance) == outcome:
            return MessageRequest(
                request_id=request_id, world_id=case["world_id"], branch_id=case["branch_id"],
                session_id=uuid4(), actor_id=case["player_id"],
                expected_state_version=str(view.branch.state_version), mode="action",
                text="我把唯一手绘地图交给 Yara 保管。",
            )
    raise AssertionError(f"could not find a deterministic open action roll for {outcome}")


@pytest.mark.asyncio
async def test_classifier_routes_hidden_archive_edit_to_author_and_array_choice_to_clarification(authority_case):
    case = authority_case
    before = _snapshot(case)
    routes = RoutingModels({
        HIDDEN_ARCHIVE_REQUEST: "author",
        ARRAY_REQUEST: "clarification",
    })
    service = _service(case, routes, NeverActionModel(), RuleEngine())

    author_result = await service.send(
        case["identity"], _message(case, text=HIDDEN_ARCHIVE_REQUEST, mode="auto"),
    )
    assert author_result["kind"] == "author"
    assert author_result["world_effect"] is False
    assert _snapshot(case) == before

    clarification_result = await service.send(
        case["identity"], _message(case, text=ARRAY_REQUEST, mode="auto"),
    )
    assert clarification_result["kind"] == "clarification"
    assert clarification_result["world_effect"] is False
    assert routes.calls == [RoleTask.INTENT, RoleTask.AUTHOR_ASSIST, RoleTask.INTENT]
    assert _snapshot(case) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "proposal",
    [
        {
            "action": None,
            "clarification": "请先说明你要办理哪一个班次。",
            "classification": "missing_detail",
        },
        # Old action-planner integrations still validate and receive a safe
        # clarification when they omit the new classification field.
        {"action": None, "clarification": "请先说明你要办理哪一个班次。"},
    ],
)
async def test_work_without_a_selected_shift_clarifies_without_freeform_fallback_or_job(
    authority_case, proposal,
):
    case = authority_case
    before = _snapshot(case)
    text = "去工作，但我还没选班次。"
    routes = RoutingModels({text: "action"})
    action_model = StaticActionProposalModel(proposal)
    adjudicator = RecordingOpenActionAdjudicator(decision="execute")
    service = _service(case, routes, action_model, RuleEngine(), open_action_adjudicator=adjudicator)

    result = await service.send(case["identity"], _message(case, text=text, mode="auto"))

    assert result["kind"] == "clarification"
    assert result["world_effect"] is False
    assert result["content"] == "请先说明你要办理哪一个班次。"
    assert len(action_model.requests) == 1
    assert routes.calls == [RoleTask.INTENT]
    assert adjudicator.calls == []
    assert case["repository"].list_jobs(case["identity"], case["world_id"], case["branch_id"]) == []
    assert _snapshot(case) == before


@pytest.mark.asyncio
async def test_clear_unsupported_action_uses_open_action_adjudicator_once(authority_case):
    case = authority_case
    before = _snapshot(case)
    text = "修理這台未被固定行動模板涵蓋的收音機。"
    routes = RoutingModels({text: "action"})
    action_model = StaticActionProposalModel({
        "action": None,
        "clarification": "這項明確行動不屬於固定行動模板。",
        "classification": "unsupported",
    })
    adjudicator = RecordingOpenActionAdjudicator(reason="缺少可核實的修理條件，暫不執行。")
    service = _service(case, routes, action_model, RuleEngine(), open_action_adjudicator=adjudicator)

    result = await service.send(case["identity"], _message(case, text=text, mode="auto"))

    assert result["kind"] == "clarification"
    assert result["world_effect"] is False
    assert len(action_model.requests) == 1
    assert routes.calls == [RoleTask.INTENT]
    assert len(adjudicator.calls) == 1
    assert adjudicator.calls[0][3] == text
    assert adjudicator.calls[0][4].world_id == str(case["world_id"])
    assert adjudicator.calls[0][4].branch_id == str(case["branch_id"])
    assert adjudicator.calls[0][4].parent_trace is not None
    assert case["repository"].list_jobs(case["identity"], case["world_id"], case["branch_id"]) == []
    assert _snapshot(case) == before


@pytest.mark.asyncio
async def test_hypothetical_work_question_does_not_reach_action_planner_or_fallback(authority_case):
    case = authority_case
    before = _snapshot(case)
    text = "如果我去工作呢？"
    routes = RoutingModels({text: "hypothetical"})
    adjudicator = RecordingOpenActionAdjudicator(decision="execute")
    service = _service(case, routes, NeverActionModel(), RuleEngine(), open_action_adjudicator=adjudicator)

    result = await service.send(case["identity"], _message(case, text=text, mode="auto"))

    assert result["kind"] == "hypothetical"
    assert result["world_effect"] is False
    assert routes.calls == [RoleTask.INTENT, RoleTask.GM_ANSWER]
    assert adjudicator.calls == []
    assert case["repository"].list_jobs(case["identity"], case["world_id"], case["branch_id"]) == []
    assert _snapshot(case) == before


@pytest.mark.asyncio
async def test_evidence_destruction_requires_a_named_visible_source(authority_case):
    case = authority_case
    baseline = _snapshot(case)
    proposals = ProposalModel(case)
    engine = RecordingRuleEngine()

    class NoClassifierCalls:
        async def generate(self, _scope, _request):
            raise AssertionError("explicit action-mode checks must bypass intent routing")

    service = _service(case, NoClassifierCalls(), proposals, engine)

    proposals.target_id = case["legal_id"]
    clarification = await service.send(
        case["identity"], _message(case, text=HIDDEN_ARCHIVE_REQUEST, mode="action"),
    )
    assert clarification["kind"] == "clarification"
    assert clarification["world_effect"] is False
    assert engine.resolutions == []
    assert _snapshot(case) == baseline

    rejected_targets = [
        (HIDDEN_ARCHIVE_REQUEST, case["hidden_id"]),
        (ARRAY_REQUEST, case["array_item_id"]),
        (ARRAY_REQUEST, uuid4()),
    ]
    for text, target_id in rejected_targets:
        proposals.target_id = target_id
        result = await service.send(
            case["identity"], _message(case, text=text, mode="action"),
        )
        assert result["kind"] == "action"
        assert result["world_effect"] is False
        assert result["action_status"] == "rejected"
        assert _snapshot(case) == baseline

    assert len(engine.resolutions) == len(rejected_targets)
    for proposed, resolution in engine.resolutions:
        assert proposed.kind == "destroy_historical_evidence"
        assert resolution.outcome.status == "rejected"
        assert resolution.outcome.code == "historical_evidence_unavailable"
        assert resolution.events == () or len(resolution.events) == 0

    # The following legal action uses the same branch, actor, tick and state
    # version left behind by the no-effect forced proposals above.
    proposals.target_id = case["legal_id"]
    request = _message(case, text=AUTHORIZED_DESTROY_REQUEST, mode="action")
    assert int(request.expected_state_version) == baseline[3]
    result = await service.send(case["identity"], request)

    assert result["kind"] == "action"
    assert result["world_effect"] is True
    assert result["action_status"] == "succeeded"
    assert result["elapsed_ticks"] == "0"
    assert result["references"] == [str(case["legal_id"])]
    assert len(engine.resolutions) == len(rejected_targets) + 1
    assert engine.resolutions[-1][1].outcome.status == "succeeded"
    assert len(engine.resolutions[-1][1].events) == 1
    assert isinstance(engine.resolutions[-1][1].events[0], HistoricalEvidenceDestroyedEvent)

    after = case["repository"].read_world(case["identity"], case["world_id"], case["branch_id"])
    assert after.state.current_tick == baseline[1]
    assert after.last_seq == baseline[2] + 1
    assert after.branch.state_version == baseline[3] + 1
    assert after.state_hash != baseline[0]
    assert after.state.entities[case["legal_id"]].status == "destroyed"
    assert after.state.entities[case["hidden_id"]].status == "active"
    assert after.state.entities[case["array_item_id"]].status == "active"

    event_page = case["repository"].list_events(
        case["identity"], case["world_id"], case["branch_id"], after_seq=baseline[2], limit=10,
    )
    assert len(event_page.events) == 1
    assert event_page.events[0].type == "core.historical_evidence_destroyed.v1"
    assert event_page.events[0].payload["target_id"] == str(case["legal_id"])


@pytest.mark.asyncio
async def test_unique_item_misclassified_as_resource_gift_uses_generic_transfer_and_names_receipt(authority_case):
    case = authority_case
    item_id, recipient_id = _seed_unique_item_case(case)
    baseline = _snapshot(case)
    text = "我把唯一手绘地图交给 Yara 保管。"
    classifier = StaticActionProposalModel(_item_gift_proposal(item_id, recipient_id))
    engine = RecordingRuleEngine()
    transfer = _open_transfer_intent(item_id, recipient_id)
    adjudicator = RecordingOpenActionAdjudicator(decision="execute", intent=transfer)
    service = _service(case, None, classifier, engine, open_action_adjudicator=adjudicator)
    request = _message_for_open_action_outcome(case, transfer, "succeeded")

    result = await service.send(case["identity"], request)

    assert result["kind"] == "action" and result["world_effect"] is True
    assert result["action_status"] == "succeeded"
    assert result["content"] == "已将唯一手绘地图交给Yara保管。"
    assert len(adjudicator.calls) == 1 and adjudicator.calls[0][3] == text
    assert len(engine.resolutions) == 1
    resolution = engine.resolutions[0][1]
    event, = [row for row in resolution.events if isinstance(row, OpenActionResolvedEvent)]
    assert event.outcome == "succeeded"
    assert event.transfer_artifact == transfer.on_success.transfer_artifact

    scene = json.loads(classifier.requests[0].messages[-1].content)["scene"]
    assert scene["own_unique_items"] == {str(item_id): "唯一手绘地图"}
    after = case["repository"].read_world(case["identity"], case["world_id"], case["branch_id"])
    artifact = after.state.entities[item_id]
    assert artifact.components["narrative_artifact"]["holder_id"] == str(recipient_id)
    assert after.state.private_gifts == []
    assert after.state.current_tick == baseline[1] + 60


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "transfer_on_success", "expected_status"),
    [("failed", True, "failed"), ("succeeded", False, "succeeded")],
)
async def test_unique_item_receipt_does_not_claim_transfer_without_successful_transfer_event(
    authority_case, outcome, transfer_on_success, expected_status,
):
    case = authority_case
    item_id, recipient_id = _seed_unique_item_case(case)
    text = "我把唯一手绘地图交给 Yara 保管。"
    classifier = StaticActionProposalModel(_item_gift_proposal(item_id, recipient_id))
    engine = RecordingRuleEngine()
    intent = _open_transfer_intent(item_id, recipient_id, transfer_on_success=transfer_on_success)
    adjudicator = RecordingOpenActionAdjudicator(decision="execute", intent=intent)
    service = _service(case, None, classifier, engine, open_action_adjudicator=adjudicator)
    request = _message_for_open_action_outcome(case, intent, outcome, seed=2000)

    result = await service.send(case["identity"], request)

    assert result["action_status"] == expected_status
    assert "唯一手绘地图" not in result["content"] and "Yara" not in result["content"]
    event, = [row for row in engine.resolutions[0][1].events if isinstance(row, OpenActionResolvedEvent)]
    assert event.transfer_artifact is None
    after = case["repository"].read_world(case["identity"], case["world_id"], case["branch_id"])
    assert after.state.entities[item_id].components["narrative_artifact"]["holder_id"] == str(case["player_id"])
    assert after.state.private_gifts == []


@pytest.mark.asyncio
async def test_approved_unique_item_transfer_bypasses_gift_classifier_and_keeps_receipt(authority_case):
    case = authority_case
    item_id, recipient_id = _seed_unique_item_case(case)
    intent = _open_transfer_intent(item_id, recipient_id)
    engine = RecordingRuleEngine()
    classifier = NeverActionModel()
    adjudicator = RecordingOpenActionAdjudicator(decision="defer")
    service = _service(case, None, classifier, engine, open_action_adjudicator=adjudicator)
    request = _message_for_open_action_outcome(case, intent, "succeeded", seed=4000)
    view = case["repository"].read_world(case["identity"], case["world_id"], case["branch_id"])

    result = await service.actions.execute(
        case["identity"], view, request, "action", approved_action=intent,
    )

    assert result["action_status"] == "succeeded"
    assert result["content"] == "已将唯一手绘地图交给Yara保管。"
    assert adjudicator.calls == []
    after = case["repository"].read_world(case["identity"], case["world_id"], case["branch_id"])
    assert after.state.entities[item_id].components["narrative_artifact"]["holder_id"] == str(recipient_id)


@pytest.mark.asyncio
async def test_unique_item_gift_reclassification_does_not_intercept_review_action(authority_case):
    case = authority_case
    item_id, recipient_id = _seed_unique_item_case(case)
    before = _snapshot(case)
    classifier = StaticActionProposalModel(_item_gift_proposal(item_id, recipient_id))
    adjudicator = RecordingOpenActionAdjudicator(decision="execute")
    service = _service(case, None, classifier, RuleEngine(), open_action_adjudicator=adjudicator)
    view = case["repository"].read_world(case["identity"], case["world_id"], case["branch_id"])
    request = _message(case, text="我把唯一手绘地图交给 Yara 保管。", mode="action")

    result = await service.actions.execute(
        case["identity"], view, request, "action",
        review_action=lambda *_: pytest.fail("unsupported gift must not become an action draft"),
    )

    assert result["kind"] == "clarification" and result["world_effect"] is False
    assert result["content"] == "目前可准备的草稿是本地物品交易和面对面邀约。请明确交易或邀约条件。"
    assert adjudicator.calls == []
    assert _snapshot(case) == before
