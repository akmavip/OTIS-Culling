"""Bounded read-only CM13 evidence. Asset references correlate rows without filenames."""
from collections import deque
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
import re
import sqlite3

from .reports import redact
from ..transfers.journal import validate_transaction_id
from ..transfers.preflight import _reject_reparse


def _ref(value):
    return sha256(value.encode("utf-8")).hexdigest()[:24]


def _codes(values):
    if not isinstance(values, (tuple, list)):
        return []
    # Native exception messages can include full paths or credentials after a code.
    codes = []
    for value in values[:16]:
        if isinstance(value, str):
            code = value.partition(":")[0]
            if re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", code) and code not in codes:
                codes.append(code)
    return codes


def _analysis(asset, status, evidence, diagnostics, decision):
    model = {}
    if isinstance(evidence, dict):
        if evidence.get("model_provider") in ("CPU", "GPU"):
            model["model_provider"] = evidence["model_provider"]
        for key, pattern in (("model_sha256", r"[a-fA-F0-9]{64}"),
                             ("preprocess_version", r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")):
            value = evidence.get(key)
            if isinstance(value, str) and re.fullmatch(pattern, value):
                model[key] = value
        if type(evidence.get("review_only")) is bool:
            model["review_only"] = evidence["review_only"]
    row = {"asset_ref": _ref(asset), "model": model, "diagnostic_codes": _codes(diagnostics)}
    if isinstance(status, str) and re.fullmatch(r"[A-Z_]{1,32}", status):
        row["status"] = status
    if isinstance(decision, dict):
        row["reason_codes"] = _codes(decision.get("reason_codes"))
        for key in ("auto_keep", "override"):
            if type(decision.get(key)) is bool:
                row[key] = decision[key]
        if type(decision.get("revision")) is int:
            row["revision"] = decision["revision"]
    return row


def _saved_rows(db, run_id, report, limit):
    rows = db.execute("""
        SELECT asset_id, CASE WHEN length(payload_json) <= 262144 THEN payload_json END
        FROM run_photo_snapshots WHERE run_id=? ORDER BY asset_id LIMIT ?
    """, (run_id, limit + 1))
    for i, (asset, payload) in enumerate(rows):
        if i >= limit or payload is None:
            report["incomplete"].add("analysis")
            continue
        try:
            data = json.loads(payload)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            report["incomplete"].add("analysis")
            continue
        report["analysis"].append(_analysis(asset, data.get("status"), data.get("face_evidence"),
                                            data.get("diagnostics"), data.get("decision")))
    columns = {r[1] for r in db.execute("PRAGMA table_info(ui_review_history)")}
    if not {"id", "run_id", "asset_id", "before_json", "after_json", "applied", "batch_id"} <= columns:
        report["incomplete"].add("manual_decisions")
        return
    rows = db.execute("""
        SELECT id, asset_id, before_json, after_json, applied, batch_id
        FROM ui_review_history WHERE run_id=? ORDER BY id DESC LIMIT ?
    """, (run_id, limit + 1))
    values = {"true": True, "false": False, "null": None}
    for i, (key, asset, before, after, applied, batch) in enumerate(rows):
        if i >= limit or before not in values or after not in ("true", "false") or applied not in (0, 1):
            report["incomplete"].add("manual_decisions")
            continue
        report["manual_decisions"].append({"id": key, "batch": batch, "asset_ref": _ref(asset),
                                          "before": values[before], "after": values[after],
                                          "applied": bool(applied)})
    report["manual_decisions"].reverse()


def _transfers(root, run_id, report, limit):
    # Inspect a bounded directory prefix. An unlinked or damaged journal never
    # borrows run identity from filenames, timestamps, SQLite or nearby transfers.
    rows = deque(maxlen=limit)
    budget = 4 * 1024 * 1024
    try:
        _reject_reparse(root)
        if not root.exists():
            return
        with os.scandir(root) as entries:
            for index, entry in enumerate(islice(entries, 513)):
                path = Path(entry.path)
                if index == 512 or budget <= 0:
                    report["incomplete"].add("transfer_journals")
                    break
                if path.suffix != ".jsonl":
                    continue
                try:
                    validate_transaction_id(path.stem)
                    _reject_reparse(path)
                    if not path.is_file():
                        continue
                    with path.open("rb") as stream:
                        head = stream.readline(min(budget, 262144))
                    budget -= len(head)
                    if not head.endswith(b"\n"):
                        report["incomplete"].add("transfer_journals")
                        continue
                    start = json.loads(head)
                    extra = start.get("extra") if isinstance(start, dict) else None
                    if (not isinstance(extra, dict) or start.get("stage") != "PREPARED"
                            or start.get("seq") != 1 or extra.get("run_id") != run_id):
                        continue
                    # Read a fixed byte count even if a writer appends concurrently.
                    # Reject the whole snapshot on a torn line or conflicting linkage.
                    size = min(budget, 2 * 1024 * 1024)
                    with path.open("rb") as stream:
                        body = stream.read(size + 1)
                    budget -= len(body)
                    if len(body) > size or not body.startswith(head) or not body.endswith(b"\n"):
                        report["incomplete"].add("transfer_journals")
                        continue
                    tx = _ref(path.stem)
                    stages = deque(maxlen=limit)
                    for seq, line in enumerate(body.splitlines(), 1):
                        event = json.loads(line)
                        if (not isinstance(event, dict) or type(event.get("seq")) is not int or event["seq"] != seq
                                or not isinstance(event.get("stage"), str)
                                or not re.fullmatch(r"[A-Z][A-Z_]{1,48}", event["stage"])
                                or (seq > 1 and event["stage"] == "PREPARED")):
                            raise ValueError("INVALID_JOURNAL_EVENT")
                        row = {"transaction_ref": tx, "sequence": event["seq"], "stage": event["stage"]}
                        at = event.get("at")
                        if isinstance(at, str) and len(at) <= 40:
                            try:
                                datetime.fromisoformat(at)
                                row["at"] = at
                            except ValueError:
                                pass
                        stages.append(row)
                    if seq > limit or len(stages) + len(rows) > limit:
                        report["incomplete"].add("transfer_stages")
                    rows.extend(stages)
                except (ValueError, OSError, RecursionError):
                    report["incomplete"].add("transfer_journals")
    except (ValueError, OSError):
        report["incomplete"].add("transfer_journals")
    report["transfer_stages"] = list(rows)


def collect_run_trace(catalog, run_id, app_data_dir, records, limit=100):
    """Read a committed saved run or clearly labeled live observations, at most 200 rows per section."""
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("TRACE_LIMIT_OUT_OF_RANGE")
    report = {"scope": "live_unlinked" if not run_id else "unknown_run", "run_id": None,
              "analysis": [], "manual_decisions": [], "transfer_stages": [], "incomplete": set()}
    if not run_id:
        for i, record in enumerate(islice(records, limit + 1)):
            if i == limit:
                report["incomplete"].add("analysis")
                break
            report["analysis"].append(_analysis(record.asset.asset_id, record.status, record.face_evidence,
                                                record.diagnostics, vars(record.decision)))
    else:
        try:
            # A separate read-only snapshot cannot see an uncommitted manual edit
            # on the UI's catalog connection. It never initializes or migrates a DB.
            uri = Path(catalog.db_path).absolute().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
                db.execute("BEGIN")
                if db.execute("SELECT 1 FROM session_catalog WHERE run_id=?", (run_id,)).fetchone():
                    report.update(scope="saved_run", run_id=run_id)
                    _saved_rows(db, run_id, report, limit)
        except (OSError, sqlite3.Error):
            report["incomplete"].add("catalog")
        if report["scope"] == "saved_run":
            _transfers(Path(app_data_dir) / "transfer_journals", run_id, report, limit)
    report["incomplete"] = sorted(report["incomplete"])
    return redact(report)
