"""Run the whole tests/ collection and preserve its IDs, JUnit and source provenance."""
import argparse
import json
import multiprocessing
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import pytest

from release_gate import digest, source_fingerprints


class Collection:
    def __init__(self):
        self.nodeids = []
        self.deselected = []

    def pytest_deselected(self, items):
        self.deselected.extend(item.nodeid for item in items)

    def pytest_collection_finish(self, session):
        self.nodeids = [item.nodeid for item in session.items]
        for item in session.items:
            item.user_properties.append(("nodeid", item.nodeid))


def write_inventory(path, data):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            suffix=".tmp", delete=False) as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        temporary = Path(stream.name)
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    out = args.output_dir.resolve()
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    out.mkdir(parents=True, exist_ok=True)
    inventory_path = out / "FULL_SUITE.json"
    junit = out / "junit.xml"
    if inventory_path.exists() or junit.exists():
        parser.error("Use a fresh output directory to preserve previous evidence")
    # Do not inherit implicit '-k', '-m' or item selections from a developer's shell.
    os.environ.pop("PYTEST_ADDOPTS", None)
    collector = Collection()
    evidence = {"schema_version": 1, "scope": "tests", "status": "RUNNING",
                "source_fingerprints_before": source_fingerprints(root)}
    write_inventory(inventory_path, evidence)
    code = int(pytest.main(["tests", "--rootdir=.", "-o", "addopts=", "-q", "-rs", "--tb=short",
                            "--junitxml=" + str(junit)], plugins=[collector]))
    after = source_fingerprints(root)
    complete = (code == 0 and collector.nodeids and not collector.deselected and junit.is_file()
                and after == evidence["source_fingerprints_before"])
    evidence.update(status="COMPLETE" if complete else "FAILED", exit_code=code,
                    source_fingerprints_after=after, nodeids=collector.nodeids,
                    deselected=collector.deselected, junit_sha256=digest(junit) if junit.is_file() else None)
    write_inventory(inventory_path, evidence)
    return 0 if complete else code or 2


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
