"""An append-only record of who proposed, checked and approved what.

Each line carries the SHA-256 of the line before it, so an edited or deleted
line breaks the chain and `countersign audit verify` says where.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


def _digest(prev: str, body: dict[str, Any]) -> str:
    raw = prev + json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


class Ledger:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def rows(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def add(self, actor: str, event: str, proposal: int | None = None, **data: Any) -> dict[str, Any]:
        with self._lock:
            rows = self.rows()
            body = {
                "n": len(rows) + 1,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "actor": actor,
                "event": event,
                "proposal": proposal,
                "data": json.loads(json.dumps(data, default=str)),
            }
            prev = rows[-1]["hash"] if rows else GENESIS
            row = {**body, "prev": prev, "hash": _digest(prev, body)}
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            return row

    def verify(self) -> tuple[bool, str]:
        prev = GENESIS
        rows = self.rows()
        for i, row in enumerate(rows, 1):
            body = {k: row[k] for k in ("n", "at", "actor", "event", "proposal", "data")}
            if row["n"] != i or row["prev"] != prev or row["hash"] != _digest(prev, body):
                return False, f"The record breaks at line {i}: it was changed, or a line before it was removed."
            prev = row["hash"]
        return True, f"{len(rows)} lines, all intact."

    def to_csv(self) -> str:
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["line", "time_utc", "who", "event", "proposal", "details", "hash"])
        for r in self.rows():
            w.writerow([r["n"], r["at"], r["actor"], r["event"], r["proposal"] or "", json.dumps(r["data"], ensure_ascii=False), r["hash"]])
        return out.getvalue()
