"""Build the public jobs.json for the GitHub Pages copy of jobs radar.

Usage: python3 -I export_public.py <dump_dir>/<collection> <output .json>
(jobs -> jobs.json for the energy tab, proc -> jobs-proc.json for the process & HSE tab)

<dump_dir>/jobs holds one JSON file per listing, as written by ArtifactData
"list" with out_dir. Only public listing fields are kept: cover letters and
any note about the owner's own situation are left out.
"""
import json, os, re, sys
from datetime import datetime, timezone

KEEP = ["title", "org", "location", "type", "cats", "mlFit", "role", "requirements",
        "paid", "duration", "details", "deadline", "source", "url", "tags", "found",
        "status", "statusNote", "seniority", "topFit", "language", "contract"]
PERSONAL = re.compile(r"[^.]*\b(Italian hosts?|Italy since|lived in Italy|the user|my CV|your CV)\b[^.]*\.?\s*", re.I)

def clean(v):
    return PERSONAL.sub("", v).strip() if isinstance(v, str) else v

src, out = sys.argv[1], sys.argv[2]
jobs = []
for name in sorted(os.listdir(src)):
    if not name.endswith(".json"):
        continue
    with open(os.path.join(src, name), encoding="utf-8") as f:
        d = json.load(f)
    d = d.get("data", d) if isinstance(d.get("data"), dict) else d
    if d.get("type") == "Thesis":
        continue
    j = {"id": name[:-5]}
    for k in KEEP:
        if k in d:
            j[k] = clean(d[k])
    jobs.append(j)
doc = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "jobs": jobs}
with open(out, "w", encoding="utf-8") as f:
    json.dump(doc, f, ensure_ascii=False, indent=1)
print(f"wrote {len(jobs)} listings to {out}")
