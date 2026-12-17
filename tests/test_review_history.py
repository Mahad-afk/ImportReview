import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import importreview as ir

SOURCE = b'id,title,due_date,priority\n00123,New task,2026-12-20,\n00456,Insert,2026-12-21,high\n'
OLD = ['00123', 'Original', '2026-12-19', 'low']


class ReviewHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'review.db'
        ir.init_db(self.path)
        self.conn = ir.connect(self.path)
        self.addCleanup(self.conn.close)
        ir.upsert(self.conn, OLD)
        self.old = ir.preview(self.conn, SOURCE)

    def edit(self, title='Independent'):
        self.conn.execute('UPDATE records SET title=? WHERE id=?', (title, '00123'))

    def test_supersede_retains_original_and_requires_new_approval(self):
        self.edit()
        new = ir.repreview(self.conn, self.old['batch_id'])
        self.assertNotEqual(new['approval'], self.old['approval'])
        self.assertEqual(ir.load_batch(self.conn, self.old['batch_id']), self.old)
        self.assertEqual(ir.repreview(self.conn, self.old['batch_id']), new)
        self.assertFalse(ir.inspect_conflicts(self.conn, self.old['batch_id'])['ready_at_snapshot'])
        for batch, approval, error in [(self.old, self.old['approval'], 'superseded_preview'),
                                       (new, self.old['approval'], 'approval_mismatch')]:
            with self.assertRaisesRegex(ir.ReviewError, error):
                ir.apply(self.conn, batch['batch_id'], approval)
        self.assertEqual(ir.apply(self.conn, new['batch_id'], new['approval'])['writes'], 2)
        self.assertEqual(ir.apply(self.conn, new['batch_id'], new['approval'])['writes'], 0)
        ir.undo(self.conn, new['batch_id'])
        self.assertEqual(ir.snapshot(self.conn, '00123')['row'][1], 'Independent')
        self.assertIsNone(ir.snapshot(self.conn, '00456')['row'])

    def test_no_refresh_if_unchanged_or_applied(self):
        with self.assertRaisesRegex(ir.ReviewError, 'preview_not_stale'):
            ir.repreview(self.conn, self.old['batch_id'])
        ir.apply(self.conn, self.old['batch_id'], self.old['approval'])
        with self.assertRaisesRegex(ir.ReviewError, 'batch_not_previewed'):
            ir.repreview(self.conn, self.old['batch_id'])

    def test_second_refresh_and_reproducible_read_only_export(self):
        self.edit()
        new = ir.repreview(self.conn, self.old['batch_id'])
        self.edit('Later')
        with self.assertRaisesRegex(ir.ReviewError, 'stale_preview'):
            ir.apply(self.conn, new['batch_id'], new['approval'])
        latest = ir.repreview(self.conn, new['batch_id'])
        before = self.conn.total_changes
        report = ir.export_review(self.conn, latest['batch_id'])
        self.assertEqual(report, ir.export_review(self.conn, self.old['batch_id']))
        self.assertEqual([r['effective_state'] for r in report['history']],
                         ['superseded', 'superseded', 'previewed'])
        self.assertEqual([r['approval'] for r in report['history']],
                         [self.old['approval'], new['approval'], latest['approval']])
        self.assertEqual(self.conn.total_changes, before)

    def test_legacy_state_update_guard_rolls_back_writes(self):
        self.edit()
        ir.repreview(self.conn, self.old['batch_id'])
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'superseded_preview'):
            with ir.write_transaction(self.conn):
                ir.upsert(self.conn, OLD)
                self.conn.execute("UPDATE batches SET state='applied' WHERE batch_id=?", (self.old['batch_id'],))
        self.assertEqual(ir.snapshot(self.conn, '00123')['row'][1], 'Independent')

    def test_html_escapes_untrusted_cells(self):
        self.edit('<script>alert(1)</script>')
        new = ir.repreview(self.conn, self.old['batch_id'])
        report = ir.export_review(self.conn, new['batch_id'])
        html = ir.review_html(report)
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertEqual(html, ir.review_html(report))

    def test_cli_repreview_and_export(self):
        self.edit()
        script = Path(ir.__file__)
        command = [sys.executable, str(script), '--db', str(self.path)]
        new = json.loads(subprocess.check_output(command + ['repreview', self.old['batch_id']]))
        args = command + ['export', new['batch_id']]
        self.assertEqual(subprocess.check_output(args), subprocess.check_output(args))
        report = json.loads(subprocess.check_output(args))
        self.assertEqual(report['history'][0]['effective_state'], 'superseded')
        self.assertIn(b'<!doctype html>', subprocess.check_output(args + ['--format', 'html']))
