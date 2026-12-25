"""Talk to the Partner Central agents MCP server.

Endpoint, service name, retry advice and message shapes follow
https://docs.aws.amazon.com/partner-central/latest/developer-guide/mcp-tools-reference.md
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Protocol

from . import __version__

ENDPOINT = "https://partnercentral-agents-mcp.us-east-1.api.aws/mcp"
SERVICE, REGION = "partnercentral-agents-mcp", "us-east-1"
PROTOCOL = "2025-03-26"


class AgentError(RuntimeError):
    """The agent did not answer as asked. `unsure` means that it may have done the work even so."""

    def __init__(self, code: int, message: str, *, unsure: bool | None = None) -> None:
        super().__init__(f"{message} (code {code})")
        self.code = code
        self.unsure = code == -32603 if unsure is None else unsure


class LostReply(AgentError):
    """The request went out and no readable answer came back. Never sent again by itself."""

    def __init__(self, why: str) -> None:
        super().__init__(-32603, f"No answer came back: {why}", unsure=True)


class Agent(Protocol):
    def send(self, content: list[dict[str, Any]], session: str | None = None) -> dict[str, Any]: ...
    def session(self, session: str) -> dict[str, Any]: ...


def _sigv4(url: str, body: bytes, headers: dict[str, str], profile: str | None) -> dict[str, str]:
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session

    creds = Session(profile=profile).get_credentials()
    if creds is None:
        raise AgentError(-32001, "No AWS credentials found. Run 'aws configure' or set COUNTERSIGN_TOKEN")
    request = AWSRequest(method="POST", url=url, data=body, headers=headers)
    SigV4Auth(creds.get_frozen_credentials(), SERVICE, REGION).add_auth(request)
    return dict(request.headers.items())


class HttpAgent:
    """JSON-RPC over HTTPS, signed with your AWS credentials or an OAuth token."""

    def __init__(self, catalog: str = "Sandbox", url: str = ENDPOINT, *, token: str | None = None, profile: str | None = None,
                 integrator: str = "Direct", sleep: Callable[[float], None] = time.sleep, timeout: float = 180) -> None:
        if catalog not in ("Sandbox", "AWS"):
            raise ValueError("catalog must be Sandbox or AWS")
        self.catalog, self.url, self.profile = catalog, url, profile
        self.token = token or os.environ.get("COUNTERSIGN_TOKEN")
        self.integrator, self.sleep, self.timeout = integrator, sleep, timeout
        self._id, self._ready, self._session_header = 0, False, None

    # -- wire -----------------------------------------------------------------

    def _post(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self._session_header:
            headers["Mcp-Session-Id"] = self._session_header
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        else:
            try:
                headers = _sigv4(self.url, body, headers, self.profile)
            except AgentError:
                raise
            except Exception as e:  # nothing has been sent yet, for example when a sign-in has expired
                raise AgentError(-32001, f"Could not sign the request: {e}") from e
        request = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as reply:
                self._session_header = reply.headers.get("Mcp-Session-Id") or self._session_header
                raw = reply.read().decode()
                kind = reply.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode(errors="replace")[:400]
            except (OSError, http.client.HTTPException):
                detail = ""
            try:
                err = json.loads(detail)["error"]
                raise AgentError(err["code"], err["message"]) from None
            except (ValueError, KeyError, TypeError):
                code = -32001 if e.code in (401, 403) else -32004 if e.code == 429 else -32603 if e.code >= 500 or e.code == 408 else -32600
                raise AgentError(code, f"HTTP {e.code} from Partner Central: {detail}") from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, (ConnectionRefusedError, socket.gaierror, ssl.SSLCertVerificationError)):
                raise AgentError(-32603, f"Could not reach {self.url}: {e.reason}", unsure=False) from None
            raise LostReply(str(e.reason)) from None
        except (OSError, http.client.HTTPException) as e:  # a timeout, or the line was cut
            raise LostReply(str(e) or type(e).__name__) from None
        if not raw.strip():
            return None
        try:
            return self._last_event(raw, payload.get("id")) if "event-stream" in kind else json.loads(raw)
        except ValueError:
            raise LostReply("the answer was not complete") from None

    @staticmethod
    def _last_event(raw: str, wanted: Any) -> dict[str, Any]:
        final = None
        for block in raw.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in block.split("\n") if line.startswith("data:"))
            if data:
                message = json.loads(data)
                if message.get("id") == wanted and ("result" in message or "error" in message):
                    final = message
        if final is None:
            raise AgentError(-32603, "The stream ended without a final answer")
        return final

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """AWS advises backoff for -32004 and up to three retries for -32603."""
        for attempt in range(5):
            self._id += 1
            try:
                reply = self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}) or {}
                if err := reply.get("error"):
                    raise AgentError(err.get("code", -32603), err.get("message", "Unknown error"))
                return reply.get("result", {})
            except AgentError as e:
                # A write must not run twice, so an approval is only retried when it was refused for rate.
                approving = any(b.get("type") == "tool_approval_response" for b in params.get("arguments", {}).get("content", []))
                tries = 0 if isinstance(e, LostReply) else 4 if e.code == -32004 else 3 if e.code == -32603 and not approving else 0
                if attempt >= tries:
                    raise
                self.sleep(2**attempt)
        raise AssertionError("unreachable")

    def _start(self) -> None:
        if not self._ready:
            self.info = self._call("initialize", {
                "protocolVersion": PROTOCOL, "capabilities": {},
                "clientInfo": {"name": "countersign", "version": __version__, "integrator": self.integrator, "sourceProduct": "Countersign"},
            })
            try:
                self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            except AgentError:
                pass  # a notification has no answer, and some servers refuse it
            self._ready = True

    def _tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            self._start()
        except AgentError as e:
            e.unsure = False  # only the greeting failed, so this call never went out
            raise
        return self._call("tools/call", {
            "name": name, "arguments": {**arguments, "catalog": self.catalog},
            "_meta": {"integrator": self.integrator, "sourceProduct": "Countersign"},
        })

    # -- what the gate uses -----------------------------------------------------

    def tools(self) -> list[str]:
        self._start()
        return [t["name"] for t in self._call("tools/list", {}).get("tools", [])]

    def send(self, content: list[dict[str, Any]], session: str | None = None) -> dict[str, Any]:
        arguments: dict[str, Any] = {"content": content}
        if session:
            arguments["sessionId"] = session
        return unwrap(self._tool("sendMessage", arguments))

    def session(self, session: str) -> dict[str, Any]:
        result = self._tool("getSession", {"sessionId": session})
        for block in result.get("content", []):
            if block.get("type") == "text":
                try:
                    return json.loads(block["text"])
                except ValueError:
                    return {"text": block["text"]}
        return result


# The Tools Reference writes "complete". AWS's own sample client (aws-samples/partner-crm-integration-samples,
# mcpService.js) shows servers that answer "COMPLETED" and put text in ASSISTANT_RESPONSE blocks. Accept both.
_STATUS = {"complete": "complete", "completed": "complete", "success": "complete", "requires_approval": "requires_approval",
           "error": "error", "failed": "error"}


def _parsed(value: Any) -> Any:
    """Some server builds send tool input as a JSON string."""
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def _first(block: dict[str, Any], *names: str) -> Any:
    """Look for a value on the block itself, then inside its content."""
    inner = block.get("content") if isinstance(block.get("content"), dict) else {}
    return next((d[n] for d in (block, inner) for n in names if d.get(n) is not None), None)


def _block(block: dict[str, Any]) -> dict[str, Any]:
    kind = str(block.get("type", ""))
    if kind == "ASSISTANT_RESPONSE":
        return {"type": "text", "text": str(_first(block, "text") or "")}
    if kind.lower() == "tool_approval_request":
        shown = _parsed(_first(block, "parameters", "input", "arguments"))
        return {"type": "tool_approval_request", "toolUseId": _first(block, "toolUseId", "tool_use_id", "id"),
                "toolName": _first(block, "toolName", "tool_name", "name") or "",
                "parameters": shown if isinstance(shown, dict) else {} if shown is None else {"parameters": shown}}
    return block


def unwrap(result: dict[str, Any]) -> dict[str, Any]:
    """Return {sessionId, status, content} in the documented shape, whichever shape the server used.

    The Tools Reference puts sessionId and status beside content. AWS's sample client expects
    the whole object as JSON inside one text block. A streamed answer puts them under _meta.
    """
    if "status" not in result:
        for block in result.get("content", []):
            if block.get("type") == "text" and isinstance(inner := _parsed(block.get("text", "")), dict) and ("content" in inner or "status" in inner):
                return unwrap({**result, "content": [], **inner})
    meta = result.get("_meta") or {}
    content = [_block(b) for b in result.get("content") or [] if isinstance(b, dict)]
    asks = [b for b in content if b.get("type") == "tool_approval_request"]
    said = str(result.get("status") or meta.get("finalState") or "").lower()
    status = "requires_approval" if asks else "error" if result.get("isError") else _STATUS.get(said, said or "complete")
    return {"sessionId": result.get("sessionId") or meta.get("sessionId"), "status": status, "content": content}


def text_of(reply: dict[str, Any]) -> str:
    return "\n".join(b.get("text", "") for b in reply.get("content", []) if b.get("type") == "text").strip()
