"""Branch-local, replayable changes to author constraints."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .world_constraints import WorldConstraint

CONSTRAINT_EVENT = "core.world_constraints_revised.v1"
CONSTRAINT_COMMAND = "author.revise_world_constraints"


class ConstraintSet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    rules: tuple[WorldConstraint, ...] = Field(max_length=128)

    @model_validator(mode="after")
    def validate_scopes(self):
        if len({rule.constraint_id for rule in self.rules}) != len(self.rules):
            raise ValueError("每条世界铁律都需要独立的编号。")
        for rule in self.rules:
            if ((rule.target_entity_id is not None) != (rule.scope == "entity")
                    or (rule.target_tier is not None) != (rule.scope == "tier")):
                raise ValueError("铁律目标与适用范围不一致。")
            if len(set(rule.hard_guards)) != len(rule.hard_guards):
                raise ValueError("同一条铁律中存在重复的硬性限制。")
        return self


class ConstraintsRevisedEvent(ConstraintSet):
    type: Literal["core.world_constraints_revised.v1"] = CONSTRAINT_EVENT
    event_id: UUID
    visibility: dict[str, Literal["author_only"]] = Field(default_factory=lambda: {"policy": "author_only"})

    @model_validator(mode="before")
    @classmethod
    def require_stable_replay_ids(cls, value):
        if isinstance(value, dict) and isinstance(value.get("rules"), (list, tuple)):
            if any(isinstance(row, dict) and "constraint_id" not in row for row in value["rules"]):
                raise ValueError("Persisted world constraints require explicit IDs.")
        return value

    @model_validator(mode="after")
    def author_only(self):
        if self.visibility != {"policy": "author_only"}:
            raise ValueError("World constraint revisions must be author-only.")
        return self
