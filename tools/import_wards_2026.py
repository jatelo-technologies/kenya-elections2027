"""Load IEBC's ward-level register (as at 8 December 2026) into app/reference/iebc_wards_2026.csv.

IEBC publishes it at https://bit.ly/IEBCVR-Disaggregated ("Voter Registration Statistics Disaggregated by
County Assembly Wards as at 8th December 2026"). Until a ward is in that file, the public pages show an
estimate for it (a share of IEBC's official constituency total) and mark it "est.".

Usage:
    python tools/import_wards_2026.py ward_file.csv            # CSV export of IEBC's table
    python tools/import_wards_2026.py ward_file.txt            # text copied from the PDF, one ward per line

Accepted CSV headers (case-insensitive, any order): county, const code / constituency code, constituency,
ward, total / registered voters. Text lines look like:  001 MOMBASA 001 CHANGAMWE 0001 PORT REITZ 17,817
The script checks that the wards of each constituency add up to IEBC's constituency total and reports any
that do not; it writes only constituencies that reconcile unless --force is given.
"""
from __future__ import annotations

import csv
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "app" / "reference"
LINE = re.compile(r"^\s*(\d{3})\s+(.+?)\s+(\d{3})\s+(.+?)\s+(\d{4})\s+(.+?)\s+([\d,]+)\s*$")


def read_rows(path: Path):
    if path.suffix.lower() == ".csv":
        with open(path, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
                get = lambda *names: next((r[n] for n in names if n in r and r[n]), "")
                yield (get("county", "county name"), get("const code", "constituency code", "const. code", "constituency_code"),
                       get("constituency", "const name", "const. name", "constituency name"), get("ward", "caw name", "ward name"),
                       int(get("total", "registered voters", "registered_voters").replace(",", "")))
    else:
        for line in open(path, encoding="utf-8"):
            m = LINE.match(line.replace("|", " "))
            if m:
                yield (m[2].title(), m[3], m[4].title(), m[6].title(), int(m[7].replace(",", "")))


def main(argv: list[str]) -> int:
    force = "--force" in argv
    files = [a for a in argv if not a.startswith("--")]
    if not files:
        print(__doc__)
        return 2
    totals = {r["constituency_code"]: int(r["registered_voters"])
              for r in csv.DictReader(open(ROOT / "iebc_constituencies_2026.csv", encoding="utf-8"))}
    by = defaultdict(list)
    for county, code, cname, ward, n in read_rows(Path(files[0])):
        by[code.zfill(3)].append((county, cname, ward, n))
    out, bad = [], []
    for code, ws in sorted(by.items()):
        s = sum(w[3] for w in ws)
        if code in totals and s != totals[code] and not force:
            bad.append((code, ws[0][1], s, totals[code]))
            continue
        out += [(w[0], code, w[1], w[2], w[3]) for w in ws]
    with open(ROOT / "iebc_wards_2026.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["county", "constituency_code", "constituency", "ward", "registered_voters"])
        w.writerows(out)
    print(f"wrote {len(out)} wards in {len(set(o[1] for o in out))} constituencies")
    for code, name, s, t in bad:
        print(f"skipped {code} {name}: wards add to {s:,}, IEBC constituency total is {t:,}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
