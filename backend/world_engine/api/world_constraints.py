"""Version-pinned author controls for a running branch."""

from uuid import UUID, uuid5

from fastapi import APIRouter, Request
from pydantic import ValidationError, model_validator

from world_engine.domain.errors import InvalidEvent

from world_engine.domain.constraint_events import CONSTRAINT_COMMAND, ConstraintSet, ConstraintsRevisedEvent
from world_engine.domain.models import CommandEnvelope, MembershipRole
from world_engine.domain.world_constraints import WORLD_CONSTRAINTS_METADATA_KEY, WorldConstraint

from .contracts import Version
from .serialization import wire


class ConstraintUpdate(ConstraintSet):
    command_id: UUID
    expected_version: Version

    @model_validator(mode="before")
    @classmethod
    def require_explicit_ids(cls, data):
        if isinstance(data, dict) and isinstance(data.get("rules"), list):
            if any(not isinstance(row, dict) or "constraint_id" not in row for row in data["rules"]):
                raise ValueError("每条铁律都需要稳定的编号。")
        return data


def constraints_router(repository, scope):
    router = APIRouter(prefix="/api/v1/worlds/{world_id}/constraints")
    roles = {MembershipRole.OWNER, MembershipRole.EDITOR}

    def present(access, world_id, branch_id):
        repository.authorize_role(access, world_id, roles)
        view = repository.read_world(access, world_id, branch_id)
        rules = []
        # Older opening drafts omitted generated IDs, active flags and empty guard lists.
        # Preserve the original state hash on GET and supply a stable editing identity.
        raw = view.state.metadata.get(WORLD_CONSTRAINTS_METADATA_KEY, [])
        if not isinstance(raw, (list, tuple)):
            raise InvalidEvent("Invalid constraint list")
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                raise InvalidEvent("Invalid constraint entry")
            fields = dict(item)
            fields.setdefault("constraint_id", uuid5(branch_id, f"legacy-constraint:{index}"))
            try:
                rules.append(WorldConstraint.model_validate(fields).model_dump(mode="json"))
            except ValidationError as exc:
                raise InvalidEvent("Invalid constraint entry") from exc
        targets = [
            {"id": entity.id, "name": entity.name}
            for entity in view.state.entities.values()
            if entity.kind in {"character", "person", "npc", "player"}
        ]
        return wire({"state_version": view.branch.state_version, "rules": rules, "targets": targets})

    @router.get("")
    def inspect_constraints(request: Request, world_id: UUID, branch_id: UUID):
        return present(scope(request), world_id, branch_id)

    @router.put("")
    def replace_constraints(request: Request, world_id: UUID, branch_id: UUID, body: ConstraintUpdate):
        access = scope(request)
        repository.authorize_role(access, world_id, roles)
        command = CommandEnvelope(
            command_id=body.command_id, actor_id=access.user_id,
            expected_state_version=int(body.expected_version),
            idempotency_key=f"constraints:{body.command_id}", command_type=CONSTRAINT_COMMAND,
            payload=body.model_dump(mode="json", include={"rules"}),
        )
        event = ConstraintsRevisedEvent(event_id=uuid5(body.command_id, CONSTRAINT_COMMAND), rules=body.rules)
        repository.commit_command(access, world_id, branch_id, command, [event])
        return present(access, world_id, branch_id)

    return router
