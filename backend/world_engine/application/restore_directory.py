"""Install a verified archive into an isolated local copy with explicit reuse."""
from threading import Lock
from uuid import UUID

from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository
from world_engine.storage.backup_import import WorldBackupImporter
from world_engine.domain.errors import Conflict


def local_restore_factory(directory, *, local_identity, migrate, restore_with_compact_ledger, backup_scratch_directory):
    restore_lock = Lock()

    def restore_copy(_scope, original, upgrade=None, *, copy_id=None):
        verified = original if upgrade is None else upgrade.bind_copy(original)
        target_version = verified.world.ruleset_version
        migration = {"source_ruleset_version": original.world.ruleset_version} if upgrade is not None else {}
        metadata = {"ruleset_version": target_version} | migration
        directory_key = verified.archive_sha256 if upgrade is None else f"{verified.archive_sha256}-ruleset-{target_version}"
        if copy_id is not None:
            directory_key += "-copy-" + UUID(str(copy_id)).hex
        original_tick = next(branch.current_tick for branch in verified.branches
                             if branch.branch_id == verified.world.active_branch_id)
        metadata.update(original_tick=str(original_tick), existing_tick=str(original_tick))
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
                    head = repository.read_world(new_owner, existing[0].world_id)
                    metadata["existing_tick"] = str(head.state.current_tick)
                    metadata["existing_branch_id"] = str(head.branch.branch_id)
                    metadata["existing_state_hash"] = head.state_hash
                    return verified.summary() | {"data_directory": str(destination), "duplicate": True} | metadata
                if restore_with_compact_ledger:
                    target.enable_compact_ledger()
                imported = WorldBackupImporter(
                    repository, scratch_directory=backup_scratch_directory,
                ).import_verified_backup(new_owner, verified)
                return imported.to_dict() | {"data_directory": str(destination), "duplicate": False} | metadata
            finally:
                target.dispose()

    return restore_copy
