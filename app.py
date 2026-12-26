from __future__ import annotations

import json
import os
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from threading import RLock, Thread
from typing import Any

from flask import Flask, jsonify, make_response, render_template, request, send_file
from io import BytesIO

# Bumped whenever templates/static change, so the page can tell whether the
# browser is running an older HTML together with a newer app.js.
APP_VERSION = "4.6.0"

app = Flask(__name__)
app.config.update(JSON_SORT_KEYS=False, MAX_CONTENT_LENGTH=2 * 1024 * 1024)
_lock = RLock()
_connection: dict[str, Any] | None = None
_activity: list[dict[str, Any]] = []
_activity_seq = 0

# Connection settings kept between runs so a browser refresh (or a restart of
# the program) does not ask for the server/credentials again.  The file lives
# in the user's home directory, never inside the repository, and is created
# with owner-only permissions.
_SAVED_CONFIG_KEYS = (
    "server", "instance", "port", "auth", "driver",
    "legacy2008", "username", "password", "lastDatabase",
)
_STATIC_VERSION = str(int(datetime.now().timestamp()))


def _config_path() -> Path:
    override = os.environ.get("SQLMON_CONFIG_PATH")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".holoo-sql-monitor.json"


def read_saved_config() -> dict[str, Any]:
    """Return the remembered connection settings, or an empty dict."""
    try:
        with open(_config_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: data[key] for key in _SAVED_CONFIG_KEYS if key in data}


def write_saved_config(changes: dict[str, Any]) -> bool:
    """Merge changes into the saved connection file (owner-only permissions)."""
    config = read_saved_config()
    config.update({key: changes[key] for key in _SAVED_CONFIG_KEYS if key in changes})
    if not config.get("server"):
        return False
    path = _config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config, handle, ensure_ascii=False, indent=2)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True
    except OSError:
        return False


def clear_saved_config() -> bool:
    try:
        _config_path().unlink()
        return True
    except OSError:
        return False


def connection_config_from(data: dict[str, Any]) -> dict[str, Any]:
    """Build the runtime connection config from a form payload."""
    auth = data.get("auth", "sql")
    config = {
        "server": str(data.get("server", "")).strip(),
        "instance": str(data.get("instance", "")).strip(),
        "port": str(data.get("port", "")).strip(),
        "auth": auth,
        "driver": data.get("driver", "ODBC Driver 17 for SQL Server"),
        "encrypt": not bool(data.get("legacy2008", False)),
    }
    if auth == "sql":
        config["username"] = str(data.get("username", "")).strip()
        config["password"] = str(data.get("password", ""))
    return config


def public_connection_config() -> dict[str, Any] | None:
    """Describe the active connection without ever returning the password."""
    with _lock:
        config = dict(_connection) if _connection else None
    if not config:
        return None
    return {
        "server": config.get("server", ""),
        "instance": config.get("instance", ""),
        "port": config.get("port", ""),
        "auth": config.get("auth", "sql"),
        "driver": config.get("driver", "ODBC Driver 17 for SQL Server"),
        "legacy2008": not config.get("encrypt", True),
        "username": config.get("username", ""),
        "hasPassword": bool(config.get("password")),
    }


def saved_public_config() -> dict[str, Any] | None:
    """Describe the remembered settings so the form can be pre-filled."""
    saved = read_saved_config()
    if not saved.get("server"):
        return None
    return {
        "server": saved.get("server", ""),
        "instance": saved.get("instance", ""),
        "port": saved.get("port", ""),
        "auth": saved.get("auth", "sql"),
        "driver": saved.get("driver", "ODBC Driver 17 for SQL Server"),
        "legacy2008": bool(saved.get("legacy2008", False)),
        "username": saved.get("username", ""),
        "hasPassword": bool(saved.get("password")),
    }


def restore_saved_connection() -> None:
    """Reuse the saved settings right after start-up, before any browser call."""
    global _connection
    saved = read_saved_config()
    if not saved.get("server"):
        return
    config = connection_config_from({
        "server": saved.get("server", ""),
        "instance": saved.get("instance", ""),
        "port": saved.get("port", ""),
        "auth": saved.get("auth", "sql"),
        "driver": saved.get("driver", "ODBC Driver 17 for SQL Server"),
        "legacy2008": bool(saved.get("legacy2008", False)),
        "username": saved.get("username", ""),
        "password": saved.get("password", ""),
    })
    with _lock:
        _connection = config


restore_saved_connection()


def _activity_key_value(item: dict[str, Any]) -> dict[str, Any] | None:
    """Return the structured PK used to identify the latest change of a field."""
    value = item.get("keyValue")
    return value if isinstance(value, dict) else None


def _activity_identity(item: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """Identify a cell, not just a field name, so equal field names in other rows stay separate."""
    key_value = _activity_key_value(item)
    key_token = (
        json.dumps(key_value, sort_keys=True, ensure_ascii=False, default=str)
        if key_value is not None
        else str(item.get("key", ""))
    )
    return (
        str(item.get("database", "")),
        str(item.get("schema", "dbo")),
        str(item.get("table", "")),
        key_token,
        str(item.get("field", "")),
    )


def record_activity(item: dict[str, Any]) -> None:
    """Keep only the newest value for each database/table/record/field.

    This is deliberately an in-memory display/report history.  It never issues
    SQL and therefore cannot delete or roll back a value in SQL Server.
    """
    global _activity_seq
    identity = _activity_identity(item)
    stamped = dict(item)
    with _lock:
        _activity_seq += 1
        stamped["seq"] = _activity_seq
        _activity[:] = [old for old in _activity if _activity_identity(old) != identity]
        _activity.append(stamped)


def activity_has(key_value: dict[str, Any], database: str, schema: str, table: str, field: str) -> bool:
    """True when this database/table/record/field is already in the history."""
    identity = _activity_identity({
        "database": database, "schema": schema, "table": table,
        "keyValue": key_value, "field": field,
    })
    with _lock:
        return any(_activity_identity(item) == identity for item in _activity)


def record_new_record(database: str, schema: str, table: str, record: dict[str, Any],
                      description: str = "رکورد تازه‌ای که بیرون از این برنامه اضافه شد",
                      key_display: str | None = None) -> bool:
    """Add a record discovered by the watcher to the change history (once)."""
    field = "(رکورد جدید)"
    key_value = record.get("key") or {}
    if activity_has(key_value, database, schema, table, field):
        return False
    summary = ", ".join(
        f"{item['name']}={activity_text(item['value'])}"
        for item in record.get("fields", [])[:3]
    )
    record_activity({
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "database": database,
        "schema": schema,
        "table": table,
        "field": field,
        "key": record.get("keyDisplay", "") or (key_display or ""),
        "keyDisplay": record.get("keyDisplay", "") or (key_display or ""),
        "keyValue": {name: json_value(value) for name, value in key_value.items()},
        "old": None,
        "new": summary,
        "description": description,
    })
    return True


def activity_items(
    database: str | None = None, schema: str | None = None, table: str | None = None
) -> list[dict[str, Any]]:
    """Return a snapshot, optionally limited to one table."""
    with _lock:
        items = [dict(item) for item in _activity]
    return [
        item for item in items
        if (database is None or item.get("database") == database)
        and (schema is None or item.get("schema") == schema)
        and (table is None or item.get("table") == table)
    ]


def public_activity(item: dict[str, Any]) -> dict[str, Any]:
    """Do not expose the internal fields used only for ordering."""
    result = dict(item)
    result.pop("keyValue", None)
    result.pop("seq", None)
    return result


def grouped_activity(database: str | None = None) -> list[dict[str, Any]]:
    """Group the latest changes by table for the changed-tables view.

    Only tables that actually changed (i.e. have entries in the activity
    store) appear here.  Under each table, every changed field is listed
    with the value registered for it.  Groups are ordered by their most
    recent change, newest first; fields inside a group are newest first.
    """
    items = activity_items(database=database)
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for item in items:
        key = (
            str(item.get("database", "")),
            str(item.get("schema", "dbo")),
            str(item.get("table", "")),
        )
        groups.setdefault(key, []).append(item)

    result: list[dict[str, Any]] = []
    for (db_name, schema, table), group_items in groups.items():
        # Ordering uses a monotonic counter, so two edits inside the same
        # second still show the newest one first.
        ordered = sorted(
            group_items,
            key=lambda i: (i.get("seq", 0), str(i.get("time", ""))),
            reverse=True,
        )
        record_tokens = {
            json.dumps(_activity_key_value(i) or i.get("key", ""), sort_keys=True, default=str)
            for i in group_items
        }
        result.append({
            "database": db_name,
            "schema": schema,
            "table": table,
            "fieldCount": len(group_items),
            "recordCount": len(record_tokens),
            "lastChange": str(ordered[0].get("time", "")),
            "lastSeq": ordered[0].get("seq", 0),
            "changes": [public_activity(i) for i in ordered],
        })
    result.sort(key=lambda g: (g.get("lastSeq", 0), g["lastChange"]), reverse=True)
    for group in result:
        group.pop("lastSeq", None)
    return result


def activity_text(value: Any) -> str:
    if value is None:
        return "NULL"
    return str(value)


def json_value(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return f"<binary: {len(value)} bytes>"
    return value


def quote_identifier(value: str) -> str:
    """Safely quote SQL Server identifiers. Values are always query parameters."""
    return "[" + value.replace("]", "]]" ) + "]"


def odbc_escape(value: Any) -> str:
    return "{" + str(value).replace("}", "}}") + "}"


def connection_string(config: dict[str, Any], database: str | None = None) -> str:
    driver = config.get("driver", "ODBC Driver 18 for SQL Server")
    server = config["server"].strip()
    if config.get("instance"):
        server = f"{server}\\{config['instance'].strip()}"
    elif config.get("port"):
        server = f"{server},{int(config['port'])}"
    encrypt = "yes" if config.get("encrypt", True) else "no"
    parts = [f"DRIVER={odbc_escape(driver)}", f"SERVER={odbc_escape(server)}", f"DATABASE={odbc_escape(database or 'master')}", f"Encrypt={encrypt}", "TrustServerCertificate=yes", "Connection Timeout=8"]
    if config.get("auth", "sql") == "windows":
        parts.append("Trusted_Connection=yes")
    else:
        parts.extend([f"UID={odbc_escape(config['username'])}", f"PWD={odbc_escape(config['password'])}"])
    return ";".join(parts) + ";"


def get_connection(database: str | None = None):
    with _lock:
        if not _connection:
            raise RuntimeError("ابتدا مشخصات SQL Server را وارد و اتصال را آزمایش کنید.")
        config = dict(_connection)
    try:
        import pyodbc
    except ImportError as exc:
        raise RuntimeError("ماژول pyodbc یا کتابخانهٔ ODBC سیستم نصب نیست. راهنمای نصب ODBC را در README ببینید.") from exc
    return pyodbc.connect(connection_string(config, database), autocommit=False)


def ensure_db_name(name: str) -> str:
    if not isinstance(name, str) or not name or len(name) > 128 or "\x00" in name:
        raise ValueError("نام دیتابیس نامعتبر است.")
    return name


def get_table_metadata(conn, database: str, schema: str, table: str):
    cur = conn.cursor()
    cur.execute("""SELECT c.name, ty.name, c.max_length, c.precision, c.scale,
                          c.is_nullable, c.is_identity, c.is_computed,
                          CASE WHEN pk.column_id IS NULL THEN 0 ELSE 1 END AS is_primary_key
                   FROM sys.tables t
                   JOIN sys.schemas s ON t.schema_id=s.schema_id
                   JOIN sys.columns c ON t.object_id=c.object_id
                   JOIN sys.types ty ON c.user_type_id=ty.user_type_id
                   LEFT JOIN (SELECT ic.object_id, ic.column_id FROM sys.indexes i
                              JOIN sys.index_columns ic ON i.object_id=ic.object_id AND i.index_id=ic.index_id
                              WHERE i.is_primary_key=1) pk ON c.object_id=pk.object_id AND c.column_id=pk.column_id
                   WHERE s.name=? AND t.name=? ORDER BY c.column_id""", schema, table)
    rows = cur.fetchall()
    if not rows:
        raise ValueError("جدول پیدا نشد یا دسترسی مشاهدهٔ ساختار ندارید.")
    cols = []
    for row in rows:
        cols.append({"name": row[0], "type": row[1], "maxLength": row[2], "precision": row[3], "scale": row[4],
                     "nullable": bool(row[5]), "identity": bool(row[6]), "computed": bool(row[7]), "primaryKey": bool(row[8])})
    return cols


# ---------------------------------------------------------------------------
# New-record watching
#
# SQL Server 2008 has no reliable "what changed since" query without enabling
# Change Tracking on the customer database, which this tool must not do.  So we
# keep a set of primary keys per table and compare it with the live table: any
# key which appeared later is a record added by another program (Holoo, SSMS).
# Only keys are read, nothing is ever written to SQL Server.
# ---------------------------------------------------------------------------
_watches: dict[str, dict[str, Any]] = {}
WATCH_KEY_LIMIT = 300_000
WATCH_RECORD_LIMIT = 20
WATCH_FIELD_LIMIT = 30

# ---------------------------------------------------------------------------
# Background change detection
#
# The watcher above needs the table to be open first.  To notice records that
# another program (Holoo, SSMS) adds anywhere in the database, we poll the row
# counts from sys.partitions (very cheap) and, only for tables whose count
# grew, compare a high-water mark of the primary key with its current value.
# New rows therefore are found without any prior baseline on that table.
# ---------------------------------------------------------------------------
_table_counts: dict[str, dict[str, int]] = {}
_row_marks: dict[str, dict[str, Any]] = {}
_marks_loaded = False

COMPARABLE_TYPES = {
    "int", "bigint", "smallint", "tinyint", "decimal", "numeric", "money",
    "smallmoney", "float", "real", "char", "varchar", "nchar", "nvarchar",
    "date", "datetime", "datetime2", "smalldatetime",
}


def marks_path() -> Path:
    override = os.environ.get("SQLMON_MARKS_PATH")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".holoo-sql-monitor-marks.json"


def load_marks() -> None:
    global _marks_loaded
    if _marks_loaded:
        return
    _marks_loaded = True
    try:
        with open(marks_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    if isinstance(data, dict):
        with _lock:
            _row_marks.update({str(key): value for key, value in data.items() if isinstance(value, dict)})


def save_marks() -> None:
    path = marks_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(_row_marks, handle, ensure_ascii=False, indent=2)
    except OSError:
        pass


def watch_id(database: str, schema: str, table: str) -> str:
    return f"{database}.{schema}.{table}"


def key_token(values: list[Any]) -> str:
    return json.dumps(values, ensure_ascii=False, default=str)


def read_key_set(conn, database: str, schema: str, table: str):
    """Return (tokens, primary key names, columns) for the whole table."""
    cols = get_table_metadata(conn, database, schema, table)
    pk = [c["name"] for c in cols if c["primaryKey"]]
    if not pk:
        raise ValueError("این جدول کلید اصلی ندارد؛ تشخیص رکورد تازه ممکن نیست.")
    qtable = f"{quote_identifier(schema)}.{quote_identifier(table)}"
    select = ", ".join(quote_identifier(name) for name in pk)
    tokens: set[str] = set()
    for row in conn.cursor().execute(f"SELECT {select} FROM {qtable}").fetchall():
        tokens.add(key_token([json_value(row[index]) for index in range(len(pk))]))
        if len(tokens) > WATCH_KEY_LIMIT:
            raise ValueError(
                f"این جدول بیش از {WATCH_KEY_LIMIT:,} رکورد دارد؛ پایش رکورد تازه برای آن سنگین است."
            )
    return tokens, pk, cols


def describe_new_records(conn, database, schema, table, pk, cols, tokens):
    """Read the rows whose primary keys appeared after the baseline."""
    names = [c["name"] for c in cols]
    qtable = f"{quote_identifier(schema)}.{quote_identifier(table)}"
    select = ", ".join(quote_identifier(name) for name in names)
    conditions, params = [], []
    for token in tokens:
        conditions.append("(" + " AND ".join(f"{quote_identifier(k)}=?" for k in pk) + ")")
        params.extend(json.loads(token))
    rows = conn.cursor().execute(
        f"SELECT {select} FROM {qtable} WHERE " + " OR ".join(conditions), tuple(params)
    ).fetchall()
    records = []
    for row in rows:
        values = {name: json_value(value) for name, value in zip(names, row)}
        fields = [
            {"name": name, "value": values[name]}
            for name in names
            if values[name] is not None and str(values[name]).strip() != ""
        ]
        # Primary keys first, because they identify the new record.
        fields.sort(key=lambda item: pk.index(item["name"]) if item["name"] in pk else len(pk))
        key_value = {name: values[name] for name in pk}
        records.append({
            "key": key_value,
            "keyDisplay": ", ".join(f"{name}={activity_text(key_value[name])}" for name in pk),
            "fields": fields[:WATCH_FIELD_LIMIT],
            "fieldCount": len(fields),
            "columnCount": len(names),
        })
    records.sort(key=lambda item: str(item["keyDisplay"]))
    return records


def watch_state(watch_id_value: str) -> dict[str, Any] | None:
    with _lock:
        watch = _watches.get(watch_id_value)
        if not watch:
            return None
        return {
            "baseline": {
                "count": watch["count"],
                "time": watch["time"],
                "primaryKey": list(watch["pk"]),
            },
        }


def store_watch(database, schema, table, tokens, pk, cols) -> dict[str, Any]:
    """Remember the given key set as the baseline and describe it."""
    entry = {
        "tokens": tokens,
        "count": len(tokens),
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "pk": pk,
    }
    with _lock:
        _watches[watch_id(database, schema, table)] = entry
    return {
        "watching": True,
        "database": database,
        "schema": schema,
        "table": table,
        "baseline": {
            "count": entry["count"],
            "time": entry["time"],
            "primaryKey": pk,
            "columnCount": len(cols),
        },
        "newCount": 0,
        "removedCount": 0,
        "records": [],
        "currentCount": len(tokens),
    }


def start_watch(conn, database, schema, table) -> dict[str, Any]:
    tokens, pk, cols = read_key_set(conn, database, schema, table)
    return store_watch(database, schema, table, tokens, pk, cols)


# ---------------------------------------------------------------------------
# Row-level change tracking for the table that is open
#
# Editing a record (a Holoo price fix) does not add a row, so the row-count
# watcher cannot see it.  For the table the user is looking at we keep the
# SQL-side checksum of every row; a poll compares the checksums and, only when
# one differs, reads that single row and reports the changed fields with their
# old and new value.  One cheap scan per poll, nothing written to SQL Server.
# ---------------------------------------------------------------------------
_tracks: dict[str, dict[str, Any]] = {}
TRACK_ROW_LIMIT = 50_000
TRACK_CHANGE_LIMIT = 50
TRACK_COLUMN_LIMIT = 200
TRACK_KEEP = 8
SKIP_TYPES = {
    "text", "ntext", "image", "xml", "timestamp", "rowversion",
    "geography", "geometry", "hierarchyid", "sql_variant",
}


def track_id(database: str, schema: str, table: str) -> str:
    return f"{database}.{schema}.{table}"


def trackable_columns(cols: list[dict[str, Any]]) -> list[dict[str, Any]]:
    usable = [c for c in cols if str(c.get("type", "")).lower() not in SKIP_TYPES]
    return usable[:TRACK_COLUMN_LIMIT]


def row_signatures(conn, schema: str, table: str, cols: list[dict[str, Any]], pk_name: str):
    """Checksum of every row, keyed by its primary key (one table scan)."""
    expression = ", ".join(quote_identifier(c["name"]) for c in cols)
    qtable = f"{quote_identifier(schema)}.{quote_identifier(table)}"
    rows = conn.cursor().execute(
        f"SELECT {quote_identifier(pk_name)}, BINARY_CHECKSUM({expression}) FROM {qtable}"
    ).fetchall()
    return {key_token([json_value(row[0])]): int(row[1] or 0) for row in rows}


def fetch_row_values(conn, schema: str, table: str, cols: list[dict[str, Any]],
                     pk_name: str, tokens: list[str]) -> dict[str, dict[str, Any]]:
    """Read the non-empty values of the rows that changed."""
    if not tokens:
        return {}
    names = [c["name"] for c in cols]
    qtable = f"{quote_identifier(schema)}.{quote_identifier(table)}"
    select = ", ".join(quote_identifier(name) for name in names)
    conditions = " OR ".join(
        f"{quote_identifier(pk_name)}=?" for _ in tokens
    )
    params = [json.loads(token)[0] for token in tokens]
    rows = conn.cursor().execute(
        f"SELECT {select} FROM {qtable} WHERE {conditions}", tuple(params)
    ).fetchall()
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        values = {name: json_value(value) for name, value in zip(names, row)}
        result[key_token([values[pk_name]])] = values
    return result


def trimmed_values(values: dict[str, Any], cols: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep only the fields that actually hold something."""
    return {
        column["name"]: values[column["name"]]
        for column in cols
        if values.get(column["name"]) is not None and str(values[column["name"]]).strip() != ""
    }


def track_snapshot(conn, database: str, schema: str, table: str) -> dict[str, Any]:
    cols = get_table_metadata(conn, database, schema, table)
    pk = [column for column in cols if column["primaryKey"]]
    if len(pk) != 1:
        raise ValueError("این جدول کلید اصلی تک‌ستونی ندارد؛ پایش تغییر رکورد ممکن نیست.")
    pk_name = pk[0]["name"]
    usable = trackable_columns(cols)
    if not usable:
        raise ValueError("ستون قابل‌مقایسه‌ای برای پایش این جدول پیدا نشد.")
    qtable = f"{quote_identifier(schema)}.{quote_identifier(table)}"
    total = conn.cursor().execute(f"SELECT COUNT_BIG(*) FROM {qtable}").fetchone()[0]
    if int(total) > TRACK_ROW_LIMIT:
        raise ValueError(
            f"این جدول {int(total):,} رکورد دارد؛ پایش تغییر برای بیش از "
            f"{TRACK_ROW_LIMIT:,} رکورد مناسب نیست."
        )
    signatures = row_signatures(conn, schema, table, usable, pk_name)
    values = fetch_row_values(conn, schema, table, usable, pk_name, list(signatures))
    entry = {
        "database": database, "schema": schema, "table": table,
        "pk": pk_name, "columns": usable,
        "signatures": signatures,
        "values": {token: trimmed_values(row, usable) for token, row in values.items()},
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "count": len(signatures),
    }
    identifier = track_id(database, schema, table)
    with _lock:
        _tracks[identifier] = entry
        # keep memory bounded: only the most recently used tables stay tracked
        while len(_tracks) > TRACK_KEEP:
            candidates = [key for key in _tracks if key != identifier]
            if not candidates:
                break
            _tracks.pop(min(candidates, key=lambda key: _tracks[key]["time"]), None)
    return {
        "tracking": True, "database": database, "schema": schema, "table": table,
        "rowCount": entry["count"], "time": entry["time"],
        "primaryKey": pk_name, "columnCount": len(usable),
        "added": 0, "changed": 0, "removed": 0, "changes": [],
    }


def track_changes(conn, database: str, schema: str, table: str) -> dict[str, Any]:
    with _lock:
        track = _tracks.get(track_id(database, schema, table))
    if not track:
        return {"tracking": False}
    usable = track["columns"]
    pk_name = track["pk"]
    signatures = row_signatures(conn, schema, table, usable, pk_name)
    old = track["signatures"]
    added = [token for token in signatures if token not in old]
    removed = [token for token in old if token not in signatures]
    changed = [token for token in signatures if token in old and signatures[token] != old[token]]

    changes: list[dict[str, Any]] = []
    touched = (added + changed)[:TRACK_CHANGE_LIMIT]
    current = fetch_row_values(conn, schema, table, usable, pk_name, touched)
    key_display = lambda token: f"{pk_name}={activity_text(json.loads(token)[0])}"  # noqa: E731

    for token in added[:TRACK_CHANGE_LIMIT]:
        values = current.get(token, {})
        trimmed = trimmed_values(values, usable)
        key_value = {pk_name: json_value(json.loads(token)[0])}
        summary = ", ".join(f"{name}={activity_text(value)}" for name, value in list(trimmed.items())[:3])
        record_new_record(database, schema, table, {
            "key": key_value, "keyDisplay": key_display(token),
            "fields": [{"name": name, "value": value} for name, value in trimmed.items()],
        })
        changes.append({
            "type": "insert", "field": "(رکورد جدید)", "keyDisplay": key_display(token),
            "old": None, "new": summary,
        })
        track["values"][token] = trimmed

    for token in changed[:TRACK_CHANGE_LIMIT]:
        values = trimmed_values(current.get(token, {}), usable)
        previous = track["values"].get(token, {})
        key_value = {pk_name: json_value(json.loads(token)[0])}
        display = key_display(token)
        for name, value in values.items():
            before = previous.get(name)
            if before == value:
                continue
            record_activity({
                "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                "database": database, "schema": schema, "table": table,
                "field": name, "key": str(key_value), "keyDisplay": display,
                "keyValue": key_value, "old": before, "new": value,
                "description": "تغییر شناسایی‌شده در نرم‌افزار هلو/SSMS",
            })
            changes.append({
                "type": "update", "field": name, "keyDisplay": display,
                "old": before, "new": value,
            })
        for name in previous:
            if name in values:
                continue
            record_activity({
                "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                "database": database, "schema": schema, "table": table,
                "field": name, "key": str(key_value), "keyDisplay": display,
                "keyValue": key_value, "old": previous[name], "new": None,
                "description": "این فیلد خالی شد (شناسایی خودکار)",
            })
            changes.append({
                "type": "update", "field": name, "keyDisplay": display,
                "old": previous[name], "new": None,
            })
        track["values"][token] = values

    for token in removed[:TRACK_CHANGE_LIMIT]:
        key_value = {pk_name: json_value(json.loads(token)[0])}
        record_activity({
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "database": database, "schema": schema, "table": table,
            "field": "(حذف رکورد)", "key": str(key_value), "keyDisplay": key_display(token),
            "keyValue": key_value, "old": key_display(token), "new": None,
            "description": "این رکورد حذف شد (شناسایی خودکار)",
        })
        changes.append({
            "type": "delete", "field": "(حذف رکورد)", "keyDisplay": key_display(token),
            "old": key_display(token), "new": None,
        })
        track["values"].pop(token, None)

    with _lock:
        track["signatures"] = signatures
        track["time"] = datetime.now().astimezone().isoformat(timespec="seconds")
        track["count"] = len(signatures)

    return {
        "tracking": True, "database": database, "schema": schema, "table": table,
        "rowCount": len(signatures),
        "added": len(added), "changed": len(changed), "removed": len(removed),
        "changes": changes,
    }


def read_table_counts(conn) -> list[dict[str, Any]]:
    rows = conn.cursor().execute("""SELECT s.name, t.name, SUM(p.rows) AS row_count
             FROM sys.tables t JOIN sys.schemas s ON t.schema_id=s.schema_id
             LEFT JOIN sys.partitions p ON p.object_id=t.object_id AND p.index_id IN (0,1)
             GROUP BY s.name,t.name ORDER BY s.name,t.name""").fetchall()
    return [{"schema": r[0], "name": r[1], "rowCount": int(r[2] or 0)} for r in rows]


def read_table_columns(conn) -> dict[str, list[dict[str, Any]]]:
    """Primary key and column metadata of every table in one query."""
    rows = conn.cursor().execute("""SELECT s.name, t.name, c.name, ty.name, c.max_length,
                                          c.is_nullable, c.is_identity, c.is_computed,
                                          CASE WHEN pkc.column_id IS NULL THEN 0 ELSE 1 END
             FROM sys.tables t
             JOIN sys.schemas s ON t.schema_id = s.schema_id
             JOIN sys.columns c ON c.object_id = t.object_id
             JOIN sys.types ty ON c.user_type_id = ty.user_type_id
             LEFT JOIN (SELECT ic.object_id, ic.column_id FROM sys.indexes i
                        JOIN sys.index_columns ic
                          ON i.object_id = ic.object_id AND i.index_id = ic.index_id
                        WHERE i.is_primary_key = 1) pkc
                    ON pkc.object_id = c.object_id AND pkc.column_id = c.column_id
             ORDER BY s.name, t.name, c.column_id""").fetchall()
    tables: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        tables.setdefault(f"{row[0]}.{row[1]}", []).append({
            "name": row[2], "type": row[3], "maxLength": row[4], "nullable": bool(row[5]),
            "identity": bool(row[6]), "computed": bool(row[7]), "primaryKey": bool(row[8]),
        })
    return tables


def top_key(conn, schema: str, table: str, column_name: str):
    row = conn.cursor().execute(
        f"SELECT MAX({quote_identifier(column_name)}) "
        f"FROM {quote_identifier(schema)}.{quote_identifier(table)}"
    ).fetchone()
    return row[0] if row else None


def rows_above_mark(conn, schema: str, table: str, cols: list[dict[str, Any]],
                    column: dict[str, Any], mark: Any):
    """Return the rows whose single primary key is greater than the mark."""
    names = [c["name"] for c in cols]
    key_name = column["name"]
    qtable = f"{quote_identifier(schema)}.{quote_identifier(table)}"
    select = ", ".join(quote_identifier(name) for name in names)
    rows = conn.cursor().execute(
        f"SELECT {select} FROM {qtable} WHERE {quote_identifier(key_name)} > ? "
        f"ORDER BY {quote_identifier(key_name)} ASC",
        (mark,),
    ).fetchall()
    records = []
    for row in rows[:WATCH_RECORD_LIMIT]:
        values = {name: json_value(value) for name, value in zip(names, row)}
        fields = [
            {"name": name, "value": values[name]}
            for name in names
            if values[name] is not None and str(values[name]).strip() != ""
        ]
        fields.sort(key=lambda item: 0 if item["name"] == key_name else 1)
        key_value = {key_name: values[key_name]}
        records.append({
            "key": key_value,
            "keyDisplay": f"{key_name}={activity_text(values[key_name])}",
            "fields": fields[:WATCH_FIELD_LIMIT],
            "fieldCount": len(fields),
            "columnCount": len(names),
        })
    return records


def detect_new_records(conn, database: str) -> dict[str, Any]:
    """Find records added by other programs, without any prior setup.

    Row counts (sys.partitions) tell *which* tables grew; a persisted
    high-water mark of the primary key then names the exact new rows.  Because
    the marks survive restarts, a record added while the program was closed is
    still found on the next start.
    """
    load_marks()
    counts = read_table_counts(conn)
    previous = _table_counts.get(database)
    _table_counts[database] = {f"{item['schema']}.{item['name']}": item["rowCount"] for item in counts}
    first_poll = previous is None
    had_marks = any(key.startswith(f"{database}.") for key in _row_marks)
    columns_map = read_table_columns(conn)

    changed_tables: list[dict[str, Any]] = []
    detected_total = 0
    marks_changed = False

    for item in counts:
        table_key = f"{item['schema']}.{item['name']}"
        token = f"{database}.{table_key}"
        cols = columns_map.get(table_key) or []
        pk = [column for column in cols if column["primaryKey"]]
        before = None if previous is None else previous.get(table_key)
        grew = before is not None and item["rowCount"] > before
        delta = (item["rowCount"] - before) if grew else 0
        usable = len(pk) == 1 and str(pk[0].get("type", "")).lower() in COMPARABLE_TYPES

        if not usable:
            if grew:
                changed_tables.append({
                    "schema": item["schema"], "table": item["name"],
                    "rowCount": item["rowCount"], "delta": delta, "detected": 0, "records": [],
                    "note": "کلید اصلی تک‌ستونی قابل‌مقایسه ندارد؛ فقط تغییر تعداد شناسایی شد.",
                })
            continue

        column = pk[0]
        mark = (_row_marks.get(token) or {}).get("mark")
        if mark is None:
            try:
                top = top_key(conn, item["schema"], item["name"], column["name"])
                if top is not None:
                    _row_marks[token] = {
                        "mark": json_value(top), "primaryKey": column["name"],
                        "schema": item["schema"], "table": item["name"],
                        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                    }
                    marks_changed = True
                    if grew:
                        changed_tables.append({
                            "schema": item["schema"], "table": item["name"],
                            "rowCount": item["rowCount"], "delta": delta, "detected": 0,
                            "records": [], "note": "وضعیت پایه برای این جدول ثبت شد؛ رکوردهای بعدی شناسایی می‌شوند.",
                        })
            except Exception:
                pass
            continue

        if not (first_poll or grew):
            continue
        try:
            records = rows_above_mark(conn, item["schema"], item["name"], cols, column, mark)
            if records:
                for record in records:
                    record_new_record(database, item["schema"], item["name"], record)
                detected_total += len(records)
                _row_marks[token] = {
                    "mark": records[-1]["key"][column["name"]], "primaryKey": column["name"],
                    "schema": item["schema"], "table": item["name"],
                    "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
                marks_changed = True
            if records or grew:
                changed_tables.append({
                    "schema": item["schema"], "table": item["name"],
                    "rowCount": item["rowCount"], "delta": delta,
                    "detected": len(records), "records": records,
                })
        except Exception as exc:  # one broken table must never stop the poll
            changed_tables.append({
                "schema": item["schema"], "table": item["name"], "rowCount": item["rowCount"],
                "delta": delta, "detected": 0, "records": [], "note": str(exc),
            })

    if marks_changed:
        save_marks()
    baseline_created = first_poll and not had_marks
    payload: dict[str, Any] = {
        "baselineCreated": baseline_created,
        "tables": changed_tables,
        "newCount": detected_total,
        "changedTableCount": len(changed_tables),
        "watchedTables": sum(1 for key in _row_marks if key.startswith(f"{database}.")),
    }
    if baseline_created:
        payload["message"] = "وضعیت پایهٔ دیتابیس ثبت شد؛ از این پس رکوردهای تازه خودکار شناسایی می‌شوند."
    return payload


# ---------------------------------------------------------------------------
# Full database scan  (the "scan every table" button)
#
# Reading every row of every table is impossible on a Holoo-sized database, so
# the scan reads one aggregate per table (COUNT + CHECKSUM_AGG over the row and
# over every column).  That single scan tells us, per table:
#
#   * did the number of rows change?
#   * which columns changed at all?
#
# Only for tables whose fingerprint changed do we go further: new rows are
# named with the persisted high-water mark of the primary key (cheap index
# seek, works for 150 000-record tables) and, when the table is small enough,
# the row-level tracker compares every row checksum to report
# ``field: old -> new``.  Nothing is ever written to SQL Server.
# ---------------------------------------------------------------------------
SCAN_COLUMN_LIMIT = 60
SCAN_TABLE_LIMIT = 5000
SCAN_KEEP_SNAPSHOTS = 8

_scan_signatures: dict[str, dict[str, Any]] = {}
_scan_loaded = False
_scan_thread: Thread | None = None
_scan_state: dict[str, Any] = {
    "status": "idle", "database": "", "startedAt": "", "finishedAt": "",
    "total": 0, "done": 0, "current": "", "changedTables": [],
    "newRecords": 0, "fieldChanges": 0, "baselineTables": 0,
    "errors": [], "message": "", "hasResult": False,
}


def scan_path() -> Path:
    override = os.environ.get("SQLMON_SCAN_PATH")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".holoo-sql-monitor-scan.json"


def load_scan_signatures() -> None:
    global _scan_loaded
    if _scan_loaded:
        return
    _scan_loaded = True
    try:
        with open(scan_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    if isinstance(data, dict):
        with _lock:
            _scan_signatures.update({
                str(key): value for key, value in data.items() if isinstance(value, dict)
            })


def save_scan_signatures() -> None:
    path = scan_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(_scan_signatures, handle, ensure_ascii=False, default=str)
    except OSError:
        pass


def scan_token(database: str, schema: str, table: str) -> str:
    return f"{database}|{schema}|{table}"


def scan_columns(cols: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Columns that BINARY_CHECKSUM accepts (text/image/xml are not usable)."""
    return [c for c in cols if str(c.get("type", "")).lower() not in SKIP_TYPES][:SCAN_COLUMN_LIMIT]


def fingerprint_sql(schema: str, table: str, cols: list[dict[str, Any]]) -> str:
    """One statement = one table scan, however many columns there are."""
    qtable = f"{quote_identifier(schema)}.{quote_identifier(table)}"
    inner = ", ".join(quote_identifier(c["name"]) for c in cols)
    parts = ["COUNT_BIG(*)"]
    if inner:
        parts.append(f"CHECKSUM_AGG(BINARY_CHECKSUM({inner}))")
        parts.extend(
            f"CHECKSUM_AGG(BINARY_CHECKSUM({quote_identifier(c['name'])}))" for c in cols
        )
    return f"SELECT {', '.join(parts)} FROM {qtable}"


def read_fingerprint(conn, schema: str, table: str, cols: list[dict[str, Any]]) -> dict[str, Any]:
    row = conn.cursor().execute(fingerprint_sql(schema, table, cols)).fetchone()
    if not row:
        return {"count": 0, "rowChecksum": None, "columns": {}}
    count = int(row[0] or 0)
    index = 1
    row_checksum = None
    if cols:
        row_checksum = None if row[1] is None else int(row[1])
        index = 2
    columns: dict[str, Any] = {}
    for column in cols:
        value = row[index]
        index += 1
        columns[column["name"]] = None if value is None else int(value)
    return {"count": count, "rowChecksum": row_checksum, "columns": columns}


def signature_delta(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, Any]:
    """Compare two table fingerprints.  Pure helper, covered by unit tests."""
    if not previous:
        return {"baseline": True, "changed": False, "delta": 0,
                "changedColumns": [], "rowsChanged": False, "beforeCount": None}
    before_count = int(previous.get("count") or 0)
    now_count = int(current.get("count") or 0)
    before_columns = previous.get("columns") or {}
    changed_columns = [
        name for name, value in (current.get("columns") or {}).items()
        if name in before_columns and before_columns[name] != value
    ]
    rows_changed = previous.get("rowChecksum") != current.get("rowChecksum")
    delta = now_count - before_count
    return {
        "baseline": False,
        "changed": delta != 0 or bool(changed_columns) or rows_changed,
        "delta": delta,
        "changedColumns": changed_columns,
        "rowsChanged": rows_changed,
        "beforeCount": before_count,
    }


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def scan_note(text: str) -> None:
    with _lock:
        errors = _scan_state.setdefault("errors", [])
        if len(errors) < 40 and text not in errors:
            errors.append(text)


def record_scan_placeholder(database: str, schema: str, table: str,
                            field: str, old: Any, new: Any, description: str) -> None:
    record_activity({
        "time": now_iso(),
        "database": database, "schema": schema, "table": table,
        "field": field, "key": "پویش کامل جدول‌ها", "keyDisplay": "پویش کامل جدول‌ها",
        "keyValue": {"__scan__": field},
        "old": old, "new": new,
        "description": description,
    })


def scan_table(conn, database: str, schema: str, table: str,
               cols: list[dict[str, Any]], row_count: int) -> dict[str, Any] | None:
    """Fingerprint one table and report what changed since the previous scan."""
    token = scan_token(database, schema, table)
    safe = scan_columns(cols)
    try:
        current = read_fingerprint(conn, schema, table, safe)
    except Exception as exc:  # a broken table must never stop the scan
        scan_note(f"{schema}.{table}: {exc}")
        current = {"count": int(row_count or 0), "rowChecksum": None, "columns": {}}
    current["at"] = now_iso()

    with _lock:
        previous = _scan_signatures.get(token)
    delta = signature_delta(previous, current)
    if delta["baseline"]:
        with _lock:
            _scan_state["baselineTables"] = int(_scan_state.get("baselineTables") or 0) + 1
    pk = [column for column in cols if column.get("primaryKey")]
    single_pk = pk[0] if len(pk) == 1 and str(pk[0].get("type", "")).lower() in COMPARABLE_TYPES else None
    mark = (previous or {}).get("mark")

    inserted = 0
    # New rows are named by the persisted high-water mark.  Checking the mark
    # does not depend on the row count and costs a single index seek, so it is
    # done for every scan even when the fingerprint looks unchanged.
    if single_pk is not None:
        try:
            if mark is None:
                top = top_key(conn, schema, table, single_pk["name"])
                if top is not None:
                    current["mark"] = json_value(top)
            else:
                records = rows_above_mark(conn, schema, table, cols, single_pk, mark)
                for record in records:
                    found = record_new_record(
                        database, schema, table, record,
                        description="پویش کامل: رکورد تازه‌ای که بیرون از این برنامه اضافه شد",
                    )
                    if found:
                        inserted += 1
                if records:
                    current["mark"] = json_value(records[-1]["key"][single_pk["name"]])
        except Exception as exc:
            scan_note(f"{schema}.{table}: {exc}")

    precise = 0
    if delta["changed"]:
        identifier = track_id(database, schema, table)
        with _lock:
            known = identifier in _tracks
        if single_pk is not None and int(current["count"]) <= TRACK_ROW_LIMIT:
            try:
                if known:
                    diff = track_changes(conn, database, schema, table)
                    precise = len(diff.get("changes", []))
                else:
                    track_snapshot(conn, database, schema, table)
            except Exception as exc:
                scan_note(f"{schema}.{table}: {exc}")
        if not (inserted or precise):
            placeholders: list[tuple[str, Any, Any, str]] = []
            for name in delta["changedColumns"]:
                placeholders.append((
                    name, "(نامشخص)", "(تغییر کرد)",
                    "پویش کامل: مقدار این ستون در جدول تغییر کرد (شناسایی از روی اثر انگشت جدول)",
                ))
            if delta["delta"]:
                placeholders.append((
                    "(تعداد رکورد)", str(delta["beforeCount"]), str(current["count"]),
                    "پویش کامل: تعداد رکوردهای این جدول تغییر کرد",
                ))
            if not placeholders and delta["rowsChanged"]:
                placeholders.append((
                    "(تغییر ردیف‌ها)", "(نامشخص)", "(تغییر کرد)",
                    "پویش کامل: برخی ردیف‌های این جدول تغییر کرده‌اند",
                ))
            for field, old, new, description in placeholders:
                record_scan_placeholder(database, schema, table, field, old, new, description)

    summary: dict[str, Any] | None = None
    if delta["changed"] or inserted:
        summary = {
            "schema": schema,
            "table": table,
            "rowCount": int(current["count"]),
            "beforeCount": delta["beforeCount"],
            "delta": delta["delta"],
            "changedColumns": delta["changedColumns"][:20],
            "newRecords": inserted,
            "fieldChanges": precise,
            "precise": bool(inserted or precise),
            "primaryKey": single_pk["name"] if single_pk else "",
        }
        if not summary["precise"]:
            summary["note"] = "تغییر شناسایی شد؛ جزئیات ردیف برای این جدول در دسترس نیست (کلید اصلی تک‌ستونی ندارد یا جدول بزرگ‌تر از حد پایش است)."

    current["pk"] = single_pk["name"] if single_pk else ""
    if previous and previous.get("mark") is not None and "mark" not in current:
        current["mark"] = previous["mark"]
    with _lock:
        _scan_signatures[token] = current
    return summary


def scan_status_payload() -> dict[str, Any]:
    with _lock:
        payload = dict(_scan_state)
        payload["changedTables"] = [dict(item) for item in _scan_state.get("changedTables", [])]
        payload["errors"] = list(_scan_state.get("errors", []))
    total = int(payload.get("total") or 0)
    done = int(payload.get("done") or 0)
    payload["progress"] = round(done / total * 100) if total else (100 if payload.get("status") == "done" else 0)
    return payload


def run_scan(database: str) -> dict[str, Any]:
    """Walk every table of one database and report what changed. Blocking."""
    load_scan_signatures()
    with _lock:
        _scan_state.update({
            "status": "running", "database": database, "startedAt": now_iso(),
            "finishedAt": "", "total": 0, "done": 0, "current": "",
            "changedTables": [], "newRecords": 0, "fieldChanges": 0,
            "baselineTables": 0, "errors": [], "hasResult": False,
            "message": "در حال خواندن فهرست جدول‌ها…",
        })
    started = datetime.now()
    conn = None
    try:
        conn = get_connection(database)
        counts = read_table_counts(conn)
        columns_map = read_table_columns(conn)
        targets = counts[:SCAN_TABLE_LIMIT]
        with _lock:
            _scan_state["total"] = len(targets)
        for index, item in enumerate(targets, start=1):
            key = f"{item['schema']}.{item['name']}"
            with _lock:
                _scan_state["current"] = key
            try:
                summary = scan_table(conn, database, item["schema"], item["name"],
                                      columns_map.get(key) or [], item["rowCount"])
            except Exception as exc:
                scan_note(f"{key}: {exc}")
                summary = None
            with _lock:
                _scan_state["done"] = index
                if summary:
                    _scan_state["changedTables"].append(summary)
                    _scan_state["newRecords"] += summary["newRecords"]
                    _scan_state["fieldChanges"] += summary["fieldChanges"]
        save_scan_signatures()
        elapsed = max(0, int((datetime.now() - started).total_seconds()))
        with _lock:
            changed_count = len(_scan_state["changedTables"])
            new_records = _scan_state["newRecords"]
            _scan_state.update({
                "status": "done", "current": "", "finishedAt": now_iso(),
                "hasResult": True, "elapsed": elapsed,
            })
            baseline_tables = int(_scan_state.get("baselineTables") or 0)
            if changed_count:
                _scan_state["message"] = (
                    f"پویش کامل تمام شد: {changed_count} جدول تغییر کرده"
                    + (f" · {new_records} رکورد تازه" if new_records else "")
                )
            elif baseline_tables:
                _scan_state["message"] = (
                    f"وضعیت پایهٔ {baseline_tables} جدول ثبت شد؛ از این پس پویش، هر تغییر و "
                    "رکورد تازه‌ای را نسبت به همین لحظه نشان می‌دهد."
                )
            else:
                _scan_state["message"] = "پویش کامل تمام شد: هیچ تغییری نسبت به پویش قبلی پیدا نشد."
    except Exception as exc:
        with _lock:
            _scan_state.update({
                "status": "error", "current": "", "finishedAt": now_iso(),
                "message": str(exc), "hasResult": True,
            })
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return scan_status_payload()


def start_scan(database: str) -> dict[str, Any]:
    """Kick off a background scan; the page then polls /api/scan/status."""
    global _scan_thread
    with _lock:
        running = _scan_state.get("status") == "running"
    if running:
        return scan_status_payload()
    _scan_thread = Thread(target=run_scan, args=(database,), daemon=True, name="holoo-scan")
    _scan_thread.start()
    with _lock:
        _scan_state["status"] = "running"
        _scan_state["database"] = database
    return scan_status_payload()


@app.after_request
def prevent_stale_assets(response):
    """A local tool is updated often; never let the browser keep old JS/HTML."""
    if request.path == "/" or request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


@app.get("/")
def home():
    return render_template("index.html", static_version=_STATIC_VERSION,
                           app_version=APP_VERSION)


@app.get("/api/version")
def version():
    """Lets the page detect a stale index.html next to a newer app.js."""
    return jsonify(version=APP_VERSION, staticVersion=_STATIC_VERSION)


@app.post("/api/connect")
def connect():
    global _connection
    data = request.get_json(silent=True) or {}
    config = connection_config_from(data)
    if not config["server"]:
        return jsonify(error="نام سرور را وارد کنید."), 400
    if config["instance"] and config["port"]:
        return jsonify(error="پورت و Instance را هم‌زمان وارد نکنید."), 400
    if config["auth"] == "sql":
        if not config.get("username") or not config.get("password"):
            return jsonify(error="نام کاربری و رمز SQL را وارد کنید."), 400
    with _lock:
        _connection = config
    try:
        with get_connection("master") as conn:
            row = conn.cursor().execute("SELECT CAST(SERVERPROPERTY('ServerName') AS nvarchar(128)), CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(30))").fetchone()
            dbs = conn.cursor().execute("SELECT name FROM sys.databases WHERE state_desc='ONLINE' ORDER BY name").fetchall()
        remembered = False
        if data.get("remember", True):
            saved = {key: config.get(key) for key in ("server", "instance", "port", "auth", "driver")}
            saved["legacy2008"] = bool(data.get("legacy2008", False))
            saved["username"] = config.get("username", "")
            saved["password"] = config.get("password", "") if data.get("savePassword", True) else ""
            remembered = write_saved_config(saved)
        else:
            clear_saved_config()
        return jsonify(connected=True, serverName=row[0], version=row[1],
                       databases=[r[0] for r in dbs], remembered=remembered,
                       lastDatabase=read_saved_config().get("lastDatabase", ""))
    except Exception as exc:
        with _lock:
            _connection = None
        return jsonify(connected=False, error=f"اتصال برقرار نشد: {exc}"), 503


def probe_connection() -> dict[str, Any]:
    """Open the remembered connection and describe the server for the UI."""
    try:
        with get_connection("master") as conn:
            row = conn.cursor().execute(
                "SELECT CAST(SERVERPROPERTY('ServerName') AS nvarchar(128)), "
                "CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(30))"
            ).fetchone()
            dbs = [r[0] for r in conn.cursor().execute(
                "SELECT name FROM sys.databases WHERE state_desc='ONLINE' ORDER BY name"
            ).fetchall()]
        return {"connected": True, "serverName": row[0], "version": row[1], "databases": dbs}
    except Exception as exc:
        return {"connected": False, "error": f"اتصال ذخیره‌شده برقرار نشد: {exc}"}


def session_payload() -> dict[str, Any]:
    saved = read_saved_config()
    active = public_connection_config()
    payload: dict[str, Any] = {
        "connected": active is not None,
        "config": active or saved_public_config(),
        "remembered": bool(saved.get("server")),
        "lastDatabase": saved.get("lastDatabase", ""),
        "passwordSaved": bool(saved.get("password")),
    }
    if active is None:
        return payload
    payload.update(probe_connection())
    return payload


@app.get("/api/session")
def session_info():
    """Describe the current connection so a page refresh needs no re-entry."""
    return jsonify(session_payload())


@app.post("/api/session/reconnect")
def reconnect():
    """Re-open the saved connection server-side, without the password crossing the wire."""
    global _connection
    with _lock:
        config = dict(_connection) if _connection else None
    if not config:
        saved = read_saved_config()
        if not saved.get("server"):
            return jsonify(connected=False,
                           error="اطلاعات ذخیره‌شدهٔ اتصال پیدا نشد؛ یک بار مشخصات را وارد کنید."), 404
        config = connection_config_from(saved)
        if config["auth"] == "sql" and not config.get("password"):
            return jsonify(connected=False,
                           error="رمز ذخیره نشده است؛ رمز عبور را وارد و «تست اتصال» را بزنید."), 400
        with _lock:
            _connection = config
    payload = session_payload()
    payload["config"] = public_connection_config()
    status = 200 if payload.get("connected") else 503
    return jsonify(payload), status


@app.post("/api/session/database")
def remember_database():
    """Remember the database the user opened last."""
    data = request.get_json(silent=True) or {}
    try:
        database = ensure_db_name(str(data.get("database", "")))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    saved = write_saved_config({"lastDatabase": database})
    return jsonify(saved=saved, database=database)


@app.post("/api/disconnect")
def disconnect():
    """Forget the in-memory connection and, optionally, the saved settings."""
    global _connection
    data = request.get_json(silent=True) or {}
    with _lock:
        _connection = None
    forgotten = clear_saved_config() if data.get("forget", True) else False
    return jsonify(disconnected=True, forgotten=forgotten)


@app.get("/api/databases")
def databases():
    try:
        with get_connection("master") as conn:
            rows = conn.cursor().execute("SELECT name FROM sys.databases WHERE state_desc='ONLINE' ORDER BY name").fetchall()
        return jsonify(databases=[r[0] for r in rows])
    except Exception as exc:
        return jsonify(error=str(exc)), 503


@app.get("/api/tables")
def tables():
    database = ensure_db_name(request.args.get("database", ""))
    try:
        with get_connection(database) as conn:
            rows = conn.cursor().execute("""SELECT s.name, t.name, SUM(p.rows) AS row_count
                     FROM sys.tables t JOIN sys.schemas s ON t.schema_id=s.schema_id
                     LEFT JOIN sys.partitions p ON p.object_id=t.object_id AND p.index_id IN (0,1)
                     GROUP BY s.name,t.name ORDER BY s.name,t.name""").fetchall()
        return jsonify(tables=[{"schema": r[0], "name": r[1], "rowCount": int(r[2] or 0)} for r in rows])
    except Exception as exc:
        return jsonify(error=str(exc)), 503


@app.get("/api/columns")
def columns():
    database = ensure_db_name(request.args.get("database", ""))
    schema, table = request.args.get("schema", "dbo"), request.args.get("table", "")
    try:
        with get_connection(database) as conn:
            data = get_table_metadata(conn, database, schema, table)
        return jsonify(columns=data)
    except Exception as exc:
        return jsonify(error=str(exc)), 400


@app.get("/api/rows")
def rows():
    database = ensure_db_name(request.args.get("database", ""))
    schema, table = request.args.get("schema", "dbo"), request.args.get("table", "")
    changed_only = request.args.get("changedOnly", "").lower() in {"1", "true", "yes"}
    try:
        page = max(1, int(request.args.get("page", 1)))
        page_size = min(200, max(1, int(request.args.get("pageSize", 50))))
        with get_connection(database) as conn:
            cols = get_table_metadata(conn, database, schema, table)
            names = [c["name"] for c in cols]
            pk = [c["name"] for c in cols if c["primaryKey"]]
            if not names:
                return jsonify(rows=[], columns=[], primaryKey=pk, total=0, page=page,
                               pageSize=page_size, changedOnly=changed_only, changedColumns=[])

            qtable = f"{quote_identifier(schema)}.{quote_identifier(table)}"
            changed_columns: list[str] = []
            record_keys: list[dict[str, Any]] = []
            if changed_only:
                # The activity store contains only the latest value for each cell.
                # Use its structured PK to return just the records that have changes.
                activity = activity_items(database, schema, table)
                changed_columns = list(dict.fromkeys(str(item.get("field", "")) for item in activity))
                col_names = set(names)
                changed_columns = [name for name in changed_columns if name in col_names]
                seen_keys = set()
                for item in activity:
                    key_value = _activity_key_value(item)
                    if not key_value or set(key_value) != set(pk):
                        continue
                    token = json.dumps(key_value, sort_keys=True, ensure_ascii=False, default=str)
                    if token in seen_keys:
                        continue
                    seen_keys.add(token)
                    record_keys.append({k: key_value[k] for k in pk})

                if not changed_columns or not record_keys:
                    return jsonify(rows=[], columns=[], primaryKey=pk, total=0, page=page,
                                   pageSize=page_size, changedOnly=True,
                                   changedColumns=changed_columns)

                # Keep PKs visible for context and for safe editing; hide every
                # other column which has not changed in the display history.
                cols = [c for c in cols if c["primaryKey"] or c["name"] in changed_columns]
                names = [c["name"] for c in cols]
                conditions = []
                params: list[Any] = []
                for key_value in record_keys:
                    conditions.append(
                        "(" + " AND ".join(f"{quote_identifier(k)}=?" for k in pk) + ")"
                    )
                    params.extend(key_value[k] for k in pk)
                where = " WHERE " + " OR ".join(conditions)
                total = conn.cursor().execute(
                    f"SELECT COUNT_BIG(*) FROM {qtable}{where}", tuple(params)
                ).fetchone()[0]
                order = ", ".join(quote_identifier(x) for x in pk)
                select = ", ".join(quote_identifier(x) for x in names)
                result = conn.cursor().execute(
                    f"SELECT {select} FROM {qtable}{where} ORDER BY {order} "
                    "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY",
                    tuple(params) + ((page - 1) * page_size, page_size),
                ).fetchall()
            else:
                total = conn.cursor().execute(f"SELECT COUNT_BIG(*) FROM {qtable}").fetchone()[0]
                order = ", ".join(quote_identifier(x) for x in pk) if pk else "(SELECT NULL)"
                select = ", ".join(quote_identifier(x) for x in names)
                result = conn.cursor().execute(
                    f"SELECT {select} FROM {qtable} ORDER BY {order} "
                    "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY",
                    ((page - 1) * page_size, page_size),
                ).fetchall()

            records = []
            for record in result:
                item = {name: json_value(value) for name, value in zip(names, record)}
                item["__key"] = (
                    {k: json_value(record[names.index(k)]) for k in pk} if pk else None
                )
                records.append(item)
        return jsonify(
            rows=records, columns=cols, primaryKey=pk, total=int(total), page=page,
            pageSize=page_size, changedOnly=changed_only, changedColumns=changed_columns,
        )
    except Exception as exc:
        return jsonify(error=str(exc)), 400


@app.post("/api/update")
def update():
    data = request.get_json(silent=True) or {}
    description = str(data.get("description", "")).strip()
    database, schema, table, field = data.get("database", ""), data.get("schema", "dbo"), data.get("table", ""), data.get("field", "")
    key = data.get("key")
    if not description: return jsonify(error="شرح تغییر را وارد کنید."), 400
    if not isinstance(key, dict) or not key: return jsonify(error="ویرایش امن نیازمند کلید اصلی جدول است."), 400
    try:
        database = ensure_db_name(database)
        with get_connection(database) as conn:
            cols = get_table_metadata(conn, database, schema, table)
            col_names = {c["name"] for c in cols}
            if field not in col_names: raise ValueError("ستون انتخاب‌شده متعلق به این جدول نیست.")
            meta = next(c for c in cols if c["name"] == field)
            if meta["identity"] or meta["computed"] or meta["type"] in ("timestamp", "rowversion"):
                raise ValueError("این فیلد سیستمی/محاسباتی است و قابل ویرایش نیست.")
            pk_names = [c["name"] for c in cols if c["primaryKey"]]
            if set(key) != set(pk_names): raise ValueError("کلید رکورد معتبر نیست.")
            qtable = f"{quote_identifier(schema)}.{quote_identifier(table)}"
            where = " AND ".join(f"{quote_identifier(k)}=?" for k in pk_names)
            cur = conn.cursor()
            old = cur.execute(f"SELECT {quote_identifier(field)} FROM {qtable} WHERE {where}", tuple(key[k] for k in pk_names)).fetchone()
            if old is None: raise ValueError("رکورد پیدا نشد؛ ممکن است هم‌زمان تغییر کرده باشد.")
            previous = json_value(old[0]); new_value = data.get("value")
            if new_value is not None and not isinstance(new_value, (str, int, float, bool)):
                raise ValueError("مقدار جدید نامعتبر است.")
            cur.execute(f"UPDATE {qtable} SET {quote_identifier(field)}=? WHERE {where}", (new_value, *(key[k] for k in pk_names)))
            if cur.rowcount != 1: raise ValueError("تعداد رکوردهای به‌روزشده یک نبود؛ تغییر لغو شد.")
            conn.commit()
        key_display = ", ".join(f"{k}={activity_text(key[k])}" for k in pk_names)
        record_activity({
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "database": database,
            "schema": schema,
            "table": table,
            "field": field,
            "key": str(key),
            "keyDisplay": key_display,
            "keyValue": {k: json_value(key[k]) for k in pk_names},
            "old": json_value(previous),
            "new": json_value(new_value),
            "description": description,
        })
        return jsonify(saved=True, oldValue=previous, newValue=new_value)
    except Exception as exc:
        return jsonify(error=str(exc)), 400


@app.get("/api/activity")
def activity():
    """Read-only in-memory history used by the changed-columns view."""
    try:
        database = request.args.get("database")
        if database is not None:
            ensure_db_name(database)
        items = activity_items(
            database=database,
            schema=request.args.get("schema"),
            table=request.args.get("table"),
        )
        return jsonify(activities=[public_activity(item) for item in items], count=len(items))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400


@app.get("/api/changes")
def changes():
    """Changed tables with their changed fields and registered values.

    This is the default view: only tables that recently changed are
    returned, each with the list of fields changed in it and the value
    registered for each field.
    """
    try:
        database = request.args.get("database")
        if database is not None:
            ensure_db_name(database)
        tables = grouped_activity(database=database)
        return jsonify(
            tables=tables,
            count=sum(table["fieldCount"] for table in tables),
            tableCount=len(tables),
        )
    except ValueError as exc:
        return jsonify(error=str(exc)), 400


@app.post("/api/watch")
def create_watch():
    """Remember the current primary keys of a table as the baseline."""
    data = request.get_json(silent=True) or {}
    try:
        database = ensure_db_name(str(data.get("database", "")))
        schema, table = str(data.get("schema", "dbo")), str(data.get("table", ""))
        with get_connection(database) as conn:
            payload = start_watch(conn, database, schema, table)
        return jsonify(payload)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception as exc:
        return jsonify(error=str(exc)), 503


@app.get("/api/watch/check")
def check_watch():
    """List only the records that appeared after the baseline was taken."""
    try:
        database = ensure_db_name(request.args.get("database", ""))
        schema = request.args.get("schema", "dbo")
        table = request.args.get("table", "")
        identifier = watch_id(database, schema, table)
        with get_connection(database) as conn:
            tokens, pk, cols = read_key_set(conn, database, schema, table)
            watch = watch_state(identifier)
            if watch is None:
                payload = store_watch(database, schema, table, tokens, pk, cols)
                payload["baselineCreated"] = True
                payload["message"] = (
                    "وضعیت پایه همین حالا ثبت شد؛ از این لحظه هر رکورد تازه‌ای که "
                    "(حتی از نرم‌افزار هلو یا SSMS) اضافه شود اینجا نمایش داده می‌شود."
                )
                return jsonify(payload)
            with _lock:
                baseline_tokens = set(_watches[identifier]["tokens"])
            new_tokens = tokens - baseline_tokens
            removed_tokens = baseline_tokens - tokens
            new_tokens_sorted = sorted(new_tokens)
            records = describe_new_records(
                conn, database, schema, table, pk, cols,
                new_tokens_sorted[:WATCH_RECORD_LIMIT],
            )
            # New rows are changes too: they must reach the changed-tables list
            # and the report.  Each record is added only once.
            for record in records:
                record_new_record(database, schema, table, record)
        payload = watch or {}
        payload.update(
            watching=True,
            database=database,
            schema=schema,
            table=table,
            baselineCreated=False,
            newCount=len(new_tokens),
            removedCount=len(removed_tokens),
            records=records,
            recordLimit=WATCH_RECORD_LIMIT,
            currentCount=len(tokens),
        )
        return jsonify(payload)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception as exc:
        return jsonify(error=str(exc)), 503


@app.post("/api/track")
def create_track():
    """Start watching one table for edits, deletes and inserts."""
    data = request.get_json(silent=True) or {}
    try:
        database = ensure_db_name(str(data.get("database", "")))
        schema, table = str(data.get("schema", "dbo")), str(data.get("table", ""))
        with get_connection(database) as conn:
            payload = track_snapshot(conn, database, schema, table)
        return jsonify(payload)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception as exc:
        return jsonify(error=str(exc)), 503


@app.get("/api/track/check")
def check_track():
    """Report the fields that changed in the tracked table since the last poll."""
    try:
        database = ensure_db_name(request.args.get("database", ""))
        schema = request.args.get("schema", "dbo")
        table = request.args.get("table", "")
        with get_connection(database) as conn:
            payload = track_changes(conn, database, schema, table)
        return jsonify(payload)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception as exc:
        return jsonify(error=str(exc)), 503


@app.delete("/api/track")
def stop_track():
    data = request.get_json(silent=True) or {}
    try:
        database = ensure_db_name(str(data.get("database", "")))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    identifier = track_id(database, str(data.get("schema", "dbo")), str(data.get("table", "")))
    with _lock:
        stopped = _tracks.pop(identifier, None) is not None
    return jsonify(stopped=stopped)


@app.get("/api/changed-tables")
def changed_tables():
    """Poll the database for tables that gained rows, with the new records."""
    try:
        database = ensure_db_name(request.args.get("database", ""))
        with get_connection(database) as conn:
            payload = detect_new_records(conn, database)
        return jsonify(payload)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception as exc:
        return jsonify(error=str(exc)), 503


@app.delete("/api/watch")
def stop_watch():
    data = request.get_json(silent=True) or {}
    try:
        database = ensure_db_name(str(data.get("database", "")))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    identifier = watch_id(database, str(data.get("schema", "dbo")), str(data.get("table", "")))
    with _lock:
        removed = _watches.pop(identifier, None) is not None
    return jsonify(stopped=removed)


@app.post("/api/activity/clear")
def clear_activity():
    """Clear only the program's display/report history, never SQL Server data."""
    with _lock:
        count = len(_activity)
        _activity.clear()
    return jsonify(cleared=True, count=count, databaseChanged=False)


@app.post("/api/scan")
def start_scan_route():
    """Scan every table of the database and report what changed."""
    data = request.get_json(silent=True) or {}
    try:
        database = ensure_db_name(str(data.get("database", "")))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if not _connection:
        return jsonify(error="ابتدا به SQL Server وصل شوید؛ پویش به اتصال فعال نیاز دارد."), 400
    return jsonify(start_scan(database))


@app.get("/api/scan/status")
def scan_status():
    return jsonify(scan_status_payload())


@app.delete("/api/scan")
def reset_scan_baseline():
    """Forget the stored fingerprints so the next scan starts a new baseline."""
    with _lock:
        _scan_signatures.clear()
        _scan_state.update({"status": "idle", "hasResult": False, "changedTables": [],
                            "done": 0, "total": 0, "current": "", "message": ""})
    save_scan_signatures()
    return jsonify(reset=True)


@app.get("/api/report.md")
def report():
    tables = grouped_activity()
    lines = [
        "# گزارش تغییرات دیتابیس SQL Server",
        "",
        f"ساخته‌شده: {datetime.now().astimezone().isoformat(timespec='minutes')}",
        "",
        "> فقط آخرین تغییر هر فیلد نمایش داده می‌شود؛ پاک کردن تاریخچه تأثیری بر داده‌های دیتابیس ندارد.",
        "",
    ]
    if not tables:
        lines += ["هنوز تغییری از طریق این برنامه ثبت نشده است."]
    for table in tables:
        lines += [
            f"## {table['schema']}.{table['table']} ({table['database']})",
            "",
            f"{table['fieldCount']} فیلد تغییرکرده در {table['recordCount']} رکورد · آخرین تغییر: {table['lastChange']}",
            "",
            "| زمان | فیلد | کلید رکورد | مقدار قبلی | مقدار جدید | شرح کار |",
            "|---|---|---|---|---|---|",
        ]
        for item in table["changes"]:
            values = [
                item.get("time", ""), item.get("field", ""),
                item.get("keyDisplay") or item.get("key", ""),
                item.get("old"), item.get("new"), item.get("description", ""),
            ]
            cells = [activity_text(value).replace("|", "\\|").replace("\n", " ") for value in values]
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
    return send_file(
        BytesIO(("\n".join(lines) + "\n").encode("utf-8")),
        mimetype="text/markdown; charset=utf-8", as_attachment=True,
        download_name="sql-change-report.md",
    )


if __name__ == "__main__":
    app.run(host=os.environ.get("APP_HOST", "127.0.0.1"), port=int(os.environ.get("APP_PORT", "5000")), debug=False)
