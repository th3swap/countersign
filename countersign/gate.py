"""The gate: every write the agent proposes is checked here before a person sees it.

    you  ->  agent  ->  gate  -> sent back to the agent with reasons (at most N times)
                             -> waiting for a person, with evidence for every value
    person approves  ->  record is read again  ->  agent writes  ->  record is read back

Nothing in this file can approve a write by itself. `decide` needs a named person,
and the model-facing server (mcp_server.py) does not expose it.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .fields import FIELDS, flatten_opportunity, read_parameters, same_value, show
from .ledger import Ledger
from .records import Records
from .rules import ASK, Change, Finding, Rules, Source, Verdict, message_for_agent
from .transport import Agent, AgentError, text_of

SESSION_HOURS = 48  # Partner Central agent sessions expire 48 hours after they start.

WAITING, SENT_BACK, APPROVED, REJECTED, FAILED, EXPIRED = "waiting", "sent_back", "approved", "rejected", "failed", "expired"


class NotAllowed(RuntimeError):
    """The decision was refused. The message says why, in words for the person."""


@dataclass
class Outcome:
    proposals: list[dict[str, Any]]
    agent_text: str
    sent_back: int


class Gate:
    def __init__(self, agent: Agent, records: Records, home: str | Path, rules: Rules | None = None, *, today: date | None = None) -> None:
        self.agent, self.records, self.rules = agent, records, rules or Rules()
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.ledger = Ledger(self.home / "audit.jsonl")
        self._today = today
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.home / "queue.db", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute(
            """create table if not exists proposals(
                id integer primary key autoincrement, created text, state text, opportunity text, company text, session text,
                tool_use text, tool text, params text, verdict text, unmapped text, sources text, request text, round integer,
                seen_modified text, decided_by text, decided_at text, comment text, result text)"""
        )
        self._db.commit()

    @property
    def today(self) -> date:
        return self._today or date.today()

    # ------------------------------------------------------- asking the agent

    def ask(self, request: str, sources: list[Source] | None = None, *, opportunity: str | None = None,
            session: str | None = None) -> Outcome:
        """Send a request and its notes to the agent, and gate whatever it proposes."""
        sources = sources or []
        body = request.strip()
        if opportunity:
            body += f"\n\nOpportunity: {opportunity}"
        for s in sources:
            body += f"\n\n--- {s.name} ---\n{s.text.strip()}"
        if sources:
            body += "\n\nUse only what these notes say. If a value is not in them, leave the field unchanged."
        self.ledger.add("you", "asked", None, request=request, opportunity=opportunity, notes=[s.name for s in sources])
        reply = self.agent.send([{"type": "text", "text": body}], session)
        return self._settle(reply, request, sources, opportunity)

    def _settle(self, reply: dict[str, Any], request: str, sources: list[Source], opportunity: str | None) -> Outcome:
        limit = int(self.rules.policy["agent"]["max_send_backs"])
        waiting: list[dict[str, Any]] = []
        sent_back = 0
        while reply["status"] == "requires_approval":
            asks = [b for b in reply["content"] if b.get("type") == "tool_approval_request"]
            if not asks or not all(a.get("toolUseId") for a in asks):
                raise AgentError(-32600, "The agent asked for an approval in a form Countersign cannot read, so nothing was approved")
            answers = []
            for ask in asks:
                row, verdict = self._judge(ask, reply["sessionId"], request, sources, opportunity, sent_back)
                final = any(f.final for f in verdict.findings)
                if verdict.state == "send_back" and (final or sent_back < limit):
                    message = message_for_agent(verdict.findings)
                    self._update(row, state=SENT_BACK, comment=message)
                    self.ledger.add("gate", "sent back", row, reasons=[f.rule for f in verdict.blocks], message=message)
                    answers.append({"type": "tool_approval_response", "toolUseId": ask["toolUseId"], "decision": "reject", "message": message})
                else:
                    if verdict.state == "send_back":
                        self.ledger.add("gate", "gave up", row, note=f"Still wrong after {sent_back} corrections. A person has to look.")
                    waiting.append(self.get(row))
            if not answers:
                break  # everything left is waiting for a person
            sent_back += 1
            reply = self.agent.send(answers, reply["sessionId"])
        if reply["status"] == "error":
            self.ledger.add("agent", "error", None, text=text_of(reply))
        return Outcome(waiting, text_of(reply), sent_back)

    def _judge(self, ask: dict[str, Any], session: str, request: str, sources: list[Source], opportunity: str | None,
               round_: int) -> tuple[int, Verdict]:
        params = ask.get("parameters") or {}
        opp, known, unknown = read_parameters(params)
        opp = opp or opportunity
        record = flatten_opportunity(self.records.get(opp)) if opp else {}
        changes = [Change(k, record.get(k), v) for k, v in known.items() if not same_value(k, record.get(k), v)]
        verdict = self.rules.check(record, changes, sources, unmapped=unknown, today=self.today, pushes=self._pushes(opp), creating=not opp)
        _flag_empty(verdict, ask.get("toolName", ""))
        with self._lock:
            cur = self._db.execute(
                """insert into proposals(created,state,opportunity,company,session,tool_use,tool,params,verdict,unmapped,sources,request,round,seen_modified)
                   values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_now(), WAITING, opp, record.get("company") or known.get("company"), session, ask["toolUseId"], ask.get("toolName", ""),
                 _js(params), _js(verdict.as_dict()), _js(unknown), _js([s.__dict__ for s in sources]), request, round_, record.get("_last_modified", "")),
            )
            self._db.commit()
        row = int(cur.lastrowid or 0)
        self.ledger.add("agent", "proposed", row, tool=ask.get("toolName"), opportunity=opp,
                        changes={c.field: [c.before, c.after] for c in changes})
        self.ledger.add("gate", "checked", row, state=verdict.state, rules=[f"{f.severity}:{f.rule}" for f in verdict.findings])
        return row, verdict

    def _pushes(self, opportunity: str | None) -> int:
        """How often an approved change has already moved this deal's close date later."""
        count = 0
        for r in self._db.execute("select verdict from proposals where opportunity=? and state=?", (opportunity, APPROVED)):
            for c in json.loads(r["verdict"])["changes"]:
                if c["field"] == "target_close_date" and c["before"] and str(c["after"]) > str(c["before"]):
                    count += 1
        return count

    # --------------------------------------------------------- a person decides

    def decide(self, proposal: int, decision: str, person: str, *, comment: str = "", checked: list[str] | None = None) -> dict[str, Any]:
        """Approve or reject. Approving needs a name and a tick for every open question."""
        with self._lock:
            p = self.get(proposal)
            person = person.strip()
            if not person:
                raise NotAllowed("Write your name first. The record has to show who decided.")
            if p["state"] != WAITING:
                raise NotAllowed(f"This proposal is already {p['state'].replace('_', ' ')}.")
            if p["expires_in_hours"] <= 0:
                self._update(proposal, state=EXPIRED)
                self.ledger.add("gate", "expired", proposal)
                raise NotAllowed("Partner Central closed this session after 48 hours. Ask the agent again.")
            if decision == "reject":
                reason = comment.strip() or "A person rejected this change."
                reply = self.agent.send([_answer(p, "reject", reason)], p["session"])
                self._close(proposal, REJECTED, person, reason, text_of(reply))
                self._fingerprint(p)
                return self.get(proposal)
            if decision != "approve":
                raise NotAllowed("Choose approve or reject.")

            fresh = flatten_opportunity(self.records.get(p["opportunity"])) if p["opportunity"] else {}
            verdict = self._recheck(p, fresh)
            if verdict.blocks:
                self._update(proposal, verdict=_js(verdict.as_dict()))
                raise NotAllowed("This cannot be approved: " + verdict.blocks[0].say)
            if p["opportunity"] and fresh.get("_last_modified", "") != p["seen_modified"]:
                self._update(proposal, verdict=_js(verdict.as_dict()), seen_modified=fresh["_last_modified"])
                self.ledger.add("gate", "record changed", proposal, was=p["seen_modified"], now=fresh["_last_modified"])
                raise NotAllowed("Someone changed this opportunity since the check. The list now shows the new values. Look again, then approve.")
            open_ = [f"{f.rule}:{f.field or ''}" for f in verdict.asks if f"{f.rule}:{f.field or ''}" not in set(checked or [])]
            if open_:
                raise NotAllowed(f"Tick the {len(open_)} open question{'s' if len(open_) > 1 else ''} first.")

            self.ledger.add(person, "approved", proposal, ticked=checked or [], comment=comment)
            reply = self.agent.send([_answer(p, "approve")], p["session"])
            if reply["status"] == "error":
                self._close(proposal, FAILED, person, comment, text_of(reply) or "Partner Central refused the write.", log=False)
                self.ledger.add("agent", "write failed", proposal, text=text_of(reply))
                return self.get(proposal)
            problems = self._read_back(p, verdict)
            self._close(proposal, FAILED if problems else APPROVED, person, comment, "; ".join(problems) or "Written and read back.", log=False)
            self.ledger.add("gate", "read back", proposal, ok=not problems, problems=problems)
            self._fingerprint(p)
            return self.get(proposal)

    def _fingerprint(self, p: dict[str, Any]) -> None:
        """Tie our record to AWS's own session history, which AWS deletes after 48 hours."""
        try:
            history = self.agent.session(p["session"])
        except Exception as e:  # the decision stands even if the history cannot be read
            self.ledger.add("gate", "no session history", p["id"], why=type(e).__name__)
            return
        digest = hashlib.sha256(json.dumps(history, sort_keys=True, default=str).encode()).hexdigest()
        self.ledger.add("gate", "session history", p["id"], session=p["session"], events=history.get("eventCount"), sha256=digest)

    def _recheck(self, p: dict[str, Any], record: dict[str, Any]) -> Verdict:
        _, known, unknown = read_parameters(p["params"])
        changes = [Change(k, record.get(k), v) for k, v in known.items() if not same_value(k, record.get(k), v)]
        verdict = self.rules.check(record, changes, [Source(**s) for s in p["sources"]], unmapped=unknown, today=self.today,
                                   pushes=self._pushes(p["opportunity"]), creating=not p["opportunity"])
        _flag_empty(verdict, p["tool"])
        return verdict

    def _read_back(self, p: dict[str, Any], verdict: Verdict) -> list[str]:
        if not p["opportunity"]:
            return []
        after = flatten_opportunity(self.records.get(p["opportunity"]))
        return [f"{FIELDS[c.field].label} should be {show(c.field, c.after)} but reads {show(c.field, after.get(c.field))}"
                for c in verdict.changes if not same_value(c.field, after.get(c.field), c.after)]

    # -------------------------------------------------------------- the queue

    def get(self, proposal: int) -> dict[str, Any]:
        row = self._db.execute("select * from proposals where id=?", (proposal,)).fetchone()
        if row is None:
            raise NotAllowed(f"There is no proposal {proposal}.")
        p = dict(row)
        for k in ("params", "verdict", "unmapped", "sources"):
            p[k] = json.loads(p[k] or "null")
        ends = datetime.fromisoformat(p["created"]) + timedelta(hours=SESSION_HOURS)
        p["expires_in_hours"] = round((ends - datetime.now(timezone.utc)).total_seconds() / 3600, 1)
        p["open_questions"] = sum(1 for f in p["verdict"]["findings"] if f["severity"] == "ask")
        p["blocked"] = any(f["severity"] == "block" for f in p["verdict"]["findings"])
        return p

    def queue(self, state: str | None = WAITING) -> list[dict[str, Any]]:
        sql, args = ("select id from proposals where state=? order by id", (state,)) if state else ("select id from proposals order by id", ())
        return [self.get(r["id"]) for r in self._db.execute(sql, args).fetchall()]

    def _update(self, proposal: int, **values: Any) -> None:
        with self._lock:
            sets = ",".join(f"{k}=?" for k in values)
            self._db.execute(f"update proposals set {sets} where id=?", (*values.values(), proposal))
            self._db.commit()

    def _close(self, proposal: int, state: str, person: str, comment: str, result: str, log: bool = True) -> None:
        self._update(proposal, state=state, decided_by=person, decided_at=_now(), comment=comment, result=result)
        if log:
            self.ledger.add(person, state, proposal, comment=comment)


def _flag_empty(verdict: Verdict, tool: str) -> None:
    """A request that shows nothing to compare must not look like a clean change."""
    if not verdict.changes and not verdict.findings:
        verdict.findings.append(Finding(
            "map.no_values", ASK, None,
            f"The agent asks to run “{tool or 'a tool'}” and shows no new value, so there is nothing to compare with your notes.", ""))


def _answer(p: dict[str, Any], decision: str, message: str = "") -> dict[str, Any]:
    block = {"type": "tool_approval_response", "toolUseId": p["tool_use"], "decision": decision}
    return {**block, "message": message} if message else block


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _js(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
