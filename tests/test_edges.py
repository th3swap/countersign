import json
import subprocess
import sys
import urllib.error
import urllib.request

import pytest

from countersign import simulator, web
from countersign.gate import Gate
from countersign.rules import Source
from countersign.transport import AgentError, HttpAgent, unwrap

from .conftest import TODAY


@pytest.fixture
def http(sim):
    made = []

    def start(**kw):
        server = simulator.serve(sim, 0, **kw)
        made.append(server)
        return server, f"http://127.0.0.1:{server.server_address[1]}/mcp"

    yield start
    for s in made:
        s.shutdown()


def test_full_loop_over_http_with_signed_requests(http, sim, tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    server, url = http()
    gate = Gate(HttpAgent(url=url), sim, tmp_path, today=TODAY)
    row = sim.rows["O1000001"]
    out = gate.ask(row["request"], [Source("n", row["notes"])], opportunity="O1000001")
    assert out.sent_back == 1 and out.proposals[0]["open_questions"] == 2
    sent = server.handler.seen[-1]
    assert "/us-east-1/partnercentral-agents-mcp/aws4_request" in sent["Authorization"]


def test_bearer_token_is_used_when_given(http):
    server, url = http()
    assert HttpAgent(url=url, token="abc").tools() == ["sendMessage", "getSession"]
    assert server.handler.seen[-1]["Authorization"] == "Bearer abc"


def test_backoff_follows_aws_advice(http):
    waits = []
    _, url = http(fail_first=[-32004, -32004, -32603])
    assert HttpAgent(url=url, token="t", sleep=waits.append).tools()
    assert waits == [1, 2, 4]


def test_bad_requests_are_not_retried(http):
    waits = []
    _, url = http(fail_first=[-32602])
    with pytest.raises(AgentError):
        HttpAgent(url=url, token="t", sleep=waits.append).tools()
    assert waits == []


def test_an_approval_is_not_sent_twice_after_a_server_error(http):
    waits = []
    failures = []
    _, url = http(fail_first=failures)
    agent = HttpAgent(url=url, token="t", sleep=waits.append)
    agent.tools()
    failures.append(-32603)
    with pytest.raises(AgentError):
        agent.send([{"type": "tool_approval_response", "toolUseId": "x", "decision": "approve"}], "session-1")
    assert waits == []


def test_streamed_answers_and_nested_answers():
    raw = 'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/progress","params":{}}\n\nevent: message\ndata: {"jsonrpc":"2.0","id":6,"result":{"content":[]}}\n\n'
    assert HttpAgent._last_event(raw, 6)["result"] == {"content": []}
    nested = {"content": [{"type": "text", "text": json.dumps({"sessionId": "s", "status": "complete", "content": [{"type": "text", "text": "hi"}]})}]}
    assert unwrap(nested) == {"sessionId": "s", "status": "complete", "content": [{"type": "text", "text": "hi"}]}


def call(url, path, key=None, body=None, host=None):
    r = urllib.request.Request(url.split("#")[0].rstrip("/") + path, data=json.dumps(body).encode() if body else None)
    r.add_header("X-Countersign-Key", url.split("#")[1] if key is None else key)
    if host:
        r.add_header("Host", host)
    try:
        with urllib.request.urlopen(r) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_review_page_guards_and_decides(ask, gate, sim):
    p = ask("O1000005").proposals[0]
    server, url = web.serve(gate, 0)
    try:
        assert server.server_address[0] == "127.0.0.1"
        assert call(url, "/api/state", key="wrong")[0] == 403
        assert call(url, "/api/state", host="evil.example.com")[0] == 403
        code, state = call(url, "/api/state")
        assert code == 200 and state["waiting"][0]["company"] == "Quillfeather Media" and state["audit"]["ok"]
        assert call(url, "/api/decide", body={"id": p["id"], "decision": "approve", "person": ""})[0] == 409
        assert call(url, "/api/decide", body={"id": p["id"], "decision": "approve", "person": "Asha Rao"})[1]["state"] == "approved"
        assert len(sim.writes) == 1
    finally:
        server.shutdown()


def test_model_facing_server_cannot_approve(tmp_path):
    """Start the real stdio server and look at what a model can call."""
    import asyncio

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        params = StdioServerParameters(command=sys.executable, args=["-m", "countersign", "--simulate", "--home", str(tmp_path), "mcp"])
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            notes = simulator.demo_script()["opportunities"][0]
            result = await session.call_tool("propose_update", {"request": notes["request"], "notes": notes["notes"], "opportunity_id": "O1000001"})
            return names, " ".join(c.text for c in result.content if c.type == "text")

    names, text = asyncio.run(run())
    assert names == {"propose_update", "review_queue", "explain_proposal", "pipeline_questions"}
    key = (tmp_path / "review-link.txt").read_text().strip().split("#")[1]
    assert "You cannot approve it" in text and key not in text
    assert (tmp_path / "review-link.txt").stat().st_mode & 0o077 == 0


def test_command_line(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, "-m", "countersign", "--simulate", "--home", str(tmp_path), *args], capture_output=True, text=True)

    notes = tmp_path / "call.txt"
    notes.write_text(simulator.demo_script()["opportunities"][4]["notes"])
    out = run("ask", "Update it", "--notes", str(notes), "--opportunity", "O1000005")
    assert out.returncode == 0 and "Launched" in out.stdout and "Nothing is written yet" in out.stdout
    assert "Launched" in run("queue").stdout
    assert run("audit", "verify").returncode == 0
    assert "What are the correct details?" in run("sweep").stdout
    assert run("approve", "99", "--name", "A").returncode == 1
