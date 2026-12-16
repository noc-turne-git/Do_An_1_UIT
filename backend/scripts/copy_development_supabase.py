"""One-time additive transfer from the named source section to development.

Reads credentials locally, never prints connection strings or account data.
Public tables with data must match the reviewed transfer plan.
"""
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import subprocess

from dotenv import dotenv_values
import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]
ENV = ROOT / 'backend' / '.env'
PLAN = ['auth.users', 'auth.identities', 'public.profiles', 'public.places',
        'public.conversations', 'public.messages', 'public.google_maps_requests']


def credentials():
    values = dotenv_values(ENV)
    source = values.get('SOURCE_DATABASE_URL')
    if not source:
        section = ''
        for line in ENV.read_text(encoding='utf-8-sig').splitlines():
            if 'ThienNgan supabase' in line:
                section = 'source'
            elif 'BichNgan supabase' in line:
                section = 'target'
            elif section == 'source' and line.strip().startswith('#DATABASE_URL='):
                source = dotenv_values(stream=__import__('io').StringIO(line.strip()[1:]))['DATABASE_URL']
    target = values.get('TARGET_DATABASE_URL') or values['DATABASE_URL']
    urls = [make_url(value).set(drivername='postgresql') for value in (source, target)]
    assert urls[0].username == 'postgres.jvspgmyxzlofkaqpjstt', 'Unexpected source project'
    assert urls[1].username == 'postgres.xzamwczoxmlikhstdfco', 'Unexpected target project'
    return urls


def backup(url, name, directory):
    env = os.environ.copy()
    env.update(PGHOST=url.host, PGPORT=str(url.port or 5432), PGUSER=url.username,
               PGPASSWORD=url.password, PGDATABASE=url.database,
               PGSSLMODE='require', PGOPTIONS='-c default_transaction_read_only=on')
    path = directory / (name + '.dump')
    result = subprocess.run(['pg_dump', '--format=custom', '--no-owner', '--no-privileges',
        '--schema=public', '--schema=auth', '--file', str(path)], env=env, capture_output=True)
    if result.returncode:
        raise RuntimeError('Backup failed for ' + name + '; no transfer attempted')
    assert path.stat().st_size > 0
    print('backup_created', name, path.stat().st_size, flush=True)


def table(name):
    return sql.Identifier(*name.split('.'))


def columns(connection, name):
    schema, relation = name.split('.')
    return connection.execute("""SELECT column_name FROM information_schema.columns
        WHERE table_schema=%s AND table_name=%s AND is_generated='NEVER'
        ORDER BY ordinal_position""", (schema, relation)).fetchall()


def main():
    source_url, target_url = credentials()
    folder = ROOT / 'backend' / '.local-backups'
    folder.mkdir(exist_ok=True)
    (folder / '.gitignore').write_text('*\n', encoding='utf-8')
    folder = folder / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    folder.mkdir()
    backup(source_url, 'source', folder)
    backup(target_url, 'target-before-copy', folder)
    report = {}
    with psycopg.connect(source_url.render_as_string(hide_password=False),
            options='-c default_transaction_read_only=on', connect_timeout=10) as source:
        source.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        source_tables = source.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall()
        for (name,) in source_tables:
            if name == 'alembic_version':
                continue
            count = source.execute(sql.SQL('SELECT count(*) FROM {}').format(table('public.' + name))).fetchone()[0]
            assert not count or 'public.' + name in PLAN, 'New nonempty source table requires review: ' + name
        with psycopg.connect(target_url.render_as_string(hide_password=False), connect_timeout=10) as target:
            target.execute("SET LOCAL lock_timeout='15s'")
            target.execute("SET LOCAL statement_timeout='120s'")
            source_ids = [row[0] for row in source.execute('SELECT id FROM auth.users')]
            target_ids = {row[0] for row in target.execute('SELECT id FROM auth.users')}
            assert not target_ids.intersection(source_ids), 'Accounts already present; review before retrying'
            for name in PLAN:
                fields = [row[0] for row in columns(source, name)]
                assert set(fields) <= {row[0] for row in columns(target, name)}, 'Incompatible columns: ' + name
                cols = sql.SQL(', ').join(map(sql.Identifier, fields))
                target.execute(sql.SQL('CREATE TEMP TABLE transfer_stage AS SELECT {} FROM {} WITH NO DATA').format(cols, table(name)))
                with source.cursor() as reader, target.cursor() as writer:
                    with reader.copy(sql.SQL('COPY (SELECT {} FROM {}) TO STDOUT').format(cols, table(name))) as output:
                        with writer.copy(sql.SQL('COPY transfer_stage ({}) FROM STDIN').format(cols)) as incoming:
                            for block in output:
                                incoming.write(block)
                count = target.execute('SELECT count(*) FROM transfer_stage').fetchone()[0]
                if name == 'public.profiles':
                    # Auth's insert trigger creates these rows. Replace only the
                    # newly imported profiles with the source preferences/names.
                    updates = sql.SQL(', ').join(sql.SQL('{}=EXCLUDED.{}').format(sql.Identifier(f), sql.Identifier(f))
                                                 for f in fields if f not in {'id', 'updated_at'})
                    query = sql.SQL('INSERT INTO {} ({}) SELECT {} FROM transfer_stage ON CONFLICT(id) DO UPDATE SET {}').format(table(name), cols, cols, updates)
                else:
                    query = sql.SQL('INSERT INTO {} ({}) SELECT {} FROM transfer_stage').format(table(name), cols, cols)
                target.execute(query)
                compared = [f for f in fields if not (name == 'public.profiles' and f == 'updated_at')]
                selected = sql.SQL(', ').join(map(sql.Identifier, compared))
                # JSON/vector equality is not available for all types. Compare
                # complete rows as canonical JSONB, including embeddings.
                missing = target.execute(sql.SQL('SELECT count(*) FROM (SELECT to_jsonb(s) FROM (SELECT {} FROM transfer_stage) s EXCEPT SELECT to_jsonb(t) FROM (SELECT {} FROM {}) t) differences').format(selected, selected, table(name))).fetchone()[0]
                assert missing == 0, 'Transfer verification failed: ' + name
                report[name] = count
                target.execute('DROP TABLE transfer_stage')
                print('copied_and_verified', name, count, flush=True)
    (folder / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('transfer_committed', flush=True)
    print('backup_directory', folder.relative_to(ROOT), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Database exceptions can contain credentials or personal row data.
        print('transfer_failed', type(exc).__name__, flush=True)
        raise SystemExit(1)
