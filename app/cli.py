"""Command line tools: python -m app.cli <command>"""
from __future__ import annotations

import argparse
import csv
import io
import json
import random
import sys
from pathlib import Path

from sqlalchemy import select

from .db import SessionLocal, init_db
from .models import Candidate, PollingStation, Role
from .services import audit, evidence, tally
from .services.auth import create_user


def cmd_init(a):
    init_db()
    print("database initialised")


def cmd_create_user(a):
    init_db()
    with SessionLocal() as db:
        u = create_user(db, a.username, a.password, Role(a.role), with_totp=a.totp)
        audit.log(db, "cli", "user.created", u.username, {"role": a.role})
        db.commit()
        if u.totp_secret:
            print("TOTP secret (add to authenticator app):", u.totp_secret)
    print("created", a.username, a.role)


def cmd_import_registry(a):
    """CSV columns: code,name,ward,constituency,county,registered_voters.
    --replace swaps out the whole register (only allowed before any form or result exists)."""
    from .services import registry
    init_db()
    with SessionLocal() as db:
        try:
            n = registry.load_rows(db, registry.read_csv(a.csv), replace=a.replace)
        except registry.RegistryError as e:
            raise SystemExit(f"error: {e}")
        registry.set_source(db, a.label or f"Imported from {Path(a.csv).name}")
        audit.log(db, "cli", "registry.imported", a.csv, {"stations": n, "replace": a.replace})
        db.commit()
    print("imported", n, "stations")


def cmd_import_candidates(a):
    """CSV columns: name,party,ballot_order  (use the IEBC gazetted list)"""
    init_db()
    from .config import settings
    with SessionLocal() as db:
        n = 0
        for r in csv.DictReader(open(a.csv, newline="", encoding="utf-8")):
            db.add(Candidate(race=settings.race, name=r["name"].strip(), party=r.get("party", "").strip(),
                             ballot_order=int(r["ballot_order"])))
            n += 1
        audit.log(db, "cli", "candidates.imported", a.csv, {"candidates": n})
        db.commit()
    print("imported", n, "candidates")


def cmd_bulk_import(a):
    """Directory of images named <STATION_CODE>[_anything].png|jpg"""
    init_db()
    created = dup = bad = 0
    with SessionLocal() as db:
        for p in sorted(Path(a.dir).iterdir()):
            if p.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
                continue
            code = p.stem.split("_")[0]
            try:
                _, new = evidence.ingest(db, code, p.read_bytes(), "bulk", actor="cli")
                created += int(new)
                dup += int(not new)
            except evidence.IngestError as e:
                print("skip", p.name, e)
                bad += 1
        db.commit()
    print(f"ingested={created} duplicates={dup} skipped={bad}")


def cmd_snapshot(a):
    with SessionLocal() as db:
        snap = tally.build_snapshot(db)
        db.commit()
    print("snapshot", snap["snapshot_id"], "stations", snap["stations_included"])


def cmd_recompute(a):
    with SessionLocal() as db:
        r = tally.check_recompute(db)
    print(json.dumps(r, indent=2))
    sys.exit(0 if r["ok"] else 1)


def cmd_verify_audit(a):
    with SessionLocal() as db:
        print(json.dumps({"chain": audit.verify_chain(db), "evidence": evidence.verify_evidence_integrity(db)}, indent=2))


def cmd_digest(a):
    with SessionLocal() as db:
        print(json.dumps(audit.publish_daily_digest(db), indent=2))


def cmd_poll(a):
    from .services.portal import poll_once
    with SessionLocal() as db:
        print(poll_once(db, a.index_url, delay=a.delay))


def cmd_simulate(a):
    from .simulate import run
    run(stations=a.stations, seed=a.seed, error_rate=a.error_rate)


def main():
    p = argparse.ArgumentParser(prog="app.cli")
    sp = p.add_subparsers(required=True)
    sp.add_parser("init").set_defaults(fn=cmd_init)
    u = sp.add_parser("create-user")
    u.add_argument("username"); u.add_argument("password")
    u.add_argument("role", choices=[r.value for r in Role]); u.add_argument("--totp", action="store_true")
    u.set_defaults(fn=cmd_create_user)
    i = sp.add_parser("import-registry"); i.add_argument("csv")
    i.add_argument("--replace", action="store_true", help="delete the existing register first (e.g. swap the 2017 reference data for the 2027 register)")
    i.add_argument("--label", default="", help="source description shown on the public page")
    i.set_defaults(fn=cmd_import_registry)
    c = sp.add_parser("import-candidates"); c.add_argument("csv"); c.set_defaults(fn=cmd_import_candidates)
    b = sp.add_parser("bulk-import"); b.add_argument("dir"); b.set_defaults(fn=cmd_bulk_import)
    sp.add_parser("snapshot").set_defaults(fn=cmd_snapshot)
    sp.add_parser("recompute-check").set_defaults(fn=cmd_recompute)
    sp.add_parser("verify-audit").set_defaults(fn=cmd_verify_audit)
    sp.add_parser("digest").set_defaults(fn=cmd_digest)
    po = sp.add_parser("poll-portal")
    po.add_argument("index_url"); po.add_argument("--delay", type=float, default=2.0)
    po.set_defaults(fn=cmd_poll)
    s = sp.add_parser("simulate")
    s.add_argument("--stations", type=int, default=300); s.add_argument("--seed", type=int, default=7)
    s.add_argument("--error-rate", type=float, default=0.03)
    s.set_defaults(fn=cmd_simulate)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
