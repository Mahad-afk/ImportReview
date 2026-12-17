"""CLI lifecycle smoke on a disposable database; optionally assert container UID."""
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    if '--container' in sys.argv:
        assert os.getuid() == 10001 and os.getgid() == 10001
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / 'review.db'
        source = root / 'tasks.csv'
        source.write_text('id,title,due_date,priority\n00123,Task,2026-12-20,\n')
        cli = Path.cwd() / 'importreview.py'
        base = [sys.executable, str(cli), '--db', str(db)]

        def run(*args):
            return json.loads(subprocess.check_output(base + list(args), text=True))

        assert run('init')['status'] == 'initialized'
        old = run('preview', str(source))
        import sqlite3
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute('INSERT INTO records VALUES(?,?,?,?)', ('00123', 'Independent', '2026-12-19', 'low'))
        new = run('repreview', old['batch_id'])
        result = run('export', new['batch_id'])
        assert [r['effective_state'] for r in result['history']] == ['superseded', 'previewed']
        rejected = subprocess.run(base + ['apply', new['batch_id'], '--approve', old['approval']],
                                  capture_output=True, text=True, check=False)
        assert rejected.returncode == 1 and json.loads(rejected.stderr)['error'] == 'approval_mismatch'
        assert run('apply', new['batch_id'], '--approve', new['approval'])['writes'] == 1
        assert run('apply', new['batch_id'], '--approve', new['approval'])['writes'] == 0
        assert run('undo', new['batch_id'])['writes'] == 1
        assert run('records') == [['00123', 'Independent', '2026-12-19', 'low']]
    print('CLI smoke passed')


if __name__ == '__main__':
    main()
