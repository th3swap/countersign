from datetime import datetime, timedelta, timezone

import pytest

from countersign.gate import NotAllowed
from countersign.rules import Source

from .conftest import ids  # noqa: F401


def ticks(p):
    return [f"{f['rule']}:{f['field'] or ''}" for f in p["verdict"]["findings"] if f["severity"] == "ask"]


def test_wrong_draft_goes_back_and_the_fixed_one_waits(ask, gate, sim):
    out = ask("O1000001")
    assert out.sent_back == 1 and len(out.proposals) == 1 and not sim.writes
    after = {c["field"]: c["after"] for c in out.proposals[0]["verdict"]["changes"]}
    assert (after["stage"], after["target_close_date"], after["monthly_spend"]) == ("Business Validation", "2027-03-31", 40000)


def test_nothing_is_written_without_a_person(ask, sim):
    for key in sim.store:
        ask(key)
    assert sim.writes == []


def test_approval_writes_and_reads_back(ask, gate, sim):
    p = ask("O1000005").proposals[0]
    done = gate.decide(p["id"], "approve", "Asha Rao")
    assert done["state"] == "approved" and done["result"] == "Written and read back."
    assert sim.store["O1000005"]["LifeCycle"]["Stage"] == "Launched"


def test_every_open_question_needs_a_tick(ask, gate, sim):
    p = ask("O1000001").proposals[0]
    with pytest.raises(NotAllowed, match="Tick the 2 open questions"):
        gate.decide(p["id"], "approve", "Asha Rao")
    with pytest.raises(NotAllowed, match="Tick the 1 open question first"):
        gate.decide(p["id"], "approve", "Asha Rao", checked=ticks(p)[:1])
    assert not sim.writes
    assert gate.decide(p["id"], "approve", "Asha Rao", checked=ticks(p))["state"] == "approved"


def test_name_is_required_and_decisions_are_final(ask, gate):
    p = ask("O1000005").proposals[0]
    with pytest.raises(NotAllowed, match="Write your name"):
        gate.decide(p["id"], "approve", "  ")
    gate.decide(p["id"], "reject", "Asha Rao", comment="Wait for the bill")
    with pytest.raises(NotAllowed, match="already rejected"):
        gate.decide(p["id"], "approve", "Asha Rao")


def test_rejection_reaches_the_agent_in_the_persons_words(ask, gate, sim):
    p = ask("O1000005").proposals[0]
    gate.decide(p["id"], "reject", "Asha Rao", comment="Wait for the first bill")
    assert sim.sessions[p["session"]]["events"][-2]["message"] == "Wait for the first bill" and not sim.writes


def test_record_changed_by_someone_else(ask, gate, sim):
    p = ask("O1000005").proposals[0]
    sim.edit_elsewhere("O1000005", NextSteps="Changed in the console")
    with pytest.raises(NotAllowed, match="Someone changed this opportunity"):
        gate.decide(p["id"], "approve", "Asha Rao")
    assert not sim.writes
    assert gate.decide(p["id"], "approve", "Asha Rao")["state"] == "approved"


def test_review_starting_after_the_check_blocks_approval(ask, gate, sim):
    p = ask("O1000005").proposals[0]
    sim.edit_elsewhere("O1000005", ReviewStatus="In review")
    with pytest.raises(NotAllowed, match="cannot be approved"):
        gate.decide(p["id"], "approve", "Asha Rao")


def test_write_that_does_not_land_is_reported(ask, gate, sim, monkeypatch):
    p = ask("O1000005").proposals[0]
    monkeypatch.setattr(sim, "_write", lambda params: None)
    done = gate.decide(p["id"], "approve", "Asha Rao")
    assert done["state"] == "failed" and "Stage should be Launched but reads Committed" in done["result"]


def test_session_expiry(ask, gate):
    p = ask("O1000005").proposals[0]
    gate._update(p["id"], created=(datetime.now(timezone.utc) - timedelta(hours=49)).isoformat())
    with pytest.raises(NotAllowed, match="48 hours"):
        gate.decide(p["id"], "approve", "Asha Rao")


def test_in_review_stops_the_agent_at_once(ask):
    out = ask("O1000004")
    assert out.sent_back == 1 and out.proposals == []


def test_stubborn_agent_ends_with_a_person(gate, sim, monkeypatch):
    tries = iter("abcdef")
    monkeypatch.setattr("countersign.simulator.obey", lambda params, message: {**params, "nudge": next(tries)})
    out = gate.ask("Update it", [Source("n", sim.rows["O1000001"]["notes"])], opportunity="O1000001")
    assert out.sent_back == 2 and out.proposals[0]["blocked"]
    with pytest.raises(NotAllowed, match="cannot be approved"):
        gate.decide(out.proposals[0]["id"], "approve", "Asha Rao", checked=ticks(out.proposals[0]))


def test_awss_own_model_accepts_what_the_gate_passes(ask, gate, sim):
    for key in sim.store:
        for p in ask(key).proposals:
            assert gate.decide(p["id"], "approve", "Asha Rao", checked=ticks(p))["state"] == "approved", key


def test_record_breaks_when_edited(ask, gate):
    ask("O1000001")
    assert gate.ledger.verify()[0]
    text = gate.ledger.path.read_text()
    gate.ledger.path.write_text(text.replace("sent back", "approved", 1))
    ok, why = gate.ledger.verify()
    assert not ok and "breaks at line" in why
    gate.ledger.path.write_text("\n".join(text.splitlines()[1:]))
    assert not gate.ledger.verify()[0]


def test_decision_is_tied_to_awss_session_history(ask, gate, monkeypatch, sim):
    p = ask("O1000005").proposals[0]
    gate.decide(p["id"], "approve", "Asha Rao")
    last = gate.ledger.rows()[-1]
    assert last["event"] == "session history" and last["data"]["session"] == p["session"] and len(last["data"]["sha256"]) == 64
    q = ask("O1000002").proposals[0]
    monkeypatch.setattr(sim, "session", lambda s: 1 / 0)
    assert gate.decide(q["id"], "approve", "Asha Rao")["state"] == "approved"
    assert gate.ledger.rows()[-1]["event"] == "no session history"
