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
    return s.save("fig2-pipeline.svg")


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
    return s.save("fig3-dev-history.svg")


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
    return s.save("fig4-ask-or-answer.svg")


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
    return s.save("fig6-lifecycle.svg")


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
    return s.save("fig7-question-types.svg")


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
    return s.save("fig8-noise.svg")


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
    """Rebuild one captured chat with an English gloss under each Vietnamese line."""
    a = bd.Anim(loop=10.0)
    chat = bd.Chat(a, *title)
    for (who, parts), gl in zip(captured, glosses):
        out = []
        for i, (kind, text) in enumerate(parts):
            out.append((kind, text))
            g = gl[i] if i < len(gl) else None
            if g:
                out.append(("en", g))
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
    path = os.path.join(HERE, "fig1-demo.svg")
    bd.save(path, W, [left, right], "Chat demo in Vietnamese with English glosses",
            "Two chats in Vietnamese with an English translation under each line. Left: asked which tasks Linh "
            "still has open, the chat asks which of two people named Linh is meant, then states its reading and "
            "lists two tasks. Right: a manager types shorthand without accents; the chat lists 26 overdue tasks, "
            "names who has the most, and says no late task lacks an owner.",
            a, "Real answers from a test run on a synthetic event. Italic lines are English translations.")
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
    right.bubble("user", 0.1, [("vi", asked["text"]), ("en", "what does Minh still have to do?")])
    right.bubble("ai", 0.1, [("vi", question_vi), ("en", "Do you mean Minh Tr\u1ea7n \u0110\u1ee9c or Minh V\u00f5 Nh\u1eadt?")])
    _buttons(bd, right, [("Minh Tr\u1ea7n \u0110\u1ee9c", "Head of content and speakers"),
                         ("Minh V\u00f5 Nh\u1eadt", "Volunteer team lead")])
    right.out.append('<text x="%d" y="%d" font-size="14.5" fill="%s">A tap sends the option key, not text.</text>'
                     % (right.x + 16, right.y + 14, INK2))
    right.y += 24
    path = os.path.join(HERE, "fig5-options.svg")
    bd.save(path, W, [left, right], "Options the user can tap instead of typing",
            "Left: to the vague message 'any news?', the chat asks which part of the event to check and offers "
            "three options, each with its figure: how the event is going (121 of 248 tasks done, 31 overdue), "
            "budget and spending (72.5% spent), upcoming deadlines (33 due in 7 days). Right: to a Vietnamese "
            "question about Minh, it asks which of two people named Minh is meant and offers both, each with "
            "their role.",
            a, "Real replies from saved test runs; roles translated from the event data.")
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
    made = [demo_bilingual(), pipeline(), dev_history(), ask_or_answer(), options_demo(), lifecycle(),
            question_types(), noise()]
    chrome = find_chrome()
    if not chrome:
        sys.exit("Chrome not found: SVGs written, PNGs skipped")
    for svg in made:
        w, h = size_of(svg)
        to_png(svg, os.path.basename(svg).replace(".svg", ".png"), w, h, chrome)
