"""Verify tracked milestone replays, or audit all historical evidence on disk."""

from __future__ import annotations

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import runpy

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/development/evidence"
REPLAY = runpy.run_path(str(ROOT / "scripts/replay-v3-evidence.py"))


def verify(path: Path) -> dict:
    item = {"file": path.relative_to(ROOT).as_posix(), "sha256": sha256(path.read_bytes()).hexdigest()}
    artifact = REPLAY["_read_artifact"](path)
    if artifact.get("schema") != "living-world-v3.gold-evidence.v1":
        raise ValueError("Expected a full replay artifact")
    result = REPLAY["_verify"](artifact)["replay"]
    return {**item, "ok": result["ok"], "replay": result}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="Include earlier development snapshots.")
    args = parser.parse_args()
    manifest = json.loads((EVIDENCE / "milestones.json").read_text(encoding="utf8"))
    baselines = {ROOT / row["file"]: row["sha256"] for row in manifest["replays"]}
    if args.all:
        for path in sorted(EVIDENCE.rglob("*.json.gz")):
            with gzip.open(path, "rt", encoding="utf8") as stream:
                document = json.load(stream)
            if isinstance(document, dict) and document.get("schema") == "living-world-v3.gold-evidence.v1":
                baselines.setdefault(path, None)
    failures = 0
    for path, expected in baselines.items():
        result = verify(path)
        if expected and result["sha256"] != expected:
            result.update(ok=False, error="archive_checksum_mismatch")
        failures += int(not result["ok"])
        print(json.dumps(result, ensure_ascii=True), flush=True)
    print(json.dumps({"checked": len(baselines), "failed": failures}))
    return int(bool(failures) or not baselines)


if __name__ == "__main__":
    raise SystemExit(main())
