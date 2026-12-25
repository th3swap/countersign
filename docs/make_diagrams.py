"""Draws the two diagrams in the README. Run: python docs/make_diagrams.py"""

from html import escape
from pathlib import Path

INK, SOFT, RULE, PEN, SHEET, DESK = "#16202c", "#4d5b69", "#aab6c1", "#1c3f9e", "#ffffff", "#eef2f5"
OK, ASK, BAD = "#c9ecc4", "#ffe88f", "#ffc9c2"
FONT = "font-family=\"'Avenir Next','Segoe UI',system-ui,sans-serif\""


class Svg:
    def __init__(self, w, h, title):
        self.w, self.h, self.items = w, h, []
        self.title = title

    def box(self, x, y, w, h, head, lines=(), fill=SHEET, stroke=INK, weight=1.6):
        self.items.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}" stroke-width="{weight}"/>')
        n = len(lines)
        top = y + h / 2 - (n * 19) / 2 + 6
        self.text(x + w / 2, top, head, 16, INK, 600)
        for i, line in enumerate(lines):
            self.text(x + w / 2, top + 20 + i * 19, line, 14, SOFT)

    def text(self, x, y, s, size=14, fill=INK, weight=400, anchor="middle"):
        self.items.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}">{escape(s)}</text>')

    def arrow(self, pts, label="", at=None, color=INK, dash=False, anchor="middle"):
        d = "M" + " L".join(f"{x} {y}" for x, y in pts)
        extra = ' stroke-dasharray="6 5"' if dash else ""
        mark = "p" if color == PEN else "k"
        self.items.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2"{extra} marker-end="url(#{mark})"/>')
        if label:
            for i, line in enumerate(label.split("\n")):
                self.text(at[0], at[1] + i * 18, line, 14, color if color == PEN else SOFT, 400, anchor)

    def save(self, path):
        marks = "".join(f'<marker id="{i}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 10 5 0 10z" fill="{c}"/></marker>' for i, c in (("k", INK), ("p", PEN)))
        Path(path).write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" {FONT} role="img" aria-label="{escape(self.title)}"><defs>{marks}</defs><rect width="{self.w}" height="{self.h}" fill="{DESK}"/>' + "".join(self.items) + "</svg>\n", encoding="utf-8")


here = Path(__file__).parent

a = Svg(1080, 560, "Countersign architecture: the gate sits between Partner Central's agent and the person who approves")
a.box(40, 60, 210, 84, "You", ["call notes, emails"], stroke=PEN)
a.box(40, 230, 210, 96, "Claude, Kiro or a script", ["calls propose_update", "has no approve tool"])
a.box(380, 150, 320, 250, "", fill=SHEET, weight=2.4)
a.text(540, 182, "Countersign, on your computer", 16, INK, 600)
for i, (t, s) in enumerate([("AWS rules", "locks, lists, lengths"), ("Your policy", "limits and approvers"), ("Your notes", "a source for every value")]):
    a.items.append(f'<rect x="398" y="{202 + i * 46}" width="284" height="38" fill="{DESK}"/>')
    a.text(410, 226 + i * 46, t, 15, INK, 600, "start")
    a.text(670, 226 + i * 46, s, 13.5, SOFT, 400, "end")
a.text(540, 362, "Record of every step,", 14, SOFT)
a.text(540, 381, "each line sealed to the last", 14, SOFT)
a.box(830, 60, 210, 84, "Partner Central agent", ["MCP: sendMessage", "and getSession"])
a.box(830, 300, 210, 84, "Selling API", ["read only:", "Get and ListOpportunity"])
a.box(380, 460, 320, 70, "Review page", ["evidence beside every change"], stroke=PEN)
a.arrow([(145, 144), (145, 230)], "request and notes", (155, 192), anchor="start")
a.arrow([(250, 278), (380, 278)], "MCP", (315, 268))
a.arrow([(700, 190), (765, 190), (765, 90), (830, 90)], "ask", (755, 145), anchor="end")
a.arrow([(935, 144), (935, 225), (700, 225)], "proposed change", (818, 216))
a.arrow([(830, 342), (700, 342)], "record now", (765, 332))
a.arrow([(500, 400), (500, 460)])
a.arrow([(580, 460), (580, 400)], color=PEN)
a.arrow([(40, 102), (20, 102), (20, 495), (380, 495)], "you approve or reject", (200, 485), color=PEN)
a.save(here / "architecture.svg")

f = Svg(1080, 610, "Process: agent proposes, gate checks, wrong drafts go back, a person approves, the write is read back")
f.box(40, 40, 200, 78, "1. Notes arrive", ["call, email, meeting"])
f.box(320, 40, 200, 78, "2. Agent drafts", ["requires_approval"])
f.box(600, 40, 200, 78, "3. Gate checks", ["rules, policy, notes"])
f.box(860, 40, 180, 78, "AWS is reviewing", ["stop, nothing to do"], fill=DESK)
f.arrow([(240, 79), (320, 79)]); f.arrow([(520, 79), (600, 79)]); f.arrow([(800, 79), (860, 79)], dash=True)
f.box(320, 210, 200, 84, "Wrong draft", ["sent back with reasons,", "at most twice"], fill=BAD)
f.box(600, 210, 200, 84, "Open questions", ["a person must", "tick each one"], fill=ASK)
f.box(840, 210, 200, 84, "Every value backed", ["ready to sign"], fill=OK)
f.arrow([(640, 118), (640, 165), (420, 165), (420, 210)]); f.arrow([(700, 118), (700, 210)]); f.arrow([(760, 118), (760, 165), (940, 165), (940, 210)])
f.arrow([(320, 252), (280, 252), (280, 100), (320, 100)], "agent\ncorrects", (270, 178), anchor="end")
f.box(600, 370, 440, 78, "4. A named person approves or rejects", ["no model can do this step, and no tool offers it"], stroke=PEN, weight=2.4)
f.arrow([(700, 294), (700, 370)]); f.arrow([(940, 294), (940, 370)])
f.box(320, 370, 200, 78, "Rejected", ["agent gets your words"])
f.arrow([(600, 409), (520, 409)], color=PEN)
f.box(600, 500, 200, 78, "5. Record re-read", ["changed since? ask again"])
f.box(840, 500, 200, 78, "6. Agent writes", ["then we read it back"])
f.arrow([(700, 448), (700, 500)], color=PEN); f.arrow([(800, 539), (840, 539)])
f.box(40, 500, 480, 78, "Sealed record", ["who asked, what was proposed, what was caught,", "who signed and what landed"], fill=DESK)
f.arrow([(600, 539), (520, 539)], dash=True)
f.save(here / "process.svg")
