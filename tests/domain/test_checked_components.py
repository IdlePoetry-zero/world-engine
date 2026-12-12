"""Trusted projections can reuse parsed values, never state-dependent decisions."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from world_engine.domain.models import _component_as, _reuse_component_parsing
from world_engine.domain.components import NeedsComponent


def test_checked_components_revalidate_nested_mutation_and_expire_after_projection():
    entity = SimpleNamespace(id=uuid4(), components={"needs": {"water": {"value": 75}}})
    def read():
        return _component_as(entity, "needs", NeedsComponent)
    with _reuse_component_parsing():
        old = read()
        with _reuse_component_parsing():
            assert read() is old
        entity.components["needs"]["water"]["value"] = 51
        current = read()
        assert current.water.value == 51 and old.water.value == 75
        entity.components["needs"]["water"]["value"] = -41
        with pytest.raises(ValueError):
            read()
    entity.components["needs"]["water"]["value"] = 51
    assert read() is not current


def test_long_replay_keeps_a_bounded_component_payload_budget(monkeypatch):
    import world_engine.domain.models as models

    entity = SimpleNamespace(id=uuid4(), components={"needs": {"water": {"value": 75}}})
    with _reuse_component_parsing():
        monkeypatch.setattr(models, "_MAX_COMPONENT_BYTES", 1)
        first = _component_as(entity, "needs", NeedsComponent)
        assert _component_as(entity, "needs", NeedsComponent) is not first
        cache = models._PARSED_COMPONENTS.get()
        assert cache.encoded_bytes == 0
        monkeypatch.setattr(models, "_MAX_COMPONENT_BYTES", 1024)
        _component_as(entity, "needs", NeedsComponent)
        size = cache.encoded_bytes
        entity.components["needs"]["water"]["value"] = 60
        assert _component_as(entity, "needs", NeedsComponent).water.value == 60
        assert 0 < size == cache.encoded_bytes


@pytest.mark.parametrize("mismatch", ["none", "different_input", "new_tick", "new_private_scope", "reorder"])
def test_recomputed_prefix_is_exact_local_and_single_use(mismatch):
    from world_engine.domain.models import TimeAdvancedEvent, WorldState
    from world_engine.domain.reducers import (
        _capture_recomputed_prefix, _trusted_reducer_batch, _RECORD_PREFIX, apply_event,
    )

    state = WorldState()
    first = TimeAdvancedEvent(to_tick=5)
    last = TimeAdvancedEvent(to_tick=6)
    with _trusted_reducer_batch(state, prevalidated=True, copy_input=False):
        with _capture_recomputed_prefix(state, (first, last)) as proof:
            checkpoint = apply_event(state, first)
            end = apply_event(checkpoint, last)
    assert _RECORD_PREFIX.get() is None
    start = state.model_copy(deep=True) if mismatch == "different_input" else state
    actual = {
        "reorder": last, "new_tick": first.model_copy(update={"to_tick": 4}),
        "new_private_scope": first.model_copy(update={"visibility": {"policy": "public"}}),
    }.get(mismatch, first)
    if mismatch == "none":
        assert proof.consume(start, actual) is checkpoint
        assert proof.consume(checkpoint, last) is end
    else:
        assert proof.consume(start, actual) is None
    assert proof.consume(state, first) is None
    assert proof.consume(checkpoint, last) is None
    with pytest.raises(RuntimeError):
        with _capture_recomputed_prefix(state, [first]):
            raise RuntimeError
    assert _RECORD_PREFIX.get() is None


def test_exact_graph_check_changes_with_nested_references_accounts_day_and_clock(monkeypatch):
    from world_engine.domain import models

    actor = uuid4()
    state = models.WorldState(entities={actor: models.WorldEntity(id=actor, kind="person")})
    checks = []
    original = models._validate_entity_components

    def verify(*args):
        checks.append(args[2:])
        return original(*args)

    monkeypatch.setattr(models, "_validate_entity_components", verify)
    with _reuse_component_parsing():
        models._validate_graph(state, 86400, reuse=True)
        models._validate_graph(state.model_copy(deep=True), 86400, reuse=True)
        models._validate_graph(state, 43200, reuse=True)
        models._validate_graph(state.model_copy(update={"current_tick": 1}), 43200, reuse=True)
        assert checks == [(0, 86400), (0, 43200)]
        state.entities[actor].components["parent_id"] = str(actor)
        for _ in range(2):
            with pytest.raises(ValueError):
                models._validate_graph(state, 43200, reuse=True)
        assert len(checks) == 4
    assert models._PARSED_COMPONENTS.get() is None


def test_earlier_tick_cannot_inherit_successful_birth_check():
    from world_engine.domain import models

    actor = uuid4()
    person = models.WorldEntity(id=actor, kind="person", components={"life": {"birth_tick": 6}})
    state = models.WorldState(current_tick=6, entities={actor: person})
    with _reuse_component_parsing():
        models._validate_graph(state, 86400, reuse=True)
        models._validate_graph(state.model_copy(update={"current_tick": 11}), 86400, reuse=True)
        with pytest.raises(ValueError, match="future birth_tick"):
            models._validate_graph(state.model_copy(update={"current_tick": 5}), 86400, reuse=True)


def test_repeated_hash_still_detects_nested_mutations_and_matches_canonical_bytes():
    from world_engine.domain.models import WorldState
    from world_engine.domain.reducers import (
        _trusted_reducer_batch, state_hash, state_payload_hash, canonical_state_payload,
    )

    state = WorldState(metadata={"facts": [{"visible": False}]})
    with _trusted_reducer_batch(state) as working:
        before = state_hash(working)
        assert before == state_hash(working.model_copy(deep=True))
        working.metadata["facts"][0]["visible"] = True
        assert state_hash(working) != before
        assert state_hash(working) == state_payload_hash(canonical_state_payload(working))
        working.metadata["facts"][0]["visible"] = False
        assert state_hash(working) == before
