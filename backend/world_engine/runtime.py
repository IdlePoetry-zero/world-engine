"""Explicit local application bootstrap; importing this module changes no state."""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
import asyncio
from dataclasses import replace
import logging
import json
import os
from pathlib import Path
import sqlite3
from threading import Lock
import time
from uuid import uuid4

from alembic import command
from alembic.config import Config

from world_engine.adapters.models.contracts import ENV_CREDENTIAL_ENDPOINTS, RoleTask
from world_engine.adapters.models.errors import ProviderError, ProviderErrorCode
from world_engine.adapters.models.gateway import ModelGateway
from world_engine.adapters.models.secrets import CompositeSecretResolver, EnvironmentSecretResolver
from world_engine.adapters.credentials.native import system_credential_store
from world_engine.api.app import create_app
from world_engine.api.security import LocalSession
from world_engine.application.operations import ModelOperations, OperationsStore
from world_engine.application.model_decisions import invoke_model_decision
from world_engine.application.pricing import bundled_price
from world_engine.application.worlds import WorldApplication
from world_engine.application.conversation import ConversationApplication, ConversationStore
from world_engine.application.instance_lock import LocalInstanceLock
from world_engine.application.credentials import CredentialService, AccountCredentialResolver
from world_engine.application.authoring import AuthoringApplication
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.open_action_adjudicator import OpenActionAdjudicator
from world_engine.application.backups import BackupLimits, DEFAULT_LIMITS
from world_engine.application.media_contracts import MediaRegistry
from world_engine.application.media_assets import MediaAssetStore
from world_engine.application.media_authorization import RepositoryMediaAuthorizer
from world_engine.application.media_jobs import MediaJobWorker
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.domain.ambient_events import AMBIENT_EVENT_HANDLER
from world_engine.domain.macro_evolution import MACRO_EVOLUTION_BEAT_HANDLER
from world_engine.application.worker_lease import (
    resolve_many_under_lease, resolve_under_lease, safe_failure_trace,
)
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER, RuleContext
from world_engine.rules.engine import RuleEngine
from world_engine.domain.models import AccessScope
from world_engine.domain.errors import Conflict, InvalidLease, StorageBusy
from world_engine.simulation.windows.shared import StaleDecisionResponse
from world_engine.domain.models import JobStatus
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository
from world_engine.storage.backup_import import WorldBackupImporter


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def local_identity(directory: Path) -> AccessScope:
    """Publish a complete identity file atomically even with concurrent startup."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "local-identity.json"
    if not target.exists():
        proposed = {"tenant_id": str(uuid4()), "user_id": str(uuid4())}
        temporary = directory / f".identity-{uuid4()}.tmp"
        try:
            with temporary.open("x", encoding="utf-8") as handle:
                json.dump(proposed, handle)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                pass
        finally:
            temporary.unlink(missing_ok=True)
    # Corruption must fail visibly; never generate a different owner over an
    # existing world database and make a player's saves appear lost.
    return AccessScope.model_validate_json(target.read_text(encoding="utf-8"))


def migrate(database_url: str):
    configuration = Config(str(PROJECT_ROOT / "backend" / "migrations" / "alembic.ini"))
    configuration.attributes["database_url"] = database_url
    command.upgrade(configuration, "head")


def initialize_model_settings(store: OperationsStore, identity: AccessScope):
    if store.list_providers(identity):
        return
    deepseek = store.save_provider(identity, {
        "kind": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com",
        "default_model": "deepseek-flash", "secret_ref": "env:WORLD_ENGINE_DEEPSEEK_API_KEY", "enabled": True,
    }, "deepseek")
    store.save_provider(identity, {
        "kind": "ollama", "name": "本地 Ollama", "base_url": "http://127.0.0.1:11434",
        "default_model": "qwen3:8b-q4_k_m", "secret_ref": None, "enabled": True,
    }, "ollama")
    store.save_settings(identity, {
        "speed": "balanced", "depth": "deep", "local_only": True,
        "routes": {
            role.value: {
                "provider_id": deepseek["provider_id"], "model": "deepseek-flash",
                "fallbacks": [{"provider_id": "ollama"}],
            }
            for role in RoleTask if role is not RoleTask.EMBEDDING
        },
    })


async def _invoke_worker_model_decision(operations, repository, scope, lease, job, decision):
    """Dispatch ordinary choices and typed NPC plan reviews through their own path.

    Keep the planning import lazy so older frozen probe environments can still
    import this runtime when they never encounter an NPC plan review.
    """
    if decision.kind == "npc.plan_review":
        from world_engine.application.model_decisions import invoke_npc_planning

        return await invoke_npc_planning(operations, repository, scope, lease, job, decision)
    if decision.kind == AMBIENT_EVENT_HANDLER:
        from world_engine.application.ambient_event_host import invoke_ambient_event

        return await invoke_ambient_event(operations, repository, scope, lease, job, decision)
    if decision.kind == LIVING_NPC_BEAT_HANDLER:
        from world_engine.application.living_world_host import invoke_living_npc_beat

        return await invoke_living_npc_beat(operations, repository, scope, lease, job, decision)
    if decision.kind == MACRO_EVOLUTION_BEAT_HANDLER:
        from world_engine.application.living_world_host import invoke_macro_evolution_beat

        return await invoke_macro_evolution_beat(operations, repository, scope, lease, job, decision)
    if decision.kind == "npc.reflection":
        from world_engine.application.model_decisions import invoke_npc_reflection

        return await invoke_npc_reflection(operations, repository, scope, lease, job, decision)
    if decision.kind == "npc.meeting_attendance":
        from world_engine.application.model_decisions import invoke_autonomous_meeting_attendance

        return await invoke_autonomous_meeting_attendance(operations, repository, scope, lease, job, decision)
    if decision.kind == "organization.vacancy_vote":
        from world_engine.application.autonomous_vacancy_decisions import invoke_autonomous_vacancy_vote

        return await invoke_autonomous_vacancy_vote(operations, repository, scope, lease, job, decision)
    return await invoke_model_decision(operations, scope, lease, job, decision)


def build_application(*, data_directory: Path | None = None, catalog=None, port: int = 8000,
                      run_simulation_worker: bool = True, media_registry: MediaRegistry | None = None,
                      backup_limits: BackupLimits | None = None, compact_ledger: bool = False):
    directory = (data_directory or PROJECT_ROOT / ".data").resolve()
    directory.mkdir(parents=True, exist_ok=True)
    backup_scratch_directory = directory / "backup-scratch"
    backup_scratch_directory.mkdir(parents=True, exist_ok=True)
    database_url = os.environ.get("WORLD_ENGINE_DATABASE_URL", f"sqlite:///{(directory / 'world-engine.db').as_posix()}")
    if database_url.startswith("sqlite:") and sqlite3.sqlite_version_info < (3, 51, 3):
        raise RuntimeError("SQLite 3.51.3 or newer is required; use the project's patched runtime")
    process_lock = LocalInstanceLock(directory / "application.lock")
    database = None
    try:
        identity = local_identity(directory)
        migrate(database_url)
        database = Database(database_url)
        if compact_ledger:
            database.enable_compact_ledger()
        restore_with_compact_ledger = database.uses_compact_ledger()
        if catalog is None:
            from world_engine.content import ContentCatalog
            catalog = ContentCatalog()
        store = OperationsStore(directory / "operations.db")
        initialize_model_settings(store, identity)
        credentials = CredentialService(store, system_credential_store())
        gateway = ModelGateway(secret_resolver=CompositeSecretResolver([
            EnvironmentSecretResolver(ENV_CREDENTIAL_ENDPOINTS),
            AccountCredentialResolver(credentials, identity),
        ]), price_resolver=bundled_price)
        operations = ModelOperations(store, gateway)
        origins = frozenset({f"http://127.0.0.1:{port}", f"http://localhost:{port}", "http://127.0.0.1:5173", "http://localhost:5173"})
        cookie_name = "world_engine_session" if port == 8000 else f"world_engine_session_{port}"
        session = LocalSession(str(identity.user_id), str(identity.tenant_id), origins, cookie_name=cookie_name)
        worlds = WorldApplication(WorldRepository(database), catalog)
        conversation_store = ConversationStore(store)
        conversation_store.recover_inflight()
        actions = RulesActionDispatcher(
            worlds.repository,
            operations,
            RuleEngine(),
            ACTION_INTENT_ADAPTER,
            RuleContext,
            open_action_adjudicator=OpenActionAdjudicator(operations),
        )
        conversations = ConversationApplication(worlds, operations, conversation_store, actions=actions)
        authoring = AuthoringApplication(worlds.repository, store)
        restore_lock = Lock()

        def restore_copy(_scope, original, upgrade=None):
            verified = original if upgrade is None else upgrade.bind_copy(original)
            target_version = verified.world.ruleset_version
            migration = {"source_ruleset_version": original.world.ruleset_version} if upgrade is not None else {}
            metadata = {"ruleset_version": target_version} | migration
            directory_key = verified.archive_sha256 if upgrade is None else f"{verified.archive_sha256}-ruleset-{target_version}"
            with restore_lock:
                destination = directory / "restored" / directory_key
                destination.mkdir(parents=True, exist_ok=True)
                target_url = f"sqlite:///{(destination / 'world-engine.db').as_posix()}"
                new_owner = local_identity(destination)
                migrate(target_url)
                target = Database(target_url)
                try:
                    repository = WorldRepository(target)
                    existing = repository.list_worlds(new_owner)
                    if existing:
                        if (len(existing) != 1 or existing[0].world_id != verified.world.world_id
                                or existing[0].ruleset_version != target_version
                                or existing[0].pack_version != verified.world.pack_version):
                            raise Conflict("The restore destination belongs to a different world.")
                        return verified.summary() | {"data_directory": str(destination), "duplicate": True} | metadata
                    if restore_with_compact_ledger:
                        target.enable_compact_ledger()
                    imported = WorldBackupImporter(
                        repository, scratch_directory=backup_scratch_directory,
                    ).import_verified_backup(new_owner, verified)
                    return imported.to_dict() | {"data_directory": str(destination), "duplicate": False} | metadata
                finally:
                    target.dispose()

        media_assets = MediaAssetStore(directory / "media")
        media_worker = (MediaJobWorker(worlds.repository, media_registry, media_assets,
                                      RepositoryMediaAuthorizer(worlds.repository))
                        if media_registry is not None else None)
        app = create_app(worlds, session, operations=operations, credentials=credentials, conversations=conversations, authoring=authoring,
                         static_directory=PROJECT_ROOT / "frontend" / "dist", restore_copy=restore_copy,
                         restore_ruleset_copy=restore_copy,
                         media_registry=media_registry, media_assets=media_assets, backup_limits=backup_limits,
                         backup_scratch_directory=backup_scratch_directory)

        @asynccontextmanager
        async def lifespan(_app):
            stop = asyncio.Event()
            jobs = SimulationJobs(worlds.repository)
            worker_id = f"local:{uuid4()}"

            async def resolve_model_decision(lease, decision):
                job = await asyncio.to_thread(worlds.repository.read_job, identity, lease.job_id)
                try:
                    return await _invoke_worker_model_decision(
                        operations, worlds.repository, identity, lease, job, decision,
                    )
                except StorageBusy:
                    raise
                except Exception as exc:
                    timed_out = isinstance(exc, TimeoutError) or (
                        isinstance(exc, ProviderError) and exc.code is ProviderErrorCode.TIMEOUT
                    )
                    reason = "MODEL_DECISION_TIMEOUT" if timed_out else "MODEL_DECISION_UNAVAILABLE"
                    try:
                        await asyncio.to_thread(worlds.repository.finish_job, lease, JobStatus.PAUSED,
                                                result={"error": reason, "request_id": str(decision.request_id)})
                    except InvalidLease:
                        pass
                    raise

            async def resolve_prefetched_model_decision(lease, decision):
                job = await asyncio.to_thread(worlds.repository.read_job, identity, lease.job_id)
                return await _invoke_worker_model_decision(
                    operations, worlds.repository, identity, lease, job, decision,
                )

            async def advance_simulation(lease, *, model_decision=None):
                while True:
                    try:
                        return await asyncio.to_thread(jobs.advance, identity, lease, model_decision=model_decision)
                    except StorageBusy:
                        if stop.is_set():
                            raise
                        try:
                            await asyncio.wait_for(stop.wait(), timeout=0.5)
                        except TimeoutError:
                            continue
                        raise

            async def commit_prefetched_decisions(lease, first_outcome):
                initial_requests = tuple(getattr(first_outcome, "decision_requests", ()))
                extras = tuple(getattr(first_outcome, "prefetch_requests", ()))
                if (
                    len(initial_requests) != 1
                    or initial_requests[0].kind != LIVING_NPC_BEAT_HANDLER
                    or not extras
                    or not jobs.prefetch_policy.enabled
                ):
                    return lease, first_outcome
                requested_extras = extras[: jobs.prefetch_policy.max_batch_size - 1]
                reserved = await asyncio.to_thread(
                    jobs.reserve_prefetch_budget, lease, requested=len(requested_extras),
                )
                if reserved == 0:
                    return lease, first_outcome
                requests = (initial_requests[0], *requested_extras[:reserved])
                await asyncio.to_thread(jobs.update_progress_stage, identity, lease, stage="waiting_model_decision")
                lease_ref = [lease]
                started = time.perf_counter()
                try:
                    lease, responses = await resolve_many_under_lease(
                        lease,
                        requests,
                        resolve_prefetched_model_decision,
                        worlds.repository.renew_job,
                        concurrency=jobs.prefetch_policy.max_concurrency,
                        seconds=120,
                        deadline_seconds=jobs.prefetch_policy.deadline_seconds,
                        on_renew=lambda renewed: lease_ref.__setitem__(0, renewed),
                    )
                except (StorageBusy, InvalidLease):
                    lease = lease_ref[0]
                    try:
                        await asyncio.to_thread(jobs.settle_prefetch_budget, lease)
                    except InvalidLease:
                        pass
                    raise
                except StaleDecisionResponse:
                    lease = lease_ref[0]
                    attempted = await asyncio.to_thread(jobs.settle_prefetch_budget, lease)
                    logging.getLogger(__name__).info(
                        "Living NPC prefetch requests=%d attempts=%d hits=0 discarded=%d reason=stale_checkpoint elapsed_ms=%.0f",
                        reserved, attempted, attempted, (time.perf_counter() - started) * 1000,
                    )
                    return lease, await advance_simulation(lease)
                except Exception as error:
                    lease = lease_ref[0]
                    attempted = await asyncio.to_thread(jobs.settle_prefetch_budget, lease)
                    logging.getLogger(__name__).info(
                        "Living NPC prefetch requests=%d attempts=%d hits=0 discarded=%d reason=provider_error elapsed_ms=%.0f",
                        reserved, attempted, attempted, (time.perf_counter() - started) * 1000,
                    )
                    timed_out = isinstance(error, TimeoutError) or (
                        isinstance(error, ProviderError) and error.code is ProviderErrorCode.TIMEOUT
                    )
                    reason = "MODEL_DECISION_TIMEOUT" if timed_out else "MODEL_DECISION_UNAVAILABLE"
                    try:
                        await asyncio.to_thread(
                            worlds.repository.finish_job,
                            lease,
                            JobStatus.PAUSED,
                            result={
                                "error": reason,
                                "request_ids": [str(request.request_id) for request in requests],
                            },
                        )
                    except InvalidLease:
                        pass
                    raise

                attempted = await asyncio.to_thread(jobs.settle_prefetch_budget, lease)
                outcome = first_outcome
                hits = 0
                context_misses = 0
                reason = "completed"
                for index, (requested, answer) in enumerate(zip(requests, responses, strict=True)):
                    invalid_answer = isinstance(answer, BaseException)
                    if not invalid_answer and (
                        answer.request_id != requested.request_id
                        or answer.state_version != requested.state_version
                        or answer.at_tick != requested.at_tick
                    ):
                        invalid_answer = True
                    if index == 0 and invalid_answer:
                        logging.getLogger(__name__).info(
                            "Living NPC prefetch requests=%d attempts=%d hits=0 discarded=%d reason=current_request_fallback elapsed_ms=%.0f",
                            reserved, attempted, attempted, (time.perf_counter() - started) * 1000,
                        )
                        await asyncio.to_thread(
                            jobs.update_progress_stage, identity, lease, stage="waiting_model_decision",
                        )
                        lease, serial_answer = await resolve_under_lease(
                            lease, initial_requests[0], resolve_model_decision,
                            worlds.repository.renew_job,
                        )
                        await asyncio.to_thread(
                            jobs.update_progress_stage, identity, lease, stage="replaying",
                        )
                        return lease, await advance_simulation(lease, model_decision=serial_answer)
                    if index:
                        previous_checkpoint = None
                        while True:
                            outcome = await advance_simulation(lease)
                            if getattr(outcome, "decision_requests", ()):
                                break
                            if getattr(outcome, "outcome", None) != "advanced":
                                logging.getLogger(__name__).info(
                                    "Living NPC prefetch requests=%d attempts=%d hits=%d discarded=%d context_misses=%d reason=job_stopped elapsed_ms=%.0f",
                                    reserved, attempted, hits, attempted - hits, context_misses,
                                    (time.perf_counter() - started) * 1000,
                                )
                                return lease, outcome
                            projected_view = await asyncio.to_thread(
                                worlds.repository.borrow_simulation_input,
                                identity, lease.world_id, lease.branch_id,
                            )
                            projected_schedule = next(
                                (row for row in projected_view.state.scheduled_events
                                 if row.id == requested.causal_subject_id),
                                None,
                            )
                            if (
                                projected_view.state.current_tick > requested.at_tick
                                or projected_schedule is None
                                or projected_schedule.status != "queued"
                                or projected_schedule.due_tick != requested.at_tick
                            ):
                                logging.getLogger(__name__).info(
                                    "Living NPC prefetch requests=%d attempts=%d hits=%d discarded=%d context_misses=%d reason=boundary_passed elapsed_ms=%.0f",
                                    reserved, attempted, hits, attempted - hits, context_misses,
                                    (time.perf_counter() - started) * 1000,
                                )
                                return lease, outcome
                            checkpoint = (projected_view.branch.state_version, projected_view.state.current_tick)
                            if checkpoint == previous_checkpoint:
                                logging.getLogger(__name__).info(
                                    "Living NPC prefetch requests=%d attempts=%d hits=%d discarded=%d context_misses=%d reason=boundary_not_progressing elapsed_ms=%.0f",
                                    reserved, attempted, hits, attempted - hits, context_misses,
                                    (time.perf_counter() - started) * 1000,
                                )
                                return lease, outcome
                            previous_checkpoint = checkpoint
                        current_request = outcome.decision_requests[0]
                        if (
                            invalid_answer
                            or current_request.kind != LIVING_NPC_BEAT_HANDLER
                            or current_request.causal_subject_id != requested.causal_subject_id
                            or current_request.actor_id != requested.actor_id
                            or current_request.at_tick != requested.at_tick
                        ):
                            if current_request.decision_owner == "model" and current_request.options:
                                if invalid_answer:
                                    reason = "prefetch_error_fallback"
                                await asyncio.to_thread(
                                    jobs.update_progress_stage, identity, lease, stage="waiting_model_decision",
                                )
                                lease, serial_answer = await resolve_under_lease(
                                    lease, current_request, resolve_model_decision,
                                    worlds.repository.renew_job,
                                )
                                await asyncio.to_thread(
                                    jobs.update_progress_stage, identity, lease, stage="replaying",
                                )
                                logging.getLogger(__name__).info(
                                    "Living NPC prefetch requests=%d attempts=%d hits=%d discarded=%d context_misses=%d reason=%s elapsed_ms=%.0f",
                                    reserved, attempted, hits, attempted - hits, context_misses, reason,
                                    (time.perf_counter() - started) * 1000,
                                )
                                return lease, await advance_simulation(lease, model_decision=serial_answer)
                            return lease, outcome

                        view, controlled = await asyncio.gather(
                            asyncio.to_thread(
                                worlds.repository.read_world, identity, lease.world_id, lease.branch_id,
                            ),
                            asyncio.to_thread(
                                worlds.repository.world_actor_control_ids, identity, lease.world_id,
                            ),
                        )
                        schedule_id = requested.causal_subject_id
                        schedule = next(
                            (row for row in view.state.scheduled_events if row.id == schedule_id), None,
                        )
                        from world_engine.application.living_world_host import living_npc_prefetch_is_compatible

                        if schedule is None or not living_npc_prefetch_is_compatible(
                            view.state, schedule, controlled, answer,
                        ):
                            # Discard the rest of this snapshot's results and recalculate serially.
                            context_misses += 1
                            await asyncio.to_thread(
                                jobs.update_progress_stage, identity, lease, stage="waiting_model_decision",
                            )
                            lease, serial_answer = await resolve_under_lease(
                                lease, current_request, resolve_model_decision,
                                worlds.repository.renew_job,
                            )
                            await asyncio.to_thread(
                                jobs.update_progress_stage, identity, lease, stage="replaying",
                            )
                            logging.getLogger(__name__).info(
                                "Living NPC prefetch requests=%d attempts=%d hits=%d discarded=%d context_misses=%d reason=context_changed elapsed_ms=%.0f",
                                reserved, attempted, hits, attempted - hits, context_misses,
                                (time.perf_counter() - started) * 1000,
                            )
                            return lease, await advance_simulation(lease, model_decision=serial_answer)
                        answer = answer.model_copy(update={
                            "request_id": current_request.request_id,
                            "state_version": current_request.state_version,
                            "at_tick": current_request.at_tick,
                            "living_npc_state_hash": view.state_hash,
                        })
                        hits += 1

                    await asyncio.to_thread(jobs.update_progress_stage, identity, lease, stage="replaying")
                    outcome = await advance_simulation(lease, model_decision=answer)
                    if getattr(outcome, "outcome", None) != "advanced":
                        logging.getLogger(__name__).info(
                            "Living NPC prefetch requests=%d attempts=%d hits=%d discarded=%d context_misses=%d reason=job_stopped elapsed_ms=%.0f",
                            reserved, attempted, hits, attempted - hits, context_misses,
                            (time.perf_counter() - started) * 1000,
                        )
                        return lease, outcome
                logging.getLogger(__name__).info(
                    "Living NPC prefetch requests=%d attempts=%d hits=%d discarded=%d context_misses=%d reason=completed elapsed_ms=%.0f",
                    reserved, attempted, hits, attempted - hits, context_misses,
                    (time.perf_counter() - started) * 1000,
                )
                return lease, outcome

            async def run_jobs():
                while not stop.is_set():
                    lease = None
                    try:
                        lease = await asyncio.to_thread(
                            worlds.repository.claim_job, worker_id,
                            job_types=("simulation.long_action", "simulation.world_advance"), lease_seconds=120,
                        )
                        renew_at = time.monotonic() + 60 if lease is not None else None
                        progress_initialized = False
                        while lease is not None and not stop.is_set():
                            if renew_at is not None and time.monotonic() >= renew_at:
                                lease = await asyncio.to_thread(worlds.repository.renew_job, lease, lease_seconds=120)
                                renew_at = time.monotonic() + 60
                            if not progress_initialized:
                                await asyncio.to_thread(jobs.update_progress, identity, lease, stage="replaying")
                                progress_initialized = True
                            outcome = await advance_simulation(lease)
                            pending = getattr(outcome, "decision_requests", ())
                            if (len(pending) == 1 and not outcome.events
                                and pending[0].decision_owner == "model"
                                and (pending[0].kind == "npc.plan_review" or pending[0].options)):
                                if (
                                    pending[0].kind == LIVING_NPC_BEAT_HANDLER
                                    and getattr(outcome, "prefetch_requests", ())
                                    and jobs.prefetch_policy.enabled
                                ):
                                    lease, outcome = await commit_prefetched_decisions(lease, outcome)
                                pending_after_prefetch = getattr(outcome, "decision_requests", ())
                                if (
                                    len(pending_after_prefetch) == 1
                                    and not getattr(outcome, "events", ())
                                    and pending_after_prefetch[0].decision_owner == "model"
                                    and pending_after_prefetch[0].options
                                ):
                                    await asyncio.to_thread(
                                        jobs.update_progress_stage, identity, lease, stage="waiting_model_decision",
                                    )
                                    lease = await asyncio.to_thread(
                                        worlds.repository.renew_job, lease, lease_seconds=120,
                                    )
                                    renew_at = time.monotonic() + 60
                                    lease, answer = await resolve_under_lease(
                                        lease, pending_after_prefetch[0], resolve_model_decision, worlds.repository.renew_job,
                                    )
                                    await asyncio.to_thread(
                                        jobs.update_progress_stage, identity, lease, stage="replaying",
                                    )
                                    outcome = await advance_simulation(lease, model_decision=answer)
                            if (
                                getattr(outcome, "outcome", None) == "decision_required"
                                and len(getattr(outcome, "decision_requests", ())) == 1
                                and outcome.decision_requests[0].decision_owner == "model"
                            ):
                                continue
                            if getattr(outcome, "outcome", None) != "advanced":
                                break
                    except InvalidLease:
                        logging.getLogger(__name__).info("Simulation worker lost lease job=%s", getattr(lease, "job_id", None))
                    except (Conflict, StorageBusy):
                        pass
                    except Exception as error:
                        logging.getLogger(__name__).error(
                            "Simulation worker failure job=%s type=%s frames=%s",
                            getattr(lease, "job_id", None), type(error).__name__, safe_failure_trace(error),
                        )
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=0.5)
                    except TimeoutError:
                        pass

            async def run_media_jobs():
                while not stop.is_set():
                    try:
                        if await media_worker.process_one(worker_id) is not None:
                            continue
                    except Exception as error:
                        logging.getLogger(__name__).error("Media worker failure: %s", type(error).__name__)
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=0.5)
                    except TimeoutError:
                        pass

            worker = asyncio.create_task(run_jobs()) if run_simulation_worker else None
            media_task = asyncio.create_task(run_media_jobs()) if media_worker is not None else None
            try:
                yield
            finally:
                stop.set()
                async with AsyncExitStack() as cleanup:
                    cleanup.callback(process_lock.close)
                    cleanup.callback(database.dispose)
                    cleanup.push_async_callback(gateway.aclose)
                    if media_task is not None:
                        media_task.cancel()
                        await asyncio.gather(media_task, return_exceptions=True)
                    if worker is not None:
                        await worker

        app.router.lifespan_context = lifespan
        return app
    except BaseException:
        if database is not None:
            database.dispose()
        process_lock.close()
        raise


def main():
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(description="Start the local world engine.")
    parser.add_argument("--data-directory", type=Path, help="Open an independent local data directory.")
    parser.add_argument("--compact-ledger", action="store_true", help="Use compact ledger storage in a new data directory.")
    parser.add_argument("--port", type=int, default=8000, help="Loopback HTTP port.")
    parser.add_argument("--windows-speech", action="store_true", help="Enable the local Windows speech plugin.")
    parser.add_argument("--windows-speech-voice", help="Use a named installed Windows voice.")
    mib = 1024 * 1024
    parser.add_argument("--backup-compressed-mib", type=int, default=DEFAULT_LIMITS.compressed_bytes // mib,
                        help="Compressed upload and download limit in MiB.")
    parser.add_argument("--backup-expanded-mib", type=int, default=DEFAULT_LIMITS.uncompressed_bytes // mib,
                        help="Expanded archive limit in MiB.")
    arguments = parser.parse_args()
    if not 1 <= arguments.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if arguments.data_directory is not None and os.environ.get("WORLD_ENGINE_DATABASE_URL"):
        parser.error("Unset WORLD_ENGINE_DATABASE_URL before opening an independent data directory.")
    if arguments.compact_ledger and arguments.data_directory is None:
        parser.error("--compact-ledger requires an explicit --data-directory.")
    if arguments.windows_speech_voice and not arguments.windows_speech:
        parser.error("--windows-speech-voice requires --windows-speech.")
    if arguments.backup_compressed_mib <= 0 or arguments.backup_expanded_mib <= 0:
        parser.error("Backup limits must be positive.")
    backup_limits = replace(DEFAULT_LIMITS, compressed_bytes=arguments.backup_compressed_mib * mib,
                            uncompressed_bytes=arguments.backup_expanded_mib * mib)
    media_registry = None
    if arguments.windows_speech:
        from world_engine.adapters.media.windows_speech import WindowsSpeechError, register_windows_speech

        media_registry = MediaRegistry()
        try:
            register_windows_speech(media_registry, voice_name=arguments.windows_speech_voice)
        except WindowsSpeechError as error:
            parser.error(str(error))
    # One authoritative local API process. Background jobs still require leases;
    # account/network deployment uses a separate explicitly configured entrypoint.
    uvicorn.run(build_application(data_directory=arguments.data_directory, port=arguments.port,
                                  media_registry=media_registry, backup_limits=backup_limits,
                                  compact_ledger=arguments.compact_ledger),
                host="127.0.0.1", port=arguments.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
