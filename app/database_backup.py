"""Portable data-only SQL backups; uploaded SQL is parsed, never executed.

Restore uses bound SQLAlchemy inserts and transactional deletes. DDL and account
data are deliberately outside this format. Apply migrations before restoring.
"""
import hashlib
import json
import re
from datetime import date, datetime
from decimal import Decimal
from tempfile import TemporaryFile

from sqlalchemy import MetaData, inspect, select, text


MAGIC = '-- B1G data backup v1 '
TOKEN = re.compile(r"NULL|X'[0-9a-f]*'|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")


class BackupError(ValueError):
    pass


def schema(connection):
    metadata = MetaData()
    metadata.reflect(bind=connection)
    tables = [t for t in metadata.sorted_tables if t.name != 'users']
    if not tables:
        raise BackupError('There are no application tables to back up.')
    inspector = inspect(connection)
    if connection.dialect.name == 'mysql':
        for table in tables:
            if inspector.get_table_options(table.name).get('mysql_engine', '').lower() != 'innodb':
                raise BackupError('Backup and restore require transactional InnoDB tables.')
        if connection.execute(text(
            'SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()'
        )).scalar():
            raise BackupError('Databases with triggers require the operator backup tools.')
    digest = schema_fingerprint(tables)
    versions = []
    if 'alembic_version' in metadata.tables:
        versions = sorted(connection.execute(select(metadata.tables['alembic_version'])).scalars())
    return tables, {'schema': digest, 'dialect': connection.dialect.name, 'versions': versions,
                    'tables': [t.name for t in tables], 'excluded': ['users']}


def schema_fingerprint(tables, legacy=False):
    """Ignore environment-specific collation on Alembic's revision identifier."""
    definition = []
    for table in tables:
        if not re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]*', table.name):
            raise BackupError('Unsupported table name.')
        columns = []
        for col in table.columns:
            if col.computed is not None or not re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]*', col.name):
                raise BackupError('Generated columns require the operator backup tools.')
            column_type = col.type
            if (not legacy and table.name == 'alembic_version'
                    and col.name == 'version_num' and getattr(column_type, 'collation', None)):
                column_type = column_type.copy()
                column_type.collation = None
            columns.append([col.name, str(column_type), col.nullable, col.primary_key,
                            sorted(fk.target_fullname for fk in col.foreign_keys)])
        definition.append([table.name, columns])
    return hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()


def prefix(table):
    return 'INSERT INTO `{}` ({}) VALUES ('.format(
        table.name, ', '.join('`{}`'.format(c.name) for c in table.columns))


def literal(value):
    if value is None:
        return 'NULL'
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, (int, float, Decimal)):
        result = str(value)
        if not TOKEN.fullmatch(result):
            raise BackupError('Non-finite numeric values are not supported.')
        return result
    if isinstance(value, (date, datetime)):
        value = value.isoformat()
    if isinstance(value, str):
        value = value.encode('utf-8')
    if isinstance(value, bytes):
        return "X'{}'".format(value.hex())
    raise BackupError('Unsupported database value type.')


def export_backup(engine):
    output = TemporaryFile(mode='w+b')
    digest = hashlib.sha256()

    def write(line):
        encoded = (line + '\n').encode('utf-8')
        digest.update(encoded)
        output.write(encoded)

    try:
        with engine.connect() as conn:
            if engine.dialect.name == 'mysql':
                conn = conn.execution_options(isolation_level='REPEATABLE READ')
            with conn.begin():
                tables, manifest = schema(conn)
                write(MAGIC + json.dumps(manifest, sort_keys=True))
                write('START TRANSACTION;')
                for table in reversed(tables):
                    write('DELETE FROM `{}`;'.format(table.name))
                counts = {}
                for table in tables:
                    counts[table.name] = 0
                    result = conn.execute(select(table).execution_options(stream_results=True))
                    for row in result:
                        write(prefix(table) + ', '.join(literal(v) for v in row) + ');')
                        counts[table.name] += 1
                write('COMMIT;')
                write('-- rows ' + json.dumps(counts, sort_keys=True))
        output.write(('-- sha256 ' + digest.hexdigest() + '\n').encode())
        output.seek(0)
        return output
    except Exception:
        output.close()
        raise


def decode(token, column):
    if token == 'NULL':
        if not column.nullable:
            raise BackupError('A required value is missing.')
        return None
    kind = column.type.python_type
    if token.startswith("X'"):
        value = bytes.fromhex(token[2:-1])
        if kind is bytes:
            return value
        value = value.decode('utf-8')
        if kind in (datetime, date):
            return kind.fromisoformat(value)
        if kind is not str:
            raise BackupError('Unexpected text value in backup.')
        return value
    if kind not in (int, float, Decimal, bool):
        raise BackupError('Unexpected numeric value in backup.')
    if kind is bool:
        if token not in ('0', '1'):
            raise BackupError('Invalid boolean value.')
        return token == '1'
    return kind(token)


def read_backup(stream, tables, expected, insert=None):
    """Validate the entire allowlisted SQL grammar, including checksum and totals."""
    stream.seek(0)
    digest = hashlib.sha256()

    def line():
        raw = stream.readline()
        digest.update(raw)
        return raw.decode('utf-8').rstrip('\n')

    header = line()
    actual = json.loads(header[len(MAGIC):]) if header.startswith(MAGIC) else None
    legacy_expected = dict(expected, schema=schema_fingerprint(tables, legacy=True))
    if actual not in (expected, legacy_expected):
        raise BackupError('Use a B1G backup from the same database engine and schema version.')
    if line() != 'START TRANSACTION;':
        raise BackupError('Invalid backup transaction.')
    for table in reversed(tables):
        if line() != 'DELETE FROM `{}`;'.format(table.name):
            raise BackupError('Incomplete or unsupported backup table list.')
    counts = {table.name: 0 for table in tables}
    current = line()
    for table in tables:
        start = prefix(table)
        while current.startswith(start) and current.endswith(');'):
            values = current[len(start):-2].split(', ')
            if len(values) != len(table.columns) or any(not TOKEN.fullmatch(v) for v in values):
                raise BackupError('Invalid backup row.')
            row = {col.name: decode(value, col) for col, value in zip(table.columns, values)}
            if insert:
                insert(table, row)
            counts[table.name] += 1
            current = line()
    if current != 'COMMIT;' or line() != '-- rows ' + json.dumps(counts, sort_keys=True):
        raise BackupError('Incomplete backup or unsupported SQL. No data was restored.')
    checksum = stream.readline().decode('ascii').rstrip('\n')
    if checksum != '-- sha256 ' + digest.hexdigest() or stream.read(1):
        raise BackupError('Backup integrity check failed. No data was restored.')
    return counts


def restore_backup(engine, stream, clear_missing_users=False):
    with engine.begin() as conn:
        tables, manifest = schema(conn)
        counts = read_backup(stream, tables, manifest)
        users = set(conn.execute(text('SELECT id FROM users')).scalars())
        cleared = 0
        pending = []
        pending_table = None
        for table in reversed(tables):
            conn.execute(table.delete())

        def flush():
            if pending:
                conn.execute(pending_table.insert(), pending)
                pending.clear()

        def insert(table, row):
            nonlocal cleared, pending_table
            if pending_table is not table:
                flush()
                pending_table = table
            for col in table.columns:
                if any(fk.target_fullname == 'users.id' for fk in col.foreign_keys):
                    if row[col.name] is not None and row[col.name] not in users:
                        if not clear_missing_users or not col.nullable:
                            raise BackupError('Backup references users missing from this database. Restore was rolled back.')
                        row[col.name] = None
                        cleared += 1
            pending.append(row)
            if len(pending) >= 100:
                flush()

        read_backup(stream, tables, manifest, insert)
        flush()
    return counts, cleared
