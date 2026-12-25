"""The approval record: what `countersign audit verify` must notice, and two programs writing at once."""

import json
import sqlite3
import subprocess
import sys
import threading

import pytest

from countersign.ledger import GENESIS, Ledger, _digest


def filled(tmp_path, lines=6):
    ledger = Ledger(tmp_path / "audit.jsonl")
    for i in range(lines):
        ledger.add("gate", "checked", i)
    return ledger


def text_of(ledger):
    return ledger.path.read_text(encoding="utf-8").splitlines()


def put(ledger, lines):
    ledger.path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def rebuilt(rows):
    """What someone who knows the method can do: recalculate every fingerprint."""
    prev, out = GENESIS, []
    for i, row in enumerate(rows, 1):
        body = {k: row[k] for k in ("at", "actor", "event", "proposal", "data")} | {"n": i}
        body = {k: body[k] for k in ("n", "at", "actor", "event", "proposal", "data")}
        out.append({**body, "prev": prev, "hash": _digest(prev, body)})
        prev = out[-1]["hash"]
    return [json.dumps(r, ensure_ascii=False) for r in out]


def old_folder(tmp_path, lines=4):
    """A folder as version 0.1.0 left it: a chained file, and a queue.db that does not know where it ends."""
    rows = [{"at": "2026-12-25T09:00:00+00:00", "actor": "gate", "event": "checked", "proposal": i, "data": {}} for i in range(lines)]
    ledger = Ledger(tmp_path / "audit.jsonl")
    put(ledger, rebuilt(rows))
    db = sqlite3.connect(tmp_path / "queue.db")
    db.execute("create table proposals(id integer primary key)")
    db.commit()
    db.close()
    return ledger


@pytest.mark.parametrize("gone", [1, 3, 6])
def test_lines_cut_from_the_end_are_noticed(tmp_path, gone):
    ledger = filled(tmp_path)
    put(ledger, text_of(ledger)[:-gone])
    ok, why = ledger.verify()
    assert not ok and ("The last line is missing" if gone == 1 else f"The last {gone} are missing") in why


def test_a_deleted_file_is_noticed(tmp_path):
    ledger = filled(tmp_path)
    ledger.path.unlink()
    assert not ledger.verify()[0]


def test_writing_on_does_not_hide_a_cut(tmp_path):
    ledger = filled(tmp_path)
    put(ledger, text_of(ledger)[:-3])
    ledger.add("gate", "checked", 99)
    ok, why = Ledger(ledger.path).verify()
    assert not ok and "line 4" in why


def test_a_recalculated_record_does_not_match_the_noted_end(tmp_path):
    ledger = filled(tmp_path)
    rows = ledger.rows()
    rows[2]["actor"] = "Asha Rao"
    put(ledger, rebuilt(rows))
    ok, why = ledger.verify()
    assert not ok and "rewritten" in why


def test_a_line_added_by_hand_is_noticed_and_stays_on_record(tmp_path):
    ledger = filled(tmp_path)
    put(ledger, rebuilt(ledger.rows() + [{"at": "2026-12-25T09:00:00+00:00", "actor": "Asha Rao", "event": "approved", "proposal": 1, "data": {}}]))
    ok, why = ledger.verify()
    assert not ok and "Line 7" in why
    ledger.add("gate", "checked", 8)
    assert ledger.verify()[0]
    assert ledger.rows()[7]["event"] == "found lines not noted" and ledger.rows()[7]["data"] == {"first": 7, "last": 7}


def test_a_half_written_line_is_named_and_the_record_goes_on(tmp_path):
    ledger = filled(tmp_path)
    with ledger.path.open("a", encoding="utf-8") as f:
        f.write('{"n": 7, "at": "2026-')
    ok, why = ledger.verify()
    assert not ok and "line 7" in why
    ledger.add("gate", "checked", 7)
    assert ledger.rows()[-1]["proposal"] == 7 and not ledger.verify()[0]
    assert "cannot be read" in ledger.to_csv()


def test_the_message_claims_no_more_than_the_check(tmp_path):
    ok, text = filled(tmp_path).verify()
    assert ok and text == "6 lines, no edited or missing ones found."


def test_a_folder_from_the_older_version_opens_and_says_what_it_cannot_know(tmp_path):
    ledger = old_folder(tmp_path)
    ok, text = ledger.verify()
    assert ok and "not noted" in text
    ledger.add("gate", "checked", 9)
    ok, text = ledger.verify()
    assert ok and text.startswith("5 lines") and "first 4" in text
    put(ledger, text_of(ledger)[:-1])
    assert not ledger.verify()[0]


def test_a_broken_folder_from_the_older_version_stays_broken_and_still_works(tmp_path):
    ledger = old_folder(tmp_path)
    lines = text_of(ledger)
    put(ledger, [lines[0], lines[2], lines[3]])
    ledger.add("gate", "checked", 9)
    ok, why = ledger.verify()
    assert not ok and "line 2" in why


WRITER = "import sys\nfrom countersign.ledger import Ledger\nledger = Ledger(sys.argv[1])\nprint('ready', flush=True)\nsys.stdin.readline()\nfor i in range(60): ledger.add(sys.argv[2], 'checked', i)\n"


def test_two_programs_writing_at_once_keep_one_unbroken_record(tmp_path):
    path = tmp_path / "audit.jsonl"
    running = [subprocess.Popen([sys.executable, "-c", WRITER, str(path), who], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for who in ("serve", "mcp")]
    for p in running:
        assert p.stdout.readline() == "ready\n"
    for p in running:  # both start on the same signal, so they really overlap
        p.stdin.write("go\n")
        p.stdin.flush()
    for p in running:
        p.communicate(timeout=60)
        assert p.returncode == 0
    ledger = Ledger(path)
    assert ledger.verify()[0], ledger.verify()[1]
    who = [r["actor"] for r in ledger.rows()]
    assert who.count("serve") == who.count("mcp") == 60


def test_checking_while_another_thread_writes_gives_no_false_alarm(tmp_path):
    writer, reader, seen = Ledger(tmp_path / "audit.jsonl"), Ledger(tmp_path / "audit.jsonl"), []
    t = threading.Thread(target=lambda: [writer.add("gate", "checked", i) for i in range(80)])
    t.start()
    while t.is_alive():
        seen.append(reader.verify())
    t.join()
    assert all(ok for ok, _ in seen), [w for ok, w in seen if not ok][:1]
