"""A stand-in for Partner Central, so the gate can run with no AWS account.

This is NOT AWS. The "agent" follows a script and then obeys corrections word for
word. What is real: the message shapes from AWS's Tools Reference, the update locks
from AWS's developer guide, and AWS's own request model, which botocore checks on
every write.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, Iterator

import yaml

from .fields import FIELDS, as_amount, flatten_opportunity, read_parameters
from .rules import load_yaml
from .transport import AgentError

_LABELS = {f.label.lower(): name for name, f in FIELDS.items()}


def demo_script() -> dict[str, Any]:
    return yaml.safe_load(resources.files("countersign").joinpath("demo.yaml").read_text(encoding="utf-8"))


def _opportunity(row: dict[str, Any], modified: datetime) -> dict[str, Any]:
    address = {"CountryCode": row.get("country"), "StateOrRegion": row.get("state"), "City": row.get("city"), "PostalCode": row.get("postal_code")}
    return {
        "Id": row["id"], "Catalog": "Sandbox", "LastModifiedDate": modified.isoformat(),
        "Customer": {"Account": {"CompanyName": row["company"], "WebsiteUrl": row.get("website"), "Industry": row.get("industry"),
                                 "Address": {k: v for k, v in address.items() if v}}},
        "Project": {"Title": row.get("title"), "CustomerBusinessProblem": row.get("business_problem"),
                    "ExpectedCustomerSpend": [{"Amount": str(row.get("monthly_spend", 0)), "CurrencyCode": row.get("currency", "USD"),
                                               "Frequency": "Monthly", "TargetCompany": "AWS"}]},
        "LifeCycle": {"Stage": row.get("stage"), "TargetCloseDate": str(row.get("target_close_date")), "NextSteps": row.get("next_steps"),
                      "ReviewStatus": row.get("review_status"), "ReviewComments": row.get("review_comments")},
    }


class SimulatedPartnerCentral:
    """Implements both protocols the gate needs: Agent and Records."""

    catalog = "Sandbox"

    def __init__(self, script: dict[str, Any] | None = None) -> None:
        self.script = script or demo_script()
        self._clock = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)
        self.rows = {r["id"]: r for r in self.script["opportunities"]}
        self.store = {r["id"]: _opportunity(r, self._tick()) for r in self.script["opportunities"]}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.writes: list[dict[str, Any]] = []
        self.locks = load_yaml("aws-co-sell")["locks"]
        self._validator, self._shape = _aws_request_model()
        self._mutex = threading.RLock()

    def _tick(self) -> datetime:
        self._clock += timedelta(minutes=7)
        return self._clock

    # ---------------------------------------------------------------- records

    def get(self, opportunity: str) -> dict[str, Any]:
        if opportunity not in self.store:
            raise AgentError(-32602, f"Opportunity {opportunity} not found")
        return copy.deepcopy(self.store[opportunity])

    def all(self) -> Iterator[dict[str, Any]]:
        for key in list(self.store):
            yield self.get(key)

    def edit_elsewhere(self, opportunity: str, **life: Any) -> None:
        """Pretend a colleague changed the record in the console."""
        self.store[opportunity]["LifeCycle"].update(life)
        self.store[opportunity]["LastModifiedDate"] = self._tick().isoformat()

    # ------------------------------------------------------------------ agent

    def send(self, content: list[dict[str, Any]], session: str | None = None) -> dict[str, Any]:
        with self._mutex:
            answers = [b for b in content if b.get("type") == "tool_approval_response"]
            if answers:
                if session not in self.sessions:
                    raise AgentError(-32602, "Unknown session")
                return self._answer(session, answers[0])
            text = "\n".join(b.get("text", "") for b in content)
            session = session or f"session-{uuid.uuid4()}"
            state = self.sessions.setdefault(session, {"events": [], "pending": None})
            state["events"].append({"role": "user", "text": text})
            m = re.search(r"\bO\d{4,}\b", text)
            row = self.rows.get(m.group()) if m else None
            if not row or not row.get("drafts"):
                return self._say(session, "Tell me which opportunity to update, for example O1000001.")
            return self._propose(session, copy.deepcopy(row["drafts"][0]))

    def session(self, session: str) -> dict[str, Any]:
        s = self.sessions[session]
        return {"sessionId": session, "eventCount": len(s["events"]), "events": s["events"], "stateType": "END_TURN"}

    def _say(self, session: str, text: str, status: str = "complete") -> dict[str, Any]:
        self.sessions[session]["events"].append({"role": "agent", "text": text})
        return {"sessionId": session, "status": status, "content": [{"type": "text", "text": text}]}

    def _propose(self, session: str, draft: dict[str, Any]) -> dict[str, Any]:
        ask = {"type": "tool_approval_request", "toolUseId": f"tool-use-{uuid.uuid4().hex[:8]}", "toolName": draft["tool"], "parameters": draft["parameters"]}
        self.sessions[session]["pending"] = ask
        listed = "\n".join(f"- {k}: {v}" for k, v in draft["parameters"].items() if k != "opportunityId")
        reply = self._say(session, f"I'd like to update {draft['parameters']['opportunityId']} with these changes:\n{listed}", "requires_approval")
        reply["content"].append(ask)
        return reply

    def _answer(self, session: str, answer: dict[str, Any]) -> dict[str, Any]:
        ask = self.sessions[session]["pending"]
        if not ask or ask["toolUseId"] != answer["toolUseId"]:
            raise AgentError(-32602, "This approval request is no longer open")
        self.sessions[session]["pending"] = None
        self.sessions[session]["events"].append({"role": "approval", **answer})
        if answer["decision"] == "approve":
            try:
                self._write(ask["parameters"])
            except AgentError as e:
                return self._say(session, f"Partner Central refused the update: {e}", "error")
            return self._say(session, f"Done. {ask['parameters']['opportunityId']} is updated.")
        fixed = obey(ask["parameters"], answer.get("message", ""))
        if len(fixed) <= 1:
            return self._say(session, "Understood. I have not changed anything.")
        if fixed == ask["parameters"]:
            return self._say(session, "Understood. I will not make this change.")
        return self._propose(session, {"tool": ask["toolName"], "parameters": fixed})

    # ------------------------------------------------------------------ write

    def _write(self, params: dict[str, Any]) -> None:
        opp, known, unknown = read_parameters(params)
        current = self.store.get(opp or "")
        if current is None:
            raise AgentError(-32602, f"Opportunity {opp} not found")
        status = current["LifeCycle"].get("ReviewStatus")
        for lock in self.locks:
            if status in lock["review_status"]:
                bad = [k for k in known if lock.get("all_fields") or k in lock.get("locked_fields", [])
                       or ("only_fields" in lock and k not in lock["only_fields"])]
                if bad:
                    raise AgentError(-32602, f"ACTION_NOT_PERMITTED: {', '.join(FIELDS[b].label for b in bad)} cannot change while the status is {status}")
        updated = copy.deepcopy(current)
        for name, value in known.items():
            _put(updated, name, value)
        request = {"Catalog": "Sandbox", "Identifier": opp, "LastModifiedDate": current["LastModifiedDate"],
                   "Customer": updated["Customer"], "Project": updated["Project"], "LifeCycle": updated["LifeCycle"]}
        report = self._validator.validate(_drop_empty(request), self._shape)
        problems = [report.generate_report()] if report.has_errors() else []
        problems += _pattern_problems(_drop_empty(request), self._shape)
        if problems:
            raise AgentError(-32602, "VALIDATION: " + "; ".join(problems))
        updated["LastModifiedDate"] = self._tick().isoformat()
        self.store[opp] = updated
        self.writes.append(copy.deepcopy(params))


def obey(params: dict[str, Any], message: str) -> dict[str, Any]:
    """Follow a numbered correction list literally: 'Use X', 'Leave Y unchanged', 'Remove Z'."""
    out = dict(params)
    names = {}
    for key in params:
        _, known, _ = read_parameters({key: params[key]})
        for name in known:
            names[name] = key
    for line in message.splitlines():
        line = re.sub(r"^\d+\. ", "", line.strip())
        field = next((n for label, n in _LABELS.items() if label in line.lower()), None)
        if field is None and "stage" in line.lower() or field is None and "signed order" in line:
            field = "stage"
        if field is None and re.search(r"a month\. Use|you proposed", line):
            field = "monthly_spend"
        if field is None and "go-live" in line:
            field = "target_close_date"
        key = names.get(field or "")
        if not key or key not in out:
            continue
        if m := re.search(r"\bUse (.+?)\.?$", line):
            value = m.group(1)
            out[key] = int(value) if value.isdigit() else value
        elif re.search(r"\bRemove an? (?:email address|phone number)", line) and isinstance(out[key], str):
            text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+\w|\+?\d[\d ()-]{8,}\d", "", out[key])
            out[key] = re.sub(r"\s{2,}", " ", re.sub(r"\s+(?:at|on|or)\s*(?=[.,]|$)", "", text)).strip()
        elif re.search(r"\b[Ll]eave\b.*\bunchanged\b|leave it out", line):
            out.pop(key)
    return out


def _put(opp: dict[str, Any], name: str, value: Any) -> None:
    if name in ("monthly_spend", "currency"):
        row = opp["Project"]["ExpectedCustomerSpend"][0]
        if name == "currency":
            row["CurrencyCode"] = value
        else:
            amount = as_amount(value)
            row["Amount"] = str(value) if amount is None else f"{amount:.2f}".rstrip("0").rstrip(".")
        return
    node: Any = opp
    *path, leaf = FIELDS[name].path.split(".")
    for part in path:
        node = node.setdefault(part, {})
    node[leaf] = value


def _drop_empty(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _drop_empty(v) for k, v in node.items() if v not in (None, "", {}) and k not in ("ReviewComments",)}
    return node


def _aws_request_model() -> tuple[Any, Any]:
    from botocore.session import Session
    from botocore.validate import ParamValidator

    model = Session().get_service_model("partnercentral-selling")
    return ParamValidator(), model.operation_model("UpdateOpportunity").input_shape


def _pattern_problems(value: Any, shape: Any, trail: str = "") -> list[str]:
    """botocore checks types and required fields; AWS also checks lists and patterns, so read them from the same model."""
    out: list[str] = []
    if shape.type_name == "structure" and isinstance(value, dict):
        for k, v in value.items():
            if k in shape.members:
                out += _pattern_problems(v, shape.members[k], f"{trail}{k}.")
    elif shape.type_name == "list" and isinstance(value, list):
        for v in value:
            out += _pattern_problems(v, shape.member, trail)
    elif shape.type_name == "string" and isinstance(value, str):
        if shape.enum and value not in shape.enum:
            out.append(f"{trail[:-1]}: '{value}' is not an allowed value")
        pattern = shape.metadata.get("pattern")
        if pattern and not re.fullmatch(pattern, value):
            out.append(f"{trail[:-1]}: does not match AWS's pattern")
    return out


# ------------------------------------------------------------ the same, over HTTP


def serve(central: SimulatedPartnerCentral, port: int = 8765, *, fail_first: list[int] | None = None) -> ThreadingHTTPServer:
    """An MCP endpoint with the documented JSON-RPC shapes. `fail_first` queues error codes for tests."""
    failures = fail_first if fail_first is not None else []

    class Handler(BaseHTTPRequestHandler):
        seen: list[dict[str, str]] = []

        def log_message(self, *_: Any) -> None: ...

        def do_POST(self) -> None:  # noqa: N802
            Handler.seen.append(dict(self.headers.items()))
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "id" not in message:
                self.send_response(202)
                self.end_headers()
                return
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
            streaming = False
            try:
                if failures:
                    code = failures.pop(0)
                    raise AgentError(code, "Injected failure")
                params = message.get("params", {})
                if message["method"] == "initialize":
                    reply["result"] = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {"listChanged": False}},
                                       "serverInfo": {"name": "SimulatedPartnerCentral", "version": "0"}}
                elif message["method"] == "tools/list":
                    reply["result"] = {"tools": [{"name": "sendMessage"}, {"name": "getSession"}]}
                elif message["method"] == "tools/call":
                    a = params["arguments"]
                    streaming = bool(a.get("stream"))
                    if a.get("catalog") != "Sandbox":
                        raise AgentError(-32602, "The simulator only has a Sandbox catalog")
                    if params["name"] == "sendMessage":
                        reply["result"] = central.send(a["content"], a.get("sessionId"))
                    else:
                        reply["result"] = {"content": [{"type": "text", "text": json.dumps(central.session(a["sessionId"]))}]}
                else:
                    raise AgentError(-32601, "Method not found")
            except AgentError as e:
                reply["error"] = {"code": e.code, "message": str(e)}
            body = json.dumps(reply, default=str)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if streaming else "application/json")
            self.end_headers()
            self.wfile.write((f"event: message\ndata: {body}\n\n" if streaming else body).encode())

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.handler = Handler  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


__all__ = ["SimulatedPartnerCentral", "demo_script", "flatten_opportunity", "obey", "serve"]
