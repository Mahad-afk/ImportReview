"""Local, fixed-schema CSV import preview, approval, and guarded undo."""
import argparse
from collections import Counter
from contextlib import contextmanager
import csv
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

MAX_BYTES = 1024 * 1024
MAX_ROWS = 5000
FIELDS = ['id', 'title', 'due_date', 'priority']
ORDERS = ('auto', 'mdy', 'dmy')
SCHEMA = '''
PRAGMA application_id = 1230129746;
PRAGMA user_version = 1;
CREATE TABLE records (
 id TEXT NOT NULL PRIMARY KEY,
 title TEXT NOT NULL,
 due_date TEXT NOT NULL,
 priority TEXT NOT NULL CHECK(priority IN ('', 'low', 'medium', 'high'))
);
-- Keep revision tombstones even after deletes; detect delete/reinsert and edit/revert.
CREATE TABLE revisions (id TEXT PRIMARY KEY, version INTEGER NOT NULL);
CREATE TRIGGER record_id_immutable BEFORE UPDATE OF id ON records
WHEN NEW.id <> OLD.id BEGIN SELECT RAISE(ABORT, 'record ID is immutable'); END;
CREATE TRIGGER record_insert AFTER INSERT ON records BEGIN
 INSERT INTO revisions VALUES(NEW.id, 1) ON CONFLICT(id) DO UPDATE SET version=version+1;
END;
CREATE TRIGGER record_update AFTER UPDATE ON records BEGIN
 INSERT INTO revisions VALUES(NEW.id, 1) ON CONFLICT(id) DO UPDATE SET version=version+1;
END;
CREATE TRIGGER record_delete AFTER DELETE ON records BEGIN
 INSERT INTO revisions VALUES(OLD.id, 1) ON CONFLICT(id) DO UPDATE SET version=version+1;
END;
CREATE TABLE batches (
 batch_id TEXT PRIMARY KEY,
 raw_source BLOB NOT NULL,
 date_order TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('previewed','applied','undone')),
 plan TEXT NOT NULL,
 approval TEXT NOT NULL,
 applied_versions TEXT,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 applied_at TEXT,
 undone_at TEXT
);
'''


class ReviewError(Exception):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def init_db(path):
    # Never overwrite or initialize an existing database.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    conn = sqlite3.connect(path)
    try:
        conn.executescript('BEGIN;\n' + SCHEMA + '\nCOMMIT;')
    finally:
        conn.close()


def connect(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=rw', uri=True,
                           isolation_level=None, timeout=5)
    try:
        if (conn.execute('PRAGMA application_id').fetchone()[0] != 1230129746 or
                conn.execute('PRAGMA user_version').fetchone()[0] != 1):
            raise ReviewError('not_an_importreview_database')
        return conn
    except Exception:
        conn.close()
        raise


@contextmanager
def write_transaction(conn):
    # Take the write reservation before validating snapshots, not after.
    conn.execute('BEGIN IMMEDIATE')
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def normalize_date(value, order):
    if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            raise ReviewError('invalid_date') from None
    if not re.fullmatch(r'[0-9]{2}/[0-9]{2}/[0-9]{4}', value):
        raise ReviewError('invalid_date')
    a, b, year = map(int, value.split('/'))
    candidates = {}
    for label, month, day in [('mdy', a, b), ('dmy', b, a)]:
        try:
            candidates[label] = date(year, month, day).isoformat()
        except ValueError:
            pass
    if order != 'auto':
        if order not in candidates:
            raise ReviewError('invalid_date_for_selected_order')
        return candidates[order]
    values = set(candidates.values())
    if len(values) > 1:
        raise ReviewError('ambiguous_date')
    if not values:
        raise ReviewError('invalid_date')
    return values.pop()


def parse(raw, order='auto'):
    if order not in ORDERS:
        raise ReviewError('invalid_date_order')
    if not 0 < len(raw) <= MAX_BYTES:
        raise ReviewError('invalid_source_size')
    try:
        source = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ReviewError('invalid_utf8') from None
    if '\x00' in source:
        raise ReviewError('nul_in_source')
    reader = csv.reader(io.StringIO(source, newline=''), strict=True)
    rows = []
    try:
        if next(reader, None) != FIELDS:
            raise ReviewError('invalid_header_expected_id_title_due_date_priority')
        while True:
            first = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if len(rows) >= MAX_ROWS:
                raise ReviewError('too_many_rows')
            rows.append({'line_start': first, 'line_end': reader.line_num, 'raw': row})
    except csv.Error:
        raise ReviewError('invalid_csv') from None
    if not rows:
        raise ReviewError('empty_batch')
    # Count all occurrences of valid IDs, even when another field is invalid.
    ids = Counter(r['raw'][0] for r in rows if r['raw'] and
                  re.fullmatch(r'[0-9]{1,32}', r['raw'][0]))
    for entry in rows:
        row = entry['raw']
        errors = []
        proposed = None
        if row and ids[row[0]] > 1:
            errors.append('duplicate_id')
        if len(row) != 4:
            errors.append('wrong_field_count')
        else:
            key, title, due, priority = row
            if not re.fullmatch(r'[0-9]{1,32}', key):
                errors.append('invalid_id')
            if not title.strip() or len(title) > 200:
                errors.append('invalid_title')
            if priority not in ('', 'low', 'medium', 'high'):
                errors.append('invalid_priority')
            try:
                normalized = normalize_date(due, order)
            except ReviewError as exc:
                errors.append(str(exc))
            if not errors:
                proposed = [key, title, normalized, priority]
        entry.update(errors=errors, proposed=proposed,
                     outcome='quarantined' if errors else 'accepted')
    return rows


def snapshot(conn, key):
    row = conn.execute('SELECT id,title,due_date,priority FROM records WHERE id=?', (key,)).fetchone()
    rev = conn.execute('SELECT version FROM revisions WHERE id=?', (key,)).fetchone()
    return {'row': list(row) if row is not None else None, 'version': rev[0] if rev else 0}


def load_batch(conn, batch_id):
    row = conn.execute('SELECT state,plan,approval,applied_versions,date_order,created_at,applied_at,undone_at '
                       'FROM batches WHERE batch_id=?', (batch_id,)).fetchone()
    if row is None:
        raise ReviewError('unknown_batch')
    return {'batch_id': batch_id, 'state': row[0], 'rows': json.loads(row[1]),
            'approval': row[2], 'applied_versions': json.loads(row[3]) if row[3] else None,
            'date_order': row[4], 'created_at': row[5], 'applied_at': row[6], 'undone_at': row[7]}


def preview(conn, raw, order='auto'):
    rows = parse(raw, order)
    batch_id = sha(b'importreview-v1\0' + order.encode('ascii') + b'\0' + raw)
    with write_transaction(conn):
        if conn.execute('SELECT 1 FROM batches WHERE batch_id=?', (batch_id,)).fetchone():
            return load_batch(conn, batch_id)
        for entry in rows:
            if entry['proposed'] is not None:
                entry['before'] = snapshot(conn, entry['proposed'][0])
                entry['operation'] = ('insert' if entry['before']['row'] is None else
                                      'unchanged' if entry['before']['row'] == entry['proposed'] else 'update')
        plan = canonical(rows)
        approval = sha((batch_id + '\0' + plan).encode('utf-8'))
        conn.execute('INSERT INTO batches(batch_id,raw_source,date_order,state,plan,approval) '
                     'VALUES(?,?,?,?,?,?)', (batch_id, raw, order, 'previewed', plan, approval))
        return load_batch(conn, batch_id)



def linked_batch(conn, batch_id, *, parent=False):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_links'").fetchone():
        return None
    source, target = ('child', 'parent') if parent else ('parent', 'child')
    row = conn.execute(f'SELECT {target} FROM review_links WHERE {source}=?', (batch_id,)).fetchone()
    return row[0] if row else None


def repreview(conn, batch_id):
    """Explicitly supersede a stale, unapplied plan, retaining its receipt."""
    with write_transaction(conn):
        previous = load_batch(conn, batch_id)
        child = linked_batch(conn, batch_id)
        if child:
            return load_batch(conn, child)
        if previous['state'] != 'previewed':
            raise ReviewError('batch_not_previewed')
        raw, order = conn.execute('SELECT raw_source,date_order FROM batches WHERE batch_id=?',
                                  (batch_id,)).fetchone()
        rows = parse(raw, order)
        for entry in rows:
            if entry['proposed'] is not None:
                entry['before'] = snapshot(conn, entry['proposed'][0])
                entry['operation'] = ('insert' if entry['before']['row'] is None else
                                      'unchanged' if entry['before']['row'] == entry['proposed'] else 'update')
        plan = canonical(rows)
        if plan == canonical(previous['rows']):
            raise ReviewError('preview_not_stale')
        child = sha(('importreview-revision-v1\0' + batch_id + '\0' + plan).encode('utf-8'))
        approval = sha((child + '\0' + plan).encode('utf-8'))
        # Additive schema: existing v1 files are migrated only on explicit re-preview.
        conn.execute('CREATE TABLE IF NOT EXISTS review_links (parent TEXT PRIMARY KEY NOT NULL, '
                     'child TEXT UNIQUE NOT NULL)')
        # Even the old CLI cannot commit a superseded plan: its final state update aborts.
        conn.execute("CREATE TRIGGER IF NOT EXISTS superseded_apply BEFORE UPDATE OF state ON batches "
                     "WHEN NEW.state='applied' AND EXISTS(SELECT 1 FROM review_links WHERE parent=OLD.batch_id) "
                     "BEGIN SELECT RAISE(ABORT, 'superseded_preview'); END")
        conn.execute('INSERT INTO batches(batch_id,raw_source,date_order,state,plan,approval) '
                     'VALUES(?,?,?,?,?,?)', (child, raw, order, 'previewed', plan, approval))
        conn.execute('INSERT INTO review_links VALUES(?,?)', (batch_id, child))
        return load_batch(conn, child)


def export_review(conn, batch_id):
    """Consistent, deterministic receipt history; never updates records."""
    conn.execute('BEGIN')
    try:
        load_batch(conn, batch_id)
        root = batch_id
        while (parent := linked_batch(conn, root, parent=True)) is not None:
            root = parent
        history = []
        current = root
        while current is not None:
            receipt = load_batch(conn, current)
            child = linked_batch(conn, current)
            raw = conn.execute('SELECT raw_source FROM batches WHERE batch_id=?', (current,)).fetchone()[0]
            receipt.update(source_sha256=sha(raw), superseded_by=child,
                           effective_state='superseded' if child else receipt['state'])
            history.append(receipt)
            current = child
        return {'format': 'importreview-history-v1', 'root_batch_id': root, 'history': history}
    finally:
        conn.rollback()


def review_html(report):
    """Offline, read-only HTML; imported cells are escaped, never executable."""
    from html import escape
    def cell(value):
        return '<td>' + escape(str(value)) + '</td>'
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8">',
             '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
             '<title>ImportReview receipt</title><style>body{font:16px system-ui;margin:2rem;max-width:90rem}'
             'table{border-collapse:collapse;width:100%}td,th{border:1px solid #aaa;padding:.5rem;'
             'text-align:left;overflow-wrap:anywhere}code{overflow-wrap:anywhere}td{white-space:pre-wrap}</style>',
             '<h1>ImportReview receipt history</h1><p>Private local snapshot. Recheck conflicts before writing.</p>']
    for receipt in report['history']:
        parts += ['<h2>' + escape(receipt['effective_state']) + '</h2>',
                  '<p>Batch <code>' + escape(receipt['batch_id']) + '</code></p>',
                  '<p>Approval <code>' + escape(receipt['approval']) + '</code></p>',
                  '<table><thead><tr><th>Source lines</th><th>Raw cells</th><th>Outcome</th>'
                  '<th>Before</th><th>Proposed</th><th>Errors</th></tr></thead><tbody>']
        for row in receipt['rows']:
            values = (f"{row['line_start']}-{row['line_end']}", canonical(row['raw']),
                      row.get('operation', row['outcome']), canonical(row.get('before')),
                      canonical(row['proposed']), ', '.join(row['errors']))
            parts.append('<tr>' + ''.join(cell(v) for v in values) + '</tr>')
        parts.append('</tbody></table>')
    return '\n'.join(parts) + '\n</html>'


def inspect_conflicts(conn, batch_id):
    """Read a consistent snapshot, without reserving a writer or changing the receipt."""
    conn.execute('BEGIN')
    try:
        batch = load_batch(conn, batch_id)
        state = batch['state']
        if state == 'previewed' and not linked_batch(conn, batch_id):
            action = 'apply'
            candidates = [(r, r['before']) for r in batch['rows']
                          if r['proposed'] is not None]
        elif state == 'applied':
            action = 'undo'
            after = batch['applied_versions']
            candidates = [(r, after[r['proposed'][0]]) for r in batch['rows']
                          if r['proposed'] is not None and r['proposed'][0] in after]
        else:
            action, candidates = None, []
        conflicts = []
        for entry, expected in candidates:
            key = entry['proposed'][0]
            current = snapshot(conn, key)
            if current == expected:
                continue
            old, new = expected['row'], current['row']
            if old is None and new is not None:
                kind = 'record_created'
            elif old is not None and new is None:
                kind = 'record_deleted'
            elif old == new:
                kind = 'revision_changed_only'
            else:
                kind = 'values_changed'
            fields = [field for field, a, b in zip(FIELDS, old, new) if a != b] if old is not None and new is not None else []
            conflicts.append({'id': key, 'line_start': entry['line_start'],
                              'line_end': entry['line_end'], 'operation': entry['operation'],
                              'kind': kind, 'changed_fields': fields,
                              'expected': expected, 'current': current})
        return {'batch_id': batch_id, 'state': state, 'action': action,
                'checked_rows': len(candidates), 'conflicts': conflicts,
                'ready_at_snapshot': action is not None and not conflicts and
                    (action != 'apply' or bool(candidates))}
    finally:
        conn.rollback()


def upsert(conn, row):
    conn.execute('INSERT INTO records(id,title,due_date,priority) VALUES(?,?,?,?) '
                 'ON CONFLICT(id) DO UPDATE SET title=excluded.title,due_date=excluded.due_date,'
                 'priority=excluded.priority', row)


def apply(conn, batch_id, approval):
    with write_transaction(conn):
        batch = load_batch(conn, batch_id)
        if linked_batch(conn, batch_id):
            raise ReviewError('superseded_preview')
        if approval != batch['approval']:
            raise ReviewError('approval_mismatch')
        if batch['state'] == 'applied':
            return {'batch_id': batch_id, 'status': 'already_applied', 'writes': 0}
        if batch['state'] != 'previewed':
            raise ReviewError('batch_already_undone')
        accepted = [r for r in batch['rows'] if r['proposed'] is not None]
        if not accepted:
            raise ReviewError('no_accepted_rows')
        # Preflight every row before making any change.
        for entry in accepted:
            key = entry['proposed'][0]
            if snapshot(conn, key) != entry['before']:
                raise ReviewError('stale_preview')
        changed = [r for r in accepted if r['operation'] != 'unchanged']
        after = {}
        for entry in changed:
            upsert(conn, entry['proposed'])
            key = entry['proposed'][0]
            after[key] = snapshot(conn, key)
        conn.execute("UPDATE batches SET state='applied',applied_versions=?,applied_at=CURRENT_TIMESTAMP "
                     'WHERE batch_id=?', (canonical(after), batch_id))
        return {'batch_id': batch_id, 'status': 'applied', 'writes': len(changed),
                'quarantined': len(batch['rows']) - len(accepted)}


def undo(conn, batch_id):
    with write_transaction(conn):
        batch = load_batch(conn, batch_id)
        if batch['state'] == 'undone':
            return {'batch_id': batch_id, 'status': 'already_undone', 'writes': 0}
        if batch['state'] != 'applied':
            raise ReviewError('batch_not_applied')
        after = batch['applied_versions']
        # All-or-nothing conflict check includes rows created by this batch.
        for key, expected in after.items():
            if snapshot(conn, key) != expected:
                raise ReviewError('undo_conflict')
        for entry in batch['rows']:
            proposed = entry['proposed']
            if proposed is None or proposed[0] not in after:
                continue
            key = proposed[0]
            before = entry['before']['row']
            if before is None:
                conn.execute('DELETE FROM records WHERE id=?', (key,))
            else:
                upsert(conn, before)
        conn.execute("UPDATE batches SET state='undone',undone_at=CURRENT_TIMESTAMP WHERE batch_id=?", (batch_id,))
        return {'batch_id': batch_id, 'status': 'undone', 'writes': len(after)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('init')
    p = sub.add_parser('preview')
    p.add_argument('csv', type=Path)
    p.add_argument('--date-order', choices=ORDERS, default='auto')
    for action in ('show', 'apply', 'undo', 'conflicts', 'repreview', 'export'):
        p = sub.add_parser(action)
        p.add_argument('batch_id')
        if action == 'export':
            p.add_argument('--format', choices=('json', 'html'), default='json')
        if action == 'apply':
            p.add_argument('--approve', required=True, help='approval hash from reviewed preview')
    sub.add_parser('records')
    args = parser.parse_args(argv)
    try:
        if args.action == 'init':
            init_db(args.db)
            result = {'status': 'initialized'}
        else:
            conn = connect(args.db)
            try:
                if args.action == 'preview':
                    with args.csv.open('rb') as source:
                        result = preview(conn, source.read(MAX_BYTES + 1), args.date_order)
                elif args.action == 'repreview':
                    result = repreview(conn, args.batch_id)
                elif args.action == 'export':
                    result = export_review(conn, args.batch_id)
                    if args.format == 'html':
                        print(review_html(result))
                        return 0
                elif args.action == 'show':
                    result = load_batch(conn, args.batch_id)
                elif args.action == 'conflicts':
                    result = inspect_conflicts(conn, args.batch_id)
                elif args.action == 'apply':
                    result = apply(conn, args.batch_id, args.approve)
                elif args.action == 'undo':
                    result = undo(conn, args.batch_id)
                else:
                    result = list(conn.execute('SELECT id,title,due_date,priority FROM records ORDER BY id'))
            finally:
                conn.close()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ReviewError, OSError, sqlite3.Error) as exc:
        # Avoid leaking raw imported business data in exceptions.
        code = str(exc) if isinstance(exc, ReviewError) else 'local_io_or_database_error'
        print(json.dumps({'status': 'failed', 'error': code}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
