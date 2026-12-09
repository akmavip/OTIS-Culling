"""Additive, per-event result snapshots; no dependency on GUI or the live run."""
import json

from ..otis_profiles import MODE_LABELS, mode_key
from .transactions import atomic_write

_FIELDS = ("job_id", "kind", "status", "dest", "run_id", "diagnostic", "copied", "created_utc")
_COUNTS = ("total", "kept", "review", "rejected")


def ensure_schema(connection):
    with atomic_write(connection):
        connection.execute("""CREATE TABLE IF NOT EXISTS otis_notifications(
            id INTEGER PRIMARY KEY, job_id TEXT, kind TEXT NOT NULL,
            status TEXT NOT NULL, dest TEXT, run_id TEXT, diagnostic TEXT,
            copied INTEGER, created_utc TEXT NOT NULL,
            read INTEGER NOT NULL DEFAULT 0, result_json TEXT)""")
        if "result_json" not in {row[1] for row in connection.execute("PRAGMA table_info(otis_notifications)")}:
            connection.execute("ALTER TABLE otis_notifications ADD COLUMN result_json TEXT")


def _validated(value):
    if not isinstance(value, dict):
        return None
    if any(type(value.get(k)) is not int or value[k] < 0 for k in _COUNTS):
        return None
    if value["kept"] + value["review"] + value["rejected"] > value["total"]:
        return None
    result = {k: value[k] for k in _COUNTS}
    name, mode, version = (value.get(k) for k in ("name", "mode", "version"))
    result.update(name=name if isinstance(name, str) and name.strip() else None,
                  mode=mode if isinstance(mode, str) and mode in MODE_LABELS else None,
                  version=version if type(version) is int and version >= 0 else None)
    # v11.18 PD-08: optional, additive keys. An invalid value drops only that key,
    # and payloads without them keep their exact pre-v11.18 shape.
    elapsed, folder = value.get("elapsed_s"), value.get("folder")
    if type(elapsed) is int and elapsed >= 0:
        result["elapsed_s"] = elapsed
    if isinstance(folder, str) and folder.strip():
        result["folder"] = folder.strip()[:120]
    return result


def result_snapshot(entry, settings, *, elapsed_s=None, folder=None):
    policy = getattr(settings, "decision_policy", None)
    policy = policy if isinstance(policy, dict) else {}
    return _validated(dict(total=entry.total, kept=entry.kept, review=entry.review_count,
                           rejected=entry.rejected, name=policy.get("name"),
                           mode=mode_key(policy), version=policy.get("version"),
                           elapsed_s=elapsed_s, folder=folder))


def _is_result(event):
    return event.get("kind") in ("analysis", "refilter") and event.get("status") == "COMMITTED"


def insert_notification(connection, event):
    result = _validated(event.get("result")) if _is_result(event) else None
    payload = json.dumps(result, ensure_ascii=False, separators=(",", ":")) if result is not None else None
    with atomic_write(connection):
        cursor = connection.execute(
            """INSERT INTO otis_notifications(job_id,kind,status,dest,run_id,diagnostic,copied,created_utc,read,result_json)
               VALUES (?,?,?,?,?,?,?,?,0,?)""",
            (*tuple(event[k] for k in _FIELDS), payload))
        return cursor.lastrowid


def read_notifications(connection, limit=20):
    cursor = connection.execute(
        """SELECT id,job_id,kind,status,dest,run_id,diagnostic,copied,created_utc,read,result_json
           FROM otis_notifications ORDER BY id DESC LIMIT ?""", (max(0, int(limit)),))
    fields = [item[0] for item in cursor.description]
    events = []
    for row in cursor:
        event = dict(zip(fields, row))
        payload = event.pop("result_json")
        result = None
        if _is_result(event) and payload is not None:
            try:
                result = _validated(json.loads(payload))
            except (TypeError, ValueError, UnicodeError):
                pass
        if result is not None:
            event["result"] = result
        events.append(event)
    return events


def snapshot_lines(event):
    result = _validated(event.get("result")) if _is_result(event) else None
    if result is None:
        return ()
    name = result["name"] or "Không xác định Gu"
    mode = MODE_LABELS.get(result["mode"], "Không xác định chế độ")
    version = f" v{result['version']}" if result["version"] is not None else ""
    return (f"Gu: {name}{version} · {mode}",
            f"Tổng {result['total']} · Đạt {result['kept']} · Duyệt {result['review']} · Bỏ {result['rejected']}")
