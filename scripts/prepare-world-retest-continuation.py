"""Continue a paused cloud experiment in a new isolated directory after an engine fix.

The original branch and evidence remain intact. The continuation retains the
original fingerprint, records the exact upgrade boundary and pins future calls
to the new engine. Use --from-genesis on the resumed verifier to check the
entire original and subsequent event stream together.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import runpy
import shutil
import sqlite3
from tempfile import mkdtemp

from world_engine.domain.models import WorldState
from world_engine.domain.reducers import state_hash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--expected-source', required=True, help='Fingerprint of the previously running code.')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source = args.source.resolve()
    evidence_root = (root / '.runtime' / 'autonomy-evidence').resolve()
    if source.parent != evidence_root or not source.name.startswith('controlled-'):
        parser.error('Choose an isolated verifier run under .runtime/autonomy-evidence.')
    e = json.loads((source / 'evidence.json').read_text(encoding='utf8'))
    fingerprint = e.get('continuation_engine_sources_sha256', e.get('engine_sources_sha256'))
    current = runpy.run_path(str(root / 'scripts' / 'verify-autonomous-world.py'))['_engine_source_digest']()
    if fingerprint != args.expected_source or current == fingerprint:
        parser.error('Supply the currently pinned source and run this command using the corrected engine.')
    if e['active_job']['status'] != 'paused' or e.get('target_reached') or not e.get('cloud'):
        parser.error('A paused, unfinished cloud verification job is required.')
    if not (e.get('replay_from_genesis') and e.get('replay_equal') and e.get('replay_status') == 'checked'):
        parser.error('The original branch must match its full replay before a continuation is prepared.')
    branch = e['branch_id'].replace('-', '')
    with sqlite3.connect((source / 'world-engine.db').as_uri() + '?mode=ro', uri=True) as old:
        old.execute('BEGIN')
        head, tick, digest, raw = old.execute(
            'SELECT head_seq,current_tick,state_hash,state_json FROM world_branches WHERE branch_id=?', (branch,),
        ).fetchone()
        if (head, tick, digest) != (e['last_seq'], int(e['last_tick']), e['final_hash']):
            parser.error('The evidence file and database do not describe the same stable head.')
        if state_hash(WorldState.model_validate_json(raw)) != digest:
            parser.error('The corrected engine does not reproduce the stored state hash.')
        destination = Path(mkdtemp(prefix=f"controlled-{e['opening']}-continued-", dir=evidence_root))
        with sqlite3.connect(destination / 'world-engine.db') as new:
            old.backup(new)
    with sqlite3.connect((source / 'operations.db').as_uri() + '?mode=ro', uri=True) as old:
        with sqlite3.connect(destination / 'operations.db') as new:
            old.backup(new)
    for name in ('local-identity.json', 'autonomy-author-detail.json'):
        if (source / name).is_file():
            shutil.copyfile(source / name, destination / name)
    history = list(e.get('source_recovery_history', []))
    history.append({
        'original_directory': source.name, 'previous_source_sha256': fingerprint,
        'next_source_sha256': current, 'through_sequence': head, 'through_tick': tick,
        'verified_state_hash': digest, 'original_replay_status_at_copy': e.get('replay_status'),
        'job_id': e['active_job']['job_id'], 'paused_at': e['active_job']['updated_at'],
        'prepared_at': datetime.now(timezone.utc).isoformat(),
    })
    e.update(database=str(destination), continuation_engine_sources_sha256=current,
             source_recovery_history=history, replay_status='pending', replay_equal=None)
    (destination / 'evidence.json').write_text(json.dumps(e, ensure_ascii=False, indent=2), encoding='utf8')
    print(destination)


if __name__ == '__main__':
    main()
