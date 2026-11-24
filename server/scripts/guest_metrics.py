"""Guest-mode numbers (.claude/guest-mode-plan.md): how many people tried ClariTale as a guest, made 1 or 2 explainers,
signed in with Google, and came back on a later day. Reads guest_log (explainer/guests.py).

    server/.venv/Scripts/python server/scripts/guest_metrics.py              last 30 days, the dev database
    server/.venv/Scripts/python server/scripts/guest_metrics.py --days 7 --json
    server/.venv/Scripts/python server/scripts/guest_metrics.py --prune      also delete guests that can't be reached again

DATABASE_URL (from the environment or .env) picks the database; without it, server/instance/dev.db.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from dotenv import load_dotenv

from explainer import guests
from explainer.config import database_url
from explainer.db import Database

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=30, help="guests made in the last N days (default 30)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--prune", action="store_true", help="first delete guests that can never be reached again")
    args = ap.parse_args()
    load_dotenv(ROOT / ".env")
    db = Database(database_url(os.environ.get("DATABASE_URL")))
    pruned = guests.prune(db) if args.prune else None
    m = guests.metrics(db, args.days)
    if args.json:
        print(json.dumps({**m, **({"prunedNow": pruned} if pruned is not None else {})}, indent=2))
        return
    if pruned is not None:
        print(f"Pruned now: {pruned}")
    rows = [
        ("Guests", m["guests"]),
        ("Made 1+ explainer", m["madeOne"]),
        ("Made 2 explainers", m["madeTwo"]),
        ("Signed in with Google", f'{m["signedIn"]} ({m["signedInPct"]}%; new {m["signedInNew"]}, existing {m["signedInExisting"]})'),
        ("Signed in, of those with 2", f'{m["signedInAfterTwoPct"]}%'),
        ("Came back on a later day", m["cameBack"]),
        ("Still guests", m["live"]),
        ("Cleared / pruned", f'{m["cleared"]} / {m["pruned"]}'),
    ]
    print(f"Guest mode, last {m['days']} days")
    for label, value in rows:
        print(f"  {label:<28} {value}")
    if m["perDay"]:
        print("  New guests per day:")
        for day, n in m["perDay"].items():
            print(f"    {day}  {n}")


if __name__ == "__main__":
    main()
