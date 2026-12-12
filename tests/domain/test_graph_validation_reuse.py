from decimal import Decimal
from uuid import uuid4

import pytest

from world_engine.domain import models


def test_graph_reuse_key_includes_all_components_and_checks_nested_graph_changes(monkeypatch):
    actor_id = uuid4()
    actor = models.WorldEntity(
        id=actor_id,
        kind="person",
        components={
            "life": {"birth_tick": 0},
            "public_description": "z" * 4000,
        },
    )
    state = models.WorldState(entities={actor_id: actor})
    calls = 0
    original = models._validate_entity_components

    def counted(*args):
        nonlocal calls
        calls += 1
        return original(*args)

    monkeypatch.setattr(models, "_validate_entity_components", counted)

    with models._reuse_component_parsing():
        models._validate_graph(state, 86_400, reuse=True)
        cache = models._PARSED_COMPONENTS.get()
        assert cache is not None and cache.last_graph is not None
        assert b"public_description" in cache.last_graph[0]
        assert b"z" * 100 in cache.last_graph[0]
        models._validate_graph(state, 86_400, reuse=True)
        assert calls == 1

        # Even a currently descriptive field is part of the checked key.
        actor.components["public_description"] = "y" * 4000
        models._validate_graph(state, 86_400, reuse=True)
        assert calls == 2

        # Nested graph inputs remain exact: a future birth tick invalidates the
        # proof and fails validation. Restoring the previously checked graph at
        # a later tick reuses its earlier proof; another graph-field change is
        # validated and becomes the next proof.
        state.entities[actor_id].components["life"]["birth_tick"] = 1
        with pytest.raises(ValueError, match="future birth_tick"):
            models._validate_graph(state, 86_400, reuse=True)
        assert calls == 3
        state.entities[actor_id].components["life"]["birth_tick"] = 0
        state = state.model_copy(update={"current_tick": 1})
        models._validate_graph(state, 86_400, reuse=True)
        assert calls == 3
        state.entities[actor_id] = state.entities[actor_id].model_copy(update={"status": "retired"})
        models._validate_graph(state, 86_400, reuse=True)
        assert calls == 4


def test_graph_reuse_key_still_tracks_resource_mutations():
    actor_id, account_id = uuid4(), uuid4()
    actor = models.WorldEntity(
        id=actor_id,
        kind="person",
        components={
            "inventory": {
                "lots": [{
                    "lot_id": str(uuid4()),
                    "account_id": str(account_id),
                    "resource_id": "grain",
                    "quantity": "5",
                }],
            },
        },
    )
    state = models.WorldState(
        entities={actor_id: actor},
        resources={account_id: models.ResourceAccount(
            resource_id="grain", balance=Decimal("10"), owner_id=actor_id,
        )},
    )

    with models._reuse_component_parsing():
        models._validate_graph(state, 86_400, reuse=True)
        state.resources[account_id] = state.resources[account_id].model_copy(
            update={"balance": Decimal("4")},
        )
        with pytest.raises(ValueError, match="inventory lots exceed account balance"):
            models._validate_graph(state, 86_400, reuse=True)


def test_graph_reuse_context_is_replay_local_and_resets_after_failure():
    state = models.WorldState()
    with pytest.raises(RuntimeError, match="replay failed"):
        with models._reuse_component_parsing():
            cache = models._PARSED_COMPONENTS.get()
            assert cache is not None
            with models._reuse_component_parsing():
                assert models._PARSED_COMPONENTS.get() is cache
            raise RuntimeError("replay failed")

    assert models._PARSED_COMPONENTS.get() is None
    with models._reuse_component_parsing():
        models._validate_graph(state, 86_400, reuse=True)
        assert models._PARSED_COMPONENTS.get().last_graph is not None
