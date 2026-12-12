"""Equivalence of per-window consumption routing and the former sorted lookup."""

from uuid import UUID

import pytest
from test_background_routine import _apply, _context, _state
from world_engine.domain import background_routine
from world_engine.domain.components import InventoryComponent, NeedsComponent
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.models import ResourceAccount, TimeAdvancedEvent
from world_engine.domain.reducers import _background, apply_event, ledger_postings, state_hash
from world_engine.rules import RuleEngine
from world_engine.rules.contracts import BackgroundAgentChoice
from world_engine.rules.handlers import resolution
from world_engine.rules.handlers.shared import RuleInvariantError


def _opening(*, missing=False):
    state, observer, people = _state()
    entities = state.entities.copy()
    for person_id in people:
        actor = entities[person_id]
        needs = NeedsComponent.model_validate(actor.components["needs"])
        low = needs.model_copy(
            update={
                "food": needs.food.model_copy(update={"value": 10}),
                "water": needs.water.model_copy(update={"value": 10}),
            }
        )
        entities[person_id] = actor.model_copy(
            update={
                "components": actor.components | {"needs": low.model_dump(mode="json")},
            }
        )
    accounts = {key: value for key, value in state.resources.items() if value.account_type != "consumption_sink"}
    if not missing:
        # Insert the larger IDs first. Do not rely on database row order.
        for number, resource in [(9, "core.water"), (8, "core.food"), (7, "core.food"), (6, "core.water")]:
            accounts[UUID(int=number)] = ResourceAccount(
                resource_id=resource,
                balance=0,
                account_type="consumption_sink",
            )
    return state.model_copy(update={"resources": accounts, "entities": entities}), observer, people


def _old_lookup(resources):
    """Select exactly the account used by the previous policy for each need."""
    result = {}
    for resource_id in ("core.food", "core.water"):
        matches = sorted(
            (
                key
                for key, row in resources.items()
                if row.resource_id == resource_id and row.account_type == "consumption_sink"
            ),
            key=str,
        )
        if matches:
            result[resource_id] = matches[0]
    return result


@pytest.mark.parametrize("missing", [False, True])
def test_routine_uses_one_local_index_per_projection_and_replay_even_when_empty(monkeypatch, missing):
    state, observer, people = _opening(missing=missing)
    before = state_hash(state)
    context = _context(observer)

    def run():
        return RuleEngine().resolve_background_window(
            state,
            from_tick=0,
            to_tick=1,
            context=context,
            choices=(),
            include_actor=True,
        )

    with monkeypatch.context() as oracle:
        oracle.setattr(resolution, "background_consumption_sinks", _old_lookup)
        oracle.setattr(_background, "background_consumption_sinks", _old_lookup)
        old = run()
        original_hash = state_hash(_apply(state, old.events))

    builds = []
    native = background_routine.background_consumption_sinks

    def counted(resources):
        result = native(resources)
        builds.append(result)
        return result

    # The standalone per-person path must not silently re-scan an empty index.
    def unexpected_lookup(_resources):
        raise AssertionError("called standalone lookup inside a batch")

    monkeypatch.setattr(background_routine, "background_consumption_sinks", unexpected_lookup)
    monkeypatch.setattr(resolution, "background_consumption_sinks", counted)
    monkeypatch.setattr(_background, "background_consumption_sinks", counted)
    current = run()
    assert current.outcome.status == "succeeded"
    assert len(builds) == 2 and builds[0] is not builds[1]
    assert builds[0] == builds[1] == _old_lookup(state.resources)
    assert [event.model_dump_json() for event in current.events] == [event.model_dump_json() for event in old.events]
    assert ledger_postings(current.events[1]) == ledger_postings(old.events[1])
    replay = _apply(state, old.events)
    assert len(builds) == 3 and builds[2] is not builds[1]
    assert state_hash(replay) == original_hash and state_hash(state) == before
    if missing:
        assert not ledger_postings(current.events[1])
        assert replay.resources == state.resources
        assert all(item.food.action_count == item.water.action_count == 0 for item in current.events[1].expected_agents)
    else:
        assert replay.resources[UUID(int=6)].balance == replay.resources[UUID(int=7)].balance == len(people)
        assert replay.resources[UUID(int=8)].balance == replay.resources[UUID(int=9)].balance == 0
        # A changed snapshot must reselect its sink and reject the stale receipt.
        introduced = {
            UUID(int=1): ResourceAccount(resource_id="core.water", account_type="consumption_sink", balance=0)
        }
        changed = state.model_copy(update={"resources": state.resources | introduced})
        after_time = apply_event(changed, old.events[0])
        with pytest.raises(InvalidEvent, match="sink"):
            apply_event(after_time, old.events[1])


@pytest.mark.parametrize("missing", [False, True])
def test_explicit_care_preserves_legacy_sink_choice_and_missing_account_error(monkeypatch, missing):
    state, observer, people = _opening(missing=missing)
    context = _context(observer).model_copy(
        update={
            "include_actor_in_background": True,
            "background_choices": [
                BackgroundAgentChoice(entity_id=person, action="drink", resource_id="core.water", quantity="1")
                for person in sorted(people, key=str)
            ],
        }
    )
    builds = []

    def counted(resources):
        builds.append(1)
        return background_routine.background_consumption_sinks(resources)

    monkeypatch.setattr(resolution, "background_consumption_sinks", counted)
    if missing:
        with pytest.raises(RuleInvariantError, match="no registered sink"):
            RuleEngine()._background_needs_event(state, 1, context)
    else:
        batch = RuleEngine()._background_needs_event(state, 1, context)
        assert all(item.consumption_sink_account_id == UUID(int=6) for item in batch.expected_agents)
        replay = _apply(state, [TimeAdvancedEvent(to_tick=1), batch])
        assert replay.resources[UUID(int=6)].balance == len(people)
        assert replay.resources[UUID(int=9)].balance == 0
    assert len(builds) == 1


def test_scan_count_independent_of_person_and_account_counts():
    class Accounts(dict):
        scans = 0

        def items(self):
            self.scans += 1
            return super().items()

    state, _, people = _opening()
    person = state.entities[people[0]]
    accounts = Accounts(state.resources)
    for i in range(800):
        accounts[UUID(int=i + 100)] = ResourceAccount(
            resource_id="core.other",
            account_type="holder",
            owner_id=person.id,
            balance=1,
        )
    args = {
        "needs": NeedsComponent.model_validate(person.components["needs"]),
        "inventory": InventoryComponent.model_validate(person.components["inventory"]),
        "resources": accounts,
        "metadata": state.metadata,
        "routine": None,
        "location_id": person.location_id,
        "from_tick": 0,
        "to_tick": 1,
        "day_seconds": state.calendar.day_seconds,
    }
    reference = background_routine.advance_background_routine(**args)
    assert accounts.scans == 1
    accounts.scans = 0
    index = background_routine.background_consumption_sinks(accounts)
    for _ in range(272):
        assert background_routine.advance_background_routine(**args, consumption_sinks=index) == reference
    assert accounts.scans == 1
