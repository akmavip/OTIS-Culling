"""CM13 typed, secret-redacted local diagnostic reports."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
from pathlib import Path, PurePath
import re
from typing import Any


_PRIVATE_KEYS = ("secret", "password", "token", "api_key", "credential",
                 "path", "source", "photo", "image", "embedding", "cookie", "authorization")
_QUOTED_PATH = re.compile(r"""(?P<quote>['"])(?:[A-Z]:[\\/]|\\\\|/).*?(?P=quote)""", re.I)
_WINDOWS_PATH = re.compile(r"""(?<![\w/])(?:[A-Z]:[\\/]|\\\\)[^\r\n'"><|]+""", re.I)
_AUTHORIZATION_HEADER = re.compile(r"""\b(?:proxy[-_])?authorization['"]?\s*[:=][^\r\n]*""", re.I)
_BEARER_VALUE = re.compile(r"\bbearer[ \t]+[a-z0-9._~+/\-]+=*", re.I)
_SECRET_ASSIGNMENT = re.compile(
    r"""\b(?:api[_ -]?key|(?:access[_ -]?)?token|password|credential|secret)\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,;]+)""",
    re.I,
)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): ("[REDACTED]" if any(private in str(key).lower()
                                         for private in _PRIVATE_KEYS)
                       else redact(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, (bytes, bytearray, memoryview, PurePath)):
        return "[REDACTED]"
    if isinstance(value, str):
        text = _AUTHORIZATION_HEADER.sub("[REDACTED]", value)
        text = _BEARER_VALUE.sub("[REDACTED]", text)
        text = _SECRET_ASSIGNMENT.sub("[REDACTED]", text)
        text = _QUOTED_PATH.sub("[REDACTED]", text)
        return _WINDOWS_PATH.sub("[REDACTED]", text)
    return value


def _payload(run_id: str, details: dict[str, Any]) -> dict:
    return {
        "run_id": str(run_id),
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "details": redact(details),
    }


def _csv_cell(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    # Excel may interpret text fields as formulas even when quoted by a CSV writer.
    if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


class DiagnosticService:
    def export_json(self, destination: Path, *, run_id: str,
                    details: dict[str, Any]) -> Path:
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = _payload(run_id, details)
        with path.open("x", encoding="utf-8") as output:
            json.dump(payload, output, indent=2, ensure_ascii=False)
        return path

    def export_csv(self, destination: Path, *, run_id: str,
                   details: dict[str, Any]) -> Path:
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = _payload(run_id, details)
        with path.open("x", encoding="utf-8-sig", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(("run_id", "captured_at_utc", "field", "value"))
            for field, value in payload["details"].items():
                writer.writerow((
                    _csv_cell(payload["run_id"]), payload["captured_at_utc"],
                    _csv_cell(field), _csv_cell(value),
                ))
        return path
