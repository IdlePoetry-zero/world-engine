"""Declarative, pack-authored living-world guidance.

The engine consumes these bounded descriptions as context. Macro clocks are
data only; special ability IDs can activate only when the engine has a
registered policy for them.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .macro_evolution import MacroClockCategory


_Text = Annotated[str, Field(min_length=1, max_length=240)]
_Identifier = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z][a-zA-Z0-9_.:-]*$")]


class _LivingProfileModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class LivingMacroClockProfile(_LivingProfileModel):
    title: Annotated[str, Field(min_length=1, max_length=120)]
    category: MacroClockCategory
    consequence: Annotated[str, Field(min_length=1, max_length=320)]
    segments: StrictInt = Field(default=6, ge=4, le=12)


class LivingWorldProfile(_LivingProfileModel):
    """Pack-supplied, non-executable starting material for NPC and region context."""

    profile_id: _Identifier
    version: Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$")]
    life_pursuits: tuple[_Text, ...] = Field(min_length=1, max_length=48)
    regional_questions: tuple[_Text, ...] = Field(default=(), max_length=24)
    growth_tracks: tuple[_Text, ...] = Field(default=(), max_length=24)
    special_ability_policy_ids: tuple[_Identifier, ...] = Field(default=(), max_length=48)
    macro_clock: LivingMacroClockProfile | None = None

    @model_validator(mode="after")
    def profile_lists_are_distinct(self) -> LivingWorldProfile:
        for values, label in (
            (self.life_pursuits, "life pursuits"),
            (self.regional_questions, "regional questions"),
            (self.growth_tracks, "growth tracks"),
            (self.special_ability_policy_ids, "special ability policy IDs"),
        ):
            if len(values) != len(set(values)):
                raise ValueError(f"living-world profile {label} must be unique")
        return self
