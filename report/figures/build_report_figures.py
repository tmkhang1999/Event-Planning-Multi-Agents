"""Static figures for report/lessons-text-to-sql.md (warm palette, no cyan).

Numbers come from docs/results.md and docs/progress.md; edit them here, not in the SVGs.
Figure 1 redraws assets/chat-demo-vi.svg with English glosses (build_demo.py), without animation.
Run: python3 report/figures/build_report_figures.py  (writes SVGs, then PNGs if Chrome is found)
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
INK, INK2, NEUTRAL, TINT = "#292724", "#625C56", "#F2F0EC", "#FAF8F4"
PEACH, MINT, LAV, BUTTER, GRID, TERRA = "#F8B79B", "#A7DFC1", "#D9CBEF", "#F7E4A1", "#E6E3DE", "#A34730"
FONT = '-apple-system, &quot;Segoe UI&quot;, Helvetica, Arial, sans-serif'


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Svg:
    def __init__(self, w, h, title, desc):
        self.w, self.h, self.parts = w, h, []
        self.head = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
                     'font-family="%s" role="img"><title>%s</title><desc>%s</desc>'
                     '<rect width="%d" height="%d" rx="6" fill="%s"/>'
                     % (w, h, w, h, FONT, esc(title), esc(desc), w, h, TINT))

    def add(self, s):
        self.parts.append(s)

    def text(self, x, y, s, size=15, anchor="start", fill=INK, weight=None):
        wt = ' font-weight="%s"' % weight if weight else ""
        self.add('<text x="%g" y="%g" font-size="%d" text-anchor="%s" fill="%s"%s>%s</text>'
                 % (x, y, size, anchor, fill, wt, esc(s)))

    def box(self, x, y, w, h, fill, label, sub=None, rx=8, size=16):
        self.add('<rect x="%g" y="%g" width="%g" height="%g" rx="%g" fill="%s" stroke="%s" stroke-width="1.5"/>'
                 % (x, y, w, h, rx, fill, INK))
        lines = label.split("\n")
        n = len(lines) + (1 if sub else 0)
        y0 = y + h / 2 - (n - 1) * 10 + 5
        for i, ln in enumerate(lines):
            self.text(x + w / 2, y0 + i * 20, ln, size, "middle", INK, 600)
        if sub:
            self.text(x + w / 2, y0 + len(lines) * 20, sub, 15, "middle", INK)

    def arrow(self, d, label=None, lx=0, ly=0):
        self.add('<path d="%s" fill="none" stroke="%s" stroke-width="1.6" marker-end="url(#h)"/>' % (d, INK))
        if label:
            self.text(lx, ly, label, 15, "middle", INK2, 600)

    def save(self, name):
        defs = ('<defs><marker id="h" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
                'orient="auto"><path d="M1 1 L9 5 L1 9" fill="none" stroke="%s" stroke-width="1.6"/></marker></defs>'
                % INK)
        path = os.path.join(HERE, name)
        with open(path, "w") as f:
            f.write(self.head + defs + "".join(self.parts) + "</svg>\n")
        print("wrote", os.path.relpath(path, ROOT))
        return path


W = 760  # viewBox width; shown at about 700 px on Medium, so 15-16 px text stays readable


def legend(s, items, y=24, x=20, step=170):
    for i, (fill, name) in enumerate(items):
        xi = x + i * step
        s.add('<rect x="%d" y="%d" width="22" height="16" rx="3" fill="%s" stroke="%s"/>' % (xi, y - 13, fill, INK))
        s.text(xi + 30, y, name, 15, "start", INK2)


def pipeline():
    s = Svg(W, 400, "How one message is answered",
            "The message with the last turns goes to grounding (code), then the action step (model), then checks "
            "(code) that can send findings back to the model up to two times. The chosen action is a fixed query "
            "built by code, model-written SQL that passes a guard (code), or a question back or plain reply. Queries "
            "run on views of this project only, and a model call writes the reply from the rows.")
    legend(s, ((PEACH, "model call"), (LAV, "code"), (BUTTER, "no data needed")))
    y1 = 70
    s.box(20, y1, 150, 70, NEUTRAL, "Message", "+ last turns")
    s.arrow("M170 105 H196")
    s.box(200, y1, 150, 70, LAV, "Grounding", "find names, dates")
    s.arrow("M350 105 H376")
    s.box(380, y1, 150, 70, PEACH, "Action step", "choose, fill spec")
    s.arrow("M530 105 H556")
    s.box(560, y1, 180, 70, LAV, "Checks", "compare with message")
    s.add('<path d="M650 70 V52 H455 V66" fill="none" stroke="%s" stroke-width="1.6" stroke-dasharray="5 4" '
          'marker-end="url(#h)"/>' % INK)
    s.text(552, 46, "findings, at most 2 rounds", 15, "middle", INK2)
    # the chosen action fans out
    s.add('<path d="M650 140 V158 H95 M95 158 V176 M290 158 V176 M650 158 V176" fill="none" stroke="%s" '
          'stroke-width="1.6"/>' % INK)
    for x in (95, 290, 650):
        s.arrow("M%d 170 V180" % x)
    y2 = 184
    s.box(20, y2, 150, 70, LAV, "Fixed query", "code writes SQL")
    s.box(215, y2, 150, 70, PEACH, "Model SQL", "rare cases")
    s.arrow("M365 219 H391")
    s.box(395, y2, 120, 70, LAV, "Guard", "one SELECT")
    s.box(560, y2, 180, 70, BUTTER, "Ask back or", "plain reply", size=16)
    y3 = 310
    s.arrow("M95 254 V306")
    s.add('<path d="M455 254 V282 H140 V306" fill="none" stroke="%s" stroke-width="1.6" marker-end="url(#h)"/>' % INK)
    s.box(20, y3, 220, 70, NEUTRAL, "Run", "this project only, read-only")
    s.arrow("M240 345 H286")
    s.box(290, y3, 160, 70, PEACH, "Write reply", "from the rows")
    s.arrow("M450 345 H506")
    s.box(510, y3, 110, 70, MINT, "Reply")
    s.add('<path d="M650 254 V345 H624" fill="none" stroke="%s" stroke-width="1.6" marker-end="url(#h)"/>' % INK)
    return s.save("pipeline.svg")


def dev_history():
    groups = (("gpt-4o-mini", (("First version (V1)", 20, "gpt-5.4"), ("+ fixed queries", 37, "gpt-5.4"),
                               ("+ action step", 52, "Claude"))),
              ("gpt-6-luna", (("Action step", 79, "Claude"), ("+ first fixes", 82, "Claude"),
                              ("+ grounding and checks", 89, "Claude"))))
    x0, w, step = 230, 400, 40
    s = Svg(W, 420, "Development history on the first development set",
            "Six bars in two groups by model. With gpt-4o-mini: first version 20%, fixed queries 37%, action step "
            "52%. With gpt-6-luna: action step 79%, first fixes 82%, grounding and checks 89%. The first two bars "
            "were graded by gpt-5.4 and the rest by Claude graders.")
    s.text(20, 30, "Correct responses, first development set (250 messages)", 16, "start", INK, 600)
    y = 52
    for model, rows in groups:
        s.text(20, y + 18, "Model: " + model, 15, "start", INK2, 600)
        y += 28
        for name, v, grader in rows:
            s.text(x0 - 12, y + 19, name, 15, "end", INK)
            last = v == 89
            s.add('<rect x="%d" y="%d" width="%.1f" height="24" rx="3" fill="%s" stroke="%s" stroke-width="1.2"/>'
                  % (x0, y + 3, w * v / 100, PEACH if last else NEUTRAL, INK))
            s.text(x0 + w * v / 100 + 8, y + 20, "%d%%" % v, 15, "start", INK, 600)
            s.text(W - 20, y + 20, grader, 15, "end", INK2)
            y += step
        y += 6
    s.text(W - 20, 30, "graded by", 15, "end", INK2)
    s.add('<line x1="20" y1="%d" x2="%d" y2="%d" stroke="%s"/>' % (y, W - 20, y, GRID))
    s.text(20, y + 24, "Tuned on this set throughout. Code, model and grader changed at different steps.", 15,
           "start", INK2)
    return s.save("dev-history.svg")


def ask_or_answer():
    s = Svg(W, 400, "The core ask-or-answer rule",
            "Code checks whether one reading is clear from the message or the previous turn; if so the chat answers "
            "and states the reading. If not, and there are a few candidates with short answers, it answers for each. "
            "Otherwise it asks one question with options.")
    legend(s, ((LAV, "decided in code"), (MINT, "answer"), (BUTTER, "question back")))
    s.box(20, 60, 150, 80, NEUTRAL, "Message", "+ candidates")
    s.arrow("M170 100 H206")
    s.box(210, 55, 190, 90, LAV, "One clear\nreading?")
    s.arrow("M400 100 H446", "yes", 423, 90)
    s.box(450, 65, 290, 70, MINT, "Answer", "and say which reading")
    s.arrow("M305 145 V191", "no", 322, 174)
    s.box(210, 195, 190, 100, LAV, "A few candidates,\nshort answers?", "up to 3 people, 10 rows in all")
    s.arrow("M400 245 H446", "yes", 423, 235)
    s.box(450, 210, 290, 70, MINT, "Answer for each", "in one reply")
    s.add('<path d="M305 295 V345 H446" fill="none" stroke="%s" stroke-width="1.6" marker-end="url(#h)"/>' % INK)
    s.text(322, 325, "no", 15, "middle", INK2, 600)
    s.box(450, 310, 290, 70, BUTTER, "Ask one question", "with options to tap")
    return s.save("ask-or-answer.svg")


def lifecycle():
    # Scores stay out of this figure (Figure 3 has the development history), except the test event's.
    rows = (("Dev 1", "Wedding, 55 tasks", 250, ((1.0, NEUTRAL, "failures read and tuned on from the start"),)),
            ("Dev 2", "Conference, 257 tasks", 119, ((1.0, NEUTRAL, "failures read and tuned on"),)),
            ("Held-out", "Year-end party, 250 tasks", 120,
             ((0.5, MINT, "first measured blind"), (0.5, NEUTRAL, "then read and tuned on"))),
            ("Test", "Road race, 260 tasks", 360, ((1.0, MINT, "counts only: 80% first run, 83% later"),)))
    x0, w, step = 290, 450, 74
    s = Svg(W, 70 + step * len(rows) + 20, "How each test event was used",
            "Four rows. Dev 1, a wedding with 250 messages, and Dev 2, a conference with 119 messages, were "
            "read and tuned on. Held-out, a year-end party with 120 messages, was first measured blind and then "
            "read and tuned on. Test, a road race with 360 messages, is read only as counts: 80% on its first "
            "run, 83% later.")
    legend(s, ((NEUTRAL, "failures read, code tuned"), (MINT, "measured without reading messages")), step=250)
    y = 50
    for name, event, n, segs in rows:
        s.text(20, y + 26, name, 16, "start", INK, 600)
        s.text(20, y + 48, "%s, %d msgs" % (event, n), 14, "start", INK2)
        x = x0
        for frac, fill, label in segs:
            ww = w * frac
            s.add('<rect x="%.1f" y="%d" width="%.1f" height="44" rx="6" fill="%s" stroke="%s" stroke-width="1.4"/>'
                  % (x, y + 8, ww - 4, fill, INK))
            s.text(x + ww / 2 - 2, y + 36, label, 15, "middle", INK)
            x += ww
        y += step
    return s.save("lifecycle.svg")


def question_types():
    rows = [("Write request (declined)", 24, 24), ("Not in the data", 23, 24), ("Small talk", 23, 24),
            ("A fact in notes", 43, 48), ("A stored field", 40, 48), ("List", 48, 60), ("Comparison", 19, 24),
            ("Ranking or grouping", 19, 24), ("Yes or no", 18, 24), ("Count or sum", 24, 36), ("Event overview", 7, 24)]
    x0, w, top, step = 220, 380, 60, 34
    s = Svg(W, top + step * len(rows) + 50, "Correct responses per question type on the test event",
            "Bars per question type, sorted: write request declined 100%, not stored 96%, small talk 96%, a fact in "
            "notes 90%, a stored field 83%, list 80%, comparison 79%, ranking 79%, yes or no 75%, count or sum 67%, "
            "overview 29%. A dashed line marks the overall rate of 80%.")
    s.text(20, 30, "Test event, 360 messages, one run on gpt-6-luna", 16, "start", INK, 600)
    bottom = top + step * len(rows)
    for p in (0, 25, 50, 75, 100):
        x = x0 + w * p / 100
        s.add('<line x1="%g" y1="%d" x2="%g" y2="%d" stroke="%s"/>' % (x, top - 6, x, bottom, GRID))
        s.text(x, bottom + 22, "%d%%" % p, 15, "middle", INK2)
    for i, (name, right, n) in enumerate(rows):
        y = top + i * step
        share = 100.0 * right / n
        s.text(x0 - 12, y + 19, name, 15, "end", INK)
        s.add('<rect x="%d" y="%d" width="%.1f" height="22" rx="3" fill="%s" stroke="%s" stroke-width="1.2"/>'
              % (x0, y + 4, w * share / 100, PEACH if share < 70 else NEUTRAL, INK))
        # halo so the value stays readable where the overall line crosses it
        s.add('<text x="%g" y="%d" font-size="15" fill="%s" stroke="%s" stroke-width="5" paint-order="stroke">%s</text>'
              % (x0 + w * share / 100 + 8, y + 20, INK, TINT, "%d%%  (%d/%d)" % (round(share), right, n)))
    xo = x0 + w * 0.80
    s.parts.insert(0, '<line x1="%g" y1="%d" x2="%g" y2="%d" stroke="%s" stroke-width="1.6" stroke-dasharray="6 4"/>'
                   % (xo, top - 14, xo, bottom, TERRA))
    s.text(xo, top - 18, "overall 80% (288/360)", 15, "middle", TERRA, 600)
    return s.save("question-types.svg")


def noise():
    groups = (("Same answers, graded twice", (("held-out", 96, 102, 120), ("dev2", 100, 98, 119))),
              ("Same code, run twice", (("dev2", 102, 104, 119), ("dev2, later version", 109, 107, 119))))
    lo, hi, x0, w = 90, 115, 230, 440
    s = Svg(W, 380, "Two sources of variation in the score",
            "Two groups. Same answers graded twice: held-out 96 then 102 of 120; dev2 100 then 98 of 119. Same code "
            "run twice: dev2 102 and 104 of 119; a later version 109 and 107 of 119.")
    s.text(20, 30, "How much a score moves when nothing changes", 16, "start", INK, 600)
    y = 60
    ys = []
    for title, rows in groups:
        s.text(20, y + 10, title, 15, "start", INK2, 600)
        y += 30
        for name, a, b, n in rows:
            yy = y + 16
            ys.append(yy)
            xa, xb = (x0 + w * (v - lo) / (hi - lo) for v in (a, b))
            s.text(x0 - 16, yy + 5, name, 15, "end", INK)
            s.add('<line x1="%g" y1="%d" x2="%g" y2="%d" stroke="%s" stroke-width="3"/>' % (xa, yy, xb, yy, PEACH))
            for xv, v in ((xa, a), (xb, b)):
                s.add('<circle cx="%g" cy="%d" r="7" fill="%s" stroke="%s" stroke-width="1.5"/>' % (xv, yy, TERRA, INK))
                s.text(xv, yy - 12, str(v), 15, "middle", INK)
            s.text(x0 + w + 12, yy + 5, "of %d" % n, 15, "start", INK2)
            y += 50
        y += 6
    bottom = y
    for v in range(lo, hi + 1, 5):
        x = x0 + w * (v - lo) / (hi - lo)
        s.add('<line x1="%g" y1="%d" x2="%g" y2="%d" stroke="%s"/>' % (x, 80, x, bottom - 20, GRID))
        s.text(x, bottom, str(v), 15, "middle", INK2)
    s.parts = [p for p in s.parts if 'stroke="%s"/>' % GRID in p] + [p for p in s.parts if 'stroke="%s"/>' % GRID not in p]
    s.text(x0 + w / 2, bottom + 26, "correct responses (about 120 messages)", 15, "middle", INK2)
    return s.save("noise.svg")


MONO = 'Menlo, Consolas, &quot;DejaVu Sans Mono&quot;, monospace'


def _pill(s, x, y, label, fill=PEACH, size=14):
    w = 9 + len(label) * size * 0.56
    s.add('<rect x="%g" y="%g" width="%.0f" height="24" rx="12" fill="%s" stroke="%s" stroke-width="1.2"/>'
          % (x, y, w, fill, INK))
    s.text(x + w / 2, y + 17, label, size, "middle", INK, 600)
    return w


def messy_messages():
    """Real messages from the development and held-out events (ids in comments); none from the test event."""
    rows = (("Language", "no accents, shorthand", "con bn cv tre ma chua co pic",  # held-out h21-t3
             "how many late tasks have no owner?",
             ("bn = how many", "cv = tasks", "tre = late", "pic = owner")),
            ("Language", "English mixed in", "vu layout vip ai pic, dl khi nao",  # held-out h23-t1
             "who owns the VIP layout, and when is it due?",
             ("layout vip = a task title", "dl = deadline")),
            ("Language", "amounts", "10tr la coc hay thanh toan het r a",  # dev 1 s047-t3
             "is the 10 million a deposit or the full payment?",
             ("10tr = 10,000,000 dong", "coc = deposit")),
            ("Conversation", "follow-up",
             "C\u00f3 c\u00e1i n\u00e0o tr\u1ec5 h\u1ea1n r\u1ed3i ko \u1ea1",  # held-out h31-t2
             "any of them already late?",
             ("any of them = the 27 open tasks of the last answer",)),
            ("Unclear", "two people match", "Linh con cv j",  # held-out h22-t1
             "what does Linh still have to do?",
             ("Linh = 2 people in this event", "j = what")))
    step = 100
    s = Svg(W, 50 + step * len(rows), "What users actually type",
            "Five real messages with what each hard word means. Shorthand without accents: 'con bn cv tre ma chua "
            "co pic', how many late tasks have no owner. English mixed in: 'vu layout vip ai pic, dl khi nao', who "
            "owns the VIP layout and when is it due. An amount: '10tr la coc hay thanh toan het r a', is the 10 "
            "million a deposit or the full payment. A follow-up: 'any of them already late?' refers to the 27 open "
            "tasks of the last answer. An unclear name: 'Linh con cv j', and the event has two people named Linh.")
    s.text(20, 30, "Real messages from the development and held-out events", 16, "start", INK, 600)
    y = 52
    last = None
    for group, kind, msg, en, glosses in rows:
        if group != last:
            s.text(20, y + 22, group, 15, "start", INK, 700)
            last = group
        s.text(20, y + 44, kind, 14, "start", INK2)
        s.add('<rect x="190" y="%d" width="550" height="%d" rx="8" fill="%s" stroke="%s" stroke-width="1.2"/>'
              % (y + 4, step - 14, NEUTRAL, INK))
        s.text(204, y + 28, '"%s"' % msg, 16, "start", INK, 600)
        s.text(204, y + 49, "= " + en, 15, "start", INK)
        x = 204
        for g in glosses:
            x += _pill(s, x, y + 58, g, BUTTER, 13) + 8
        y += step
    return s.save("messy-messages.svg")


def _spec_box(s, x, y, w, spec, changed):
    h = 14 + 22 * len(spec)
    s.add('<rect x="%g" y="%g" width="%g" height="%g" rx="6" fill="white" stroke="%s" stroke-width="1.2"/>'
          % (x, y, w, h, INK))
    for i, (k, v) in enumerate(spec):
        yy = y + 8 + 22 * i
        if k in changed:
            s.add('<rect x="%g" y="%g" width="%g" height="21" rx="3" fill="%s"/>' % (x + 4, yy, w - 8, PEACH))
        s.add('<text x="%g" y="%g" font-family="%s" font-size="13.5" fill="%s">%s: %s</text>'
              % (x + 12, yy + 15, MONO, INK, esc(k), esc(v)))
    return h


def follow_up_spec():
    """Two real follow-ups whose spec changed in one field: held-out h31-t1/t2 (final-heldout-gpt6luna.json)
    and dev 2 c41-t1/t2 (a2-dev2-run1-gpt6luna.json). person_words is left out: it only echoes the message."""
    pairs = (("Held-out event",
              ("Em c\u00f2n nh\u1eefng vi\u1ec7c n\u00e0o ch\u01b0a xong v\u1eady \u1ea1", "which tasks do I still have open?",
               (("subject", "tasks"), ("person", "me"), ("status", "open")), "27 rows"),
              ("C\u00f3 c\u00e1i n\u00e0o tr\u1ec5 h\u1ea1n r\u1ed3i ko \u1ea1", "any of them already late?",
               (("subject", "tasks"), ("person", "me"), ("status", "overdue")), "2 rows"), {"status"}),
             ("Second development event",
              ("Th\u00e1ng 11 m\u00ecnh chi h\u1ebft bn r\u1ed3i nh\u1ec9", "how much did we spend in November?",
               (("subject", "expenses"), ("measure", "total"), ("date_from", "2026-11-01"), ("date_to", "2026-11-30")),
               "1 row"),
              ("T\u00e1ch theo t\u1eebng h\u1ea1ng m\u1ee5c gi\u00fap c", "split it by category for me",
               (("subject", "expenses"), ("measure", "total"), ("group_by", "category"), ("date_from", "2026-11-01"),
                ("date_to", "2026-11-30")), "11 rows"), {"group_by"}))
    height = 48 + sum(34 + 46 + (14 + 22 * len(b[2])) + 40 for _, _, b, _ in pairs) - 6
    s = Svg(W, height, "A follow-up is the previous spec with one field changed",
            "Two real follow-ups. Held-out event: 'which tasks do I still have open?' gives subject tasks, person "
            "me, status open, 27 rows; the follow-up 'any of them already late?' keeps subject and person and "
            "changes status to overdue, 2 rows. Second development event: 'how much did we spend in November?' "
            "gives expenses, total, 1 to 30 November, 1 row; 'split it by category' adds group_by category, 11 rows.")
    legend(s, ((PEACH, "the one field the follow-up changed"),), step=300)
    y = 48
    for title, a, b, changed in pairs:
        s.text(20, y + 22, title, 15, "start", INK, 700)
        y += 34
        hs = []
        for col, (msg, en, spec, rows) in enumerate((a, b)):
            x = 20 + col * 380
            s.text(x, y + 16, ("Turn 1: " if col == 0 else "Follow-up: ") + en, 15, "start", INK, 600)
            s.text(x, y + 36, 'typed: "%s"' % msg, 14, "start", INK2)
            h = _spec_box(s, x, y + 46, 340, spec, changed if col else set())
            s.text(x + 340, y + 46 + h + 20, rows, 14, "end", INK2, 600)
            hs.append(h)
        s.arrow("M362 %d H396" % (y + 46 + hs[0] / 2))
        y += 46 + max(hs) + 40
    return s.save("follow-up-spec.svg")


def sql_guard():
    """From modules/services/graphs/event_database/sql_guard.py, event_sql.py (3 attempts) and
    utils/db_engine.py (read-only session, 15 s default limit)."""
    s = Svg(W, 470, "Safeguards for model-written SQL",
            "Model-written SQL goes through three steps in code. Refuse: it must be one SELECT statement, read only "
            "allowed tables (at most 12 reads), call only listed functions and name no other project. Rewrite: "
            "every table becomes a view of this project, and a row limit is added. Run: in a read-only session with "
            "a 15-second limit. A refusal or a database error goes back to the model, up to three attempts.")
    legend(s, ((PEACH, "model call"), (LAV, "code"), (MINT, "result")))
    s.box(20, 60, 160, 70, PEACH, "Model SQL", "separate call")
    s.arrow("M180 95 H216")
    # 1. refuse
    s.add('<rect x="220" y="50" width="520" height="130" rx="8" fill="%s" stroke="%s" stroke-width="1.5"/>' % (LAV, INK))
    s.text(236, 76, "1. Refuse unless", 16, "start", INK, 700)
    for i, ln in enumerate(("one statement, and it is a SELECT (WITH allowed)",
                            "only allowed tables, at most 12 table reads",
                            "only listed functions, no @variables",
                            "no other project named")):
        s.text(250, 102 + 22 * i, "- " + ln, 15, "start", INK)
    s.arrow("M480 180 V206")
    # 2. rewrite
    s.add('<rect x="220" y="210" width="520" height="120" rx="8" fill="%s" stroke="%s" stroke-width="1.5"/>' % (LAV, INK))
    s.text(236, 236, "2. Rewrite every table as a view of this project", 16, "start", INK, 700)
    for i, ln in enumerate(("   planz_tasks t", "=> (SELECT * FROM planz_tasks WHERE project_id = 7) AS t")):
        s.add('<text x="250" y="%d" font-family="%s" font-size="13.5" fill="%s" xml:space="preserve">%s</text>'
              % (262 + 22 * i, MONO, INK, esc(ln)))
    s.text(250, 316, "- LIMIT 50 added; a LIMIT the model wrote is cut to 200", 15, "start", INK)
    s.arrow("M480 330 V356")
    # 3. run
    s.add('<rect x="220" y="360" width="330" height="80" rx="8" fill="%s" stroke="%s" stroke-width="1.5"/>' % (NEUTRAL, INK))
    s.text(236, 386, "3. Run", 16, "start", INK, 700)
    s.text(250, 412, "read-only session, 15-second limit", 15, "start", INK)
    s.arrow("M550 400 H596")
    s.box(600, 365, 140, 70, MINT, "Rows")
    # failures go back to the model
    s.add('<path d="M220 150 H50 V134" fill="none" stroke="%s" stroke-width="1.6" stroke-dasharray="5 4" '
          'marker-end="url(#h)"/>' % TERRA)
    s.add('<path d="M220 420 H50 V150" fill="none" stroke="%s" stroke-width="1.6" stroke-dasharray="5 4"/>' % TERRA)
    for i, ln in enumerate(("the exact problem", "or database error", "goes back to the", "model; up to 3", "attempts")):
        s.text(62, 240 + 20 * i, ln, 15, "start", TERRA, 600)
    return s.save("sql-guard.svg")


def grader_agreement():
    """Numbers from Section 4.5 (docs/results.md): one grading round of 577 answers."""
    groups = (("Grader pair agrees on content (one round, 577 answers)",
               (("Claude + Claude", 211, 220, NEUTRAL), ("ChatGPT + ChatGPT", 58, 60, NEUTRAL),
                ("Claude + ChatGPT", 211, 297, PEACH))),
              ("Both graders agree on every field",
               (("Sheet: reference rows only", 431, 577, PEACH), ("+ the event's data", 538, 578, NEUTRAL))))
    x0, w = 250, 380
    s = Svg(W, 330, "Two graders from one family agree; mixed pairs do not",
            "Content agreement: Claude with Claude 211 of 220 (96%), ChatGPT with ChatGPT 58 of 60 (97%), Claude "
            "with ChatGPT 211 of 297 (71%). Agreement on every field: 431 of 577 (75%) when the grading sheet held "
            "only the reference rows, 538 of 578 (93%) after the event's data was added to every sheet.")
    y = 20
    for title, rows in groups:
        s.text(20, y + 16, title, 16, "start", INK, 600)
        y += 30
        for name, a, n, fill in rows:
            share = 100.0 * a / n
            s.text(x0 - 12, y + 19, name, 15, "end", INK)
            s.add('<rect x="%d" y="%d" width="%d" height="24" rx="3" fill="%s"/>' % (x0, y + 3, w, GRID))
            s.add('<rect x="%d" y="%d" width="%.1f" height="24" rx="3" fill="%s" stroke="%s" stroke-width="1.2"/>'
                  % (x0, y + 3, w * share / 100, fill, INK))
            s.text(x0 + w + 10, y + 20, "%d%%  (%d/%d)" % (round(share), a, n), 15, "start", INK, 600)
            y += 38
        y += 22
    s.text(20, y + 4, "Same model in both passes of the second group, so part of the gain may be shared bias.",
           15, "start", INK2)
    return s.save("grader-agreement.svg")


def dropped_ideas():
    """One square per message, numbers from Table 2 (docs/progress.md)."""
    S, G, PER = 12, 3, 26
    rows = (("Continue the previous turn", "when a message names nothing",
             ((1, MINT, "fixed"), (4, PEACH, "broke")), None),
            ("Drop filters the message", "does not state (replayed)",
             ((1, MINT, "fixed"), (21, PEACH, "broke")), None),
            ("Cue words for \"my tasks\"", "35 correct filters",
             ((27, MINT, "kept"), (8, "white", "lost"), (6, PEACH, "added, not asked")), None),
            ("Its replacement:", "one small model question",
             ((34, MINT, "kept"), (1, "white", "lost")), "34 kept, 1 lost, 0 added"),
            ("\"State another reading\"", "5 open + 69 clear messages",
             ((0, MINT, "filled, open"), (5, "white", "empty, open"), (1, PEACH, "filled, clear"),
              (68, "white", "empty, clear")), "filled on 0 of 5 open messages, and on 1 of 69 clear ones"))
    x0 = 290
    heights = []
    for _, _, segs, _ in rows:
        n = sum(c for c, _, _ in segs)
        heights.append(((n - 1) // PER + 1) * (S + G) + 30)
    s = Svg(W, 70 + sum(heights) + 14 * len(rows), "What the dropped ideas did, one square per message",
            "Continue the previous turn when a message names nothing: fixed 1, broke 4. Drop filters the message "
            "does not state, replayed on saved outputs: fixed 1, broke 21. Cue words for 'my tasks': of 35 correct "
            "filters, 27 kept, 8 lost, and 6 filters added that nobody asked for; its replacement, one small model "
            "question, kept 34 and lost 1. A field asking the model to state another reading was filled on 0 of 5 "
            "open messages and 1 of 69 clear ones.")
    legend(s, ((MINT, "helped or kept"), (PEACH, "harmed"), ("white", "lost or empty")), step=180)
    y = 52
    for (name, sub, segs, label), h in zip(rows, heights):
        s.text(20, y + 14, name, 15, "start", INK, 600)
        s.text(20, y + 34, sub, 14, "start", INK2)
        i = 0
        for count, fill, _ in segs:
            for _ in range(count):
                cx, cy = x0 + (i % PER) * (S + G), y + 2 + (i // PER) * (S + G)
                s.add('<rect x="%d" y="%d" width="%d" height="%d" rx="2" fill="%s" stroke="%s" stroke-width="1"/>'
                      % (cx, cy, S, S, fill, INK))
                i += 1
        lab = label or ", ".join("%d %s" % (c, l) for c, _, l in segs)
        s.text(x0, y + 2 + ((i - 1) // PER + 1) * (S + G) + 14, lab, 14, "start", INK2)
        y += h + 14
    return s.save("dropped-ideas.svg")


# ---- chat figures: reuse the README demo drawing, add English glosses, drop the animation ----

def _demo_module():
    sys.path.insert(0, os.path.join(ROOT, "assets", "figures"))
    import build_demo as bd
    bd.SIZE, bd.GLOSS, bd.LINE = 16, 14.5, 22  # larger text: the report is read at about 700 px
    return bd


def _static(path):
    # Remove the CSS animation so every bubble shows; Medium gets a still image.
    import re
    svg = open(path).read()
    svg = re.sub(r"<style>.*?</style>", "", svg, flags=re.S)
    with open(path, "w") as f:
        f.write(svg)
    print("wrote", os.path.relpath(path, ROOT))
    return path


def _replay(bd, captured, title, glosses):
    """Rebuild one captured chat in English for readers who do not read Vietnamese.

    User bubbles: the English translation first, then the message as typed (the evidence of shorthand and
    missing accents), small. Chat replies: English only; a numbered item keeps its number and date."""
    import re
    a = bd.Anim(loop=10.0)
    chat = bd.Chat(a, *title)
    for (who, parts), gl in zip(captured, glosses):
        if who == "user":
            out = [("vi", gl[0])]
        else:
            out = []
            for i, (kind, text) in enumerate(parts):
                g = gl[i] if i < len(gl) else None
                if g and kind == "item":
                    m = re.match(r"^(\d+\.)\s.*?(, \d\d/\d\d)$", text)
                    g = "%s %s%s" % (m.group(1), g, m.group(2)) if m else g
                out.append((kind, g or text))
        chat.bubble(who, 0.1, out)
    return a, chat


def demo_bilingual():
    """Figure 1: the README's Vietnamese demo with English glosses (translations are mine)."""
    bd = _demo_module()
    cols = []

    class Rec(bd.Chat):
        def __init__(self, anim, x, w, title, tag):
            super().__init__(anim, x, w, title, tag)
            self.parts = []
            cols.append(self)

        def bubble(self, who, t, parts):
            self.parts.append((who, parts))
            super().bubble(who, t, parts)

    orig_chat, orig_save = bd.Chat, bd.save
    bd.Chat, bd.save = Rec, (lambda *args, **kw: None)
    try:
        bd.vietnamese()
    finally:
        bd.Chat, bd.save = orig_chat, orig_save
    left_gl = [["Which tasks does Linh still have open?"],
               ["Do you mean Linh Tr\u1ea7n Kh\u00e1nh or Linh Ph\u1ea1m Ng\u1ecdc?"],
               ["The Linh in company HR; only tasks due from now to the end of next week."],
               ["I read this as: Linh = Linh Tr\u1ea7n Kh\u00e1nh.",
                "Linh Tr\u1ea7n Kh\u00e1nh has 2 open tasks due from today to the end of next week:",
                "Collect costume sizes for the show", "Follow up RSVP, round 1"]]
    right_gl = [["check the list of overdue tasks not done yet"],
                ["26 tasks are overdue and not done:", "Finalize the vegetarian menu",
                 "Confirm the overtime service fee"],
                ["who has the most?"],
                ["Tu\u1ea5n L\u00ea Anh has the most overdue tasks: 6, with 4 in progress and 2 not started."],
                ["how many late tasks have no owner?"],
                ["No task is both overdue and without an owner."],
                ["remind everyone who is late for me"],
                ["I can only read the event's data, so I cannot send reminders, messages or emails. "
                 "I can list the open tasks and their owners so you can remind them yourself."]]
    a, left = _replay(bd, cols[0].parts, (20, 350, "PlanAsk", "Two people named Linh"), left_gl)
    # The last exchange (a refusal to send reminders) is left out to keep the figure short; the text covers it.
    _, right = _replay(bd, cols[1].parts[:6], (390, 350, "PlanAsk", "Shorthand, no accents"), right_gl[:6])
    right.a = a
    path = os.path.join(HERE, "demo.svg")
    bd.save(path, W, [left, right], "Two chats, translated from Vietnamese",
            "Two chats translated from Vietnamese, each user message also shown as typed. Left: asked which tasks Linh "
            "still has open, the chat asks which of two people named Linh is meant, then states its reading and "
            "lists two tasks. Right: a manager types shorthand without accents; the chat lists 26 overdue tasks, "
            "names who has the most, and says no late task lacks an owner.",
            a, "Real answers from a test run on a synthetic event, translated from Vietnamese typed in shorthand.")
    # The same two chats as tested, in Vietnamese only, for readers who want the original wording.
    va = bd.Anim(loop=10.0)
    vchats = []
    for col, parts, (x, tag) in ((cols[0], cols[0].parts, (20, "Hai ng\u01b0\u1eddi t\u00ean Linh")),
                                 (cols[1], cols[1].parts[:6], (390, "Vi\u1ebft t\u1eaft, kh\u00f4ng d\u1ea5u"))):
        c = bd.Chat(va, x, 350, "PlanAsk", tag)
        for who, ps in parts:
            c.bubble(who, 0.1, ps)
        vchats.append(c)
    vpath = os.path.join(HERE, "demo-vi.svg")
    bd.save(vpath, W, vchats, "The same two chats in the original Vietnamese",
            "The two chats of Figure 1 exactly as tested, in Vietnamese: the user messages as typed, some with "
            "accents and some in shorthand without accents, and the chat's replies.",
            va, "Original Vietnamese chats as tested; Figure 1 is the English translation.")
    _static(vpath)
    return _static(path)


def _buttons(bd, chat, items):
    """Draw tappable options under the last bubble, as the page shows them."""
    x, w = chat.x + 16, chat.w - 32
    for label, detail in items:
        lines = bd.wrap(detail, w - 28, 14.5)
        h = 34 + 19 * len(lines)
        chat.out.append('<rect x="%d" y="%d" width="%d" height="%d" rx="10" fill="%s" stroke="%s" stroke-width="1.4"/>'
                        % (x, chat.y + 2, w, h, INK, INK))
        chat.out.append('<rect x="%d" y="%d" width="%d" height="%d" rx="10" fill="%s" stroke="%s" stroke-width="1.4"/>'
                        % (x, chat.y, w, h, BUTTER, INK))
        chat.out.append('<text x="%d" y="%d" font-size="16" font-weight="600" fill="%s">%s</text>'
                        % (x + 14, chat.y + 23, INK, bd.xml(label)))
        for i, ln in enumerate(lines):
            chat.out.append('<text x="%d" y="%d" font-size="14.5" fill="%s">%s</text>'
                            % (x + 14, chat.y + 43 + 19 * i, INK, bd.xml(ln)))
        chat.y += h + 10


def options_demo():
    """Options the user taps instead of typing. Texts are real answers from saved runs (q85-extra x08-t1,
    q85-dev2 c22-t1); the people's roles come from the event data, translated."""
    import json
    bd = _demo_module()
    run = json.load(open(os.path.join(ROOT, "evals", "results", "q85-dev2-gpt6luna.json")))
    asked = [r for r in run if r["id"] == "c22-t1"][0]
    question_vi = asked["answer"].replace("<p>", "").replace("</p>", "").strip()
    a = bd.Anim(loop=10.0)
    left = bd.Chat(a, 20, 350, "PlanAsk", "Vague first message")
    left.bubble("user", 0.1, [("vi", "any news?")])
    left.bubble("ai", 0.1, [("vi", "Which part of the event would you like me to check?")])
    _buttons(bd, left, [("How the event is going", "121 of 248 tasks done, 31 overdue"),
                        ("Budget and spending", "72.5% of the budget spent"),
                        ("Upcoming deadlines", "33 tasks due in the next 7 days")])
    left.out.append('<text x="%d" y="%d" font-size="14.5" fill="%s">No model call: code writes the question.</text>'
                    % (left.x + 16, left.y + 14, INK2))
    left.y += 24
    right = bd.Chat(a, 390, 350, "PlanAsk", "Shared first name")
    right.bubble("user", 0.1, [("vi", "what does Minh still have to do?")])
    # The reply is shown in English only; question_vi is the saved Vietnamese text it translates.
    assert "Minh" in question_vi
    right.bubble("ai", 0.1, [("vi", "Do you mean Minh Tr\u1ea7n \u0110\u1ee9c or Minh V\u00f5 Nh\u1eadt?")])
    _buttons(bd, right, [("Minh Tr\u1ea7n \u0110\u1ee9c", "Head of content and speakers"),
                         ("Minh V\u00f5 Nh\u1eadt", "Volunteer team lead")])
    right.out.append('<text x="%d" y="%d" font-size="14.5" fill="%s">A tap sends the option key, not text.</text>'
                     % (right.x + 16, right.y + 14, INK2))
    right.y += 24
    path = os.path.join(HERE, "options.svg")
    bd.save(path, W, [left, right], "Options the user can tap instead of typing",
            "Left: to the vague message 'any news?', the chat asks which part of the event to check and offers "
            "three options, each with its figure: how the event is going (121 of 248 tasks done, 31 overdue), "
            "budget and spending (72.5% spent), upcoming deadlines (33 due in 7 days). Right: to a Vietnamese "
            "question about Minh, it asks which of two people named Minh is meant and offers both, each with "
            "their role.",
            a, "Real replies from saved test runs, translated from Vietnamese.")
    return _static(path)



def find_chrome():
    for c in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", shutil.which("google-chrome"),
              shutil.which("chromium"), shutil.which("chrome")):
        if c and os.path.exists(c):
            return c
    return None


def to_png(svg_path, out_name, width, height, chrome):
    """Screenshot the SVG at 2x with headless Chrome; Medium does not take SVG."""
    out_dir = os.path.join(HERE, "png")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, out_name)
    html = os.path.join(out_dir, "_page.html")
    with open(html, "w") as f:
        f.write('<html><body style="margin:0;background:#fff"><img src="file://%s" width="%d" height="%d"></body></html>'
                % (svg_path, width, height))
    profile = os.path.join(out_dir, "_chrome")  # own profile so a running Chrome does not block it
    cmd = [chrome, "--headless=new", "--user-data-dir=" + profile, "--no-first-run", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2",
           "--window-size=%d,%d" % (width, height), "--screenshot=%s" % out, "file://" + html]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    os.remove(html)
    shutil.rmtree(profile, ignore_errors=True)
    if r.returncode != 0 or not os.path.exists(out):
        print("PNG failed for %s: %s" % (out_name, r.stderr.strip()[-300:]), file=sys.stderr)
    else:
        print("wrote", os.path.relpath(out, ROOT))


def size_of(svg_path):
    import re
    head = open(svg_path).read(4000)
    m = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', head)
    return int(float(m.group(1))), int(float(m.group(2)))


if __name__ == "__main__":
    # Reading order of the full report (figure numbers live in the Markdown, not in file names)
    made = [demo_bilingual(), os.path.join(HERE, "demo-vi.svg"), messy_messages(), pipeline(), follow_up_spec(), sql_guard(), dev_history(),
            ask_or_answer(), options_demo(), lifecycle(), question_types(), noise(), grader_agreement(),
            dropped_ideas()]
    chrome = find_chrome()
    if not chrome:
        sys.exit("Chrome not found: SVGs written, PNGs skipped")
    for svg in made:
        w, h = size_of(svg)
        to_png(svg, os.path.basename(svg).replace(".svg", ".png"), w, h, chrome)
