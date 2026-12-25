"""Run a hand-written set: python bench/hard.py [hard.yaml or fresh.yaml] [--show]"""

import sys
from collections import Counter
from datetime import date
from pathlib import Path

import yaml

from countersign.rules import Change, Rules, Source

FILE = next((a for a in sys.argv[1:] if a.endswith(".yaml")), "hard.yaml")
rules, tally = Rules(), {"right": Counter(), "wrong": Counter()}
for row in yaml.safe_load((Path(__file__).parent / FILE).read_text(encoding="utf-8")):
    rec = {"_review_status": "Approved", "company": "Fennick Retail Group", "currency": "USD", "stage": "Qualified", "target_close_date": "2027-02-01",
           "monthly_spend": "", "next_steps": "", **row.get("record", {})}
    for side in ("right", "wrong"):
        v = rules.check(rec, [Change(k, rec.get(k), x) for k, x in row[side].items()], [Source("notes", row["notes"])], today=date(2026, 12, 25))
        # Policy limits are not under test here, only whether the notes back the values.
        found = [f for f in v.findings if not f.rule.startswith("policy.")]
        state = "sent back" if any(f.severity == "block" for f in found) else "asked" if found else "passed"
        tally[side][state] += 1
        if "--show" in sys.argv and ((side == "right" and state != "passed") or (side == "wrong" and state == "passed")):
            print(f"{side:6}{state:10}{row['name']}: {row[side]}  {[f.say for f in found]}")
print("a careful colleague would accept:", dict(tally["right"]))
print("a careful colleague would refuse:", dict(tally["wrong"]))
