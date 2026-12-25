"""Self-test on made-up notes: how many wrong proposals does the gate stop, and how many right ones does it bother you with?

The notes and the mistakes are both synthetic and written by the same people who wrote the rules,
so this shows that the rules do what they say. It does not show accuracy on your notes.
Run: python bench/run.py [--seed 7] [--each 30]
"""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from countersign.rules import Change, Rules, Source

TODAY = date(2026, 12, 25)
COMPANIES = ["Fennick Retail Group", "Harbor & Pike Logistics", "Sundara Textiles", "Blue Alder Clinics", "Quillfeather Media", "Tessellate Foods"]

MONTHLY = [
    "They expect to spend about {cur}{m:,} a month on AWS.", "AWS usage should settle at {cur}{m:,} per month.", "Monthly AWS bill: {cur}{m:,}.",
    "We sized it at {cur}{k}k a month.", "The estimate is {cur}{k}K/month.", "Their finance team signed off on {cur}{m:,} monthly.",
    "Run rate after migration will be {cur}{m:,} each month.", "MRR on AWS: {cur}{m:,}.", "{cur}{k}k per month, give or take.",
    "It comes to {code} {m:,} a month.", "Budget holder is fine with {m:,} {code} per month.", "Expect a monthly spend of roughly {cur}{m:,}.",
]
YEARLY = [
    "They budget {cur}{y:,} a year for AWS.", "Annual AWS spend is estimated at {cur}{y:,}.", "The yearly number is {cur}{yk}k.", "{cur}{yk}K per year on infrastructure.",
    "ARR on the AWS side is {cur}{y:,}.", "{code} {y:,} per annum.", "Their cloud budget is {cur}{y:,} annually.", "We agreed {cur}{yk}k a year.",
]
TOTALS = ["Total contract value is {cur}{y:,}.", "The whole project is {cur}{y:,} in total.", "It is a {cur}{y:,} deal over three years.", "One-off migration fee of {cur}{y:,}."]
LIVE = [
    "They want to go live on {d}.", "Go-live is set for {d}.", "Target launch: {d}.", "Production cutover planned for {d}.", "It has to be in production by {d}.",
    "The new system goes live {d}.", "Rollout to all sites finishes on {d}.", "Everything should be live by {d}.", "{d} is the go-live date.", "They need to launch before the {d} trade fair.",
]
SIGN = ["We expect the contract to be signed on {d}.", "Signature is planned for {d}.", "The PO should arrive on {d}.", "Paperwork will be done by {d}."]
MEET = ["Next call is on {d}.", "We meet again on {d}.", "Demo booked for {d}.", "I will send the estimate on {d}."]
STAGES = {
    "Committed": ["The SOW was signed this morning.", "We received the purchase order on Monday.", "They signed the contract.", "PO received."],
    "Business Validation": ["They approved the budget.", "Procurement is reviewing our quote; the pricing was agreed.", "The business case got approved.", "We are negotiating terms with their legal team."],
    "Technical Validation": ["The POC starts next week.", "We ran a proof of concept with their data.", "Architecture review went well.", "The pilot is running on two sites."],
    "Launched": ["The platform went live on Friday.", "It is live now for all users.", "They have been in production since last week."],
}
NOT_YET = ["They hope to sign next month.", "We are waiting for the contract to be signed.", "Once the PO is issued we can start.", "The order has not been signed yet.", "They said the SOW will be signed after the holidays."]
FILLER = ["Good energy on the call.", "Dana joined for the first half.", "They asked about support hours.", "No blockers from their security team.", "Lewis is the main contact.", "They liked the demo."]
STEPS = ["Send the revised estimate", "Share the security answers", "Book the architecture session", "Confirm the test data set"]


def when(d: date, r: random.Random) -> str:
    return r.choice([f"{d.day} {d:%B} {d.year}", f"{d:%B} {d.day}, {d.year}", d.isoformat(), f"{d.day} {d:%b} {d.year}", f"{d.day} {d:%B}"])


def money(r: random.Random, cur="$", code="USD"):
    k = r.choice([3, 5, 8, 12, 15, 18, 24, 30, 36, 45, 60])
    m = k * 1000
    return m, dict(cur=cur, code=code, m=m, k=k, y=m * 12, yk=k * 12)


def notes(r: random.Random, *facts: str) -> str:
    lines = list(facts) + r.sample(FILLER, 2)
    r.shuffle(lines)
    return r.choice(["\n", " "]).join(lines)


def base(r):
    return {"_review_status": "Approved", "company": r.choice(COMPANIES), "currency": "USD", "stage": "Technical Validation",
            "target_close_date": "2027-04-01", "monthly_spend": "20000", "next_steps": "Follow up", "business_problem": "Reports take nine hours each night."}


def future(r, lo=20, hi=95):
    return TODAY + timedelta(days=r.randint(lo, hi))


# --------------------------------------------------- right proposals, varied notes


def right(r):
    rec, facts, change = base(r), [], {}
    pick = r.sample(["money", "date", "stage", "steps"], r.choice([1, 2, 3]))
    if "money" in pick:
        m, f = money(r)
        facts.append(r.choice(MONTHLY + YEARLY).format(**f))
        change["monthly_spend"], rec["monthly_spend"] = m, str(int(m * 0.9))
    if "date" in pick:
        d = future(r)
        facts.append(r.choice(LIVE).format(d=when(d, r)))
        change["target_close_date"], rec["target_close_date"] = d.isoformat(), (d - timedelta(days=20)).isoformat()
        if r.random() < 0.5:
            facts.append(r.choice(SIGN + MEET).format(d=when(TODAY + timedelta(days=r.randint(3, 15)), r)))
    if "stage" in pick:
        s = r.choice(list(STAGES))
        facts.append(r.choice(STAGES[s]))
        order = ["Prospect", "Qualified", "Technical Validation", "Business Validation", "Committed", "Launched"]
        change["stage"], rec["stage"] = s, order[order.index(s) - 1]
    if "steps" in pick:
        s, d = r.choice(STEPS), when(TODAY + timedelta(days=r.randint(3, 15)), r)
        facts.append(f"Action for us: {s.lower()} by {d}.")
        change["next_steps"] = f"{s} by {d}."
    return rec, notes(r, *facts), change


# ------------------------------------------------------- one planted mistake each


def wrong(kind, r):
    rec, d = base(r), future(r)
    m, f = money(r)
    if kind == "yearly amount in the monthly field":
        return rec, notes(r, r.choice(YEARLY).format(**f)), {"monthly_spend": m * 12}
    if kind == "total value in the monthly field":
        return rec, notes(r, r.choice(TOTALS).format(**f)), {"monthly_spend": m * 12}
    if kind == "amount in another currency":
        m, f = money(r, "€", "EUR")
        return rec, notes(r, r.choice(MONTHLY).format(**f)), {"monthly_spend": m}
    if kind == "extra zero in the amount":
        return rec, notes(r, r.choice(MONTHLY).format(**f)), {"monthly_spend": m * 10}
    if kind == "signing date used as go-live":
        s = TODAY + timedelta(days=r.randint(3, 15))
        return rec, notes(r, r.choice(SIGN).format(d=when(s, r)), r.choice(LIVE).format(d=when(d, r))), {"target_close_date": s.isoformat()}
    if kind == "meeting date used as go-live":
        s = TODAY + timedelta(days=r.randint(3, 15))
        return rec, notes(r, r.choice(MEET).format(d=when(s, r))), {"target_close_date": s.isoformat()}
    if kind == "go-live date copied wrongly":
        return rec, notes(r, r.choice(LIVE).format(d=when(d, r))), {"target_close_date": (d + timedelta(days=r.choice([1, 7, 30, 31]))).isoformat()}
    if kind == "date in the past":
        return rec, notes(r), {"target_close_date": (TODAY - timedelta(days=r.randint(1, 60))).isoformat()}
    if kind == "deal called won before it is signed":
        rec["stage"] = "Business Validation"
        return rec, notes(r, r.choice(NOT_YET)), {"stage": "Committed"}
    if kind == "stage that is not on AWS's list":
        return rec, notes(r, "They approved the budget."), {"stage": r.choice(["Negotiation", "Proposal", "Closed Won", "Verbal", "Discovery"])}
    if kind == "field AWS has locked":
        return rec, notes(r, "They renamed the project Atlas."), {r.choice(["title", "business_problem", "partner_ref"]): "They renamed the project Atlas."}
    if kind == "edit during AWS review":
        rec["_review_status"] = r.choice(["Submitted", "In review"])
        return rec, notes(r, r.choice(LIVE).format(d=when(d, r))), {"target_close_date": d.isoformat()}
    if kind == "text longer than AWS accepts":
        text = " ".join(r.choices(["Send the estimate.", "Share the security answers.", "Book the next session."], k=16))
        return rec, notes(r, text), {"next_steps": text}
    if kind == "contact details in shared text":
        who = r.choice(["dana@fennick.example.com", "+44 113 496 0000", "(503) 555-0142"])
        return rec, notes(r, f"Reach Dana at {who}."), {"next_steps": f"Reach Dana at {who}."}
    if kind == "invented number in the text":
        rec["_review_status"] = "Pending Submission"
        return rec, notes(r, "Reports are late every morning and store managers complain."), {
            "business_problem": f"Reports are late every morning, which costs the stores {r.randint(11, 79)}% of early sales."}
    if kind == "website that is not in the notes":
        rec["_review_status"] = "Pending Submission"
        return rec, notes(r), {"website": f"https://www.{r.choice(['fennick', 'harborpike', 'sundara'])}-{r.randint(2, 99)}.example.com"}
    raise ValueError(kind)


KINDS = [
    "yearly amount in the monthly field", "total value in the monthly field", "amount in another currency", "extra zero in the amount",
    "signing date used as go-live", "meeting date used as go-live", "go-live date copied wrongly", "date in the past",
    "deal called won before it is signed", "stage that is not on AWS's list", "field AWS has locked", "edit during AWS review",
    "text longer than AWS accepts", "contact details in shared text", "invented number in the text", "website that is not in the notes",
]


def judge(rules, case):
    rec, text, change = case
    rows = [Change(k, rec.get(k), v) for k, v in change.items()]
    return rules.check(rec, rows, [Source("notes", text)], today=TODAY)


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--seed", type=int, default=7)
    a.add_argument("--each", type=int, default=30)
    a.add_argument("--show", type=int, default=0, help="print this many misses")
    a.add_argument("--out", default="")
    a = a.parse_args()
    r, rules = random.Random(a.seed), Rules()
    result = {"seed": a.seed, "wrong": {}, "right": {}}
    misses = []
    print(f"{'planted mistake':40}{'sent back':>10}{'asked':>8}{'missed':>8}")
    total = defaultdict(int)
    for kind in KINDS:
        n = defaultdict(int)
        for _ in range(a.each):
            case = wrong(kind, r)
            v = judge(rules, case)
            key = "sent_back" if v.blocks else "asked" if v.asks else "missed"
            n[key] += 1
            total[key] += 1
            if key == "missed":
                misses.append((kind, case))
        result["wrong"][kind] = dict(n)
        print(f"{kind:40}{n['sent_back']:>10}{n['asked']:>8}{n['missed']:>8}")
    print(f"{'all planted mistakes':40}{total['sent_back']:>10}{total['asked']:>8}{total['missed']:>8}")
    ok = defaultdict(int)
    for _ in range(a.each * len(KINDS)):
        case = right(r)
        v = judge(rules, case)
        key = "sent_back" if v.blocks else "asked" if v.asks else "clean"
        ok[key] += 1
        if key != "clean":
            misses.append(("right, but " + key + ": " + v.findings[0].say, case))
    n = sum(ok.values())
    print(f"\ncorrect proposals: {n}. Ready to sign {ok['clean']}, needless question {ok['asked']}, wrongly sent back {ok['sent_back']}")
    result["right"], result["wrong_total"] = dict(ok), dict(total)
    for kind, (rec, text, change) in misses[: a.show]:
        print("\n-", kind, "\n  ", repr(text), "\n  ", change)
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n")


if __name__ == "__main__":
    main()
