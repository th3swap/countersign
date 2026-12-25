"""Turn a stale pipeline into short questions for the people who own the deals.

The gate never guesses a missing value, so a sweep does not propose one either.
It asks. The answers become the notes that back the next proposal.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from .fields import as_amount, flatten_opportunity
from .records import Records

EARLY = {"Prospect", "Qualified", "Technical Validation", "Business Validation"}


def questions(opp: dict[str, Any], today: date) -> list[str]:
    r = flatten_opportunity(opp)
    name, stage = r.get("company") or r["_id"], r.get("stage")
    if stage in ("Launched", "Closed Lost"):
        return []
    out = []
    if r["_review_status"] == "Action Required":
        comment = (r["_review_comments"] or "").strip().rstrip(".")
        out.append(f"AWS sent {name} back" + (f": “{comment}”." if comment else ".") + " What are the correct details?")
    try:
        close = date.fromisoformat(str(r["target_close_date"])[:10])
    except ValueError:
        close = None
    if close is None:
        out.append(f"When will {name} go live?")
    elif close < today:
        out.append(f"{name} was due to go live on {close:%-d %B %Y}. Did it? If not, what is the new date?")
    elif (close - today).days <= 21 and stage in EARLY:
        out.append(f"{name} should go live on {close:%-d %B %Y} but is still at {stage}. Is that date real?")
    if not (r.get("next_steps") or "").strip():
        out.append(f"What happens next with {name}, and on what date?")
    if not as_amount(r.get("monthly_spend")):
        out.append(f"What will {name} spend on AWS each month once live?")
    if len(r.get("business_problem") or "") < 60:
        out.append(f"What problem does {name} have today, with one number that shows its size?")
    try:
        idle = (today - datetime.fromisoformat(r["_last_modified"].replace("Z", "+00:00")).date()).days
    except ValueError:
        idle = 0
    if idle > 30 and not out:
        out.append(f"Nothing about {name} has changed for {idle} days. Is it still active?")
    return out


def sweep(records: Records, today: date) -> list[dict[str, Any]]:
    rows = []
    for opp in records.all():
        found = questions(opp, today)
        if found:
            r = flatten_opportunity(opp)
            rows.append({"opportunity": r["_id"], "company": r["company"], "stage": r["stage"], "spend": as_amount(r["monthly_spend"]) or 0, "questions": found})
    return sorted(rows, key=lambda x: -x["spend"])
