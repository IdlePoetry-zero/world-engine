"""Translate player language to a typed proposal, then commit rule events."""

from .simulation_jobs import SimulationJobs
from .dispatch.context import (
    _MEETING_UNAVAILABLE_CODE,
    _MEETING_UNAVAILABLE_TEXT,
    _ATTENDANCE_UNAVAILABLE_TEXT,
    _INTERLOCUTOR_CUSTODY_RE,
    _asks_interlocutor_about_item_custody,
    action_command_payload,
    _ActionProposalSchemaGenerator,
    _build_action_proposal_schema,
    _requests_life_arrangement,
    _DIALOGUE_TARGET_SCHEMA,
    _DIALOGUE_REPLY_SCHEMA,
    _ACTIONABLE_NAVIGATION_RE,
    _SELF_DIRECTED_NAVIGATION_INTENT_RE,
    _NAVIGATION_CONDITIONAL_LEADIN_RE,
    _contains_actionable_navigation_advice,
    _remove_unverified_navigation_clauses,
    _validate_dialogue_navigation,
    _render_dialogue_navigation,
    _scene_accessible_routes,
    action_scene,
    _self_treatment_context,
    _owned_treatment_medicine,
)
from .dispatch.proposal import ProposalHandlers
from .dispatch.social import SocialHandlers
from .dispatch.testimony import TestimonyHandlers
from .dispatch.dialogue import DialogueHandlers


class RulesActionDispatcher(
    ProposalHandlers,
    SocialHandlers,
    TestimonyHandlers,
    DialogueHandlers,
):
    def __init__(self, repository, models, engine, intent_adapter, context_type, *, open_action_adjudicator=None):
        self.repository = repository
        self.models = models
        self.engine = engine
        self.intent_adapter = intent_adapter
        self.context_type = context_type
        self.open_action_adjudicator = open_action_adjudicator
        self.simulation_jobs = SimulationJobs(repository)
        self.schema = _build_action_proposal_schema(
            intent_adapter, schema_generator=_ActionProposalSchemaGenerator,
        )
        self.life_arrangement_schema = _build_action_proposal_schema(
            intent_adapter, schema_generator=_ActionProposalSchemaGenerator, include_life_arrangement=True,
        )
