"""Command line for Countersign."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import webbrowser
from datetime import date
from pathlib import Path

from . import __version__
from .fields import FIELDS, show
from .gate import UNCLEAR, Gate, NotAllowed
from .rules import Rules, Source
from .transport import ENDPOINT, AgentError, HttpAgent


def _gate(a: argparse.Namespace) -> Gate:
    rules = Rules(policy=a.policy or "policy")
    home = Path(a.home).expanduser()
    if a.simulate:
        from .simulator import SimulatedPartnerCentral, demo_script

        sim = SimulatedPartnerCentral()
        return Gate(sim, sim, home, rules, today=date.fromisoformat(str(demo_script()["today"])))
    from .records import SellingApi

    return Gate(HttpAgent(a.catalog, a.url, profile=a.profile), SellingApi(a.catalog, profile=a.profile), home, rules)


def _print(p: dict) -> None:
    print(f"\n#{p['id']}  {p['company'] or 'New opportunity'}  {p['opportunity'] or ''}  [{p['state'].replace('_', ' ')}]")
    for c in p["verdict"]["changes"]:
        b = c["backing"]
        print(f"   {FIELDS[c['field']].label}: {show(c['field'], c['before'])} -> {show(c['field'], c['after'])}")
        if b["quote"] or b["note"]:
            print(f"      {b['status']}: {b['quote'] or b['note']}")
    for f in p["verdict"]["findings"]:
        print(f"   {'STOP' if f['severity'] == 'block' else 'ASK '} {f['say']}")


def _demo(a: argparse.Namespace) -> int:
    from .web import serve

    a.simulate = True
    a.home = a.home or ".countersign-demo"
    for f in ("queue.db", "audit.jsonl"):
        (Path(a.home) / f).unlink(missing_ok=True)
    gate = _gate(a)
    print("Demo with invented companies. Nothing reaches AWS.\n")
    for row in gate.agent.script["opportunities"]:  # type: ignore[attr-defined]
        out = gate.ask(row["request"], [Source(row["note_name"], row["notes"])], opportunity=row["id"])
        caught = [f for p in gate.queue("sent_back") if p["opportunity"] == row["id"] for f in p["verdict"]["findings"] if f["severity"] == "block"]
        waiting = f"{len(out.proposals)} waiting for you" if out.proposals else "nothing to approve"
        print(f"{row['company']:26} {len(caught)} mistake{'' if len(caught) == 1 else 's'} caught, {waiting}")
        for f in caught:
            print(f"{'':28}{f['say']}")
    _, url = serve(gate, a.port)
    print(f"\nReview page: {url}\nPress Ctrl+C to stop.")
    return _hold(url, a.no_browser)


def _hold(url: str, quiet: bool) -> int:
    if not quiet:
        webbrowser.open(url)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


def _doctor(a: argparse.Namespace) -> int:
    """Check each thing a real connection needs, and say how to fix what is missing."""
    ok = True

    def line(good: bool, text: str, fix: str = "") -> None:
        nonlocal ok
        ok &= good
        print(("ok    " if good else "FIX   ") + text + (f"\n      {fix}" if fix and not good else ""))

    try:
        import boto3

        who = boto3.Session(profile_name=a.profile).client("sts", region_name="us-east-1").get_caller_identity()
        line(True, f"AWS credentials work (account ending {who['Account'][-4:]})")
    except Exception as e:
        line(False, f"AWS credentials: {type(e).__name__}", "Run 'aws configure', or pass --profile.")
    agent = HttpAgent(a.catalog, a.url, profile=a.profile)
    try:
        tools = agent.tools()
        line({"sendMessage", "getSession"} <= set(tools), f"The agent server answers and offers {', '.join(tools)}")
        reply = agent.send([{"type": "text", "text": "Hello, what can you help me with?"}])
        line(reply["status"] == "complete" and bool(reply["sessionId"]), f"The {a.catalog} agent replies")
    except AgentError as e:
        line(False, f"Agent server: {e}", "Your AWS account must be linked to Partner Central, with AWSPartnerCentralFullAccess on your role.")
    try:
        from .records import SellingApi

        first = next(SellingApi(a.catalog, profile=a.profile).all(), None)
        line(True, "The Selling API answers" + (f" (first opportunity {first['Id']})" if first else " (no opportunities yet)"))
    except Exception as e:
        line(False, f"Selling API: {type(e).__name__}", "Allow partnercentral:ListOpportunities and partnercentral:GetOpportunity.")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="countersign", description="Check every change the AWS Partner Central agent proposes before you approve it.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--home", default=os.environ.get("COUNTERSIGN_HOME", ""), help="folder for the queue and the record")
    p.add_argument("--catalog", choices=["Sandbox", "AWS"], default=os.environ.get("COUNTERSIGN_CATALOG", "Sandbox"), help="Sandbox (default) or AWS for live data")
    p.add_argument("--profile", help="AWS profile name")
    p.add_argument("--policy", help="your own policy file")
    p.add_argument("--url", default=ENDPOINT, help=argparse.SUPPRESS)
    p.add_argument("--simulate", action="store_true", help="use the built-in stand-in for Partner Central")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="try it with invented companies, no AWS account needed")
    s = sub.add_parser("serve", help="open the review page")
    for x in (d, s):
        x.add_argument("--port", type=int, default=8770)
        x.add_argument("--no-browser", action="store_true")
    r = sub.add_parser("ask", help="ask the agent for an update, using your notes")
    r.add_argument("request")
    r.add_argument("--notes", action="append", default=[], help="a text file; repeat for several")
    r.add_argument("--opportunity")
    sub.add_parser("queue", help="list what is waiting")
    for name in ("approve", "reject"):
        x = sub.add_parser(name)
        x.add_argument("proposal", type=int)
        x.add_argument("--name", required=True, help="your name, for the record")
        x.add_argument("--comment", default="")
        if name == "approve":
            x.add_argument("--checked", action="store_true", help="you have checked every open question")
    x = sub.add_parser("check", help="read the record again after an approval whose answer was lost; sends nothing")
    x.add_argument("proposal", type=int)
    sub.add_parser("sweep", help="list questions about stale or thin opportunities")
    sub.add_parser("doctor", help="check your connection to AWS")
    sub.add_parser("mcp", help="run as an MCP server for Claude, Kiro and others")
    au = sub.add_parser("audit", help="check or export the record")
    au.add_argument("what", choices=["verify", "export"])
    a = p.parse_args(argv)

    if a.cmd == "demo":
        return _demo(a)
    a.home = a.home or "~/.countersign"
    if a.cmd == "doctor":
        return _doctor(a)
    try:
        gate = _gate(a)
        if a.cmd == "ask":
            notes = [Source(Path(n).name, Path(n).read_text(encoding="utf-8")) for n in a.notes]
            out = gate.ask(a.request, notes, opportunity=a.opportunity)
            print(out.agent_text)
            print(f"\nSent back to the agent {out.sent_back} time{'' if out.sent_back == 1 else 's'}.")
            for q in out.proposals:
                _print(q)
            if out.proposals:
                print("\nNothing is written yet. Open 'countersign serve', or approve by number.")
        elif a.cmd == "queue":
            rows = gate.queue()
            for q in rows:
                _print(q)
            print("" if rows else "Nothing is waiting.")
            for q in gate.queue(UNCLEAR):
                print(f"\n#{q['id']} {q['company'] or ''} unclear. {q['result'] or ''}\n   Run: countersign check {q['id']}")
        elif a.cmd in ("approve", "reject"):
            q = gate.get(a.proposal)
            ticks = [f"{f['rule']}:{f['field'] or ''}" for f in q["verdict"]["findings"] if f["severity"] == "ask"] if getattr(a, "checked", False) else []
            done = gate.decide(a.proposal, a.cmd, a.name, comment=a.comment, checked=ticks)
            print(f"#{done['id']} {done['state']}. {done['result'] or ''}")
        elif a.cmd == "check":
            done = gate.check_again(a.proposal)
            print(f"#{done['id']} {done['state']}. {done['result'] or ''}")
            return 1 if done["state"] == UNCLEAR else 0
        elif a.cmd == "sweep":
            from .sweep import sweep

            for row in sweep(gate.records, gate.today):
                print(f"\n{row['company']}  {row['opportunity']}  {row['stage']}")
                for q in row["questions"]:
                    print(f"  - {q}")
        elif a.cmd == "audit":
            if a.what == "export":
                print(gate.ledger.to_csv(), end="")
            else:
                good, text = gate.ledger.verify()
                print(text)
                if good and (rows := gate.ledger.rows()):
                    print(f"Line {rows[-1]['n']} has the fingerprint {rows[-1]['hash']}\nKeep a copy outside this folder. Someone who may write here could redo the whole record, and only your copy would show it.")
                return 0 if good else 1
        elif a.cmd == "serve":
            from .web import serve

            _, url = serve(gate, a.port)
            print(f"Review page: {url}\nPress Ctrl+C to stop.")
            return _hold(url, a.no_browser)
        elif a.cmd == "mcp":
            from .mcp_server import build
            from .web import serve

            _, url = serve(gate, 0)
            # The key must not reach the model, so the full link goes to stderr and a file only you can read.
            link = Path(a.home).expanduser() / "review-link.txt"
            link.touch(mode=0o600, exist_ok=True)
            link.write_text(url + "\n", encoding="utf-8")
            print(f"Review page: {url}", file=sys.stderr)
            build(gate, f"link in {link}").run()
    except (NotAllowed, AgentError, FileNotFoundError) as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
