#!/usr/bin/env bash
# Pull a live claim off the SDB box for local testing: its uploaded
# documents (as staged, Arabic names intact), the submission JSON (the
# header as typed + which file went to which slot) and the last run's JSON
# (the findings the box produced, to compare against a local run).
#
#   bash scripts/pull_claim.sh VRM-900012 [VRM-900013 ...]
#
# Lands in supporting_docs/test_scenarios/real docs from client/<id>/ with
# _submission.json and _run.json beside the files, and appends a section to
# CLIENT_CLAIMS.md there (header table + file/slot table) unless one exists.
# Override the box, its data dir or the destination with CLAIMINT_SERVER,
# CLAIMINT_DATA, CLAIMINT_PULL_DIR. Needs key-based ssh to the box (the same
# access deploy/ops/deploy.sh uses).
set -euo pipefail

SERVER="${CLAIMINT_SERVER:-forge@143.110.175.251}"
DATA="${CLAIMINT_DATA:-/srv/claimint/data}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${CLAIMINT_PULL_DIR:-$ROOT/supporting_docs/test_scenarios/real docs from client}"
PY="$ROOT/backend/.venv/Scripts/python.exe"
[ -x "$PY" ] || PY="$ROOT/backend/.venv/bin/python"
[ -x "$PY" ] || PY=python

if [ $# -eq 0 ]; then
  echo "usage: bash scripts/pull_claim.sh VRM-900012 [more ids]" >&2
  exit 2
fi

for id in "$@"; do
  case "$id" in VRM-*) ;; *) echo "skip '$id': not a claim id" >&2; continue ;; esac
  mkdir -p "$DEST/$id"
  echo "== $id"
  # tar keeps UTF-8 names intact across Windows / Linux; scp does not always.
  ssh "$SERVER" "cd '$DATA/uploads' && tar -czf - '$id'" | tar -xzf - -C "$DEST"
  ssh "$SERVER" "sqlite3 '$DATA/db/claims.db' \"select data from submissions where id='$id'\"" > "$DEST/$id/_submission.json"
  ssh "$SERVER" "sqlite3 '$DATA/db/claims.db' \"select data from runs where claim_id='$id'\"" > "$DEST/$id/_run.json" || true
  [ -s "$DEST/$id/_run.json" ] || rm -f "$DEST/$id/_run.json"
  ls -1 "$DEST/$id"
  PYTHONIOENCODING=utf-8 "$PY" - "$DEST" "$id" <<'PYEOF'
import json, os, sys

dest, cid = sys.argv[1], sys.argv[2]
sub_path = os.path.join(dest, cid, "_submission.json")
md_path = os.path.join(dest, "CLIENT_CLAIMS.md")
if not os.path.getsize(sub_path):
    print(f"   no submission row for {cid} on the box (files only)")
    sys.exit(0)
sub = json.load(open(sub_path, encoding="utf-8"))
existing = open(md_path, encoding="utf-8").read() if os.path.exists(md_path) else ""
if f"## {cid}" in existing:
    print(f"   CLIENT_CLAIMS.md already has a section for {cid}")
    sys.exit(0)
fields = [
    "vendor_name_ar", "vendor_name_en", "po_no", "project_no", "project_name_en", "contract_value", "contract_kind",
    "contract_end_date", "claim_amount_base", "vat_amount", "claim_amount_total", "invoice_no", "payment_no",
    "claim_type", "claim_date", "cumulative_prior", "prior_payment_count", "status_ar",
]
lines = [f"\n## {cid}  (pulled from the box; submitted {sub.get('created_at', '')})".rstrip(), "", "| field | value |", "|---|---|"]
lines += [f"| {k} | {sub[k]} |" for k in fields if sub.get(k) not in (None, "", [])]
lines += ["", "| file | slot |", "|---|---|"]
for f in sub.get("source_files") or []:
    lines.append(f"| {os.path.basename(str(f.get('path', '')))} | {f.get('doc_type', '')} |")
for d in sub.get("attachment_docs") or []:
    lines.append(f"| {d.get('file_name', '')} | attachment:{d.get('doc_key', '')} |")
with open(md_path, "a", encoding="utf-8") as fh:
    fh.write("\n".join(lines) + "\n")
print(f"   CLIENT_CLAIMS.md: section added for {cid}")
PYEOF
done
