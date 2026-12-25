"""An append-only record of who proposed, checked and approved what.

Each line carries the SHA-256 of the line before it, so an edited line, or one
deleted from the middle, breaks the chain. A chain alone cannot show that lines
were cut from its end, so the number and fingerprint of the last line are also
noted in queue.db. `countersign audit verify` compares the two.

What this cannot show: someone who may write to both files can recalculate every
line and the note as well. Only a fingerprint kept somewhere else shows that.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

GENESIS = "0" * 64
FIELDS = ("n", "at", "actor", "event", "proposal", "data")


def _digest(prev: str, body: dict[str, Any]) -> str:
    raw = prev + json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _follows(row: dict[str, Any] | None, n: int, prev: str) -> bool:
    """Is this line number n, unchanged, and written right after the line with fingerprint prev?"""
    if row is None or any(k not in row for k in (*FIELDS, "prev", "hash")):
        return False
    return row["n"] == n and row["prev"] == prev and row["hash"] == _digest(prev, {k: row[k] for k in FIELDS})


def _unnoted(lines: list[dict[str, Any] | None], n: int, prev: str) -> list[dict[str, Any]]:
    """Sound lines that come after the noted end: the program stopped before noting them, or someone else added them."""
    if len(lines) <= n or (n and (lines[n - 1] or {}).get("hash") != prev):
        return []
    extra = []
    for i, row in enumerate(lines[n:], n + 1):
        if not _follows(row, i, prev):
            return []
        prev = row["hash"]  # type: ignore[index]
        extra.append(row)
    return extra  # type: ignore[return-value]


class Ledger:
    def __init__(self, path: str | Path, notes: str | Path | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.notes = Path(notes) if notes else self.path.with_name("queue.db")
        self._lock = threading.Lock()

    @contextmanager
    def _alone(self) -> Iterator[sqlite3.Connection]:
        """Hold the record for one writer or checker, also against other programs on the same folder.

        SQLite's write lock does this on every system, and lets go by itself if the program dies.
        """
        with self._lock:
            db = sqlite3.connect(self.notes, timeout=30, isolation_level=None)
            try:
                db.execute("begin immediate")
                db.execute("create table if not exists record_end(id integer primary key check (id = 1), n integer, hash text, unnoted integer)")
                yield db
                db.execute("commit")
            finally:
                db.close()  # without a commit, this undoes the note

    def _lines(self) -> list[dict[str, Any] | None]:
        """Every line of the file. One that is not a JSON object comes back as None."""
        out: list[dict[str, Any] | None] = []
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8", errors="replace").split("\n"):
                if line.strip():
                    try:
                        row = json.loads(line)
                    except ValueError:
                        row = None
                    out.append(row if isinstance(row, dict) else None)
        return out

    def rows(self) -> list[dict[str, Any]]:
        return [r for r in self._lines() if r is not None]

    def add(self, actor: str, event: str, proposal: int | None = None, **data: Any) -> dict[str, Any]:
        with self._alone() as db:
            lines, noted = self._lines(), db.execute("select n, hash, unnoted from record_end").fetchone()
            if noted is None:  # a new folder, or one from before the end was noted
                last = next((r for r in reversed(lines) if r is not None), {})
                n, prev, unnoted = len(lines), str(last.get("hash", GENESIS)), len(lines)
            else:
                # Always go on from the noted end, not from the end of the file: a cut then leaves a gap for good.
                n, prev, unnoted = noted
                if extra := _unnoted(lines, n, prev):
                    found = self._write(n + len(extra), extra[-1]["hash"], "gate", "found lines not noted", None, {"first": n + 1, "last": n + len(extra)})
                    n, prev = found["n"], found["hash"]
            row = self._write(n, prev, actor, event, proposal, data)
            db.execute("insert or replace into record_end values(1, ?, ?, ?)", (row["n"], row["hash"], unnoted))
            return row

    def _write(self, n: int, prev: str, actor: str, event: str, proposal: int | None, data: dict[str, Any]) -> dict[str, Any]:
        body = {
            "n": n + 1,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "actor": actor,
            "event": event,
            "proposal": proposal,
            "data": json.loads(json.dumps(data, default=str)),
        }
        row = {**body, "prev": prev, "hash": _digest(prev, body)}
        with self.path.open("ab+") as f:
            if f.tell():
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":  # the program stopped in the middle of a line
                    f.write(b"\n")
            f.write((json.dumps(row, ensure_ascii=False) + "\n").encode())
            f.flush()
            os.fsync(f.fileno())  # on disk before the note says that it is
        return row

    def verify(self) -> tuple[bool, str]:
        """Whether a fault was found, and what was checked. The text must not promise more than that."""
        with self._alone() as db:
            lines, noted = self._lines(), db.execute("select n, hash, unnoted from record_end").fetchone()
        prev, count = GENESIS, len(lines)
        for i, row in enumerate(lines, 1):
            if row is None:
                return False, f"The record breaks at line {i}: it cannot be read. It was damaged, or the program stopped while writing it."
            if not _follows(row, i, prev):
                return False, f"The record breaks at line {i}: it was changed, or a line before it was removed."
            prev = row["hash"]
        fine = f"{count} line{'' if count == 1 else 's'}, no edited or missing ones found."
        if noted is None:
            return True, fine + (" Where the record ends was not noted (older version, or a new queue.db), so lines cut from the end would not show." if lines else "")
        n, end, unnoted = noted
        if count < n:
            gone = "The last line is" if n - count == 1 else f"The last {n - count} are"
            return False, f"The record stops at line {count}, but {n} lines were written. {gone} missing."
        if n and lines[n - 1]["hash"] != end:  # type: ignore[index]
            return False, f"The record was rewritten: its lines fit together, but line {n} is not the one that was noted."
        if count > n:
            which = f"Line {count} is" if count - n == 1 else f"Lines {n + 1} to {count} are"
            return False, f"{which} in the record but not noted: the program stopped at that moment, an older version wrote there, or someone added to the file."
        if unnoted:
            fine += f" The first {unnoted} were written before the end was noted, so a cut from that time would not show."
        return True, fine

    def to_csv(self) -> str:
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["line", "time_utc", "who", "event", "proposal", "details", "hash"])
        for i, r in enumerate(self._lines(), 1):
            if r is None:
                w.writerow([i, "", "", "this line cannot be read", "", "", ""])
            else:
                w.writerow([r.get("n"), r.get("at"), r.get("actor"), r.get("event"), r.get("proposal") or "", json.dumps(r.get("data"), ensure_ascii=False), r.get("hash")])
        return out.getvalue()
