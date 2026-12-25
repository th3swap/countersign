"""Replies in the form that AWS's sample client expects.

AWS publishes two forms. The Tools Reference puts sessionId and status beside content. The sample client
(aws-samples/partner-crm-integration-samples, opportunityManagement/src/services/mcpService.js and
AGENT_CHAT_README.md) expects the whole answer as JSON inside one text block, with other names in it.
Neither has been seen from a live account by this project.
"""

import json
import os
import signal
import subprocess
import sys
import threading

import pytest

from countersign.gate import Gate, NotAllowed
from countersign.rules import Source
from countersign.transport import AgentError, text_of, unwrap

from .conftest import TODAY

SESSION = "session-550e8400-e29b-41d4-a716-446655440000"
RECORD = {"Id": "O1234567", "LastModifiedDate": "2026-12-20T10:00:00Z", "Customer": {"Account": {"CompanyName": "Fennick Retail Group"}},
          "LifeCycle": {"Stage": "Technical Validation", "TargetCloseDate": "2027-02-28", "ReviewStatus": "Approved"}}
NOTES = [Source("notes", "They approved the pricing. They want to go live by 31 March 2027.")]


def sample(status, *blocks):
    """The envelope from AGENT_CHAT_README.md, 'Server response shape'."""
    return {"content": [{"type": "text", "text": json.dumps({"sessionId": SESSION, "status": status, "content": list(blocks)})}]}


def said(text):
    return {"type": "ASSISTANT_RESPONSE", "content": {"text": text}}


def test_finished_answer_from_the_sample_client():
    reply = unwrap(sample("COMPLETED", {"type": "serverToolUse", "content": {"name": "get_full_opportunity", "input": "{}", "toolUseId": "tooluse_1"}},
                          said("Here are your opportunities...")))
    assert reply["sessionId"] == SESSION and reply["status"] == "complete"
    assert text_of(reply) == "Here are your opportunities..."


VALUES = {"opportunityId": "O1234567", "stage": "Business Validation", "targetCloseDate": "2027-03-31"}


@pytest.mark.parametrize("block", [
    {"type": "tool_approval_request", "toolUseId": "tooluse_abc123", "toolName": "update_opportunity_enhanced", "parameters": VALUES},
    {"type": "tool_approval_request", "content": {"toolUseId": "tooluse_abc123", "name": "update_opportunity_enhanced", "input": VALUES}},
    {"type": "tool_approval_request", "content": {"tool_use_id": "tooluse_abc123", "name": "update_opportunity_enhanced", "input": json.dumps(VALUES)}},
])
@pytest.mark.parametrize("status", ["requires_approval", "REQUIRES_APPROVAL"])
def test_every_approval_form_the_sample_client_reads(status, block):
    reply = unwrap(sample(status, said("I'd like to update opportunity O1234567"), block))
    assert reply["status"] == "requires_approval"
    assert reply["content"][-1] == {"type": "tool_approval_request", "toolUseId": "tooluse_abc123",
                                    "toolName": "update_opportunity_enhanced", "parameters": VALUES}


def test_streamed_end_state_and_errors():
    streamed = {"content": [{"type": "text", "text": "Done"}], "isError": False, "_meta": {"eventType": "stream_end", "sessionId": SESSION, "finalState": "complete"}}
    assert unwrap(streamed) == {"sessionId": SESSION, "status": "complete", "content": [{"type": "text", "text": "Done"}]}
    assert unwrap(sample("ERROR", said("No access")))["status"] == "error"
    assert unwrap({"content": [{"type": "text", "text": "Refused"}], "isError": True})["status"] == "error"


class Scripted:
    """An agent that answers from a list, and a store that holds one record."""

    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    def send(self, content, session=None):
        self.sent.append((content, session))
        return unwrap(self.replies.pop(0))

    def session(self, session):
        return {"sessionId": session, "eventCount": 0}

    def get(self, opportunity):
        return json.loads(json.dumps(RECORD))


def ask_block(params, use="tooluse_1"):
    return {"type": "tool_approval_request", "content": {"toolUseId": use, "name": "update_opportunity_enhanced", "input": params}}


def test_the_gate_checks_and_sends_back_in_the_sample_form(tmp_path):
    wrong = {**VALUES, "stage": "Committed"}
    agent = Scripted(sample("REQUIRES_APPROVAL", ask_block(wrong)), sample("REQUIRES_APPROVAL", ask_block(VALUES, "tooluse_2")))
    out = Gate(agent, agent, tmp_path, today=TODAY).ask("Update it", NOTES, opportunity="O1234567")
    answer, session = agent.sent[1]
    assert session == SESSION and answer[0]["toolUseId"] == "tooluse_1" and answer[0]["decision"] == "reject"
    assert out.sent_back == 1 and out.proposals[0]["verdict"]["findings"] == []


def test_an_approval_without_an_id_stops_instead_of_guessing(tmp_path):
    for blocks in ([said("Please approve")], [{"type": "tool_approval_request", "parameters": VALUES}]):
        agent = Scripted(sample("REQUIRES_APPROVAL", *blocks))
        with pytest.raises(AgentError, match="cannot read"):
            Gate(agent, agent, tmp_path, today=TODAY).ask("Update it", NOTES, opportunity="O1234567")
        assert len(agent.sent) == 1


def test_a_request_that_shows_no_values_needs_a_tick(tmp_path):
    agent = Scripted(sample("REQUIRES_APPROVAL", ask_block({"opportunityId": "O1234567"})))
    gate = Gate(agent, agent, tmp_path, today=TODAY)
    p = gate.ask("Submit it", NOTES, opportunity="O1234567").proposals[0]
    assert [f["rule"] for f in p["verdict"]["findings"]] == ["map.no_values"]
    with pytest.raises(NotAllowed, match="Tick the 1 open question"):
        gate.decide(p["id"], "approve", "Asha Rao")


def test_the_demo_runs_to_the_review_page(tmp_path):
    run = subprocess.Popen([sys.executable, "-u", "-m", "countersign", "--home", str(tmp_path), "demo", "--port", "0", "--no-browser"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env={**os.environ, "PYTHONUTF8": "1"})
    guard = threading.Timer(60, run.kill)
    guard.start()
    try:
        seen = []
        for line in run.stdout:
            seen.append(line)
            if line.startswith("Review page:"):
                break
        text = "".join(seen)
        assert "Review page: http://127.0.0.1:" in text
        assert "Fennick Retail Group       3 mistakes caught, 1 waiting for you" in text
        assert "Quillfeather Media         0 mistakes caught, 1 waiting for you" in text
    finally:
        guard.cancel()
        run.send_signal(signal.SIGINT)
        run.wait(10)
