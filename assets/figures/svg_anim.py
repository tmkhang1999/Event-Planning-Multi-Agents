"""Small engine for animated SVG figures in the visual-figure-style (light, warm palette).

Ported from the author's dark README animations (CIAI tests/viz/build_readme_anim.py):
one shared loop, CSS keyframes + SMIL only, so the animation plays inside a GitHub
<img> and on any static host (no JavaScript, which <img> never runs).

Storyboard model:
  - every element is idle at t=0, switches on at its step time, holds, and every lit
    element fades back to idle just before the loop restarts;
  - edges draw themselves (pathLength=100 + stroke-dashoffset) and can carry a dot;
  - image thumbnails sit under a paper-tint veil that lifts when their step arrives;
  - prefers-reduced-motion shows the final, fully lit frame with no motion and no dots,
    so the static state is the complete figure.

Usage (library):
    from svg_anim import Anim, Fig
    a = Anim(loop=8.0)
    fig = Fig(900, 360, "Title", "One-sentence description.", a)
    fig.node(40, 60, 120, 60, "peach", t=1.0, label="Encoder")
    fig.edge("M160 90 H220", t0=1.2, t1=1.6, dot=True)
    fig.save("out.svg")
"""

import base64
import os

INK, INK2, TINT, WHITE = "#292724", "#625C56", "#FAF8F4", "#FFFFFF"
NEUTRAL = "#F2F0EC"
IDLE_STROKE = "#B9B2A9"   # opaque light ink for not-yet-active outlines and edges
DOT = "#A34730"           # terracotta travelling dot
ROLE = {"peach": "#F8B79B", "mint": "#A7DFC1", "lavender": "#D9CBEF",
        "butter": "#F7E4A1", "neutral": NEUTRAL, "white": WHITE}
FONT = "-apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"

# Two themes share the same pastel role fills; only the surface, line and text colours change.
# Dark replaces the old slate + cyan look: warm charcoal surface, cream lines, peach dots.
THEMES = {
    "light": {"bg": TINT, "line": INK, "text": INK, "text2": INK2, "idle_fill": NEUTRAL,
              "idle_stroke": IDLE_STROKE, "dot": DOT, "frame": TINT},
    "dark": {"bg": "#242321", "line": "#F7F3ED", "text": "#F7F3ED", "text2": "#BDB5AC",
             "idle_fill": "#2F2D2A", "idle_stroke": "#5A5550", "dot": "#F8B79B", "frame": "#242321"},
}


def f(v):
    v = round(float(v), 2)
    return str(int(v)) if v == int(v) else ("%g" % v)


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Anim:
    """Collects per-element keyframes on one shared loop of `loop` seconds."""

    def __init__(self, loop=8.0, ramp=0.25, hold_until=0.8, reset=0.25):
        self.L = float(loop)
        self.ramp = ramp
        self.h0 = self.L - hold_until   # everything lit holds until here
        self.h1 = self.L - reset        # ...and is back to idle here
        self.css, self.final, self.n = [], [], 0
        self.last_step = 0.0

    def _check(self, t):
        if not 0 < t < self.h0 - self.ramp:
            raise ValueError("step at %.2fs must be inside (0, %.2f) of a %.1fs loop"
                             % (t, self.h0 - self.ramp, self.L))
        self.last_step = max(self.last_step, t)

    def keyframes(self, frames, final):
        self.n += 1
        name = "k%d" % self.n
        frames = sorted(frames, key=lambda fr: fr[0])
        if frames[0][0] > 0:
            frames.insert(0, (0, frames[0][1]))
        if frames[-1][0] < self.L:
            frames.append((self.L, frames[-1][1]))
        body = "".join("%.2f%%{%s}" % (100.0 * t / self.L, ";".join("%s:%s" % kv for kv in p.items()))
                       for t, p in frames)
        self.css.append("@keyframes %s{%s}" % (name, body))
        self.css.append(".%s{animation:%s %ss linear infinite}" % (name, name, f(self.L)))
        self.final.append(".%s{%s}" % (name, ";".join("%s:%s !important" % kv for kv in final.items())))
        return name

    def light(self, t, idle, on):
        self._check(t)
        return self.keyframes([(t, idle), (t + self.ramp, on), (self.h0, on), (self.h1, idle)], on)

    def draw(self, t0, t1):
        self._check(t0)
        return self.keyframes([
            (t0, {"stroke-dashoffset": "100", "opacity": "1"}),
            (t1, {"stroke-dashoffset": "0", "opacity": "1"}),
            (self.h0, {"stroke-dashoffset": "0", "opacity": "1"}),
            (self.h1, {"stroke-dashoffset": "0", "opacity": "0"}),
            (self.h1 + 0.01, {"stroke-dashoffset": "100", "opacity": "0"}),
        ], {"stroke-dashoffset": "0", "opacity": "1"})

    def dot(self, d, t0, t1, r=4.5, color=DOT):
        a, b = t0 / self.L, t1 / self.L
        if not 0 < a < b < 1:
            raise ValueError("dot window %.2f-%.2f outside loop %.1f" % (t0, t1, self.L))
        return ('<circle class="dot" r="%s" fill="%s"><animateMotion path="%s" dur="%ss" '
                'repeatCount="indefinite" calcMode="linear" keyPoints="0;0;1;1" keyTimes="0;%.4f;%.4f;1"/>'
                '<animate attributeName="opacity" values="0;1;0" keyTimes="0;%.4f;%.4f" dur="%ss" '
                'calcMode="discrete" repeatCount="indefinite"/></circle>'
                % (f(r), color, d, f(self.L), a, b, a, b, f(self.L)))

    def style(self):
        return ("\n".join(self.css) + "\n@media (prefers-reduced-motion: reduce){"
                "*{animation:none !important}.dot{display:none}" + "".join(self.final) + "}")


class Fig:
    """Light, self-contained animated SVG built from a storyboard of timed steps."""

    def __init__(self, w, h, title, desc, anim, theme="light"):
        if theme not in THEMES:
            raise SystemExit("unknown theme %r (use %s)" % (theme, ", ".join(THEMES)))
        self.w, self.h, self.title, self.desc, self.a = w, h, title, desc, anim
        self.th = THEMES[theme]
        self.body, self.background = [], self.th["bg"]
        self._img = {}

    # -- static helpers --------------------------------------------------
    def raw(self, s):
        self.body.append(s)

    def text(self, x, y, s, size=15, anchor="middle", fill=None, weight=None, italic=False):
        fill = fill or self.th["text"]
        extra = (' font-weight="%s"' % weight if weight else "") + (' font-style="italic"' if italic else "")
        self.body.append('<text x="%s" y="%s" font-size="%s" text-anchor="%s" fill="%s"%s>%s</text>'
                         % (f(x), f(y), size, anchor, fill, extra, s))

    # -- animated elements -----------------------------------------------
    def node(self, x, y, w, h, role, t, label=None, sub=None, rx=10, dashed=False):
        """A box that is neutral/idle until step t, then takes its role colour and ink outline."""
        th = self.th
        cls = self.a.light(t, {"fill": th["idle_fill"], "stroke": th["idle_stroke"]},
                           {"fill": ROLE[role], "stroke": th["line"] if th["bg"] != TINT else INK})
        da = ' stroke-dasharray="6 4"' if dashed else ""
        self.body.append('<rect x="%s" y="%s" width="%s" height="%s" rx="%s" fill="%s" stroke="%s" '
                         'stroke-width="1.5"%s class="%s"/>' % (f(x), f(y), f(w), f(h), rx, ROLE[role], INK, da, cls))
        cy = y + h / 2.0
        # Labels sit on a pastel once lit, so they end in dark ink in both themes; on the
        # dark theme they start light so they stay readable on the idle charcoal fill.
        lines = [(label, cy - 4 if sub else cy + 6, 16, "600"), (sub, cy + 18, 15, None)]
        for s, ly, size, weight in lines:
            if not s:
                continue
            if self.th["bg"] == TINT:
                self.text(x + w / 2.0, ly, s, size, weight=weight)
            else:
                tc = self.a.light(t, {"fill": self.th["text"]}, {"fill": INK})
                wt = ' font-weight="%s"' % weight if weight else ""
                self.body.append('<text x="%s" y="%s" font-size="%s" text-anchor="middle" fill="%s"%s class="%s">%s</text>'
                                 % (f(x + w / 2.0), f(ly), size, INK, wt, tc, s))

    def edge(self, d, t0, t1, dot=True, head=True, dashed=False):
        """Idle light path underneath, an ink path that draws itself, and an optional dot."""
        da = ' stroke-dasharray="5 4"' if dashed else ""
        mk = ' marker-end="url(#arr-idle)"' if head else ""
        self.body.append('<path d="%s" fill="none" stroke="%s" stroke-width="1.5"%s%s/>' % (d, self.th["idle_stroke"], da, mk))
        mk = ' marker-end="url(#arr)"' if head else ""
        if dashed:
            # The draw trick would overwrite the dash pattern, and dashed means "loss or
            # supervision" in this style, so dashed edges fade in instead of drawing.
            cls = self.a.light(t0, {"opacity": "0"}, {"opacity": "1"})
            self.body.append('<path d="%s" fill="none" stroke="%s" stroke-width="1.8" stroke-dasharray="5 4" '
                             'class="%s"%s/>' % (d, self.th["line"], cls, mk))
            return
        cls = self.a.draw(t0, t1)
        # pathLength lets the same dash trick draw any path length.
        self.body.append('<path d="%s" pathLength="100" fill="none" stroke="%s" stroke-width="1.8" '
                         'stroke-dasharray="100 101" stroke-dashoffset="0" class="%s"%s/>' % (d, self.th["line"], cls, mk))
        if dot:
            self.body.append(self.a.dot(d, t0, t1, color=self.th["dot"]))

    def image(self, x, y, w, h, path, t):
        """Real thumbnail under a veil that lifts at step t (the static state shows it clearly)."""
        if path not in self._img:
            try:
                with open(path, "rb") as fh:
                    self._img[path] = base64.b64encode(fh.read()).decode("ascii")
            except OSError as exc:
                raise SystemExit("missing image %s (%s)" % (path, exc))
        ext = os.path.splitext(path)[1].lower().lstrip(".") or "png"
        mime = "jpeg" if ext in ("jpg", "jpeg") else ext
        self.body.append('<image href="data:image/%s;base64,%s" x="%s" y="%s" width="%s" height="%s" '
                         'preserveAspectRatio="xMidYMid slice"/>' % (mime, self._img[path], f(x), f(y), f(w), f(h)))
        cls = self.a.light(t, {"opacity": "0.78"}, {"opacity": "0"})
        self.body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="%s" opacity="0" class="%s"/>'
                         % (f(x), f(y), f(w), f(h), self.background, cls))
        self.body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="none" stroke="%s"/>'
                         % (f(x), f(y), f(w), f(h), self.th["line"]))

    def pulse_text(self, x, y, s, t, size=15, anchor="middle", weight=None):
        """Text that is faint until step t (use for loss names or results that arrive late)."""
        cls = self.a.light(t, {"opacity": "0.35"}, {"opacity": "1"})
        extra = ' font-weight="%s"' % weight if weight else ""
        self.body.append('<text x="%s" y="%s" font-size="%s" text-anchor="%s" fill="%s"%s class="%s">%s</text>'
                         % (f(x), f(y), size, anchor, self.th["text"], extra, cls, s))

    # -- output ----------------------------------------------------------
    def svg(self):
        defs = ('<defs>'
                '<marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
                'orient="auto-start-reverse"><path d="M1 1 L9 5 L1 9" fill="none" stroke="%s" stroke-width="1.6" '
                'stroke-linecap="round" stroke-linejoin="round"/></marker>'
                '<marker id="arr-idle" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
                'orient="auto-start-reverse"><path d="M1 1 L9 5 L1 9" fill="none" stroke="%s" stroke-width="1.6" '
                'stroke-linecap="round" stroke-linejoin="round"/></marker></defs>' % (self.th["line"], self.th["idle_stroke"]))
        out = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" font-family="%s" role="img" '
               'aria-labelledby="t d">\n<title id="t">%s</title>\n<desc id="d">%s</desc>\n<style>\n%s\n</style>\n%s\n'
               '<rect width="%d" height="%d" rx="12" fill="%s"/>\n%s\n</svg>\n'
               % (self.w, self.h, FONT, esc(self.title), esc(self.desc), self.a.style(), defs,
                  self.w, self.h, self.background, "\n".join(self.body)))
        try:
            out.encode("ascii")
        except UnicodeEncodeError as exc:
            raise SystemExit("non-ASCII character in SVG (use &#NNN; references): %s" % exc)
        return out

    def save(self, path):
        with open(path, "w") as fh:
            fh.write(self.svg())
        print("wrote %s (loop %.1fs, last step at %.1fs)" % (path, self.a.L, self.a.last_step))
