"""Synthetic comparison: duplicate order and careful manual undo, no external services."""
import json
from pathlib import Path
import tempfile

import importreview as ir
from demo import SOURCE, OLD, records


def duplicate_trial(path, reverse):
    lines = SOURCE.splitlines(keepends=True)
    source = b''.join(lines[:-2] + lines[-2:][::-1]) if reverse else SOURCE
    ir.init_db(path)
    conn = ir.connect(path)
    try:
        existing = ['00999', 'Keep existing', '2026-01-01', 'low']
        ir.upsert(conn, existing)
        batch = ir.preview(conn, source)
        result = ir.apply(conn, batch['batch_id'], batch['approval'])
        duplicate_rows = [r for r in batch['rows'] if 'duplicate_id' in r['errors']]
        assert len(duplicate_rows) == 2
        assert ir.snapshot(conn, '00999')['row'] == existing
        assert ir.snapshot(conn, '00456')['row'] is not None
        return {'reversed': reverse, 'duplicate_titles': [r['raw'][1] for r in duplicate_rows],
                'quarantined_duplicates': len(duplicate_rows), 'writes': result['writes'],
                'final': records(conn)}
    finally:
        conn.close()


def careful_manual_undo(conn, receipt):
    # Simulate a careful operator using the same receipt, including revisions,
    # with all preflight comparisons and writes within one transaction.
    # This is a local scripted comparator, not an observed human workflow.
    expected = receipt['applied_versions']
    with ir.write_transaction(conn):
        checks = [(key, ir.snapshot(conn, key) == state) for key, state in expected.items()]
        if not all(ok for _, ok in checks):
            return {'status': 'blocked', 'checks': checks, 'writes': 0}
        writes = 0
        for entry in receipt['rows']:
            proposed = entry['proposed']
            if proposed is None or proposed[0] not in expected:
                continue
            before = entry['before']['row']
            if before is None:
                conn.execute('DELETE FROM records WHERE id=?', (proposed[0],))
            else:
                ir.upsert(conn, before)
            writes += 1
        # The comparator is business-data recovery only, not a batch state update.
        return {'status': 'undone', 'checks': checks, 'writes': writes}


def undo_trial(path, manual, conflict):
    ir.init_db(path)
    conn = ir.connect(path)
    try:
        ir.upsert(conn, OLD)
        original = records(conn)
        batch = ir.preview(conn, SOURCE)
        ir.apply(conn, batch['batch_id'], batch['approval'])
        receipt = ir.load_batch(conn, batch['batch_id'])
        if conflict:
            conn.execute("UPDATE records SET title='Independent edit' WHERE id='00123'")
        pre_undo = records(conn)
        diagnosis = ir.inspect_conflicts(conn, batch['batch_id'])
        if manual:
            result = careful_manual_undo(conn, receipt)
        else:
            try:
                result = ir.undo(conn, batch['batch_id'])
            except ir.ReviewError as exc:
                assert str(exc) == 'undo_conflict'
                result = {'status': 'blocked', 'writes': 0}
        final = records(conn)
        assert final == (pre_undo if conflict else original)
        assert result['status'] == ('blocked' if conflict else 'undone')
        return {'manual_comparator': manual, 'intervening_edit': conflict,
                'result': result, 'diagnosis': diagnosis, 'final': final,
                'batch_state': ir.load_batch(conn, batch['batch_id'])['state']}
    finally:
        conn.close()


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        duplicate = [duplicate_trial(root / f'duplicate-{r}.db', r) for r in (False, True)]
        assert duplicate[0]['final'] == duplicate[1]['final']
        undo = [undo_trial(root / f'undo-{m}-{c}.db', m, c)
                for m in (False, True) for c in (False, True)]
    print(json.dumps({'duplicate_order': duplicate, 'undo_comparison': undo}, indent=2))


if __name__ == '__main__':
    main()
