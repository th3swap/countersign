from datetime import date

import pytest

from countersign.gate import Gate
from countersign.rules import Change, Rules, Source
from countersign.simulator import SimulatedPartnerCentral

TODAY = date(2026, 12, 25)


@pytest.fixture
def sim():
    return SimulatedPartnerCentral()


@pytest.fixture
def gate(sim, tmp_path):
    return Gate(sim, sim, tmp_path, today=TODAY)


@pytest.fixture
def ask(gate, sim):
    def run(opportunity):
        row = sim.rows[opportunity]
        return gate.ask(row["request"], [Source(row["note_name"], row["notes"])], opportunity=opportunity)

    return run


@pytest.fixture
def check():
    rules = Rules()

    def run(notes, changes, record=None, **extra):
        record = {"_review_status": "Approved", "company": "Fennick Retail Group", "currency": "USD", "stage": "Qualified", **(record or {})}
        rows = [Change(k, record.get(k), v) for k, v in changes.items()]
        return rules.check(record, rows, [Source("notes", notes)], today=TODAY, **extra)

    return run


def ids(verdict, severity=None):
    return {f.rule for f in verdict.findings if severity in (None, f.severity)}
