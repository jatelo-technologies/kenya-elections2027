"""Build app/reference/iebc_registry_2017.csv from the IEBC 2017 polling-station register (xlsx).

Source file: polling_stations.xlsx (IEBC "Registered voters per polling station, 2017 general
election", as compiled at github.com/lawrence615/kenya under database/seeds/files/).

    python tools/build_registry.py path/to/polling_stations.xlsx

Output columns match `python -m app.cli import-registry`:
    code,name,ward,constituency,county,registered_voters
The IEBC file is in capitals; names are converted to normal capitalisation.
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

import openpyxl

OUT = Path(__file__).resolve().parent.parent / "app" / "reference" / "iebc_registry_2017.csv"
UPPER = {
    "ACK", "AIC", "PAG", "SDA", "DEB", "DC", "RC", "PCEA", "CPK", "KCC", "KANU", "TTC", "ECDE", "ECD", "GK", "NYS",
    "CDF", "KWS", "KEFRI", "KPA", "MKT", "PHC", "HGM", "KIHBT", "II", "III", "IV", "VI", "VII", "KPLC", "FGCK",
    "CCM", "CMS", "ELCK", "PEFA", "AGC", "COG", "KAG", "NGO", "DO", "DOK", "KBC", "KTDA", "KMTC", "KIE", "KALRO",
}
PIECE = re.compile(r"[^\W_]+(?:'[^\W_]+)*", re.UNICODE)


def _piece(m: re.Match) -> str:
    w = m.group(0)
    u = w.upper()
    if u in UPPER or len(w) == 1 or (len(w) <= 4 and not re.search(r"[AEIOUY]", u)):
        return u
    head, _, tail = w.partition("'")
    return head.capitalize() + ("'" + tail.lower() if tail else "")


def nice(s: str) -> str:
    s = re.sub(r"\s+", " ", str(s or "").strip())
    return PIECE.sub(_piece, s)


def main(src: str) -> None:
    ws = openpyxl.load_workbook(src, read_only=True).active
    out, seen = [], set()
    for r in ws.iter_rows(values_only=True):
        if not r[0] or len(str(r[0])) != 3:  # header/title/footer rows
            continue
        code = str(r[9]).strip()
        if code in seen:
            raise SystemExit(f"duplicate station code {code}")
        seen.add(code)
        out.append([code, nice(r[10]), nice(r[5]), nice(r[3]), nice(r[1]), int(r[11] or 0)])
    out.sort(key=lambda x: x[0])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["code", "name", "ward", "constituency", "county", "registered_voters"])
        w.writerows(out)
    print(f"wrote {len(out)} stations to {OUT}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
