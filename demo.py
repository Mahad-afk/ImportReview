"""Run the same synthetic import in three disposable SQLite databases."""
from pathlib import Path
import json
import tempfile

import importreview as ir

SOURCE = (Path(__file__).parent / 'examples/tasks.csv').read_bytes()
OLD = ['00123','Original task','2026-12-19','low']


def records(conn):
    return [list(r) for r in conn.execute('SELECT * FROM records ORDER BY id')]


def run(path, mode):
    ir.init_db(path)
    conn = ir.connect(path)
    try:
        ir.upsert(conn, OLD)
        before = records(conn)
        batch = ir.preview(conn, SOURCE)
        applied = ir.apply(conn, batch['batch_id'], batch['approval'])
        repeated = ir.apply(conn, batch['batch_id'], batch['approval'])
        if mode != 'clean_undo':
            conn.execute("UPDATE records SET title='Independent edit' WHERE id='00123'")
        pre_undo = records(conn)
        if mode == 'replay_old_values':
            # Model an ordinary update from the saved old CSV; not a Salesforce execution.
            ir.upsert(conn, OLD)
            result = {'status': 'old_values_replayed'}
        else:
            try:
                result = ir.undo(conn, batch['batch_id'])
            except ir.ReviewError as exc:
                result = {'status': 'blocked', 'reason': str(exc)}
        return {'mode': mode, 'batch_id': batch['batch_id'], 'original': before,
                'outcomes': [{'line': r['line_start'], 'raw': r['raw'],
                              'outcome': r['outcome'], 'errors': r['errors']}
                             for r in batch['rows']],
                'apply': applied, 'repeat_apply': repeated, 'before_undo': pre_undo,
                'undo': result, 'final': records(conn)}
    finally:
        conn.close()


def main():
    with tempfile.TemporaryDirectory() as directory:
        results = [run(Path(directory) / (mode + '.db'), mode) for mode in
                   ('clean_undo', 'guarded_conflict', 'replay_old_values')]
    clean, guarded, baseline = results
    assert clean['final'] == clean['original']
    assert guarded['undo']['reason'] == 'undo_conflict'
    assert guarded['final'] == guarded['before_undo']
    assert baseline['final'][0] == OLD and len(baseline['final']) == 2
    assert all(r['repeat_apply']['writes'] == 0 for r in results)
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
