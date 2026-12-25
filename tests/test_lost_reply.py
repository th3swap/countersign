"""An approval was sent and its answer never came. The change may or may not have gone through."""

import json
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from countersign import simulator, web
from countersign.gate import Gate, NotAllowed
from countersign.rules import Source
from countersign.simulator import SimulatedPartnerCentral
from countersign.transport import AgentError, HttpAgent

from .conftest import TODAY
from .test_edges import call, http  # noqa: F401


@pytest.fixture
def waiting(ask):
    return ask("O1000005").proposals[0]


class Lossy:
    """Counts the approvals that leave this computer, and loses the answer to them."""

    def __init__(self, sim, *, lands, error=None):
        self.sim, self.real, self.lands, self.approvals = sim, sim.send, lands, 0
        self.error = error or TimeoutError("The read operation timed out")
        sim.send = self.send

    def send(self, content, session=None):
        if content[0].get("decision") == "approve":
            self.approvals += 1
            if self.lands:
                self.real(content, session)
            raise self.error
        return self.real(content, session)


def events(gate, p):
    return [r["event"] for r in gate.ledger.rows() if r["proposal"] == p["id"]]


LOST = [TimeoutError("The read operation timed out"), ConnectionResetError("reset"), AgentError(-32603, "Internal error")]


@pytest.mark.parametrize("error", LOST, ids=lambda e: type(e).__name__)
def test_the_change_went_through(gate, sim, waiting, error):
    line = Lossy(sim, lands=True, error=error)
    done = gate.decide(waiting["id"], "approve", "Asha Rao")
    assert done["state"] == "approved" and done["decided_by"] == "Asha Rao"
    assert "No clear answer came" in done["result"] and "Written and read back." not in done["result"]
    assert events(gate, waiting)[-4:] == ["approved", "answer lost", "read back", "session history"]
    with pytest.raises(NotAllowed, match="already approved"):
        gate.decide(waiting["id"], "approve", "Asha Rao")
    assert line.approvals == 1 and len(sim.writes) == 1 and gate.ledger.verify()[0]


@pytest.mark.parametrize("error", LOST, ids=lambda e: type(e).__name__)
def test_the_change_did_not_go_through(gate, sim, waiting, error):
    line = Lossy(sim, lands=False, error=error)
    p = gate.decide(waiting["id"], "approve", "Asha Rao")
    assert p["state"] == "unclear" and "Stage should be Launched but reads Committed" in p["result"]
    for decision in ("approve", "reject"):
        with pytest.raises(NotAllowed, match="already sent"):
            gate.decide(p["id"], decision, "Asha Rao")
    assert gate.check_again(p["id"])["state"] == "unclear"
    # Once Partner Central has closed the session, the approval cannot arrive any more.
    gate._update(p["id"], created=(datetime.now(timezone.utc) - timedelta(hours=49)).isoformat())
    late = gate.check_again(p["id"])
    assert late["state"] == "failed" and "Stage should be Launched" in late["result"]
    assert line.approvals == 1 and sim.writes == []


def test_the_change_arrives_late(gate, sim, waiting):
    line = Lossy(sim, lands=False)
    p = gate.decide(waiting["id"], "approve", "Asha Rao")
    sim.edit_elsewhere("O1000005", Stage="Launched", NextSteps=next(c["after"] for c in p["verdict"]["changes"] if c["field"] == "next_steps"))
    done = gate.check_again(p["id"])
    assert done["state"] == "approved" and done["decided_by"] == "Asha Rao" and line.approvals == 1
    with pytest.raises(NotAllowed, match="nothing to check"):
        gate.check_again(p["id"])


@pytest.mark.parametrize("answered", [False, True])
def test_the_read_back_fails_too(gate, sim, waiting, monkeypatch, answered):
    real, reads = sim.get, []

    def get(opportunity):
        reads.append(opportunity)
        if len(reads) > 1:  # the first read is the one before the approval
            raise OSError("Network is unreachable")
        return real(opportunity)

    if not answered:
        Lossy(sim, lands=True)
    monkeypatch.setattr(sim, "get", get)
    p = gate.decide(waiting["id"], "approve", "Asha Rao")
    assert p["state"] == "unclear" and "could not be read" in p["result"] and "may have gone through" in p["result"]
    assert gate.check_again(p["id"])["state"] == "unclear"
    monkeypatch.setattr(sim, "get", real)
    assert gate.check_again(p["id"])["state"] == "approved" and len(sim.writes) == 1


def test_nothing_to_compare_is_never_called_done(gate, sim, waiting):
    """With no field to read back, the record cannot settle it, so the state stays open."""
    gate._update(waiting["id"], params=json.dumps({"opportunityId": "O1000005"}))
    Lossy(sim, lands=False)
    p = gate.decide(waiting["id"], "approve", "Asha Rao", checked=["map.no_values:"])
    assert p["state"] == "unclear" and "Look in Partner Central" in p["result"]


def test_a_clear_refusal_can_be_tried_again(gate, sim, waiting):
    line = Lossy(sim, lands=False, error=AgentError(-32001, "The token has expired"))
    with pytest.raises(AgentError):
        gate.decide(waiting["id"], "approve", "Asha Rao")
    p = gate.get(waiting["id"])
    assert p["state"] == "waiting" and p["decided_by"] is None and events(gate, waiting)[-2:] == ["approved", "decision not taken"]
    sim.send = line.real
    assert gate.decide(p["id"], "approve", "Asha Rao")["state"] == "approved"


def test_a_lost_answer_to_a_rejection_still_closes_it(gate, sim, waiting):
    real = sim.send

    def send(content, session=None):
        real(content, session)
        raise TimeoutError

    sim.send = send
    done = gate.decide(waiting["id"], "reject", "Asha Rao", comment="Wait")
    assert done["state"] == "rejected" and "may not have" in done["result"] and sim.writes == []


def test_a_program_that_dies_while_waiting_leaves_an_open_state(gate, sim, waiting):
    Lossy(sim, lands=True, error=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        gate.decide(waiting["id"], "approve", "Asha Rao")
    p = gate.get(waiting["id"])
    assert p["state"] == "unclear" and "Check" in p["result"]
    assert gate.check_again(p["id"])["state"] == "approved"


def test_two_programs_cannot_both_send_the_approval(gate, sim, waiting, tmp_path):
    other = Gate(sim, sim, tmp_path, today=TODAY)
    real, inside, outcomes = sim.send, threading.Barrier(2, timeout=5), []
    get = sim.get

    def slow_get(opportunity):  # both have read "waiting" before either goes on
        try:
            inside.wait()
        except threading.BrokenBarrierError:
            pass
        return get(opportunity)

    sent = []
    sim.get = slow_get
    sim.send = lambda content, session=None: (sent.append(content), real(content, session))[1]

    def go(g):
        try:
            outcomes.append(g.decide(waiting["id"], "approve", "Asha Rao")["state"])
        except NotAllowed as e:
            outcomes.append(str(e))
        finally:
            inside.abort()

    threads = [threading.Thread(target=go, args=(g,)) for g in (gate, other)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert len(sent) == 1 and len(sim.writes) == 1 and "approved" in outcomes and len(outcomes) == 2


def test_an_approval_lost_by_the_older_version_is_not_sent_again(gate, sim, waiting):
    """Version 0.1.0 left such a proposal waiting, with a line that says it was approved."""
    gate.ledger.add("Asha Rao", "approved", waiting["id"], ticked=[], comment="")
    sim.edit_elsewhere("O1000005", Stage="Launched", NextSteps=next(c["after"] for c in waiting["verdict"]["changes"] if c["field"] == "next_steps"))
    line = Lossy(sim, lands=False)
    done = gate.decide(waiting["id"], "approve", "Asha Rao")
    assert done["state"] == "approved" and line.approvals == 0


def test_an_old_record_beside_a_new_queue_is_not_mistaken_for_a_lost_answer(sim, waiting, gate, tmp_path):
    gate.decide(waiting["id"], "approve", "Asha Rao")
    (tmp_path / "queue.db").unlink()  # proposals are numbered from 1 again, the record goes on
    fresh = Gate(sim, sim, tmp_path, today=TODAY)
    row = sim.rows["O1000002"]
    p = fresh.ask(row["request"], [Source("n", row["notes"])], opportunity="O1000002").proposals[0]
    while p["id"] < waiting["id"]:
        p = fresh.ask(row["request"], [Source("n", row["notes"])], opportunity="O1000002").proposals[0]
    before = len(sim.writes)
    assert fresh.decide(p["id"], "approve", "Asha Rao")["result"] == "Written and read back." and len(sim.writes) == before + 1


# ------------------------------------------------------------- over a real connection


@pytest.mark.parametrize("lands", [True, False])
@pytest.mark.parametrize("how", ["silence", "cut"])
def test_over_http(http, sim, tmp_path, lands, how):  # noqa: F811
    server, url = http()
    gate = Gate(HttpAgent(url=url, token="t", timeout=0.4), sim, tmp_path, today=TODAY)
    row = sim.rows["O1000005"]
    p = gate.ask(row["request"], [Source("n", row["notes"])], opportunity="O1000005").proposals[0]
    real, approvals = sim.send, []

    def send(content, session=None):
        if content[0].get("decision") != "approve":
            return real(content, session)
        approvals.append(content)
        if lands:
            real(content, session)
        if how == "cut":
            raise ConnectionAbortedError  # the server drops the line without an answer
        time.sleep(0.8)
        return {"sessionId": session, "status": "complete", "content": []}

    sim.send = send
    server.handle_error = lambda *_: None
    done = gate.decide(p["id"], "approve", "Asha Rao")
    assert done["state"] == ("approved" if lands else "unclear") and len(approvals) == 1


def test_never_connected_means_never_sent(tmp_path, sim, waiting, gate):
    gate.agent = HttpAgent(url="http://127.0.0.1:9/mcp", token="t", sleep=lambda s: None)
    with pytest.raises(AgentError, match="Could not reach"):
        gate.decide(waiting["id"], "approve", "Asha Rao")
    assert gate.get(waiting["id"])["state"] == "waiting"


def test_the_page_shows_an_open_outcome_and_checks_again(gate, sim, waiting):
    line = Lossy(sim, lands=False)
    server, url = web.serve(gate, 0)
    try:
        code, p = call(url, "/api/decide", body={"id": waiting["id"], "decision": "approve", "person": "Asha Rao"})
        assert code == 200 and p["state"] == "unclear"
        state = call(url, "/api/state")[1]
        assert [q["id"] for q in state["unclear"]] == [waiting["id"]] and not state["waiting"] and not state["done"]
        assert call(url, "/api/check", key="wrong", body={"id": waiting["id"]})[0] == 403
        assert call(url, "/api/check", body={"id": waiting["id"]})[1]["state"] == "unclear"
        line.real([{"type": "tool_approval_response", "toolUseId": waiting["tool_use"], "decision": "approve"}], waiting["session"])
        assert call(url, "/api/check", body={"id": waiting["id"]})[1]["state"] == "approved"
        assert call(url, "/api/check", body={"id": waiting["id"]})[0] == 409
    finally:
        server.shutdown()


def test_the_command_line_can_check_again(tmp_path):
    sim = SimulatedPartnerCentral()
    gate = Gate(sim, sim, tmp_path, today=TODAY)
    row = simulator.demo_script()["opportunities"][4]
    p = gate.ask(row["request"], [Source("n", row["notes"])], opportunity="O1000005").proposals[0]
    Lossy(sim, lands=False)
    gate.decide(p["id"], "approve", "Asha Rao")

    def run(*args):
        return subprocess.run([sys.executable, "-m", "countersign", "--simulate", "--home", str(tmp_path), *args], capture_output=True, text=True)

    assert f"countersign check {p['id']}" in run("queue").stdout
    out = run("check", str(p["id"]))
    assert out.returncode == 1 and "unclear" in out.stdout and "Stage should be Launched" in out.stdout
