"""Check one proposed change against AWS's rules, your policy and your notes."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from . import facts
from .fields import FIELDS, as_amount, show

BLOCK, ASK = "block", "ask"


@dataclass
class Finding:
    rule: str
    severity: str
    field: str | None
    say: str  # for the person
    fix: str  # for the agent
    source: str = ""
    approver: str = ""
    final: bool = False  # nothing the agent resubmits can pass


@dataclass
class Backing:
    """Where a proposed value came from."""

    status: str  # found, record, missing, conflict, not_needed
    quote: str = ""
    note: str = ""
    source: str = ""


@dataclass
class Source:
    name: str
    text: str


@dataclass
class Change:
    field: str
    before: Any
    after: Any
    backing: Backing = field(default_factory=lambda: Backing("not_needed"))


@dataclass
class Verdict:
    state: str  # send_back, waiting
    findings: list[Finding]
    changes: list[Change]

    @property
    def blocks(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == BLOCK]

    @property
    def asks(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == ASK]

    @property
    def clean(self) -> bool:
        return not self.findings

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "findings": [asdict(f) for f in self.findings],
            "changes": [asdict(c) for c in self.changes],
        }


def load_yaml(name_or_path: str) -> dict[str, Any]:
    path = Path(name_or_path)
    if path.suffix in (".yaml", ".yml") and path.exists():
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    text = resources.files("countersign").joinpath("rulepacks", f"{name_or_path}.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


class Rules:
    def __init__(self, pack: str = "aws-co-sell", policy: str = "policy") -> None:
        self.pack = load_yaml(pack)
        self.policy = load_yaml(policy)

    def _src(self, key: str) -> str:
        return self.pack.get("sources", {}).get(key, "")

    # ------------------------------------------------------------- the check

    def check(
        self,
        record: dict[str, Any],
        changes: list[Change],
        sources: list[Source],
        *,
        unmapped: dict[str, Any] | None = None,
        today: date | None = None,
        pushes: int = 0,
        creating: bool = False,
    ) -> Verdict:
        today = today or date.today()
        out: list[Finding] = []
        out += self._locks(record, changes)
        if not any(f.final for f in out):
            for change in changes:
                out += self._shape(change)
            out += self._policy(record, changes, pushes)
            text = "\n".join(s.text for s in sources)
            for change in changes:
                out += self._evidence(change, record, sources, text, today, {c.field: c.after for c in changes})
            out += self._dependencies(record, changes)
            for key, value in (unmapped or {}).items():
                out.append(Finding(
                    "map.unknown", ASK, None,
                    f"The agent also wants to set “{key}” to “{str(value)[:80]}”. Countersign does not know this field, so nothing has checked it.",
                    f"Explain what {key} changes, or leave it out.",
                ))
        state = "send_back" if any(f.severity == BLOCK for f in out) else "waiting"
        return Verdict(state, out, changes)

    # ---------------------------------------------------------- AWS's own rules

    def _locks(self, record: dict[str, Any], changes: list[Change]) -> list[Finding]:
        status = record.get("_review_status")
        out: list[Finding] = []
        for lock in self.pack["locks"]:
            if status not in lock["review_status"]:
                continue
            src = self._src(lock["source"])
            if lock.get("all_fields"):
                return [Finding(lock["id"], BLOCK, None, lock["say"],
                                "Do not propose changes to this opportunity while AWS is reviewing it.", src, final=True)]
            for c in changes:
                label = FIELDS[c.field].label
                closed = "only_fields" in lock and c.field not in lock["only_fields"]
                fixed = c.field in lock.get("locked_fields", [])
                if closed or fixed:
                    say = lock["say"].replace("{field}", label)
                    out.append(Finding(lock["id"], BLOCK, c.field, say, f"Leave {label} unchanged. {say}", src))
        return out

    def _shape(self, c: Change) -> list[Finding]:
        kind, label, out = FIELDS[c.field].kind, FIELDS[c.field].label, []
        src = self._src("model")

        def block(rule: str, say: str, fix: str) -> None:
            out.append(Finding(rule, BLOCK, c.field, say, fix, src))

        allowed = self.pack["enums"].get(c.field)
        if allowed and c.after not in (None, "", []):
            for value in c.after if isinstance(c.after, list) else [c.after]:
                if str(value) not in allowed:
                    near = _closest(str(value), allowed)
                    hint = f" Did you mean “{near}”?" if near else ""
                    block("format.list", f"“{value}” is not on AWS's list for {label}.{hint}",
                          f"{label} must be one of AWS's listed values." + (f" Use {near}." if near else ""))
        if c.field in self.pack["lengths"] and isinstance(c.after, str):
            low, high = self.pack["lengths"][c.field]
            size = len(c.after)
            if size > high:
                block("format.length", f"{label} is {size} characters. AWS accepts at most {high}.",
                      f"Shorten {label} to {high} characters or fewer.")
            elif size < low:
                block("format.length", f"{label} is {size} characters. AWS needs at least {low}.",
                      f"Write {label} in at least {low} characters, using only facts from the notes.")
        if kind == "money":
            amount = as_amount(c.after)
            if amount is None or amount < 0:
                block("format.amount", f"“{c.after}” is not an amount.", f"{label} must be a plain number.")
        if c.field == "currency" and str(c.after).upper() not in self.pack["currencies"]:
            block("format.currency", f"AWS takes spend in USD or EUR, not {c.after}.",
                  "Convert the amount to USD and say which rate you used.")
        if kind == "date" and _as_date(c.after) is None:
            block("format.date", f"“{c.after}” is not a date in the form 2027-03-31.", f"Write {label} as YYYY-MM-DD.")
        return out

    def _dependencies(self, record: dict[str, Any], changes: list[Change]) -> list[Finding]:
        after = {c.field: c.after for c in changes}
        now = {**record, **after}
        out = []
        if after.get("stage") == "Closed Lost" and not now.get("closed_lost_reason"):
            out.append(Finding("depends.lost_reason", BLOCK, "stage",
                               "A lost deal needs a reason, and none is proposed.",
                               "Add a closed-lost reason from AWS's list, taken from the notes.", self._src("model")))
        return out

    # ------------------------------------------------------------- your policy

    def _policy(self, record: dict[str, Any], changes: list[Change], pushes: int) -> list[Finding]:
        out: list[Finding] = []
        pol = self.policy
        for c in changes:
            if c.field == "monthly_spend":
                old, new = as_amount(c.before), as_amount(c.after)
                limit = pol["spend_change"]["ask_above_percent"]
                if old and new is not None and abs(new - old) / old * 100 > limit:
                    pct = (new - old) / old * 100
                    out.append(Finding("policy.spend_change", ASK, c.field,
                                       f"Monthly spend changes by {pct:+.0f}%, from {show(c.field, old)} to {show(c.field, new)}. Your limit is {limit}%.",
                                       "", approver=pol["spend_change"]["approver"]))
            if c.field == "target_close_date":
                old_d, new_d = _as_date(c.before), _as_date(c.after)
                rule = pol["close_date"]
                if old_d and new_d and new_d > old_d:
                    days = (new_d - old_d).days
                    if days > rule["ask_if_moved_more_than_days"]:
                        out.append(Finding("policy.date_move", ASK, c.field,
                                           f"The close date moves {days} days later. Your limit is {rule['ask_if_moved_more_than_days']}.",
                                           "", approver=rule["approver"]))
                    if pushes >= rule["ask_after_pushes"]:
                        out.append(Finding("policy.date_pushes", ASK, c.field,
                                           f"This date has already been pushed back {pushes} times.", "", approver=rule["approver"]))
            if c.field == "stage" and c.before in facts.STAGE_ORDER and c.after in facts.STAGE_ORDER:
                a, b = facts.STAGE_ORDER.index(c.before), facts.STAGE_ORDER.index(c.after)
                rule = pol["stage"]
                if b - a > 1 and rule["ask_on_skip"]:
                    skipped = ", ".join(facts.STAGE_ORDER[a + 1 : b])
                    out.append(Finding("policy.stage_skip", ASK, "stage",
                                       f"The deal jumps from {c.before} to {c.after} and skips {skipped}.", "", approver=rule["approver"]))
                if b < a and rule["ask_on_step_back"]:
                    out.append(Finding("policy.stage_back", ASK, "stage",
                                       f"The deal moves back from {c.before} to {c.after}.", "", approver=rule["approver"]))
            if FIELDS[c.field].kind == "text" and pol["free_text"]["block_personal_data"]:
                # ISO dates and money look like phone numbers to a digit pattern, so take them out first.
                shared = re.sub(r"\b20\d\d-\d\d-\d\d\b|[$€₹£]\s?[\d,.]+", " ", str(c.after))
                for name, pattern in _PRIVATE.items():
                    if m := re.search(pattern, shared):
                        out.append(Finding("policy.private_data", BLOCK, c.field,
                                           f"{FIELDS[c.field].label} contains {name} (“{_mask(m.group())}”), and AWS staff can read this field.",
                                           f"Remove {name} from {FIELDS[c.field].label}."))
        return out

    # ------------------------------------------------------------ your evidence

    def _evidence(self, c: Change, record: dict[str, Any], sources: list[Source], text: str,
                  today: date, after: dict[str, Any]) -> list[Finding]:
        kind, label = FIELDS[c.field].kind, FIELDS[c.field].label
        if c.after in (None, "", []):
            c.backing = Backing("missing", note="The agent clears this field.")
            return [Finding("evidence.cleared", ASK, c.field, f"The agent empties {label}.", f"Keep {label} unless the notes say it is wrong.")]
        if kind == "money":
            return self._money(c, sources, text, after.get("currency") or record.get("currency"))
        if kind == "date":
            return self._date(c, sources, text, today)
        if c.field == "stage":
            return self._stage(c, sources, text)
        if kind == "text":
            return self._text(c, record, sources, text)
        if kind == "enums" or c.field in ("use_case", "industry", "closed_lost_reason"):
            # Categories are a judgement, so words in the notes can support them but not prove them.
            c.backing = Backing("not_needed", note="A category chosen from AWS's list. Read it as a judgement.")
            return []
        value = str(c.after).strip()
        probe = re.sub(r"^https?://(www\.)?|/$", "", value) if c.field == "website" else value
        hit = _locate(probe, text) or (_locate(_COUNTRIES.get(value.upper(), ""), text) if c.field == "country" else None)
        if hit:
            c.backing = _found(sources, text, *hit)
            return []
        c.backing = Backing("missing", note="Not in your notes.")
        extra = " The agent may have looked it up, so open it and check." if c.field == "website" else ""
        return [Finding("evidence.not_in_notes", ASK, c.field, f"{label} “{value[:80]}” is not in your notes.{extra}",
                        f"{label} is not in the notes. Leave it unchanged unless the notes give it.")]

    def _money(self, c: Change, sources: list[Source], text: str, currency: str | None) -> list[Finding]:
        amount = as_amount(c.after)
        if amount is None:
            return []
        label, seen = FIELDS[c.field].label, facts.find_money(text)
        near = lambda a, b: abs(a - b) <= max(1.0, 0.005 * max(a, b))  # noqa: E731
        monthly = [m for m in seen if m.monthly is not None and near(m.monthly, amount)]
        if monthly:
            m = next((x for x in monthly if x.about == "aws"), next((x for x in monthly if x.about is None), monthly[0]))
            c.backing = _found(sources, text, m.start, m.end)
            if m.period == "year":
                c.backing.note = f"{m.words} a year is {amount:,.0f} a month."
            if m.currency and currency and m.currency != str(currency).upper():
                c.backing.status = "conflict"
                return [Finding("evidence.currency", BLOCK, c.field,
                                f"The notes give this amount in {m.currency}, but the opportunity is in {currency}.",
                                f"The notes give {m.words} in {m.currency}. Convert it to {currency} and say which rate you used.")]
            others = [x for x in seen if x.monthly is not None and not near(x.monthly, amount)]
            rivals = [x for x in others if x.about not in ("other", "old") and not (m.about == "aws" and x.about != "aws")]
            if m.about in ("other", "old") or rivals:
                c.backing.status = "missing"
                also = " and ".join(dict.fromkeys(f"{x.monthly:,.0f}" for x in (rivals or others)[:3]))
                why = {"old": "comes from an older, quoted message", "other": "seems to be about something other than AWS spend"}.get(m.about or "")
                say = f"{amount:,.0f} a month {why}." if why else f"Your notes give more than one monthly amount: {amount:,.0f} and {also}."
                return [Finding("evidence.which_amount", ASK, c.field, say + (f" They also give {also}." if why and also else ""),
                                f"The notes give several amounts. {label} is the AWS spend only.")]
            return []
        for low, high in facts.money_ranges(text):
            if low.monthly is not None and high.monthly is not None and low.monthly <= amount <= high.monthly:
                c.backing = _found(sources, text, low.start, high.end)
                c.backing.note = f"The notes give a range, {low.monthly:,.0f} to {high.monthly:,.0f} a month."
                return []
        for m in seen:
            if near(m.amount, amount) and m.period in ("year", "total"):
                c.backing = _found(sources, text, m.start, m.end)
                c.backing.status = "conflict"
                if m.period == "year":
                    right = m.amount / 12
                    return [Finding("evidence.yearly_as_monthly", BLOCK, c.field,
                                    f"The notes give {m.words} a year. This field is per month, so it should be {right:,.0f}.",
                                    f"{label} is a monthly figure. The notes give {m.words} a year. Use {right:.0f}.", self._src("model"))]
                return [Finding("evidence.total_as_monthly", BLOCK, c.field,
                                f"The notes give {m.words} as a total, but this field is per month.",
                                f"{label} is a monthly figure and the notes only give a total of {m.words}. Leave it unchanged and ask for the monthly figure.",
                                self._src("model"))]
        stated = [m for m in seen if m.monthly is not None]
        if len(stated) == 1:
            m = stated[0]
            right = m.monthly or 0
            c.backing = _found(sources, text, m.start, m.end)
            c.backing.status = "conflict"
            return [Finding("evidence.amount_differs", BLOCK, c.field,
                            f"The notes support {right:,.0f} a month, not {amount:,.0f}.",
                            f"The notes give {m.words}, which is {right:.0f} a month. Use {right:.0f}.")]
        c.backing = Backing("missing", note="No matching amount in your notes.")
        return [Finding("evidence.no_amount", ASK, c.field, f"Nothing in your notes gives {amount:,.0f} a month.",
                        f"The notes give no monthly amount of {amount:.0f}. Leave {label} unchanged.")]

    def _date(self, c: Change, sources: list[Source], text: str, today: date) -> list[Finding]:
        day = _as_date(c.after)
        if day is None:
            return []
        label, seen = FIELDS[c.field].label, facts.find_dates(text, today)
        if day < today:
            c.backing = Backing("conflict", note="In the past.")
            return [Finding("format.date_past", BLOCK, c.field, f"{day.isoformat()} is in the past.",
                            f"{label} must be today or later.", self._src("model"))]
        live = [w for w in seen if w.about == "live" and not w.old]
        hits = [w for w in seen if w.covers(day)]
        good = [w for w in hits if w.about == "live"]
        if good:
            w = next((x for x in good if not x.old), good[0])
            c.backing = _found(sources, text, w.start, w.end)
            rivals = [x for x in live if not x.covers(day)]
            if w.old and rivals:
                c.backing.status = "conflict"
                return [Finding("evidence.old_date", BLOCK, c.field, f"{w.words} is the old go-live date. The notes now say {rivals[0].words}.",
                                f"{w.words} is the old date. Use {rivals[0].last.isoformat()}.")]
            if w.unclear:
                return [Finding("evidence.date_two_ways", ASK, c.field, f"{w.words} can be read two ways. Is {day:%-d %B %Y} right?",
                                f"{w.words} is ambiguous. Ask which date is meant.")]
            if rivals and w.exact and any(x.exact for x in rivals):
                c.backing.status = "missing"
                return [Finding("evidence.which_date", ASK, c.field, f"Your notes give more than one go-live date: {w.words} and {rivals[0].words}.",
                                "The notes give more than one go-live date. Ask which one is meant.")]
            return []
        if hits:
            w = hits[0]
            c.backing = _found(sources, text, w.start, w.end)
            if w.about is None:
                c.backing.status = "missing"
                extra = f" They put go-live at {live[0].words}." if live else ""
                return [Finding("evidence.date_unlabelled", ASK, c.field, f"Your notes mention {w.words}, but do not say it is the go-live date.{extra}",
                                f"The notes do not say that {w.words} is the go-live date.")]
            c.backing.status = "conflict"
            what = {"meet": "a meeting", "sign": "the signature"}.get(w.about, "something other than go-live")
            better = f" The notes put go-live at {live[0].words}." if live else ""
            use = f" Use {live[0].last.isoformat()}." if live else " Leave it unchanged and ask for the go-live date."
            return [Finding("evidence.wrong_event", BLOCK, c.field,
                            f"{w.words} is the date of {what}. This field is when the project goes live and AWS billing starts.{better}",
                            f"{label} is the go-live date, not the date of {what}.{use}", self._src("model"))]
        if live:
            w = live[0]
            c.backing = _found(sources, text, w.start, w.end)
            c.backing.status = "conflict"
            return [Finding("evidence.date_differs", BLOCK, c.field,
                            f"The notes put go-live at {w.words}, not {day.isoformat()}.",
                            f"The notes put go-live at {w.words}. Use {w.last.isoformat()}.")]
        c.backing = Backing("missing", note="No matching date in your notes.")
        return [Finding("evidence.no_date", ASK, c.field, f"Nothing in your notes gives {day.isoformat()}.",
                        f"The notes give no go-live date. Leave {label} unchanged.")]

    def _stage(self, c: Change, sources: list[Source], text: str) -> list[Finding]:
        signals = facts.stage_signals(text)
        if c.after in signals:
            c.backing = _found(sources, text, *signals[c.after])
            return []
        order = facts.STAGE_ORDER
        reached = max((order.index(s) for s in signals if s in order), default=-1)
        if c.after in order and reached > order.index(c.after):
            stage = order[reached]
            c.backing = _found(sources, text, *signals[stage])
            c.backing.note = f"The notes point further, to {stage}."
            return []
        if c.after in ("Committed", "Launched", "Closed Lost"):
            best = order[reached] if reached >= 0 else None
            c.backing = _found(sources, text, *signals[best]) if best else Backing("missing", note="No sign of this in your notes.")
            c.backing.status = "conflict" if best else "missing"
            proof = {"Committed": "a signed order or contract", "Launched": "a finished go-live", "Closed Lost": "the customer ending the project"}[c.after]
            tail = f" They support {best}." if best else ""
            return [Finding("evidence.stage_ahead", BLOCK if best else ASK, "stage",
                            f"{c.after} needs {proof}, and your notes do not say that happened.{tail}",
                            f"The notes do not show {proof}." + (f" Use {best}." if best and best != c.before else " Leave the stage unchanged."))]
        c.backing = Backing("missing", note="No clear sign of this stage in your notes.")
        return [Finding("evidence.stage_unclear", ASK, "stage", f"Your notes do not clearly show {c.after}.",
                        "Leave the stage unchanged unless the notes show what moved it.")]

    def _text(self, c: Change, record: dict[str, Any], sources: list[Source], text: str) -> list[Finding]:
        known = text + "\n" + "\n".join(str(v) for k, v in record.items() if not k.startswith("_") and v and k != c.field)
        known += "\n" + str(c.before or "")
        missing = [f for f in facts.hard_facts(str(c.after)) if not facts.appears(f, known)]
        label = FIELDS[c.field].label
        if not missing:
            c.backing = Backing("found", note="Every number and name in this text is in your notes or on the record.")
            return []
        listed = ", ".join(f"“{m}”" for m in missing[:6])
        c.backing = Backing("missing", note=f"Not in your notes: {listed}.")
        return [Finding("evidence.text_facts", ASK, c.field, f"{label} says {listed}. Your notes do not.",
                        f"Remove {listed} from {label}, or use only what the notes say.")]


# ------------------------------------------------------------------- helpers

_PRIVATE = {
    "an AWS access key": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "an email address": r"[\w.+-]+@[\w-]+\.[\w.]+\w",
    "a phone number": r"(?<![\w.])\+?\d[\d ()-]{8,}\d(?![\w%])",
}
_COUNTRIES = {
    "US": "United States", "GB": "United Kingdom", "DE": "Germany", "AT": "Austria", "CH": "Switzerland", "IN": "India",
    "FR": "France", "ES": "Spain", "NL": "Netherlands", "CA": "Canada", "JP": "Japan", "IE": "Ireland", "SE": "Sweden",
    "DK": "Denmark", "PL": "Poland", "BE": "Belgium", "PT": "Portugal", "MX": "Mexico", "KR": "South Korea", "NZ": "New Zealand",
}


def _mask(value: str) -> str:
    return value[:3] + "…" + value[-2:] if len(value) > 6 else "…"


def _as_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _closest(value: str, allowed: list[str]) -> str | None:
    import difflib

    lowered = {a.lower(): a for a in allowed}
    hit = difflib.get_close_matches(value.lower(), list(lowered), n=1, cutoff=0.55)
    if hit:
        return lowered[hit[0]]
    inside = [a for a in allowed if value.lower() in a.lower() or a.lower() in value.lower()]
    return inside[0] if len(inside) == 1 else None


def _locate(needle: str, text: str) -> tuple[int, int] | None:
    if not needle:
        return None
    pattern = r"\s+".join(re.escape(part) for part in needle.split())
    m = re.search(r"(?<!\w)" + pattern + r"(?!\w)", text, re.I)
    return (m.start(), m.end()) if m else None


def _found(sources: list[Source], text: str, start: int, end: int) -> Backing:
    offset = 0
    for s in sources:
        if offset <= start <= offset + len(s.text):
            return Backing("found", facts.quote_around(s.text, start - offset, end - offset), source=s.name)
        offset += len(s.text) + 1
    return Backing("found", facts.quote_around(text, start, end))


def message_for_agent(findings: list[Finding]) -> str:
    """One numbered list the agent can act on. Sent as the reason for a rejection."""
    lines, seen = [], set()
    for f in findings:
        if f.severity == BLOCK and f.fix and f.fix not in seen:
            seen.add(f.fix)
            lines.append(f"{len(lines) + 1}. {f.fix}")
    if any(f.final for f in findings):
        return "Not approved. " + lines[0][3:]
    return "Not approved. Please correct this and propose it again:\n" + "\n".join(lines)
