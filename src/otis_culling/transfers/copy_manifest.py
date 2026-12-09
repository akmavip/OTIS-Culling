"""Durable public COPY preview. Internal vault and restore copies never publish one."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from .journal import validate_transaction_id
from .plan import PlannedMember, TransferPlan
from .preflight import _reject_reparse, validate_roots
from .windows_locks import staged_output


def _bytes(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def manifest_path(root, tx_id):
    validate_transaction_id(tx_id)
    path = root / (tx_id + ".copy-plan.json")
    _reject_reparse(path)
    return path


def _encode_child(plan):
    return {"id": plan.tx_id, "src": str(plan.source_root), "dst": str(plan.dest_root),
            "members": [{"relative": m.relative_path, "sha256": m.sha256_hex, "mtime": m.mtime_ns,
                         "size": m.size_bytes, "file_id": m.file_id} for m in plan.members]}


def persist(root, plan):
    children = (plan,) if isinstance(plan, TransferPlan) else plan.plans
    body = {"version": 1, "tx_id": plan.tx_id, "source": str(plan.source_root), "dest": str(plan.dest_root),
            "raw": None if isinstance(plan, TransferPlan) else str(plan.raw_root),
            "decisions": plan.decisions, "run_id": plan.run_id,
            "children": [_encode_child(p) for p in children]}
    encoded = _bytes({"plan": body, "checksum": sha256(_bytes(body)).hexdigest()})
    path = manifest_path(root, plan.tx_id)
    with staged_output(root) as (stream, publish):
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
        publish(path)


def load(root, tx_id):
    path = manifest_path(root, tx_id)
    data = json.loads(path.read_bytes())
    body = data["plan"]
    if (body["version"] != 1 or body["tx_id"] != tx_id or
            data["checksum"] != sha256(_bytes(body)).hexdigest()):
        raise ValueError("COPY_MANIFEST_CHANGED")
    source, dest = validate_roots(Path(body["source"]), Path(body["dest"]))
    raw = Path(body["raw"]) if body["raw"] else None
    roots = {(source, dest)} if raw is None else {(source, dest/"JPG"), (raw, dest/"RAW")}
    decisions = tuple(tuple(row) for row in body["decisions"])
    plans = []
    used_ids = set()
    for child in body["children"]:
        key = child["id"]
        validate_transaction_id(key)
        src, dst = validate_roots(Path(child["src"]), Path(child["dst"]))
        if (src, dst) not in roots or key in used_ids or raw is not None and key == tx_id:
            raise ValueError("INVALID_COPY_SUBPLAN")
        roots.remove((src, dst))
        used_ids.add(key)
        members = []
        seen = set()
        for row in child["members"]:
            rel = row["relative"]
            part = Path(rel)
            _id = tuple(row["file_id"]) if row["file_id"] is not None else None
            if (not part.parts or part.anchor or ".." in part.parts or ":" in rel
                    or part.as_posix() != rel or rel.casefold() in seen
                    or not re.fullmatch("[0-9a-f]{64}", row["sha256"])
                    or row["size"] < 0 or row["mtime"] < 0):
                raise ValueError("INVALID_COPY_MEMBER")
            seen.add(rel.casefold())
            members.append(PlannedMember(src/part, dst/part, rel, row["size"], row["mtime"], row["sha256"], _id))
        if not members:
            raise ValueError("EMPTY_COPY_SUBPLAN")
        plans.append(TransferPlan(key, src, dst, tuple(members), run_id=body["run_id"], decisions=decisions))
    if not plans:
        raise ValueError("EMPTY_COPY_MANIFEST")
    if raw is None:
        if len(plans) != 1 or plans[0].tx_id != tx_id:
            raise ValueError("INVALID_COPY_ID")
        return plans[0]
    from .multi_root_copy import MultiRootTransferPlan
    return MultiRootTransferPlan(tx_id, source, raw, dest, tuple(plans),
                                tuple(m for p in plans for m in p.members),
                                run_id=body["run_id"], decisions=decisions)
