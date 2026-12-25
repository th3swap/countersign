"""Find money, dates and stage signals in call notes.

No language model is involved. The same notes always give the same answer, and
every match keeps the exact words it came from, so a reviewer can see them.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

# ---------------------------------------------------------------- sentences


def sentences(text: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for m in re.finditer(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])|\n+", text):
        if text[start:m.start()].strip():
            spans.append((start, m.start()))
        start = m.end()
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


def quote_around(text: str, start: int, end: int, limit: int = 190) -> str:
    for a, b in sentences(text):
        if a <= start < b:
            piece = text[a:b].strip()
            if len(piece) <= limit:
                return piece
            left = max(a, start - limit // 2)
            right = min(b, end + limit // 2)
            return ("…" if left > a else "") + text[left:right].strip() + ("…" if right < b else "")
    return text[max(0, start - 60) : end + 60].strip()


# -------------------------------------------------------------------- money

_CUR = {
    "$": "USD", "us$": "USD", "usd": "USD", "dollars": "USD", "dollar": "USD",
    "€": "EUR", "eur": "EUR", "euros": "EUR", "euro": "EUR",
    "₹": "INR", "inr": "INR", "rs": "INR", "rs.": "INR", "rupees": "INR",
    "£": "GBP", "gbp": "GBP", "pounds": "GBP",
}
_MULT = {
    "k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "mm": 1e6, "million": 1e6,
    "bn": 1e9, "billion": 1e9, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "crore": 1e7, "crores": 1e7, "cr": 1e7,
}
_MONEY = re.compile(
    r"(?P<pre>us\$|usd|eur|inr|gbp|rs\.?|[$€₹£])?\s?"
    r"(?P<num>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d{1,3}(?:\.\d{3})+(?!\d)|\d{1,3}(?:[ \u00a0]\d{3})+(?!\d)|\d+(?:\.\d+)?)"
    r"\s?(?P<mult>k|mn|mm|m|bn|thousand|million|billion|lakhs?|lac|crores?|cr)?(?![a-z0-9%])"
    r"(?:\s?(?P<post>usd|eur|inr|gbp|dollars?|euros?|rupees|pounds)\b)?",
    re.I,
)
_MONTH = r"per month|a month|each month|every month|monthly|/\s?month|/\s?mo\b|p\.?m\.?\b(?!\s*(?:ist|call))|mrr|pro monat|im monat|monatlich"
_YEAR = r"per year|a year|each year|every year|per annum|annual(?:ly|ised|ized)?|yearly|/\s?year|/\s?yr|p\.a\.|arr|pro jahr|im jahr|jährlich"
_TOTAL = r"in total|total(?: contract)? value|tcv|one[- ]off|one[- ]time|over (?:the )?(?:\w+ )?(?:years?|months?)|contract value|lump sum"


@dataclass(frozen=True)
class Money:
    amount: float
    currency: str | None
    period: str | None  # month, year, total or None
    start: int
    end: int
    words: str
    about: str | None = None  # aws, other or old, when the words around it say so

    @property
    def monthly(self) -> float | None:
        if self.period == "month":
            return self.amount
        if self.period == "year":
            return self.amount / 12
        return None


def find_money(text: str) -> list[Money]:
    out = []
    for m in _MONEY.finditer(text):
        pre, post, mult = m.group("pre"), m.group("post"), m.group("mult")
        after = text[m.end() : m.end() + 34].lower()
        before = text[max(0, m.start() - 60) : m.start()].lower()
        # Stay inside the clause: a comma or full stop ends the reach of a period word.
        after_clause = re.split(r"[;.,\n]\s|\n", after)[0]
        before_clause = re.split(r"[;.,\n]\s|\n|\band\b|\bbut\b", before)[-1]
        period = None
        for name, pattern in (("month", _MONTH), ("year", _YEAR), ("total", _TOTAL)):
            if re.search(pattern, after_clause):
                period = name
                break
        if period is None:
            for name, pattern in (("month", _MONTH), ("year", _YEAR), ("total", _TOTAL)):
                if re.search(pattern, before_clause):
                    period = name
                    break
        currency = _CUR.get((pre or post or "").lower())
        if currency is None and not (mult and period):
            continue
        digits = re.sub(r"[ \u00a0]", "", m.group("num"))
        # 9.500 with exactly three digits after the dot is how German notes write 9,500.
        digits = digits.replace(".", "") if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", digits) and not mult else digits.replace(",", "")
        amount = float(digits) * _MULT.get((mult or "").lower(), 1)
        out.append(Money(amount, currency, period, m.start(), m.end(), text[m.start() : m.end()].strip(), _money_context(text, m.start(), m.end())))
    # "between $8,000 and $10,000 a month": the first amount shares the second one's unit.
    for i, (a, b) in enumerate(zip(out, out[1:])):
        if a.period is None and b.period and re.fullmatch(r"\s*(?:and|to|or|-|–)\s*", text[a.end : b.start]):
            out[i] = Money(a.amount, a.currency or b.currency, b.period, a.start, a.end, a.words, a.about)
    return out


def money_ranges(text: str) -> list[tuple[Money, Money]]:
    seen = find_money(text)
    return [(a, b) for a, b in zip(seen, seen[1:]) if a.period == b.period and re.fullmatch(r"\s*(?:and|to|or|-|–)\s*", text[a.end : b.start])]


_OTHER = r"\b(?:current(?:ly)?|today they|existing|hosting|our (?:services|fees?|work|rate)|services|consulting|support fee|competitor|azure|google|gcp|oracle|used to|previous(?:ly)?|last year|they pay|paying)\b"


def _money_context(text: str, start: int, end: int) -> str | None:
    line = text[text.rfind("\n", 0, start) + 1 : start]
    if line.lstrip().startswith(">"):
        return "old"
    left = re.split(r"[.;\n]\s|\n|, (?:our|and|but|plus)\b", text[max(0, start - 90) : start])[-1]
    right = re.split(r"[.;,\n](?:\s|$)", text[end : end + 60])[0]
    clause = (left + " " + right).lower()
    if re.search(r"\baws\b", clause):
        return "aws"
    return "other" if re.search(_OTHER, clause) else None


# -------------------------------------------------------------------- dates

_MONTHS = {n.lower(): i for i, n in enumerate(calendar.month_name) if n}
_MONTHS |= {n.lower(): i for i, n in enumerate(calendar.month_abbr) if n}
_MONTHS["sept"] = 9
_MONTHS |= {"januar": 1, "februar": 2, "märz": 3, "mai": 5, "juni": 6, "juli": 7, "oktober": 10, "dezember": 12}
_MN = "(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b\.?"
_WHEN_WORDS = {
    "live": r"go[- ]?live|go[- ]lives|goes live|going live|\blive\b|in production|into production|to production|production by|cut[- ]?over|launch|roll[- ]?out|complete the migration|finish|produktiv",
    "sign": r"\bsign|signature|contract|\bpo\b|purchase order|\bsow\b|paperwork",
    "other": r"kick[- ]?off|start(?:s|ing)?\b|begin|training|invoice|\bbill|expire|renew|freeze|since|review|test",
    "meet": r"\bcall\b|meet|met\b|demo|workshop|follow[- ]?up|speak|spoke|send|sent|review on|catch up|session",
}


@dataclass(frozen=True)
class When:
    first: date
    last: date
    about: str | None  # live, sign, meet, other or None
    start: int
    end: int
    words: str
    old: bool = False  # "was 15 February", "moved from March"
    unclear: bool = False  # 03/04/2027 can be read two ways

    def covers(self, day: date) -> bool:
        return self.first <= day <= self.last

    @property
    def exact(self) -> bool:
        return self.first == self.last


def _month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def _roll(month: int, ref: date) -> int:
    return ref.year if month >= ref.month else ref.year + 1


def find_dates(text: str, ref: date) -> list[When]:
    hits: list[tuple[int, int, date, date]] = []
    taken: list[tuple[int, int]] = []
    unclear: set[int] = set()

    def add(m: re.Match[str], first: date, last: date) -> None:
        if all(m.end() <= a or m.start() >= b for a, b in taken):
            taken.append((m.start(), m.end()))
            hits.append((m.start(), m.end(), first, last))

    def safe(y: int, mo: int, d: int) -> date | None:
        try:
            return date(y, mo, d)
        except ValueError:
            return None

    for m in re.finditer(r"\b(20\d\d)-(\d\d)-(\d\d)\b", text):
        if d := safe(int(m[1]), int(m[2]), int(m[3])):
            add(m, d, d)
    for m in re.finditer(r"\b(\d{1,2})[/.](\d{1,2})[/.](20\d\d)\b", text):
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        day_first, month_first = safe(y, b, a), safe(y, a, b)
        if day_first or month_first:
            add(m, day_first or month_first, day_first or month_first)  # type: ignore[arg-type]
            if day_first and month_first and day_first != month_first and "/" in m.group():
                unclear.add(m.start())
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th|\.)?(?: of)? " + _MN + r",?(?: (20\d\d))?", text, re.I):
        mo = _MONTHS[m[2].lower()]
        if d := safe(int(m[3]) if m[3] else _roll(mo, ref), mo, int(m[1])):
            add(m, d, d)
    for m in re.finditer(r"\b" + _MN + r" (\d{1,2})(?:st|nd|rd|th)?\b(?!\d)(?:,? (20\d\d))?", text, re.I):
        mo = _MONTHS[m[1].lower()]
        if d := safe(int(m[3]) if m[3] else _roll(mo, ref), mo, int(m[2])):
            add(m, d, d)
    part = r"(?:(end|close|middle|mid|start|beginning|early|late)(?: of)?[- ](?:the )?)?"
    for m in re.finditer(r"\b" + part + r"q([1-4])(?: (?:of )?(20\d\d))?\b", text, re.I):
        q = int(m[2])
        y = int(m[3]) if m[3] else (ref.year if q >= (ref.month + 2) // 3 else ref.year + 1)
        first, last = date(y, 3 * q - 2, 1), _month_end(y, 3 * q)
        word = (m[1] or "").lower()
        if word in ("end", "close", "late"):
            first = last - timedelta(days=20)
        elif word in ("start", "beginning", "early"):
            last = first + timedelta(days=30)
        add(m, first, last)
    for m in re.finditer(r"\b" + part + _MN + r"(?: (20\d\d))?\b", text, re.I):
        if m[2].lower() == "may" and m[2] != "May":
            continue  # "may" the verb
        mo = _MONTHS[m[2].lower()]
        y = int(m[3]) if m[3] else _roll(mo, ref)
        first, last = date(y, mo, 1), _month_end(y, mo)
        word = (m[1] or "").lower()
        if word in ("end", "close", "late"):
            first = last - timedelta(days=9)
        elif word in ("mid", "middle"):
            first, last = date(y, mo, 10), date(y, mo, 20)
        elif word in ("start", "beginning", "early"):
            last = date(y, mo, 10)
        add(m, first, last)

    count = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8, "ten": 10, "twelve": 12}
    number = r"(\d{1,2}|" + "|".join(count) + r")"
    for m in re.finditer(r"\b(?:in |within )?" + number + r" (week|month)s?(?: from (?:today|now)| time)?\b", text, re.I):
        if not re.match(r"(?:in|within) ", m.group(), re.I) and not re.search(r"from|time", m.group(), re.I):
            continue
        n = int(m[1]) if m[1].isdigit() else count[m[1].lower()]
        end = ref + timedelta(days=round(n * (7 if m[2].lower() == "week" else 30.44)))
        slack = 3 if m[2].lower() == "week" else 10
        add(m, end - timedelta(days=slack), end + timedelta(days=slack))
    for m in re.finditer(r"\b(?:end of (?:the |this )?year|year[- ]end)\b", text, re.I):
        add(m, date(ref.year, 12, 11), date(ref.year, 12, 31))

    out = []
    spans = sentences(text)
    for a, b, first, last in sorted(hits):
        s, e = next(((x, y) for x, y in spans if x <= a < y), (0, len(text)))
        best: tuple[int, str] | None = None
        for about, pattern in _WHEN_WORDS.items():
            for k in re.finditer(pattern, text[s:e], re.I):
                ks, ke = s + k.start(), s + k.end()
                gap = a - ke if ke <= a else ks - b
                # A word before the date usually governs it, so words after cost more.
                cost = gap if ke <= a else gap * 2 + 6
                if gap >= 0 and (best is None or cost < best[0]):
                    best = (cost, about)
        old = bool(re.search(r"(?:\bwas|were|originally|moved from|slipped from|pushed from|instead of|not|no longer|used to be)\W+(?:\w+\W+){0,2}$", text[max(0, a - 40) : a], re.I))
        out.append(When(first, last, best[1] if best else None, a, b, text[a:b].strip(), old, a in unclear))
    return out


# ------------------------------------------------------------------- stages

STAGE_ORDER = ["Prospect", "Qualified", "Technical Validation", "Business Validation", "Committed", "Launched"]
_STAGE_SIGNALS: dict[str, str] = {
    "Launched": r"went live|is live|are live|now live|in production since|running in production|cut over (?:is )?(?:done|complete)|launched (?:on|last|this)|\bcut over (?:on|last|this|yesterday)",
    "Committed": r"signed (?:the |our |an? )?(?:sow|contract|order|agreement|po)|(?:sow|contract|po|agreement|purchase order) (?:is |was |has been |came back )?(?:signed|issued|received)|received (?:the |their )?(?:po|purchase order)",
    "Business Validation": r"(?:budget|pricing|commercials?|business case|quote|proposal) (?:is |was |has been |were |got )?(?:approved|agreed|accepted|signed off)|approved (?:the |our )?(?:budget|pricing|business case|quote|proposal)|(?:with|in) (?:procurement|legal)|negotiat",
    "Technical Validation": r"\bpoc\b|proof of concept|pilot|technical (?:review|validation|deep dive)|architecture (?:review|session|agreed)|tested|benchmark",
    "Qualified": r"confirmed (?:the |their )?(?:need|budget|interest|project)|has (?:a )?budget|qualified|decision[- ]maker|want(?:s)? to (?:move|migrate|replace)",
    "Prospect": r"first (?:call|meeting)|intro(?:ductory)? call|early conversation|exploring",
    "Closed Lost": r"(?:went|going|gone|chose|picked) with (?:a |another |google|azure|microsoft|oracle)|chose (?:google|azure|microsoft|oracle|another)|lost (?:the |this )?(?:deal|project)|project (?:is |was |has been )?(?:cancell?ed|shelved)|no longer (?:going ahead|proceeding)|decided (?:to stay|against|not to)|staying (?:on|with) (?:azure|google|gcp|oracle|their)|not (?:moving|going) (?:forward|ahead)",
}
_NEGATION = re.compile(r"\b(?:not|n't|no|never|yet to|before|until|once|if|when|waiting|awaiting|expect(?:s|ed)?|hopes?|plans?|will|would|should|might|may|could|to be)\b[^.;]{0,40}$", re.I)


_PARTIAL = re.compile(r"\b(?:pilot|poc|proof of concept|trial|test|demo|staging|sandbox|phase (?:1|one)|first (?:site|store|team|phase))\b[^.;]{0,40}$", re.I)


def stage_signals(text: str) -> dict[str, tuple[int, int]]:
    """Stages the notes state as done. 'Once the SOW is signed' is a plan, not a signal."""
    found: dict[str, tuple[int, int]] = {}
    for stage, pattern in _STAGE_SIGNALS.items():
        for m in re.finditer(pattern, text, re.I):
            clause = re.split(r"[.;\n]", text[max(0, m.start() - 60) : m.start()])[-1]
            if stage in ("Committed", "Launched", "Business Validation", "Closed Lost") and _NEGATION.search(clause):
                continue
            if stage == "Launched" and _PARTIAL.search(clause):
                continue  # a pilot going live is not the project going live
            found.setdefault(stage, (m.start(), m.end()))
    return found


# --------------------------------------------------------- facts in free text

_SAFE_WORDS = set(
    """a an and are as at by for from has have in into is it its of on or our that the their them they this to was
    we will with customer partner aws amazon cloud data team project migration business current existing new
    api apis sla crm erp etl sap sql it i sow poc po q1 q2 q3 q4 usd eur inr gbp ai ml bi hr kpi""".split()
)
_SERVICES = set(
    """redshift s3 ec2 rds aurora lambda glue athena bedrock sagemaker quicksight quick dynamodb eks ecs fargate kinesis
    msk emr cloudfront cloudwatch iam vpc outposts connect lex textract comprehend kendra opensearch step functions
    eventbridge sns sqs lake formation dms snowball fsx efs ebs waf guardduty backup direct""".split()
)


def hard_facts(text: str) -> list[str]:
    """Numbers, links, addresses and names in a sentence: the parts that can be wrong."""
    facts: list[str] = []
    masked = text
    for pattern in (r"https?://\S+|\bwww\.\S+", r"[\w.+-]+@[\w-]+\.[\w.]+"):
        for m in re.finditer(pattern, masked):
            facts.append(m.group().rstrip(".,;)"))
        masked = re.sub(pattern, " ", masked)
    for m in re.finditer(r"(?<![\w.])\d[\d,]*(?:\.\d+)?\s?(?:%|percent|[kmb]\b|tb\b|gb\b|pb\b)?", masked, re.I):
        facts.append(m.group().strip().rstrip(",."))
    for a, b in sentences(masked):
        words = list(re.finditer(r"[A-Za-z][\w&'’-]*", masked[a:b]))
        for i, w in enumerate(words):
            token = w.group()
            bare = re.sub(r"['’]s$", "", token)
            low = bare.lower()
            if i == 0 or not token[0].isupper() or low in _SAFE_WORDS or low in _SERVICES or low in _MONTHS:
                continue
            facts.append(bare)
    return list(dict.fromkeys(facts))


def _loose(text: str) -> str:
    return re.sub(r"[^a-z0-9%@.]+", " ", text.lower().replace(",", "").replace("percent", "%").replace(" %", "%"))


def appears(fact: str, haystack: str) -> bool:
    needle = _loose(fact).strip(" .")
    if not needle:
        return True
    hay = _loose(haystack)
    if re.search(r"(?<![a-z0-9.])" + re.escape(needle) + r"(?![a-z0-9])", hay):
        return True
    if (m := re.fullmatch(r"(\d+(?:\.\d+)?)\s?([kmb])", needle)) :
        value = float(m[1]) * {"k": 1e3, "m": 1e6, "b": 1e9}[m[2]]
        return any(abs(x.amount - value) < 1 for x in find_money(haystack)) or f"{value:.0f}" in hay
    if re.fullmatch(r"\d+(?:\.\d+)?", needle):
        return any(abs(x.amount - float(needle)) < 0.5 for x in find_money(haystack))
    return False
