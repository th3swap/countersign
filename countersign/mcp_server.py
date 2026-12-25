"""Tools for Claude, Kiro or any other MCP client.

There is deliberately no approve tool. A model can ask for changes and read the
gate's findings, but only a person at the review page or the command line can
approve, so the thing that drafts a change can never sign it.
"""

from __future__ import annotations

from typing import Any

try:
    from mcp.server import MCPServer  # mcp 2.x
except ImportError:
    from mcp.server.fastmcp import FastMCP as MCPServer  # mcp 1.x

from .fields import FIELDS, show
from .gate import Gate
from .rules import Source
from .sweep import sweep


def _plain(p: dict[str, Any]) -> dict[str, Any]:
    v = p["verdict"]
    return {
        "proposal": p["id"], "customer": p["company"], "opportunity": p["opportunity"], "state": p["state"],
        "changes": [{"field": FIELDS[c["field"]].label, "now": show(c["field"], c["before"]), "proposed": show(c["field"], c["after"]),
                     "evidence": c["backing"]["quote"] or c["backing"]["note"]} for c in v["changes"]],
        "questions_for_a_person": [f["say"] for f in v["findings"] if f["severity"] == "ask"],
        "cannot_be_approved_because": [f["say"] for f in v["findings"] if f["severity"] == "block"],
        "outcome": p["result"] or "",
    }


def build(gate: Gate, page: str = "") -> MCPServer:
    server = MCPServer("countersign")
    where = f"the review page ({page})" if page else "the review page or with 'countersign approve'"

    @server.tool()
    def propose_update(request: str, notes: str, opportunity_id: str = "", notes_name: str = "Notes") -> dict[str, Any]:
        """Ask the Partner Central agent to update an opportunity, using only the notes given.

        Pass the person's notes word for word. Every value the agent proposes is checked against them,
        against AWS's rules and against company policy. Nothing is written until a person approves it.
        """
        out = gate.ask(request, [Source(notes_name, notes)] if notes.strip() else [], opportunity=opportunity_id or None)
        return {"agent_said": out.agent_text, "drafts_sent_back": out.sent_back, "waiting": [_plain(p) for p in out.proposals],
                "next": f"A person must approve or reject at {where}. You cannot approve it." if out.proposals else "No change is waiting."}

    @server.tool()
    def review_queue() -> list[dict[str, Any]]:
        """List the proposals that are waiting for a person."""
        return [_plain(p) for p in gate.queue()]

    @server.tool()
    def explain_proposal(proposal: int) -> dict[str, Any]:
        """Show one proposal with the evidence for each value and what the gate found."""
        return _plain(gate.get(proposal))

    @server.tool()
    def pipeline_questions() -> list[dict[str, Any]]:
        """List open deals with missing, late or unclear details, as questions to ask their owners."""
        return sweep(gate.records, gate.today)

    return server
