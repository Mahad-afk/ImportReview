import sqlite3
import tempfile
import unittest
from pathlib import Path

import importreview as ir

HEADER = b'id,title,due_date,priority\n'
FIXTURE = (Path(__file__).resolve().parents[1] / 'examples/tasks.csv').read_bytes()
OLD = ['00123', 'Original task', '2026-12-19', 'low']


class ImportReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'review.db'
        ir.init_db(self.path)
        self.conn = ir.connect(self.path)
        self.addCleanup(self.conn.close)
        ir.upsert(self.conn, OLD)

    def batch(self, raw=FIXTURE, order='auto'):
        return ir.preview(self.conn, raw, order)

    def apply(self, batch):
        return ir.apply(self.conn, batch['batch_id'], batch['approval'])

    def all_records(self):
        return list(self.conn.execute('SELECT * FROM records ORDER BY id'))

    def test_preview_raw_and_outcomes(self):
        b = self.batch()
        self.assertEqual(self.all_records(), [tuple(OLD)])
        self.assertEqual([r['outcome'] for r in b['rows']], ['accepted']*2 + ['quarantined']*3)
        self.assertEqual(b['rows'][0]['proposed'], ['00123','Updated task','2026-12-20',''])
        self.assertEqual(b['rows'][2]['errors'], ['ambiguous_date'])
        self.assertEqual([r['errors'] for r in b['rows'][3:]], [['duplicate_id'],['duplicate_id']])
        self.assertEqual(self.conn.execute('SELECT raw_source FROM batches').fetchone()[0], FIXTURE)
        self.assertEqual([r['line_start'] for r in b['rows']], [2,3,4,5,6])

    def test_stable_batch_and_idempotent_apply(self):
        b = self.batch()
        self.assertEqual(b, self.batch())
        self.assertEqual(self.apply(b)['writes'], 2)
        before = self.conn.total_changes
        self.assertEqual(self.apply(b)['writes'], 0)
        self.assertEqual(self.conn.total_changes, before)
        self.assertEqual(self.batch()['state'], 'applied')
        self.assertEqual(self.all_records(), [('00123','Updated task','2026-12-20',''),('00456','New task','2026-12-21','high')])

    def test_clean_undo(self):
        b = self.batch()
        self.apply(b)
        self.assertEqual(ir.undo(self.conn,b['batch_id'])['writes'], 2)
        self.assertEqual(self.all_records(), [tuple(OLD)])
        self.assertEqual(ir.undo(self.conn,b['batch_id'])['writes'], 0)
        with self.assertRaisesRegex(ir.ReviewError,'batch_already_undone'):
            self.apply(b)
        self.assertEqual(ir.load_batch(self.conn,b['batch_id'])['state'],'undone')

    def test_edit_after_preview_blocks_entire_batch(self):
        b = self.batch()
        self.conn.execute("UPDATE records SET title='Manual edit' WHERE id='00123'")
        before = self.all_records()
        with self.assertRaisesRegex(ir.ReviewError,'stale_preview'):
            self.apply(b)
        self.assertEqual(self.all_records(),before)
        self.assertEqual(ir.load_batch(self.conn,b['batch_id'])['state'],'previewed')

    def test_insert_after_preview_blocks_entire_batch(self):
        b = self.batch()
        ir.upsert(self.conn,['00456','External insert','2026-01-01',''])
        before = self.all_records()
        with self.assertRaisesRegex(ir.ReviewError,'stale_preview'):
            self.apply(b)
        self.assertEqual(self.all_records(),before)

    def test_edit_then_revert_is_detected(self):
        b = self.batch()
        self.conn.execute("UPDATE records SET title='Manual edit' WHERE id='00123'")
        ir.upsert(self.conn, OLD)
        with self.assertRaisesRegex(ir.ReviewError,'stale_preview'):
            self.apply(b)

    def test_undo_conflict_preserves_inserted_row(self):
        b = self.batch()
        self.apply(b)
        self.conn.execute("UPDATE records SET title='Manual edit' WHERE id='00123'")
        before = self.all_records()
        with self.assertRaisesRegex(ir.ReviewError,'undo_conflict'):
            ir.undo(self.conn,b['batch_id'])
        self.assertEqual(self.all_records(),before)
        self.assertEqual(len(before),2)
        self.assertEqual(ir.load_batch(self.conn,b['batch_id'])['state'],'applied')

    def test_undo_conflict_on_inserted_row_preserves_prior_update(self):
        b = self.batch()
        self.apply(b)
        self.conn.execute("UPDATE records SET title='Later edit' WHERE id='00456'")
        before = self.all_records()
        with self.assertRaisesRegex(ir.ReviewError,'undo_conflict'):
            ir.undo(self.conn,b['batch_id'])
        self.assertEqual(self.all_records(),before)

    def test_undo_conflict_on_deleted_then_reinserted_row(self):
        b = self.batch()
        self.apply(b)
        r = ir.snapshot(self.conn,'00456')['row']
        self.conn.execute("DELETE FROM records WHERE id='00456'")
        ir.upsert(self.conn,r)
        with self.assertRaisesRegex(ir.ReviewError,'undo_conflict'):
            ir.undo(self.conn,b['batch_id'])

    def test_sql_failure_rolls_back_business_and_audit_state(self):
        b = self.batch()
        self.conn.execute("CREATE TRIGGER fail_new BEFORE INSERT ON records WHEN NEW.id='00456' BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.apply(b)
        self.assertEqual(self.all_records(),[tuple(OLD)])
        self.assertEqual(ir.load_batch(self.conn,b['batch_id'])['state'],'previewed')
        self.assertEqual(ir.snapshot(self.conn,'00123')['version'],1)

    def test_approval_required(self):
        b = self.batch()
        with self.assertRaisesRegex(ir.ReviewError,'approval_mismatch'):
            ir.apply(self.conn,b['batch_id'],'wrong')
        self.assertEqual(self.all_records(),[tuple(OLD)])

    def test_explicit_date_order(self):
        self.assertEqual(self.batch(order='mdy')['rows'][2]['proposed'][2],'2026-03-04')
        self.assertEqual(self.batch(order='dmy')['rows'][2]['proposed'][2],'2026-04-03')
        self.assertEqual(ir.normalize_date('13/04/2026','auto'),'2026-04-13')
        self.assertEqual(ir.normalize_date('02/02/2026','auto'),'2026-02-02')
        with self.assertRaisesRegex(ir.ReviewError,'invalid_date'):
            ir.normalize_date('2026-02-29','auto')

    def test_quoted_multiline_and_blank_row_provenance(self):
        b = self.batch(HEADER + b'00123,"First, line\nSecond line",2026-01-01,\n\n')
        self.assertEqual(b['rows'][0]['proposed'][1],'First, line\nSecond line')
        self.assertEqual((b['rows'][0]['line_start'],b['rows'][0]['line_end']),(2,3))
        self.assertEqual(b['rows'][1]['line_start'],4)
        self.assertEqual(b['rows'][1]['errors'],['wrong_field_count'])

    def test_duplicate_even_if_other_row_invalid(self):
        b = self.batch(HEADER + b'00123,Valid,2026-01-01,\n00123,bad\n')
        self.assertEqual(b['rows'][0]['errors'],['duplicate_id'])
        self.assertEqual(b['rows'][1]['errors'],['duplicate_id','wrong_field_count'])
        with self.assertRaisesRegex(ir.ReviewError,'no_accepted_rows'):
            self.apply(b)

    def test_bad_file_does_not_create_batch(self):
        for raw in [b'id,id,due_date,priority\n', HEADER+b'00123,"unterminated', HEADER+b'\xff', HEADER+b'\x00',HEADER]:
            with self.subTest(raw=raw), self.assertRaises(ir.ReviewError):
                self.batch(raw)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM batches').fetchone()[0],0)

    def test_unchanged_row_no_business_write_or_undo(self):
        b = self.batch(HEADER + b'00123,Original task,2026-12-19,low\n')
        self.assertEqual(b['rows'][0]['operation'],'unchanged')
        self.assertEqual(self.apply(b)['writes'],0)
        self.conn.execute("UPDATE records SET title='New independent edit' WHERE id='00123'")
        self.assertEqual(ir.undo(self.conn,b['batch_id'])['writes'],0)
        self.assertEqual(ir.snapshot(self.conn,'00123')['row'][1],'New independent edit')

    def test_no_overwrite_or_open_foreign_db(self):
        with self.assertRaises(FileExistsError):
            ir.init_db(self.path)
        other = Path(self.tmp.name)/'foreign.db'
        sqlite3.connect(other).close()
        with self.assertRaisesRegex(ir.ReviewError,'not_an_importreview_database'):
            ir.connect(other)

    def test_conflict_between_connections(self):
        b = self.batch()
        other = ir.connect(self.path)
        try:
            other.execute("UPDATE records SET title='Other connection' WHERE id='00123'")
        finally:
            other.close()
        with self.assertRaisesRegex(ir.ReviewError,'stale_preview'):
            self.apply(b)

    def test_id_immutable(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE records SET id='12' WHERE id='00123'")

    def test_conflict_report_is_read_only_and_lists_all_stale_rows(self):
        b = self.batch()
        self.assertTrue(ir.inspect_conflicts(self.conn,b['batch_id'])['ready_at_snapshot'])
        self.conn.execute("UPDATE records SET title='Independent' WHERE id='00123'")
        ir.upsert(self.conn,['00456','External','2026-01-01',''])
        before = self.conn.total_changes
        report = ir.inspect_conflicts(self.conn,b['batch_id'])
        self.assertFalse(report['ready_at_snapshot'])
        self.assertEqual(report['action'],'apply')
        self.assertEqual([r['kind'] for r in report['conflicts']], ['values_changed','record_created'])
        self.assertEqual(report['conflicts'][0]['changed_fields'],['title'])
        self.assertEqual(report['conflicts'][0]['line_start'],2)
        self.assertEqual(self.conn.total_changes,before)
        self.assertEqual(ir.load_batch(self.conn,b['batch_id']),b)

    def test_conflict_report_detects_revision_only_and_deleted(self):
        b = self.batch()
        self.apply(b)
        row = ir.snapshot(self.conn,'00123')['row']
        ir.upsert(self.conn,row)
        self.conn.execute("DELETE FROM records WHERE id='00456'")
        report = ir.inspect_conflicts(self.conn,b['batch_id'])
        self.assertEqual(report['action'],'undo')
        self.assertEqual([r['kind'] for r in report['conflicts']], ['revision_changed_only','record_deleted'])
        self.assertEqual(report['conflicts'][0]['changed_fields'],[])
        self.assertFalse(report['ready_at_snapshot'])

    def test_conflict_report_does_not_touch_unchanged_rows_or_undone_batches(self):
        b = self.batch(HEADER+b'00123,Original task,2026-12-19,low\n')
        self.apply(b)
        self.conn.execute("UPDATE records SET title='Independent' WHERE id='00123'")
        report = ir.inspect_conflicts(self.conn,b['batch_id'])
        self.assertEqual(report['checked_rows'],0)
        self.assertTrue(report['ready_at_snapshot'])
        ir.undo(self.conn,b['batch_id'])
        report = ir.inspect_conflicts(self.conn,b['batch_id'])
        self.assertIsNone(report['action'])
        self.assertFalse(report['ready_at_snapshot'])

    def test_conflict_report_all_quarantined_not_ready(self):
        b = self.batch(HEADER+b'1,Ambiguous,03/04/2026,\n')
        self.assertFalse(ir.inspect_conflicts(self.conn,b['batch_id'])['ready_at_snapshot'])

    def test_report_does_not_authorize_later_write(self):
        b = self.batch()
        self.assertTrue(ir.inspect_conflicts(self.conn,b['batch_id'])['ready_at_snapshot'])
        self.conn.execute("UPDATE records SET title='Later change' WHERE id='00123'")
        with self.assertRaisesRegex(ir.ReviewError,'stale_preview'):
            self.apply(b)

    def test_duplicate_order_independent_with_existing_key(self):
        original = ['00999','Keep existing','2026-01-01','low']
        ir.upsert(self.conn,original)
        lines = FIXTURE.splitlines(keepends=True)
        for raw in (FIXTURE,b''.join(lines[:-2]+lines[-2:][::-1])):
            with self.subTest(raw=raw):
                b = self.batch(raw)
                self.assertEqual([r['errors'] for r in b['rows'][-2:]], [['duplicate_id'],['duplicate_id']])
                self.apply(b)
                self.assertEqual(ir.snapshot(self.conn,'00999')['row'],original)
                self.assertIsNotNone(ir.snapshot(self.conn,'00456')['row'])
                ir.undo(self.conn,b['batch_id'])

    def test_size_and_row_limit(self):
        with self.assertRaisesRegex(ir.ReviewError,'invalid_source_size'):
            ir.parse(b'x'*(ir.MAX_BYTES+1))
        with self.assertRaisesRegex(ir.ReviewError,'too_many_rows'):
            ir.parse(HEADER + b'1,a,2026-01-01,\n'*(ir.MAX_ROWS+1))

if __name__ == '__main__':
    unittest.main()
