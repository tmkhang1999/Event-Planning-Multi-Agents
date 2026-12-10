"""Small explainer figures for the text-to-SQL article (one idea each, few words).
Writes SVGs next to this file and PNGs (2x, for Medium) into png/ when no outdir is given.

Boxes are sized from measured text so they hug their labels. Same palette as
build_report_figures.py. Run: python3 report/figures/build_extra_figures.py [outdir]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_report_figures as b  # noqa: E402
from build_report_figures import INK, INK2, NEUTRAL, PEACH, MINT, LAV, BUTTER, GRID, TERRA, MONO, W  # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else b.HERE
WHITE = "#FFFFFF"

try:
    from PIL import ImageFont
    _F = {}

    def _font(bold, size):
        k = (bold, size)
        if k not in _F:
            _F[k] = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", size * 4, index=1 if bold else 0)
        return _F[k]

    def _tw(t, size, bold):
        return _font(bold, size).getlength(t) / 4.0
except Exception:  # fallback keeps the script portable; boxes get a little looser
    def _tw(t, size, bold):
        return len(t) * size * (0.58 if bold else 0.53)


def tw(t, size=15, bold=False, mono=False):
    return len(t) * size * 0.602 if mono else _tw(t, size, bold)


def norm(line):
    """A line is 'text', (text, True) for bold, or (text, 'bma') with flags b bold, m mono, a accent colour."""
    if isinstance(line, str):
        return line, ""
    t, st = line
    return t, ("b" if st is True else "" if st is False else st)


class Fig(b.Svg):
    def save(self, name):
        defs = ('<defs><marker id="h" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
                'orient="auto"><path d="M1 1 L9 5 L1 9" fill="none" stroke="%s" stroke-width="1.6"/></marker></defs>'
                % INK)
        path = os.path.join(OUT, name)
        with open(path, "w") as f:
            f.write(self.head + defs + "".join(self.parts) + "</svg>\n")
        print("wrote", path)
        return path

    def styled(self, x, y, text, st="", size=15, anchor="start"):
        fam = ' font-family="%s"' % MONO if "m" in st else ""
        col = TERRA if "a" in st else INK
        wt = ' font-weight="600"' if "b" in st else ""
        self.add('<text x="%g" y="%g" font-size="%g" text-anchor="%s" fill="%s"%s%s xml:space="preserve">%s</text>'
                 % (x, y, size, anchor, col, wt, fam, b.esc(text)))

    def chip(self, x, y, lines, fill, minw=0, minh=0, size=15, pad=14, anchor="l", dash=False, stroke=1.5):
        """Box that hugs its text. anchor 'l' = x is left edge, 'c' = centre. Returns (left, top, width, height)."""
        ls = [norm(l) for l in lines]
        w = max(max(tw(tx, size, "b" in st, "m" in st) for tx, st in ls) + 2 * pad, minw)
        h = max(len(ls) * 20 + 16, minh)
        left = x - w / 2 if anchor == "c" else x
        d = ' stroke-dasharray="5 4"' if dash else ""
        self.add('<rect x="%g" y="%g" width="%g" height="%g" rx="6" fill="%s" stroke="%s" stroke-width="%g"%s/>'
                 % (left, y, w, h, fill, INK, stroke, d))
        y0 = y + h / 2 - len(ls) * 10 + 15
        for i, (tx, st) in enumerate(ls):
            self.styled(left + w / 2, y0 + i * 20 - 1, tx, st, size, "middle")
        return left, y, w, h


def grounding():
    s = Fig(W, 266, "Grounding: code looks up the words first",
            "A message asks which tasks Linh still has open. Code finds everyone called Linh before the model "
            "sees the message: Linh Tran Khanh, an HR specialist, and Linh Pham Ngoc, an event coordinator. "
            "The same step turns hom 18 into the 18th and 1tr5 into 1.5 million dong.")
    msg = "Linh con nhung viec gi chua hoan thanh?"
    mw = tw(msg, 15, False, True) + 28
    s.add('<rect x="20" y="22" width="%g" height="38" rx="6" fill="%s" stroke="%s" stroke-width="1.5"/>' % (mw, NEUTRAL, INK))
    lw = tw("Linh", 15, True, True)
    s.add('<text x="34" y="46" font-size="15" font-family="%s" xml:space="preserve"><tspan fill="%s" font-weight="700">Linh</tspan>'
          '<tspan fill="%s"> con nhung viec gi chua hoan thanh?</tspan></text>' % (MONO, TERRA, INK))
    s.text(20 + mw + 12, 46, "which tasks does Linh still have open?", 14, "start", INK2)
    cx = 34 + lw / 2
    s.arrow("M%g 62 V88" % cx)
    look = s.chip(20, 90, [("first-name lookup", True)], LAV, minh=36, minw=180)
    s.arrow("M%g 128 V152" % (look[0] + 40))
    rows = (("Linh Tran Khanh", "HR specialist"), ("Linh Pham Ngoc", "event coordinator"))
    kw = max(tw(a, 14, False, True) for a, _ in rows)
    vw = max(tw(c, 14) for _, c in rows)
    cw = kw + vw + 14 * 2 + 50
    s.add('<rect x="20" y="154" width="%g" height="%g" rx="6" fill="%s" stroke="%s" stroke-width="1.5"/>' % (cw, 20 + 2 * 28 + 14, MINT, INK))
    s.text(34, 176, "added to the prompt: 2 people", 14, "start", INK, 600)
    for i, (a, c) in enumerate(rows):
        yy = 184 + i * 28
        s.add('<rect x="34" y="%d" width="%g" height="22" rx="4" fill="%s" stroke="%s" stroke-width="1"/>' % (yy, cw - 28, WHITE, INK))
        s.styled(42, yy + 16, a, "ma", 14)
        s.text(42 + kw + 26, yy + 16, c, 14, "start", INK)
    # other lookups of the same step
    x0 = 20 + cw + 60
    s.text(x0, 112, "same step, other words", 14, "start", INK2, 600)
    others = (("\"hom 18\"", "on the 18th"), ("\"1tr5\"", "1.5 million dong"))
    for i, (a, c) in enumerate(others):
        yy = 126 + i * 54
        w1 = s.chip(x0, yy, [(a, "m")], NEUTRAL, minh=34, size=14)
        s.arrow("M%g %g H%g" % (w1[0] + w1[2], yy + 17, w1[0] + w1[2] + 36))
        s.chip(w1[0] + w1[2] + 38, yy, [c], MINT, minh=34, size=14)
    return s.save("grounding.svg")


def decision_check():
    s = Fig(W, 232, "Checks after the decision",
            "A message with a time word goes to the action step. The first spec has no date filter, so a code "
            "check sends one finding back. The model decides again, at most twice, and may keep its first choice.")
    y = 28
    a = s.chip(20, y, [("Message", True), ("\"this week\"", "m")], NEUTRAL, minh=56, pad=12)
    b2 = s.chip(a[0] + a[2] + 36, y, [("Action step", True), ("date filter: none", "m")], PEACH, minh=56, pad=12)
    c = s.chip(b2[0] + b2[2] + 36, y, [("Checks", True), "compare with message"], LAV, minh=56, pad=12)
    d = s.chip(c[0] + c[2] + 36, y, [("Query runs", True), "if no finding"], LAV, minh=56, pad=12)
    for p, q in ((a, b2), (b2, c), (c, d)):
        s.arrow("M%g %g H%g" % (p[0] + p[2], y + 28, q[0] - 2))
    bx, cx_ = b2[0] + b2[2] / 2, c[0] + c[2] / 2
    y2 = 120
    f = s.chip(cx_, y2, [("Finding", True), "names a time, no date filter"], BUTTER, anchor="c", minh=76, pad=12)
    r = s.chip(bx, y2, [("Decide again", True), "at most 2 rounds", "may keep its choice"], PEACH, anchor="c", minh=76, pad=12)
    s.arrow("M%g %g V%g" % (cx_, y + 56, y2 - 2))
    s.arrow("M%g %g H%g" % (f[0], y2 + 38, r[0] + r[2] + 2))
    s.arrow("M%g %g V%g" % (bx, y2, y + 58))
    return s.save("checks.svg")


def fixed_query():
    s = Fig(W, 236, "From a structured spec to a fixed query",
            "The model fills a short spec: the subject, a person, whether they are the assignee, a status and a "
            "date range. Code binds those values as parameters of a hand-written query and gets two rows.")
    spec = (("subject", "tasks", ""), ("person", "Linh Tran Khanh", "a"), ("person_part", "assignee", ""),
            ("status", "open", ""), ("date_from", "2026-12-03", ""), ("date_to", "2026-12-13", ""))
    kw = max(tw(k, 14, False, True) for k, _, _ in spec)
    vw = max(tw(v, 14, False, True) for _, v, _ in spec)
    x, y = 20, 40
    w = kw + vw + 14 * 2 + 14
    h = 36 + len(spec) * 22 + 6
    s.add('<rect x="%g" y="%g" width="%g" height="%g" rx="6" fill="%s" stroke="%s" stroke-width="1.5"/>' % (x, y, w, h, PEACH, INK))
    s.text(x + 14, y + 24, "Spec filled by the model", 14, "start", INK, 600)
    for i, (k, v, st) in enumerate(spec):
        yy = y + 46 + i * 22
        s.styled(x + 14, yy + 6, k, "m", 14)
        if st:  # the Linh thread: accent text on a white cell so it stays readable on peach
            s.add('<rect x="%g" y="%g" width="%g" height="20" rx="4" fill="%s"/>'
                  % (x + 14 + kw + 8, yy - 9, tw(v, 14, False, True) + 12, WHITE))
        s.styled(x + 14 + kw + 14, yy + 6, v, "m" + ("b" if st else "") + st, 14)
    my = y + h / 2
    ax0 = x + w + 4
    s.text(ax0 + 60, my - 26, "values bound", 14, "middle", INK2)
    s.text(ax0 + 60, my - 9, "as parameters", 14, "middle", INK2)
    gx = ax0 + 128
    q = s.chip(gx + 18, my - 34, [("Fixed query", True), "hand-written SQL"], LAV, minh=68, pad=12)
    r = s.chip(q[0] + q[2] + 34, my - 34, [("2 rows", True), ("due 7 Dec", "m"), ("due 11 Dec", "m")], MINT, minh=68, pad=12)
    bw = r[0] + r[2] + 18 - gx
    s.add('<rect x="%g" y="%g" width="%g" height="%g" rx="8" fill="none" stroke="%s" stroke-width="1.5" '
          'stroke-dasharray="5 4"/>' % (gx, my - 64, bw, 128, INK2))
    s.text(gx + bw / 2, my + 56, "code only: the model never sees this SQL", 13, "middle", INK2)
    s.arrow("M%g %g H%g" % (ax0, my, q[0] - 2))
    s.arrow("M%g %g H%g" % (q[0] + q[2], my, r[0] - 2))
    return s.save("fixed-query.svg")


def score_reply():
    s = Fig(W, 250, "Score the reply, not only the query",
            "Row one: the query returned the right rows but the sentence was wrong. Row two: there was no SQL to "
            "score, and the reply that asks which Linh was right. The user reads the reply, so it is scored too.")
    xl, xq, xr = 20, 200, 470
    s.text(xq, 34, "query", 15, "start", INK2, 600)
    s.text(xr, 34, "reply the user reads", 15, "start", INK2, 600)
    rows = (("data question", ("right rows", MINT, "due 7 and 11 Dec"), ("wrong sentence", BUTTER, "\"both due 7 Dec\"")),
            ("question back", ("no SQL to score", NEUTRAL), ("correct reply", MINT, "\"Which Linh do you mean?\"")))
    y = 50
    for lab, q, r in rows:
        s.text(xl, y + 34, lab, 15, "start", INK, 600)
        s.chip(xq, y + 6, [(q[0], True)] + ([q[2]] if len(q) > 2 else []), q[1], minw=200, minh=56)
        s.arrow("M%g %g H%g" % (xq + 202, y + 34, xr - 4))
        rl = [(r[0], True)] + ([r[2]] if len(r) > 2 else [])
        s.chip(xr, y + 6, rl, r[1], minw=270, minh=56)
        y += 82
    s.text(xl, y + 18, "Wording is illustrative.", 14, "start", INK2)
    return s.save("score-reply.svg")


def fixed_library():
    s = Fig(W, 300, "Nine fixed queries and the rare model-written SQL",
            "The action step picks one of nine hand-written queries, writes its own SQL only when none fit, or "
            "asks back. Model-written SQL fell from 11-12% to 2-3% of messages on the second development event.")
    names = (("budget summary", "budget per category", "over budget"), ("expenses", "task counts", "task lists"),
             ("milestones", "event info", "members"))
    colw = [max(tw(r[i], 14) for r in names) + 24 for i in range(3)]
    px, py = 230, 38
    s.text(px, 24, "9 fixed queries, written by hand", 15, "start", INK, 600)
    for r, row in enumerate(names):
        cx = px
        for c, n in enumerate(row):
            s.add('<rect x="%g" y="%g" width="%g" height="32" rx="5" fill="%s" stroke="%s" stroke-width="1.5"/>'
                  % (cx, py + r * 42, colw[c], LAV, INK))
            s.text(cx + colw[c] / 2, py + r * 42 + 21, n, 14, "middle", INK)
            cx += colw[c] + 10
    lib_mid = py + 1.5 * 42 + 5
    a = s.chip(20, 100, [("Action step", True), "chooses an action"], PEACH, minh=56, pad=12)
    my = a[1] + a[3] / 2
    m = s.chip(px, 176, [("Model-written SQL", True), "only if no fixed query fits"], PEACH, minh=56, pad=12)
    s.chip(m[0] + m[2] + 14, 176, [("11-12% to 2-3%", True), "of messages, event 2"], NEUTRAL, minh=56, pad=12)
    k = s.chip(px, 248, [("Ask back", True)], NEUTRAL, minh=34, pad=12)
    s.chip(k[0] + k[2] + 14, 248, [("Reply without data", True)], NEUTRAL, minh=34, pad=12)
    bx = a[0] + a[2] + 24
    s.add('<path d="M%g %g H%g M%g %g V%g" fill="none" stroke="%s" stroke-width="1.6"/>'
          % (a[0] + a[2], my, bx, bx, lib_mid, 265, INK))
    s.arrow("M%g %g H%g" % (bx, lib_mid, px - 2))
    s.arrow("M%g %g H%g" % (bx, 204, m[0] - 2))
    s.arrow("M%g %g H%g" % (bx, 265, k[0] - 2))
    return s.save("fixed-queries.svg")


def grader_sheet():
    s = Fig(W, 330, "What the LLM grader sees",
            "The same answer is graded twice. With only the reference rows, the HR role is not on the sheet and "
            "the true detail is flagged as unsupported. With the event data added, the grader can check it.")
    top = s.chip(380, 20, [("Same answer (example)", True), "2 tasks, and Linh is an HR specialist"], NEUTRAL, anchor="c", minh=56)
    cols = (190, 570)
    sheets = (["sheet: reference rows only", "2 tasks, due 7 and 11 Dec", ("HR role: not shown", True)],
              ["sheet: rows + event data", "2 tasks, due 7 and 11 Dec", ("Linh: HR specialist", True)])
    for c, sh in zip(cols, sheets):
        s.chip(c, 112, sh, NEUTRAL, anchor="c", minw=290, minh=76)
        s.chip(c, 214, [("LLM grader", True)], PEACH, anchor="c", minw=290, minh=44)
    res = ((BUTTER, "flag: unsupported claim"), (MINT, "HR role checked"))
    for c, (f, tx) in zip(cols, res):
        s.chip(c, 276, [(tx, True)], f, anchor="c", minw=290, minh=44)
        s.arrow("M%g 188 V212" % c)
        s.arrow("M%g 258 V274" % c)
    ty = top[1] + top[3]
    s.add('<path d="M380 %g V%g M190 %g H570" fill="none" stroke="%s" stroke-width="1.6"/>' % (ty, ty + 16, ty + 16, INK))
    for c in cols:
        s.arrow("M%g %g V%g" % (c, ty + 16, 110))
    return s.save("grader-sheet.svg")


def held_out():
    s = Fig(W, 330, "A held-out event stops being held out",
            "Bars of correct responses. The held-out event scored 81 to 82% before its failures were read and 88 "
            "and 91% in two runs after fixing them. A fresh fourth event, read as counts only, scored 80%.")
    x0, x1, yb, k = 70, 740, 250, 1.6
    for v in (0, 50, 100):
        y = yb - v * k
        s.add('<line x1="%d" y1="%g" x2="%d" y2="%g" stroke="%s"/>' % (x0, y, x1, y, GRID))
        s.text(x0 - 10, y + 5, "%d%%" % v, 14, "end", INK2)
    bars = ((120, 81.5, "81-82%", NEUTRAL), (250, 88, "88%", BUTTER), (330, 91, "91%", BUTTER), (560, 80, "80%", MINT))
    bw = 64
    for x, v, lab, f in bars:
        s.add('<rect x="%g" y="%g" width="%d" height="%g" rx="3" fill="%s" stroke="%s" stroke-width="1.5"/>'
              % (x, yb - v * k, bw, v * k, f, INK))
        s.text(x + bw / 2, yb - (84 if x == 560 else v) * k - 8, lab, 15, "middle", INK, 600)
    # interval on the fourth event
    xm = 560 + bw / 2
    s.add('<path d="M%g %g V%g M%g %g H%g M%g %g H%g" stroke="%s" stroke-width="1.5" fill="none"/>'
          % (xm, yb - 84 * k, yb - 76 * k, xm - 7, yb - 84 * k, xm + 7, xm - 7, yb - 76 * k, xm + 7, INK))
    s.text(xm + bw / 2 + 12, yb - 80 * k + 5, "95% interval", 13, "start", INK2)
    s.text(xm + bw / 2 + 12, yb - 80 * k + 21, "76-84%", 13, "start", INK2)
    s.text(152, yb + 24, "held-out event,", 14, "middle", INK)
    s.text(152, yb + 42, "messages unread", 14, "middle", INK)
    s.text(314, yb + 24, "same event, after", 14, "middle", INK)
    s.text(314, yb + 42, "fixing its failures", 14, "middle", INK)
    s.text(592, yb + 24, "fourth event, first run", 14, "middle", INK)
    s.text(592, yb + 42, "288 of 360 messages", 14, "middle", INK)
    s.add('<line x1="450" y1="24" x2="450" y2="%d" stroke="%s" stroke-dasharray="5 4"/>' % (yb + 46, INK2))
    s.text(314, 30, "tuning scores", 14, "middle", INK2, 600)
    s.text(314, 48, "not an estimate for a new event", 13, "middle", INK2)
    return s.save("held-out.svg")


def unclear():
    s = Fig(W, 190, "Unclear questions on the test event",
            "One square per test message. Shared name or missing referent: 16 of 16 correct. Vague message: 2 of "
            "10. Open scope: 1 of 11.")
    b.legend(s, ((MINT, "correct"), (BUTTER, "not correct")), y=26, x=20, step=120)
    rows = (("Shared name or missing referent", 16, 16), ("Vague message", 10, 2), ("Open scope", 11, 1))
    x0, st = 260, 25
    for i, (lab, n, ok) in enumerate(rows):
        y = 56 + i * 42
        s.text(20, y + 17, lab, 15, "start", INK)
        for j in range(n):
            s.add('<rect x="%d" y="%d" width="20" height="20" rx="3" fill="%s" stroke="%s" stroke-width="1.4"/>'
                  % (x0 + j * st, y, MINT if j < ok else BUTTER, INK))
        s.text(W - 20, y + 17, "%d/%d" % (ok, n), 15, "end", INK, 600)
    return s.save("unclear.svg")


def target_result():
    s = Fig(W, 190, "Target versus result on the fourth event",
            "On the fourth event, 360 messages, first run: 80% correct responses against a target of 85%, and 9% wrong "
            "stated as fact against a limit of 6%. Both targets were missed.")
    x0, wbar, k = 230, 440, 4.4
    rows = (("Correct responses", 80, 85, MINT, "80%", "target 85% or more"),
            ("Wrong stated as fact", 9, 6, BUTTER, "9%", "limit under 6%"))
    s.add('<line x1="%d" y1="40" x2="%d" y2="130" stroke="%s"/>' % (x0, x0, INK))
    for i, (lab, v, t, f, vl, tl) in enumerate(rows):
        y = 50 + i * 48
        s.text(x0 - 14, y + 20, lab, 15, "end", INK)
        s.add('<rect x="%d" y="%d" width="%g" height="28" rx="3" fill="%s" stroke="%s" stroke-width="1.5"/>'
              % (x0, y, v * k, f, INK))
        if i == 0:
            s.text(x0 + v * k - 12, y + 20, vl, 15, "end", INK, 600)
        else:
            s.text(x0 + v * k + 10, y + 20, vl, 15, "start", INK, 600)
        tx = x0 + t * k
        s.add('<line x1="%g" y1="%d" x2="%g" y2="%d" stroke="%s" stroke-width="2" stroke-dasharray="4 3"/>'
              % (tx, y - 8, tx, y + 36, INK2))
        off = 66 if i == 0 else 40
        s.text(tx + 6 + (off if i == 0 else 0) - (off if i == 0 else 0), y - 12 if i == 0 else y + 50, tl, 13,
               "start" if i else "middle", INK2)
    s.text(20, 176, "Fourth event, first run (360 messages). A full row would be 100%.", 14, "start", INK2)
    return s.save("target-result.svg")


def compare_runs():
    s = Fig(W, 230, "Compare messages, not scores",
            "The same code run twice scored 102 and 104 correct, which looks the same, but 8 messages were correct "
            "in one run and not the other, and only 30 of 119 answers were worded the same.")
    xl, xc = 20, 150
    s.text(xl, 52, "score", 15, "start", INK2, 600)
    a = s.chip(xc, 30, [("run 1", True), "102 correct"], NEUTRAL, minw=130, minh=54)
    c = s.chip(xc + 160, 30, [("run 2", True), "104 correct"], NEUTRAL, minw=130, minh=54)
    s.text(c[0] + c[2] + 14, 62, "looks the same", 15, "start", INK2)
    s.text(xl, 122, "messages", 15, "start", INK2, 600)
    m = s.chip(xc, 100, [("8 messages", True), "correct in one run, not the other"], BUTTER, minh=54)
    w = s.chip(xc, 166, [("30 of 119", True), "answers worded the same"], BUTTER, minh=54)
    s.text(xl, 192, "wording", 15, "start", INK2, 600)
    return s.save("n16-compare-runs.svg")


NAMES = ("grounding", "checks", "fixed-query", "score-reply", "fixed-queries", "grader-sheet", "held-out", "unclear",
         "target-result")


def render_all(outdir):
    """PNG at 2x via headless Chrome (an img wrapper keeps the window size honest)."""
    import shutil, subprocess
    chrome = b.find_chrome()
    if not chrome:
        sys.exit("Chrome not found: SVGs written, PNGs skipped")
    pngdir = os.path.join(outdir, "png") if os.path.abspath(outdir) == b.HERE else outdir
    os.makedirs(pngdir, exist_ok=True)
    for name in NAMES:
        svg = os.path.join(outdir, name + ".svg")
        w, h = b.size_of(svg)
        html, prof = svg + ".html", svg + ".prof"
        open(html, "w").write('<html><body style="margin:0;background:#fff"><img src="file://%s" width="%d" height="%d"></body></html>' % (svg, w, h))
        try:
            subprocess.run([chrome, "--headless=new", "--user-data-dir=" + prof, "--no-first-run", "--disable-gpu", "--hide-scrollbars",
                            "--force-device-scale-factor=2", "--window-size=%d,%d" % (w, h),
                            "--screenshot=" + os.path.join(pngdir, name + ".png"), "file://" + html],
                           capture_output=True, timeout=40)
        except subprocess.TimeoutExpired:
            pass  # headless Chrome sometimes lingers after writing the file
        os.remove(html)
        shutil.rmtree(prof, ignore_errors=True)


if __name__ == "__main__":
    for f in (grounding, decision_check, fixed_query, score_reply, fixed_library, grader_sheet, held_out,
              unclear, target_result):
        f()
    render_all(OUT)
