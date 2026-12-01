import json
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

import world_engine.domain.reducers as reducers
from world_engine.domain.components import LifeComponent, SkillValue, SkillsComponent
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.models import (
    EntityFieldChangedEvent,
    ResourceAccount,
    TimeAdvancedEvent,
    WorldEntity,
    WorldState,
)
from world_engine.domain.reducers import (
    _validated_state,
    _trusted_reducer_batch,
    apply_event,
    canonical_state_payload,
    state_hash,
    state_json,
)


def test_json_state_validation_rejects_malformed_nested_resource_account():
    account_id = uuid4()
    owner_id = uuid4()
    payload = {
        "entities": {str(owner_id): {"id": str(owner_id), "kind": "character"}},
        "resources": {
            str(account_id): {
                "resource_id": "grain",
                "balance": "-1",
                "owner_id": str(owner_id),
                "account_type": "holder",
            }
        },
    }

    with pytest.raises(ValidationError, match="holder account balance cannot be negative"):
        WorldState.model_validate_json(json.dumps(payload))


def test_json_state_validation_still_checks_cross_record_graph_invariants():
    entity_id = uuid4()
    missing_location_id = uuid4()
    payload = {
        "entities": {
            str(entity_id): {
                "id": str(entity_id),
                "kind": "character",
                "location_id": str(missing_location_id),
            }
        }
    }

    with pytest.raises(ValidationError, match="missing or non-location location"):
        WorldState.model_validate_json(json.dumps(payload))


def test_json_entity_validation_rejects_non_object_components():
    payload = {"id": str(uuid4()), "kind": "character", "components": []}

    with pytest.raises(ValidationError, match="components must be an object"):
        WorldEntity.model_validate_json(json.dumps(payload))


def test_json_entity_validation_still_checks_registered_component_shapes():
    payload = {
        "id": str(uuid4()),
        "kind": "character",
        "components": {"needs": {"custom": []}},
    }

    with pytest.raises(ValidationError):
        WorldEntity.model_validate_json(json.dumps(payload))


def test_json_and_python_component_inputs_have_the_same_canonical_shape():
    entity_id = uuid4()
    known_place_id = uuid4()
    python_entity = WorldEntity.model_validate(
        {
            "id": entity_id,
            "kind": "character",
            "components": {
                "life": LifeComponent(birth_tick=0),
                "skills": SkillsComponent(skills={"foraging": SkillValue(level=Decimal("1.25"))}),
                "known_places": (known_place_id,),
            },
        }
    )
    json_entity = WorldEntity.model_validate_json(
        json.dumps(
            {
                "id": str(entity_id),
                "kind": "character",
                "components": {
                    "life": {"birth_tick": 0},
                    "skills": {"skills": {"foraging": {"level": "1.25"}}},
                    "known_places": [str(known_place_id)],
                },
            }
        )
    )

    assert json_entity.model_dump(mode="json") == python_entity.model_dump(mode="json")


def test_python_state_validation_reparses_nested_model_copy_updates():
    account_id = uuid4()
    owner_id = uuid4()
    forged_account = ResourceAccount(
        resource_id="grain",
        balance=Decimal("1"),
        owner_id=owner_id,
    ).model_copy(update={"balance": Decimal("-1")})

    with pytest.raises(ValidationError, match="holder account balance cannot be negative"):
        WorldState(
            entities={owner_id: WorldEntity(id=owner_id, kind="character")},
            resources={account_id: forged_account},
        )


def test_reducer_state_validation_rejects_forged_nested_model_update():
    entity_id = uuid4()
    state = WorldState(
        entities={entity_id: WorldEntity(id=entity_id, kind="character")},
    )
    forged = state.entities[entity_id].model_copy(update={"kind": "not a valid kind"})

    with pytest.raises(InvalidEvent):
        _validated_state(state, {"entities": {entity_id: forged}})


def _legacy_reducer_state() -> tuple[WorldState, object, object, object]:
    place_id, actor_id, legacy_account_id, explicit_account_id = (uuid4() for _ in range(4))
    state = WorldState.model_validate_json(json.dumps({
        "entities": {
            str(place_id): {
                "id": str(place_id),
                "kind": "place",
                "components": {"place": {"place_type": "settlement"}},
            },
            str(actor_id): {
                "id": str(actor_id),
                "kind": "character",
                "location_id": str(place_id),
                "components": {
                    "needs": {
                        "food": {"value": 50, "desired": 80, "critical_below": 20},
                        "water": {"value": 70, "desired": 90, "critical_below": 20},
                        "rest": {"value": 60, "desired": 80, "critical_below": 20},
                    },
                },
            },
        },
        "resources": {
            str(legacy_account_id): {
                "resource_id": "core.wood",
                "balance": "0",
                "account_type": "production_source",
            },
            str(explicit_account_id): {
                "resource_id": "core.stone",
                "balance": "0",
                "account_type": "production_source",
                "credit_limit": None,
            },
        },
        "player_id": str(actor_id),
    }))
    return state, actor_id, legacy_account_id, explicit_account_id


def test_reducer_replacements_preserve_canonical_state_and_legacy_field_presence(monkeypatch):
    state, actor_id, legacy_account_id, explicit_account_id = _legacy_reducer_state()
    updates = {
        "entities": dict(state.entities),
        "resources": dict(state.resources),
        "knowledge": list(state.knowledge),
        "scheduled_events": list(state.scheduled_events),
        # These are absent from the old canonical payload when empty. dict.update
        # appends them in this order; the optimized merge must retain that detail.
        "investigation_cases": [],
        "relationship_promises": [],
        "travel_journeys": [],
    }
    original_validate_json = WorldState.model_validate_json.__func__
    captured_json: list[str | bytes] = []

    def capture_validate_json(cls, data, *args, **kwargs):
        captured_json.append(data)
        return original_validate_json(cls, data, *args, **kwargs)

    monkeypatch.setattr(WorldState, "model_validate_json", classmethod(capture_validate_json))
    updated = _validated_state(state, updates)

    assert len(captured_json) == 1
    actual_payload = json.loads(captured_json[0])
    expected_order = list(canonical_state_payload(state))
    for field_name in updates:
        if field_name not in expected_order:
            expected_order.append(field_name)
    assert list(actual_payload) == expected_order

    assert state_json(updated) == state_json(state)
    assert state_hash(updated) == state_hash(state)
    accounts = state_json(updated)["resources"]
    assert "credit_limit" not in accounts[str(legacy_account_id)]
    assert accounts[str(explicit_account_id)]["credit_limit"] is None
    canonical_needs = state_json(updated)["entities"][str(actor_id)]["components"]["needs"]
    for need_name in ("food", "water", "rest"):
        need = canonical_needs[need_name]
        assert "decay_remainder" not in need
        assert "last_critical_damage_tick" not in need
    assert "investigation_cases" not in state_json(updated)
    assert "relationship_promises" not in state_json(updated)
    assert "travel_journeys" not in state_json(updated)


def test_reducer_replacements_keep_old_state_event_replay_and_reject_malformed_updates():
    state, actor_id, legacy_account_id, _explicit_account_id = _legacy_reducer_state()
    actor = state.entities[actor_id]
    event = EntityFieldChangedEvent(entity_id=actor.id, field_name="name", value="After replay")
    updated = apply_event(state, event)
    reopened = WorldState.model_validate_json(json.dumps(state_json(updated)))

    assert reopened == updated
    assert state_hash(reopened) == state_hash(updated)
    assert "credit_limit" not in state_json(updated)["resources"][str(legacy_account_id)]
    canonical_needs = state_json(updated)["entities"][str(actor_id)]["components"]["needs"]
    for need_name in ("food", "water", "rest"):
        need = canonical_needs[need_name]
        assert "decay_remainder" not in need
        assert "last_critical_damage_tick" not in need

    with pytest.raises(InvalidEvent):
        _validated_state(state, {"resources": []})
    with pytest.raises(InvalidEvent):
        _validated_state(state, {"unknown_state_field": True})


def test_trusted_reducer_batch_validates_each_event_without_full_state_serialization(monkeypatch):
    entity_id = uuid4()
    state = WorldState(entities={entity_id: WorldEntity(
        id=entity_id,
        kind="character",
        components={"public_description": "Before"},
    )})
    serialization_calls = 0
    original_serializer = reducers._canonical_state_payload

    def record_serialization(*args, **kwargs):
        nonlocal serialization_calls
        serialization_calls += 1
        return original_serializer(*args, **kwargs)

    monkeypatch.setattr(reducers, "_canonical_state_payload", record_serialization)
    with _trusted_reducer_batch(state) as working:
        first = apply_event(working, EntityFieldChangedEvent(
            entity_id=entity_id, field_name="name", value="First"))
        result = apply_event(first, EntityFieldChangedEvent(
            entity_id=entity_id, field_name="name", value="Second"))

    assert serialization_calls == 1
    assert result.entities[entity_id].name == "Second"
    assert state.entities[entity_id].name is None
    result.entities[entity_id].components["public_description"] = "After"
    assert state.entities[entity_id].components["public_description"] == "Before"


def test_trusted_reducer_batch_still_rejects_forged_replacements_and_global_invariant_breaks():
    entity_id = uuid4()
    state = WorldState(entities={entity_id: WorldEntity(id=entity_id, kind="character")})
    with _trusted_reducer_batch(state) as working:
        forged = working.entities[entity_id].model_copy(update={"kind": "not a valid kind"})
        with pytest.raises(InvalidEvent):
            _validated_state(working, {"entities": {entity_id: forged}})
        with pytest.raises(InvalidEvent, match="missing or non-location location"):
            invalid_location = WorldEntity(id=uuid4(), kind="character", location_id=uuid4())
            _validated_state(working, {"entities": {**working.entities, invalid_location.id: invalid_location}})


def test_trusted_reducer_batch_fully_checks_untrusted_entry_state():
    entity_id = uuid4()
    state = WorldState(entities={entity_id: WorldEntity(id=entity_id, kind="character")})
    forged = state.model_copy(update={
        "entities": {entity_id: state.entities[entity_id].model_copy(update={"kind": "not a valid kind"})},
    })

    with pytest.raises(InvalidEvent):
        with _trusted_reducer_batch(forged):
            pytest.fail("a forged entry state cannot enter the incremental reducer path")


def test_trusted_reducer_batch_can_adopt_prevalidated_exclusive_replay_state():
    state = WorldState()

    with _trusted_reducer_batch(state, prevalidated=True, copy_input=False) as working:
        assert working is state
        result = apply_event(working, TimeAdvancedEvent(to_tick=1))

    assert result.current_tick == 1
    assert state.current_tick == 0
    with pytest.raises(ValueError, match="already be validated"):
        with _trusted_reducer_batch(state, copy_input=False):
            pytest.fail("unvalidated external state cannot be adopted")


def test_trusted_reducer_batch_context_nests_and_resets_after_exceptions():
    state = WorldState()

    assert not reducers._TRUSTED_REDUCER_BATCH.get()
    with pytest.raises(RuntimeError, match="outer failure"):
        with _trusted_reducer_batch(state) as outer:
            assert reducers._TRUSTED_REDUCER_BATCH.get()
            with pytest.raises(RuntimeError, match="inner failure"):
                with _trusted_reducer_batch(outer) as inner:
                    assert reducers._TRUSTED_REDUCER_BATCH.get()
                    raise RuntimeError("inner failure")
            assert reducers._TRUSTED_REDUCER_BATCH.get()
            raise RuntimeError("outer failure")
    assert not reducers._TRUSTED_REDUCER_BATCH.get()


def test_trusted_reducer_batch_preserves_legacy_field_presence_and_hashes():
    state, _actor_id, legacy_account_id, explicit_account_id = _legacy_reducer_state()
    resources = dict(state.resources)
    resources[legacy_account_id] = resources[legacy_account_id].model_copy(update={"balance": Decimal("-3")})
    updates = {"resources": resources}

    expected = _validated_state(state, updates)
    with _trusted_reducer_batch(state) as working:
        actual = _validated_state(working, updates)

    assert actual == expected
    assert state_json(actual) == state_json(expected)
    assert state_hash(actual) == state_hash(expected)
    assert "credit_limit" not in state_json(actual)["resources"][str(legacy_account_id)]
    assert state_json(actual)["resources"][str(explicit_account_id)]["credit_limit"] is None
    assert "credit_limit" not in actual.resources[legacy_account_id].model_fields_set
    assert "credit_limit" in actual.resources[explicit_account_id].model_fields_set


def test_trusted_reducer_batch_rejects_nonfinite_values_in_open_fields():
    state = WorldState(metadata={"nested": {"value": "safe"}})

    with _trusted_reducer_batch(state) as working:
        with pytest.raises(InvalidEvent):
            _validated_state(working, {"metadata": {"nested": {"value": float("nan")}}})

    forged = state.model_copy(update={"metadata": {"invalid": float("inf")}})
    with pytest.raises(InvalidEvent):
        with _trusted_reducer_batch(forged):
            pytest.fail("non-finite open JSON values cannot enter an untrusted batch")
