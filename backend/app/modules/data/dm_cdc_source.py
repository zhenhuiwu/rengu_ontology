"""Opt-in DM transactional capture with versioned, authorized native row images.

Sequence values identify events, never commit order. Every read includes all
visible pending rows; only exact IDs applied durably by the sink may be ACKed.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import threading
from datetime import UTC, date, datetime
from decimal import Decimal
from sqlalchemy import column, inspect, select, table, text
from sqlalchemy.sql import quoted_name

from app.core.errors import AppError
from app.modules.data import connector

KIND = '达梦 DM8'
CAPTURE_SCHEMA_VERSION = 2
JOURNAL_COLUMNS = ('event_id', 'generation', 'operation', 'old_key', 'new_key', 'captured_at')
_IMAGE_TYPE = re.compile(
    r'(?:BIGINT|INTEGER|INT|SMALLINT|TINYINT|BIT|BOOLEAN|BOOL|DECIMAL|DEC|NUMERIC|NUMBER|'
    r'FLOAT|DOUBLE(?: PRECISION)?|REAL|CHAR|CHARACTER|VARCHAR2?|NVARCHAR2?|NCHAR|'
    r'DATE|TIMESTAMP|DATETIME)'
    r'(?:\(\d+(?:\s*,\s*-?\d+)?(?: CHAR)?\))?(?: WITH(?: LOCAL)? TIME ZONE)?'
)


class SourceCaptureInvalid(AppError):
    status_code, code, message = 409, 'CDC_CAPTURE_INVALID', '源CDC捕获配置已失效，请重新建立完整基线'


def _quote(value):
    if not isinstance(value, str) or not value or '\x00' in value or len(value) > 128:
        raise SourceCaptureInvalid('CDC源标识符无效')
    return '"' + value.replace('"', '""') + '"'


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _capture(value):
    result = dict(value)
    version = result.get('schemaVersion', 1)
    if type(version) is not int or version not in (1, CAPTURE_SCHEMA_VERSION):
        raise SourceCaptureInvalid('CDC捕获schema版本不受支持')
    generation = result.get('generation', '')
    if not isinstance(generation, str) or not re.fullmatch('[0-9a-f]{32}', generation):
        raise SourceCaptureInvalid('CDC generation必须是新的UUID hex值')
    for name in ('schema', 'table', 'primaryKey'):
        _quote(result.get(name))
    columns = result.get('readColumns')
    if (not isinstance(columns, list) or not columns or len(columns) > 1000 or not all(isinstance(name, str) for name in columns)
            or len(set(columns)) != len(columns) or result['primaryKey'] not in columns):
        raise SourceCaptureInvalid('CDC必须使用包含单列主键的明确授权字段')
    for name in columns:
        _quote(name)
    if version == CAPTURE_SCHEMA_VERSION:
        image_types = result.get('imageColumnTypes')
        if image_types is not None and (not isinstance(image_types, dict) or set(image_types) != set(columns)
                or any(not isinstance(value, str) or not _IMAGE_TYPE.fullmatch(value) for value in image_types.values())):
            raise SourceCaptureInvalid('CDC原生行镜像类型合同无效')
    if result.get('primaryKind') not in ('integer', 'string'):
        raise SourceCaptureInvalid('CDC仅支持整数或文本单列主键')
    for name in ('structureSignature', 'bindingSignature'):
        if not isinstance(result.get(name), str) or not re.fullmatch('[0-9a-f]{64}', result[name]):
            raise SourceCaptureInvalid('CDC源签名无效')
    resources = {name: f'RGCDC_{prefix}_{generation}' for name, prefix in
                 (('metadata', 'M'), ('journal', 'J'), ('trigger', 'T'))}
    if result.get('resources', resources) != resources:
        raise SourceCaptureInvalid('CDC资源名称与generation不匹配')
    result['resources'] = resources
    return result


def _config_hash(capture):
    keys = ['generation', 'schema', 'table', 'primaryKey', 'primaryKind', 'readColumns',
            'structureSignature', 'bindingSignature', 'resources']
    if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION:
        keys.extend(('schemaVersion', 'imageColumnTypes'))
    return _hash({key: capture[key] for key in keys})


def _qualified(capture, resource):
    return _quote(capture['schema']) + '.' + _quote(capture['resources'][resource])


def _image_columns(capture):
    return [(name, f'before_{index}', f'after_{index}') for index, name in enumerate(capture['readColumns'])]


def _native_image_types(conn, capture):
    columns = {item['name']: item['type'] for item in inspect(conn).get_columns(
        capture['table'], schema=capture['schema'])}
    try:
        result = {name: columns[name].compile(dialect=conn.dialect).upper() for name in capture['readColumns']}
    except (KeyError, TypeError, AttributeError):
        raise SourceCaptureInvalid('源授权列缺少可复制的原生类型') from None
    if any(value in ('CLOB', 'NCLOB', 'TEXT', 'LONGVARCHAR') for value in result.values()):
        raise SourceCaptureInvalid('完整行捕获尚不支持LOB授权列；请移除该列后重新计划，不会安装源触发器')
    temporal = [name for name, value in result.items() if value.startswith(('TIME', 'DATETIME'))]
    if temporal:
        # The installed DM dialect omits fractional precision when reflecting temporal types.
        catalog = {conn.dialect.normalize_name(row[0]): (str(row[1]).upper().strip(), row[2]) for row in conn.execute(text(
            'SELECT COLUMN_NAME, DATA_TYPE, DATA_SCALE FROM ALL_TAB_COLS WHERE OWNER=:owner AND TABLE_NAME=:table'),
            {'owner': conn.dialect.denormalize_name(capture['schema']),
             'table': conn.dialect.denormalize_name(capture['table'])})}
        for name in temporal:
            evidence = {'schema': str(capture['schema']), 'table': str(capture['table']), 'column': str(name)}
            if name not in catalog:
                raise SourceCaptureInvalid('时间列原生目录元数据缺失，无法核验精度',
                                           details={**evidence, 'reason': 'column_metadata_missing'})
            native, scale = catalog[name]
            evidence.update(dataType=native, dataScale=None if scale is None else str(scale))
            match = re.fullmatch(r'(TIME|TIMESTAMP|DATETIME)(?:\((\d+)\))?( WITH(?: LOCAL)? TIME ZONE)?', native)
            if match is None:
                raise SourceCaptureInvalid('时间列原生类型无法核验', details={**evidence, 'reason': 'type_metadata_invalid'})
            explicit_precision = int(match[2]) if match[2] is not None else None
            if scale is None and explicit_precision is None:
                raise SourceCaptureInvalid('时间列目录未提供精度，无法核验',
                                           details={**evidence, 'reason': 'precision_metadata_missing'})
            try:
                precision = int(scale) if scale is not None else explicit_precision
            except (TypeError, ValueError, OverflowError):
                raise SourceCaptureInvalid('时间列目录精度无效',
                                           details={**evidence, 'reason': 'precision_metadata_invalid'}) from None
            if (isinstance(scale, bool) or (scale is not None and scale != precision)
                    or (explicit_precision is not None and explicit_precision != precision)):
                raise SourceCaptureInvalid('时间列目录精度无效或互相冲突',
                                           details={**evidence, 'reason': 'precision_metadata_invalid'})
            if not 0 <= precision <= 6:
                raise SourceCaptureInvalid('时间列原生精度超出0至6位，无法无损读取',
                                           details={**evidence, 'reason': 'precision_unsupported', 'precision': precision})
            result[name] = f'{match[1]}({precision}){match[3] or ""}'
    if any(not _IMAGE_TYPE.fullmatch(value) for value in result.values()):
        raise SourceCaptureInvalid('源授权列包含不支持的行镜像类型，请调整读取列')
    return result


def _trigger_body(capture):
    journal = _qualified(capture, 'journal')
    primary = _quote(capture['primaryKey'])
    generation = capture['generation']  # Validated hex, never arbitrary SQL text.
    if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION:
        before_columns, before_values, after_columns, after_values = [], [], [], []
        for name, old, new in _image_columns(capture):
            before_columns.append(_quote(old))
            before_values.append(':OLD.' + _quote(name))
            after_columns.append(_quote(new))
            after_values.append(':NEW.' + _quote(name))
        inserts = []
        for op, columns, values in (
            ('I', ['"new_key"', *after_columns], [f':NEW.{primary}', *after_values]),
            ('D', ['"old_key"', *before_columns], [f':OLD.{primary}', *before_values]),
            ('U', ['"old_key"', '"new_key"', *before_columns, *after_columns],
             [f':OLD.{primary}', f':NEW.{primary}', *before_values, *after_values]),
        ):
            inserts.append(f'INSERT INTO {journal} ("generation", "operation", "captured_at", '
                           + ', '.join(columns) + f") VALUES ('{generation}', '{op}', SYS_EXTRACT_UTC(CURRENT_TIMESTAMP), "
                           + ', '.join(values) + ');')
        return f'BEGIN\nIF INSERTING THEN\n{inserts[0]}\nELSIF DELETING THEN\n{inserts[1]}\nELSE\n{inserts[2]}\nEND IF;\nEND;'
    return f'''BEGIN
IF INSERTING THEN
INSERT INTO {journal} ("generation", "operation", "new_key", "captured_at") VALUES ('{generation}', 'I', :NEW.{primary}, SYS_EXTRACT_UTC(CURRENT_TIMESTAMP));
ELSIF DELETING THEN
INSERT INTO {journal} ("generation", "operation", "old_key", "captured_at") VALUES ('{generation}', 'D', :OLD.{primary}, SYS_EXTRACT_UTC(CURRENT_TIMESTAMP));
ELSE
INSERT INTO {journal} ("generation", "operation", "old_key", "new_key", "captured_at") VALUES ('{generation}', 'U', :OLD.{primary}, :NEW.{primary}, SYS_EXTRACT_UTC(CURRENT_TIMESTAMP));
END IF;
END;'''


def _tokens(sql):
    # Ignore formatting only outside quoted identifiers/literals.
    tokens = re.findall(r'"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'|[\w$#]+|[^\s]', sql)
    return tuple(token if token.startswith(('"', "'")) else token.upper() for token in tokens)


def _trigger_matches(value, capture):
    actual = _tokens(str(value))
    # DM 2024 returns a complete CREATE OR REPLACE statement in TRIGGER_BODY;
    # other versions expose only the PL body. Compare either complete form.
    if actual[:4] == ('CREATE', 'OR', 'REPLACE', 'TRIGGER'):
        actual = ('CREATE',) + actual[3:]
    return actual in (_tokens(_trigger_body(capture)), _tokens(_statements(capture)[2]))


def _bootstrap_fence_sql(capture):
    return f'LOCK TABLE {_quote(capture["schema"])}.{_quote(capture["table"])} IN EXCLUSIVE MODE NOWAIT'


def _statements(capture):
    meta, journal, trigger = (_qualified(capture, name) for name in ('metadata', 'journal', 'trigger'))
    key_type = (capture['imageColumnTypes'][capture['primaryKey']] if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION
                else 'BIGINT' if capture['primaryKind'] == 'integer' else 'VARCHAR(1600)')
    source = _quote(capture['schema']) + '.' + _quote(capture['table'])
    # CTAS stores ownership with table creation, so an interruption cannot leave
    # an empty unowned metadata table that a retry might accidentally adopt.
    ownership = f'''CREATE TABLE {meta} AS SELECT
CAST('{capture['generation']}' AS VARCHAR(32)) AS "generation",
CAST('{_config_hash(capture)}' AS VARCHAR(64)) AS "config_hash"
FROM DUAL'''
    image_columns = ''
    if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION:
        image_columns = ''.join(f',\n{_quote(side)} {capture["imageColumnTypes"][name]}'
                                for name, old, new in _image_columns(capture) for side in (old, new))
    create_journal = f'''CREATE TABLE {journal} (
"event_id" BIGINT IDENTITY(1,1) PRIMARY KEY,
"generation" VARCHAR(32) DEFAULT '{capture['generation']}' NOT NULL,
"operation" CHAR(1) NOT NULL,
"old_key" {key_type}, "new_key" {key_type},
"captured_at" TIMESTAMP(6) NOT NULL{image_columns})'''
    create_trigger = f'CREATE TRIGGER {trigger} AFTER INSERT OR UPDATE OR DELETE ON {source} FOR EACH ROW\n{_trigger_body(capture)}'
    return [ownership, create_journal, create_trigger]


_ENGINE_LOCK = threading.Lock()
_ENGINES = {}


def _cached_engine(kind, cfg, host):
    key = (kind, host, int(cfg['port']), cfg.get('user') or '',
           hashlib.sha256((cfg.get('password') or '').encode()).hexdigest(), bool(cfg.get('ssl')))
    with _ENGINE_LOCK:
        engine = _ENGINES.get(key)
        if engine is None:
            if len(_ENGINES) >= 8:
                _, retired = _ENGINES.popitem()
                retired.dispose()
            engine = connector._engine(kind, {**cfg, 'host': host}, pooled=True)
            _ENGINES[key] = engine
        return engine


async def _run(kind, cfg, operation, *, write=False, stage='源CDC检查'):
    if kind != KIND:
        raise AppError('当前事务触发器CDC仅支持达梦DM8', code='CDC_SOURCE_UNSUPPORTED', status_code=422)
    if cfg.get('ssl'):
        raise AppError('达梦TLS主机验证尚不可用', code='CDC_SOURCE_UNSUPPORTED', status_code=422)
    if not connector.permitted(kind, cfg):
        raise AppError('未授权连接此CDC数据源', code='CDC_SOURCE_NOT_ALLOWED', status_code=403)
    pinned = connector._approved_ip(cfg) if connector.real_connect_enabled() else cfg['host']
    if not pinned:
        raise AppError('未授权连接此CDC数据源', code='CDC_SOURCE_NOT_ALLOWED', status_code=403)

    def execute():
        engine = _cached_engine(kind, cfg, pinned)
        try:
            with engine.connect() as conn:
                if not write:
                    # A pooled DM connection may carry an implicit transaction from
                    # the previous checkout; READ ONLY must start a clean transaction.
                    conn.rollback()
                    conn.exec_driver_sql('SET TRANSACTION READ ONLY')
                result = operation(conn)
                if write:
                    conn.commit()
                return result
        except AppError:
            raise
        except Exception:
            # Do not expose driver SQL, credentials, keys or source payloads.
            raise AppError(f'{stage}失败；已提交的捕获对象和未确认变更均保留，可检查权限或连接后重试',
                           code='CDC_SOURCE_OPERATION_FAILED', status_code=409) from None

    return await asyncio.to_thread(execute)


def _check_source(conn, capture):
    from app.modules.data.external_mirror import structure_signature

    reflected = connector.inspect_connection_tables(conn, capture['schema'], [capture['table']])
    if len(reflected) != 1 or reflected[0].pk != [capture['primaryKey']]:
        raise SourceCaptureInvalid('CDC源需要与绑定一致的单列主键')
    kinds = {item.name: item.kind for item in reflected[0].columns}
    if kinds.get(capture['primaryKey']) != capture['primaryKind']:
        raise SourceCaptureInvalid('CDC源主键类型已变化')
    try:
        signature = structure_signature(capture['schema'], capture['table'], reflected[0], capture['readColumns'])
    except ValueError:
        raise SourceCaptureInvalid() from None
    if signature != capture['structureSignature']:
        raise SourceCaptureInvalid('CDC所选源结构已变化，请重新确认绑定并建立完整基线')
    if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION and capture.get('imageColumnTypes') != _native_image_types(conn, capture):
        raise SourceCaptureInvalid('CDC授权列原生类型已变化，请重新计划安装并建立基线')


def _objects(conn, capture):
    values = {'owner': conn.dialect.denormalize_name(capture['schema']),
              **{name: conn.dialect.denormalize_name(resource) for name, resource in capture['resources'].items()}}
    result = conn.execute(text('SELECT OBJECT_NAME, OBJECT_TYPE, OBJECT_ID, STATUS FROM ALL_OBJECTS '
                              'WHERE OWNER=:owner AND OBJECT_NAME IN (:metadata,:journal,:trigger)'), values)
    return {row[0]: {'type': row[1], 'id': int(row[2]), 'status': row[3]} for row in result}


def _owned(conn, capture, objects):
    metadata = objects.get(capture['resources']['metadata'])
    if not metadata or metadata['type'] != 'TABLE':
        raise SourceCaptureInvalid('CDC所有权元数据缺失或同名对象冲突；不会覆盖现有对象')
    columns = inspect(conn).get_columns(capture['resources']['metadata'], schema=capture['schema'])
    if {item['name'] for item in columns} != {'generation', 'config_hash'}:
        raise SourceCaptureInvalid('CDC所有权元数据定义变化；不会接管现有对象')
    rows = conn.exec_driver_sql(f'SELECT "generation", "config_hash" FROM {_qualified(capture, "metadata")}').fetchmany(2)
    if len(rows) != 1 or tuple(rows[0]) != (capture['generation'], _config_hash(capture)):
        raise SourceCaptureInvalid('CDC所有权或generation不匹配；不会接管现有对象')


def _check_journal(conn, capture):
    columns = inspect(conn).get_columns(capture['resources']['journal'], schema=capture['schema'])
    expected = set(JOURNAL_COLUMNS)
    if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION:
        expected.update(side for _, old, new in _image_columns(capture) for side in (old, new))
    if {item['name'] for item in columns} != expected:
        raise SourceCaptureInvalid('CDC变更日志定义已变化')
    types = {item['name']: str(item['type']).upper() for item in columns}
    definitions = {item['name']: item for item in columns}
    if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION:
        image_names = ['old_key', 'new_key', *(side for _, old, new in _image_columns(capture) for side in (old, new))]
        image_types = _native_image_types(conn, {**capture, 'table': capture['resources']['journal'], 'readColumns': image_names})
        if any(image_types[key] != capture['imageColumnTypes'][capture['primaryKey']] for key in ('old_key', 'new_key')):
            raise SourceCaptureInvalid('CDC日志主键列与源原生类型不匹配')
        for name, old, new in _image_columns(capture):
            for side in (old, new):
                if (image_types[side] != capture['imageColumnTypes'][name]
                        or not definitions[side].get('nullable')):
                    raise SourceCaptureInvalid('CDC原生行镜像列类型或可空性已变化')
    key_type = 'BIGINT' if capture['primaryKind'] == 'integer' else 'VARCHAR'
    if ((capture.get('schemaVersion', 1) == 1 and not all(types[name].startswith(key_type) for name in ('old_key', 'new_key')))
            or not types['event_id'].startswith('BIGINT')):
        raise SourceCaptureInvalid('CDC变更日志字段类型已变化')
    default = _tokens(str(definitions['generation'].get('default') or ''))
    if (not definitions['event_id'].get('autoincrement')
            or tuple(token for token in default if token not in ('(', ')')) != (f"'{capture['generation']}'",)):
        raise SourceCaptureInvalid('CDC日志identity或generation定义不匹配；不会接管现有对象')
    pk = inspect(conn).get_pk_constraint(capture['resources']['journal'], schema=capture['schema'])
    if pk.get('constrained_columns') != ['event_id']:
        raise SourceCaptureInvalid('CDC变更日志唯一身份约束已变化')


def _validate_conn(conn, capture):
    _check_source(conn, capture)
    objects = _objects(conn, capture)
    _owned(conn, capture, objects)
    for name, kind in (('journal', 'TABLE'), ('trigger', 'TRIGGER')):
        obj = objects.get(capture['resources'][name])
        if not obj or obj['type'] != kind:
            raise SourceCaptureInvalid('CDC捕获对象缺失或类型不匹配')
    ids = {name: objects[resource]['id'] for name, resource in capture['resources'].items()}
    if capture.get('resourceIds', ids) != ids:
        raise SourceCaptureInvalid('CDC捕获对象已被重建，原位点不可继续使用')
    _check_journal(conn, capture)
    row = conn.execute(text('SELECT TABLE_OWNER,TABLE_NAME,STATUS,TRIGGER_BODY FROM ALL_TRIGGERS '
                            'WHERE OWNER=:owner AND TRIGGER_NAME=:name'),
                       {'owner': conn.dialect.denormalize_name(capture['schema']),
                        'name': conn.dialect.denormalize_name(capture['resources']['trigger'])}).first()
    # DM reports catalog identifiers folded to upper case even when the quoted
    # source objects were created lower case (this imported schema does that).
    if (not row or str(row[0]).casefold() != capture['schema'].casefold()
            or str(row[1]).casefold() != capture['table'].casefold()
            or str(row[2]).upper() not in ('Y', 'ENABLED', 'VALID') or not _trigger_matches(row[3], capture)):
        raise SourceCaptureInvalid('CDC触发器被禁用、定义变化或目标表不匹配')
    pending, oldest = conn.exec_driver_sql(f'SELECT COUNT(*), MIN("captured_at") FROM {_qualified(capture, "journal")}').one()
    return {'valid': True, 'pendingCount': int(pending), 'oldestCapturedAt': _utc_iso(oldest), 'sourceTimeZoneKnown': True,
            'capture': {**capture, 'resourceIds': ids}, 'mechanism': 'transactional-trigger-row-image' if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION else 'transactional-trigger-dirty-key',
            'sourceCommitPosition': None}


async def probe(kind, cfg):
    def query(conn):
        params = {row[0]: str(row[1]) for row in conn.exec_driver_sql("SELECT PARA_NAME,PARA_VALUE FROM V$DM_INI WHERE PARA_NAME IN ('ARCH_INI','RLOG_APPEND_LOGIC','LOGMNR_PARSE_LOB')")}
        installed = bool(conn.exec_driver_sql("SELECT COUNT(*) FROM ALL_OBJECTS WHERE OWNER='SYS' AND OBJECT_NAME='DBMS_LOGMNR' AND OBJECT_TYPE='PACKAGE' AND STATUS='VALID'").scalar())
        return {'triggerSupported': True, 'nativeLogPackageInstalled': installed,
                'nativeLogConfigured': params.get('ARCH_INI') == '1' and params.get('RLOG_APPEND_LOGIC') in ('1', '2', '3'),
                'archiveEnabled': params.get('ARCH_INI') == '1', 'logicalLogMode': params.get('RLOG_APPEND_LOGIC'),
                'lobLogParsing': params.get('LOGMNR_PARSE_LOB') == '1',
                'ddlPermissionVerified': False, 'mechanism': 'transactional-trigger-row-image',
                'captureSchemaVersion': CAPTURE_SCHEMA_VERSION, 'requiresNativeColumnTypes': True}
    return await _run(kind, cfg, query)


async def plan(kind, cfg, capture):
    capture = _capture({'schemaVersion': 1 if capture.get('resources') else CAPTURE_SCHEMA_VERSION, **capture})
    connector.require_configured_schema(kind, cfg, [capture['schema']])

    def query(conn):
        if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION:
            native_types = _native_image_types(conn, capture)
            if capture.get('imageColumnTypes', native_types) != native_types:
                raise SourceCaptureInvalid('源授权列原生类型已变化，请建立新捕获计划')
            capture['imageColumnTypes'] = native_types
        _check_source(conn, capture)
        sql = _statements(capture)
        return {'capture': capture, 'sql': sql,
                'planDigest': _hash({'sql': sql, 'bootstrapFenceSql': _bootstrap_fence_sql(capture)}),
                'bootstrapFenceSql': _bootstrap_fence_sql(capture),
                'bootstrapFenceRequired': True,
                'mechanism': 'transactional-trigger-row-image' if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION else 'transactional-trigger-dirty-key', 'sourceCommitPosition': None,
                'unsupportedOperations': ['TRUNCATE', 'trigger-bypassing-load', 'administrator-capture-tampering'],
                'rowImagesAvailable': capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION,
                'sourceWriteImpact': '行镜像日志与业务变更同事务写入；日志写入失败会使业务变更失败',
                'requiresExplicitInstall': True, 'sourceTransactionAtomicMirror': False}
    return await _run(kind, cfg, query)


async def install(kind, cfg, capture):
    capture = _capture(capture)
    connector.require_configured_schema(kind, cfg, [capture['schema']])

    def apply(conn):
        _check_source(conn, capture)
        objects = _objects(conn, capture)
        if capture['resources']['metadata'] not in objects:
            if objects:
                raise SourceCaptureInvalid('发现不明同名CDC对象；不会覆盖或删除现有对象')
            conn.exec_driver_sql(_statements(capture)[0])
            conn.commit()  # DM DDL implicitly commits; retries verify persisted ownership.
            objects = _objects(conn, capture)
        _owned(conn, capture, objects)
        for index, name in ((1, 'journal'), (2, 'trigger')):
            if capture['resources'][name] not in objects:
                conn.exec_driver_sql(_statements(capture)[index])
                conn.commit()
                objects = _objects(conn, capture)
            elif name == 'journal':
                if objects[capture['resources'][name]]['type'] != 'TABLE':
                    raise SourceCaptureInvalid('CDC日志名称被其他类型对象占用')
                _check_journal(conn, capture)
        result = _validate_conn(conn, capture)
        # CREATE TRIGGER does not necessarily wait for pre-existing DM writers.
        # Drain those transactions before a later baseline is allowed to start.
        # NOWAIT bounds installation impact; preserve all DDL and retry the same
        # plan when a writer or missing LOCK permission prevents the fence.
        try:
            conn.exec_driver_sql(_bootstrap_fence_sql(capture))
            conn.commit()
        except Exception:
            raise AppError('源表事务栅栏未取得（可能仍有未结束事务或缺少LOCK权限）；捕获资源保留，请处理后重试同一安装计划',
                           code='CDC_BOOTSTRAP_REQUIRED', status_code=409) from None
        result['capture'] = {**result['capture'], 'bootstrapFenced': True,
                             'bootstrapFencedAt': datetime.now(UTC).isoformat()}
        return result
    return await _run(kind, cfg, apply, write=True, stage='源CDC安装（可能已部分完成）')


async def validate(kind, cfg, capture):
    capture = _capture(capture)
    connector.require_configured_schema(kind, cfg, [capture['schema']])
    return await _run(kind, cfg, lambda conn: _validate_conn(conn, capture))


async def pending(kind, cfg, capture):
    """Cheap idle probe: read the private journal only, without re-reflecting the source."""
    capture = _capture(capture)
    connector.require_configured_schema(kind, cfg, [capture['schema']])

    def query(conn):
        count, oldest = conn.exec_driver_sql(
            f'SELECT COUNT(*), MIN("captured_at") FROM {_qualified(capture, "journal")}').one()
        return {'pendingCount': int(count), 'oldestCapturedAt': _utc_iso(oldest),
                'sourceTimeZoneKnown': True}
    return await _run(kind, cfg, query, stage='源CDC变更检查')


def _source_table(capture):
    return table(quoted_name(capture['table'], True),
                 *(column(quoted_name(name, True)) for name in capture['readColumns']),
                 schema=quoted_name(capture['schema'], True))


def _utc_iso(value):
    # Our validated trigger explicitly stores SYS_EXTRACT_UTC, not local time.
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)).isoformat() if value else None


def _row_event(capture, record):
    from app.modules.data.external_mirror import scalar

    event_id, generation, operation, old, new, captured_at = (record[name] for name in JOURNAL_COLUMNS)
    if (isinstance(event_id, bool) or not isinstance(event_id, (int, Decimal))
            or (isinstance(event_id, Decimal) and not event_id.is_finite()) or event_id <= 0
            or event_id != int(event_id) or generation != capture['generation'] or operation not in ('I', 'U', 'D')):
        raise SourceCaptureInvalid('CDC日志事件身份、generation或操作无效')
    if ((operation == 'I' and (old is not None or new is None))
            or (operation == 'D' and (old is None or new is not None))
            or (operation == 'U' and (old is None or new is None))):
        raise SourceCaptureInvalid('CDC变更操作与主键不匹配')
    normalized_keys = []
    for key in (old, new):
        if capture['primaryKind'] == 'integer' and isinstance(key, Decimal):
            if not key.is_finite() or key != key.to_integral_value():
                raise SourceCaptureInvalid('CDC整数主键日志包含非整数值')
            key = int(key)
        if key is not None and (type(key) is not (int if capture['primaryKind'] == 'integer' else str) or len(str(key)) > 400):
            raise SourceCaptureInvalid('CDC变更主键类型或长度不受支持')
        normalized_keys.append(key)
    old, new = normalized_keys
    row_images = capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION
    if row_images and not isinstance(captured_at, datetime):
        raise SourceCaptureInvalid('CDC行事实缺少有效捕获时间')
    event = {'eventId': int(event_id), 'operation': operation, 'oldKey': old, 'newKey': new,
             'capturedAt': _utc_iso(captured_at)}
    if not row_images:
        return event
    images, decimal_paths = {}, []
    for side, present in (('before', operation != 'I'), ('after', operation != 'D')):
        image = {}
        for name, old_column, new_column in _image_columns(capture):
            column_name = old_column if side == 'before' else new_column
            if column_name not in record:
                raise SourceCaptureInvalid('CDC日志缺少完整授权列行镜像')
            value = record[column_name]
            if not present and value is not None:
                raise SourceCaptureInvalid('CDC变更操作与行镜像不匹配')
            native_type = capture['imageColumnTypes'][name].split('(')[0].split()[0]
            if value is not None:
                if native_type in ('TIMESTAMP', 'DATETIME'):
                    valid = isinstance(value, datetime)
                elif native_type == 'DATE':
                    valid = isinstance(value, date)
                elif native_type in ('CHAR', 'CHARACTER', 'VARCHAR', 'VARCHAR2', 'NVARCHAR', 'NVARCHAR2', 'NCHAR', 'CLOB', 'NCLOB', 'TEXT', 'LONGVARCHAR'):
                    valid = type(value) is str
                elif native_type in ('BIT', 'BOOL', 'BOOLEAN'):
                    valid = type(value) in (bool, int) and value in (0, 1)
                elif native_type in ('BIGINT', 'INTEGER', 'INT', 'SMALLINT', 'TINYINT'):
                    valid = type(value) is int
                elif native_type in ('NUMBER', 'NUMERIC', 'DECIMAL', 'DEC'):
                    valid = type(value) in (int, Decimal)
                else:
                    valid = type(value) in (int, float, Decimal)
                if not valid:
                    raise SourceCaptureInvalid('CDC行镜像值与原生列类型不匹配')
            if name == capture['primaryKey'] and capture['primaryKind'] == 'integer' and isinstance(value, Decimal):
                if not value.is_finite() or value != value.to_integral_value():
                    raise SourceCaptureInvalid('CDC整数主键行镜像包含非整数值')
                value = int(value)
            if isinstance(value, Decimal):
                if not value.is_finite():
                    raise SourceCaptureInvalid('CDC行镜像包含非有限数值')
                decimal_paths.append(f'{side}.{name}')
            if type(value) is float and not math.isfinite(value):
                raise SourceCaptureInvalid('CDC行镜像包含非有限数值')
            image[name] = scalar(value)
        if present and (type(image[capture['primaryKey']]) is not type(old if side == 'before' else new)
                        or image[capture['primaryKey']] != (old if side == 'before' else new)):
            raise SourceCaptureInvalid('CDC行镜像主键与日志身份不匹配')
        if len(json.dumps(image, ensure_ascii=False, allow_nan=False).encode()) > 262144:
            raise SourceCaptureInvalid('CDC行镜像超过大小上限')
        images[side] = image if present else None
    return {**event, **images, 'eventKey': f'dm:{generation}:{event["eventId"]}',
            'op': {'I': 'insert', 'U': 'update', 'D': 'delete'}[operation],
            'at': event['capturedAt'], 'source': 'dm-trigger',
            'position': {'generation': generation, 'eventId': int(event_id), 'schemaVersion': CAPTURE_SCHEMA_VERSION,
                         **({'decimalPaths': decimal_paths} if decimal_paths else {})}}


async def read_changes(kind, cfg, capture, limit=100):
    capture = _capture(capture)
    connector.require_configured_schema(kind, cfg, [capture['schema']])
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise SourceCaptureInvalid('CDC批大小必须在1至1000之间')

    def query(conn):
        status = _validate_conn(conn, capture)
        names = list(JOURNAL_COLUMNS)
        if capture.get('schemaVersion', 1) == CAPTURE_SCHEMA_VERSION:
            names.extend(side for _, old, new in _image_columns(capture) for side in (old, new))
        journal = table(quoted_name(capture['resources']['journal'], True),
                        *(column(quoted_name(name, True)) for name in names),
                        schema=quoted_name(capture['schema'], True))
        records = conn.execute(select(journal).order_by(journal.c.event_id).limit(limit)).all()
        events, keys = [], set()
        for record in records:
            event = _row_event(capture, dict(zip(names, record, strict=True)))
            for key in (event['oldKey'], event['newKey']):
                if key is not None:
                    keys.add(key)
            events.append(event)
        if len({event['eventId'] for event in events}) != len(events):
            raise SourceCaptureInvalid('CDC日志含重复事件身份')
        source = _source_table(capture)
        rows = []
        # A PK-changing update can contribute two keys; keep IN lists bounded.
        values = list(keys)
        for offset in range(0, len(values), 500):
            rows.extend(dict(row._mapping) for row in conn.execute(select(source).where(source.c[capture['primaryKey']].in_(values[offset:offset + 500]))))
        return {**status, 'events': events, 'rows': rows}
    return await _run(kind, cfg, query, stage='源CDC变更读取')


async def ack(kind, cfg, capture, event_ids):
    capture = _capture(capture)
    connector.require_configured_schema(kind, cfg, [capture['schema']])
    if (not isinstance(event_ids, list) or len(event_ids) > 1000
            or any(type(value) is not int or value < 1 for value in event_ids)):
        raise SourceCaptureInvalid('CDC确认必须提供本批已持久化的精确event ID列表')
    if not event_ids:
        return 0

    def apply(conn):
        # The batch was fully validated by read_changes before PG committed it.
        # ACK only needs the generation guard: a replaced capture cannot consume
        # or delete another generation's journal rows.
        journal = _qualified(capture, 'journal')
        params = {'generation': capture['generation'], **{f'id{i}': value for i, value in enumerate(event_ids)}}
        placeholders = ','.join(f':id{i}' for i in range(len(event_ids)))
        result = conn.execute(text(f'DELETE FROM {journal} WHERE "generation"=:generation AND "event_id" IN ({placeholders})'), params)
        return result.rowcount
    return await _run(kind, cfg, apply, write=True, stage='源CDC精确确认')
