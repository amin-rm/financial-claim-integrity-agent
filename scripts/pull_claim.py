#!/usr/bin/env python
"""Pull a live claim off the SDB box for local testing: its uploaded
documents (as staged, Arabic names intact), the submission JSON (the header
as typed + which file went to which slot) and the last run's JSON (the
findings the box produced, to compare against a local run).

    python scripts/pull_claim.py VRM-900012 [VRM-900013 ...]

Lands in supporting_docs/test_scenarios/real docs from client/<id>/ with
_submission.json and _run.json beside the files, and appends a section to
CLIENT_CLAIMS.md there (header table + file/slot table) unless one exists.
Works from Windows or Linux: it only needs `ssh` on PATH with key-based
access to the box (the same access deploy/ops/deploy.sh uses). Override the
box, its data dir or the destination with CLAIMINT_SERVER, CLAIMINT_DATA,
CLAIMINT_PULL_DIR.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = os.environ.get("CLAIMINT_SERVER", "forge@143.110.175.251")
DATA = os.environ.get("CLAIMINT_DATA", "/srv/claimint/data")
DEST = Path(os.environ.get("CLAIMINT_PULL_DIR", ROOT / "supporting_docs" / "test_scenarios" / "real docs from client"))

HEADER_FIELDS = (
    "vendor_name_ar", "vendor_name_en", "po_no", "project_no", "project_name_en", "contract_value", "contract_kind",
    "contract_end_date", "claim_amount_base", "vat_amount", "claim_amount_total", "invoice_no", "payment_no",
    "claim_type", "claim_date", "cumulative_prior", "prior_payment_count", "status_ar",
)


def ssh(command: str) -> bytes:
    """Run one command on the box, return its stdout; ssh errors are fatal."""
    proc = subprocess.run(["ssh", "-o", "BatchMode=yes", SERVER, command], capture_output=True, check=False)
    if proc.returncode != 0:
        sys.exit(f"ssh {SERVER} failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout


def pull_files(cid: str) -> list[str]:
    """The claim's upload folder, streamed as a tar (keeps UTF-8 names intact
    where scp between Windows and Linux does not)."""
    blob = ssh(f"cd '{DATA}/uploads' && tar -czf - '{cid}'")
    names: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        members = [m for m in tar.getmembers() if m.isfile() and Path(m.name).parts[0] == cid]
        for m in members:
            target = DEST / m.name
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(m)
            if src is None:
                continue
            target.write_bytes(src.read())
            names.append(target.name)
    return sorted(names)


def pull_row(table: str, key: str, cid: str) -> str:
    return ssh(f"sqlite3 '{DATA}/db/claims.db' \"select data from {table} where {key}='{cid}'\"").decode("utf-8").strip()


def append_section(cid: str, sub: dict) -> str:
    md_path = DEST / "CLIENT_CLAIMS.md"
    existing = md_path.read_text(encoding="utf-8") if md_path.exists() else ""
    if f"## {cid}" in existing:
        return f"CLIENT_CLAIMS.md already has a section for {cid}"
    lines = [f"\n## {cid}  (pulled from the box)", "", "| field | value |", "|---|---|"]
    lines += [f"| {k} | {sub[k]} |" for k in HEADER_FIELDS if sub.get(k) not in (None, "", [])]
    lines += ["", "| file | slot |", "|---|---|"]
    for f in sub.get("source_files") or []:
        lines.append(f"| {Path(str(f.get('path', ''))).name} | {f.get('doc_type', '')} |")
    for d in sub.get("attachment_docs") or []:
        lines.append(f"| {d.get('file_name', '')} | attachment:{d.get('doc_key', '')} |")
    with md_path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return f"CLIENT_CLAIMS.md: section added for {cid}"


def pull(cid: str) -> None:
    print(f"== {cid}")
    folder = DEST / cid
    folder.mkdir(parents=True, exist_ok=True)
    for name in pull_files(cid):
        print(f"   {name}")
    sub_json = pull_row("submissions", "id", cid)
    if not sub_json:
        print("   no submission row on the box (files only)")
        return
    (folder / "_submission.json").write_text(sub_json, encoding="utf-8")
    run_json = pull_row("runs", "claim_id", cid)
    if run_json:
        (folder / "_run.json").write_text(run_json, encoding="utf-8")
    print(f"   _submission.json{' + _run.json' if run_json else ''}")
    print(f"   {append_section(cid, json.loads(sub_json))}")


def main(argv: list[str]) -> int:
    ids = [a for a in argv if a.startswith("VRM-")]
    if not ids or len(ids) != len(argv):
        print("usage: python scripts/pull_claim.py VRM-900012 [more ids]", file=sys.stderr)
        return 2
    for cid in ids:
        pull(cid)
    return 0


if __name__ == "__main__":
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")  # Arabic file names on a cp1252 console
    sys.exit(main(sys.argv[1:]))
