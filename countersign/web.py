"""The review page. Runs on this computer only and needs the key printed at start."""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any

from .fields import FIELDS, flatten_opportunity, show
from .gate import SENT_BACK, UNCLEAR, WAITING, Gate, NotAllowed
from .transport import AgentError


def _brief(p: dict[str, Any]) -> dict[str, Any]:
    return {"id": p["id"], "company": p["company"], "opportunity": p["opportunity"], "state": p["state"], "decided_by": p["decided_by"],
            "fields": [FIELDS[c["field"]].label for c in p["verdict"]["changes"]], "questions": p["open_questions"], "blocked": p["blocked"]}


def state_of(gate: Gate) -> dict[str, Any]:
    rows = gate.queue(None)
    ok, text = gate.ledger.verify()
    return {"catalog": getattr(gate.agent, "catalog", "Sandbox"), "simulated": type(gate.agent).__name__.startswith("Simulated"),
            "waiting": [_brief(p) for p in rows if p["state"] == WAITING],
            "unclear": [_brief(p) for p in rows if p["state"] == UNCLEAR],
            "done": [_brief(p) for p in reversed(rows) if p["state"] not in (WAITING, SENT_BACK, UNCLEAR)][:20],
            "audit": {"ok": ok, "text": text}}


def detail_of(gate: Gate, proposal: int) -> dict[str, Any]:
    p = gate.get(proposal)
    record: dict[str, Any] = {}
    if p["opportunity"]:
        try:
            record = flatten_opportunity(gate.records.get(p["opportunity"]))
        except Exception:  # the page still works without the live record
            record = {}
    for c in p["verdict"]["changes"]:
        c["label"], c["before_text"], c["after_text"] = FIELDS[c["field"]].label, show(c["field"], c["before"]), show(c["field"], c["after"])
    earlier = [q for q in gate.queue(SENT_BACK) if q["session"] == p["session"] and q["id"] < p["id"]]
    p["earlier"] = [{"id": q["id"], "reasons": [f["say"] if not f["field"] or FIELDS[f["field"]].label in f["say"] else f"{FIELDS[f['field']].label}: {f['say']}"
                                                for f in q["verdict"]["findings"] if f["severity"] == "block"]} for q in earlier]
    p["title"], p["review_status"] = record.get("title"), record.get("_review_status")
    return p


def serve(gate: Gate, port: int = 8770, key: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    key = key or secrets.token_urlsafe(18)
    page = resources.files("countersign").joinpath("ui", "index.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None: ...

        def _reply(self, code: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, value: Any) -> None:
            self._reply(code, json.dumps(value, ensure_ascii=False, default=str).encode())

        def _allowed(self) -> bool:
            # The Host check stops another website from reaching this page through DNS tricks.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):
                self._json(403, {"error": "Open this page on the computer that runs Countersign."})
                return False
            if not hmac.compare_digest(self.headers.get("X-Countersign-Key") or "", key):
                self._json(403, {"error": "This link has no key. Use the full link that Countersign printed when it started."})
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/favicon.ico":
                return self._reply(204, b"", "image/x-icon")
            if self.path.split("?")[0] == "/":
                return self._reply(200, page, "text/html")
            if not self._allowed():
                return None
            try:
                if self.path == "/api/state":
                    return self._json(200, state_of(gate))
                if self.path.startswith("/api/proposal/"):
                    return self._json(200, detail_of(gate, int(self.path.rsplit("/", 1)[1])))
                if self.path == "/audit.csv":
                    return self._reply(200, gate.ledger.to_csv().encode(), "text/csv")
            except (NotAllowed, ValueError) as e:
                return self._json(404, {"error": str(e)})
            return self._json(404, {"error": "There is nothing at this address."})

        def do_POST(self) -> None:  # noqa: N802
            if not self._allowed():
                return None
            try:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(size, 100_000)))
                if self.path == "/api/check":
                    return self._json(200, _brief(gate.check_again(int(body["id"]))))
                if self.path != "/api/decide":
                    return self._json(404, {"error": "There is nothing at this address."})
                p = gate.decide(int(body["id"]), str(body["decision"]), str(body.get("person", "")),
                                comment=str(body.get("comment", "")), checked=[str(c) for c in body.get("checked", [])])
                return self._json(200, _brief(p))
            except NotAllowed as e:
                return self._json(409, {"error": str(e)})
            except AgentError as e:
                return self._json(502, {"error": f"Partner Central did not take this: {e}"})
            except (KeyError, ValueError, TypeError):
                return self._json(400, {"error": "The page sent something Countersign could not read. Reload it."})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/#{key}"
