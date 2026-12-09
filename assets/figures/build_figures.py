"""Build the README figures: the /chat text-to-SQL pipeline (animated) and accuracy by stage (static).

Run from anywhere: python assets/figures/build_figures.py
svg_anim.py is a copy of the engine from the author's visual-figure-style skill, kept here so the
figures can be rebuilt without it. Numbers in the chart come from docs/results.md; edit both together.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from svg_anim import Anim, Fig, INK, INK2, FONT  # noqa: E402

ASSETS = os.path.dirname(HERE)


def pipeline():
    a = Anim(loop=9.0)
    fig = Fig(990, 400, "How /chat answers a question",
              "A chat message first goes to grounding, where code finds the names, titles, dates and amounts it "
              "mentions in this event's data. One model call, the action step, then picks one of four moves: a "
              "query spec that code turns into SQL, free SQL written by the model, a question back, or a plain "
              "reply. Model SQL passes a guard that allows one SELECT on this project's views only. The query runs, "
              "code checks the rows, and the answer is written in the user's language.", a)

    fig.node(20, 150, 120, 70, "neutral", t=0.3, label="Message", sub="vi, en, mixed")
    fig.edge("M140 185 H176", 0.5, 0.9)
    fig.node(180, 150, 130, 70, "lavender", t=1.0, label="Grounding", sub="code, no model")
    fig.edge("M310 185 H346", 1.2, 1.6)
    fig.node(350, 135, 140, 100, "peach", t=1.7, label="Action step", sub="one model call")

    # four moves fan out from the action step
    fig.edge("M490 160 H505 Q515 160 515 150 V70 Q515 60 525 60 H556", 2.0, 2.5)
    fig.node(560, 30, 160, 60, "neutral", t=2.6, label="Query builder", sub="code writes SQL")
    fig.edge("M490 175 H520 Q530 175 530 165 V150 Q530 140 540 140 H556", 2.0, 2.5, dot=False)
    fig.node(560, 110, 160, 60, "neutral", t=2.6, label="Model SQL", sub="no spec fits")
    fig.edge("M490 200 H520 Q530 200 530 210 V230 Q530 240 540 240 H556", 2.0, 2.5, dot=False)
    fig.node(560, 215, 160, 50, "butter", t=2.6, label="Ask back", rx=25)
    fig.edge("M490 220 H505 Q515 220 515 230 V300 Q515 310 525 310 H556", 2.0, 2.5, dot=False)
    fig.node(560, 285, 160, 50, "butter", t=2.6, label="Plain reply", rx=25)

    # the guard sits on the model SQL path only; builder SQL is written by code
    fig.edge("M720 140 H746", 3.0, 3.3, dot=False)
    fig.node(750, 110, 100, 60, "lavender", t=3.4, label="Guard", sub="one SELECT")
    fig.edge("M720 60 H885 Q895 60 895 70 V106", 3.0, 3.6)
    fig.edge("M850 140 H866", 3.6, 3.8, dot=False)
    fig.node(870, 110, 70, 60, "neutral", t=3.9, label="Run", sub="scoped")
    fig.edge("M905 170 V226", 4.2, 4.6)
    fig.node(840, 230, 130, 60, "mint", t=4.7, label="Answer", sub="rows checked")

    fig.text(180, 255, "Grounding finds names, titles,", 14, anchor="start", fill=INK2)
    fig.text(180, 275, "dates and amounts in the event", 14, anchor="start", fill=INK2)
    fig.text(20, 362, "The guard allows one SELECT and runs it on views limited to this project.", 14, anchor="start", fill=INK2)
    fig.text(20, 382, "A query that fails goes back to the model with the reason, up to 3 times.", 14, anchor="start", fill=INK2)
    fig.save(os.path.join(ASSETS, "chat-pipeline.svg"))


def accuracy():
    # dev set, 250 messages, share graded right (docs/results.md, "Accuracy over time").
    rows = [("v1 flow, gpt-4o-mini", 20, "neutral"),
            ("Query builder, gpt-4o-mini", 37, "neutral"),
            ("Action step, gpt-4o-mini", 52, "neutral"),
            ("Action step, gpt-6-luna", 79, "neutral"),
            ("+ fixes", 82, "neutral"),
            ("+ grounding and checks (V2)", 89, "peach")]
    w, top, bar_h, gap, x0, scale = 900, 70, 34, 14, 270, 5.6
    h = top + len(rows) * (bar_h + gap) + 70
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" font-family="%s" role="img" '
           'aria-labelledby="t d">' % (w, h, FONT),
           '<title id="t">Chat accuracy by stage</title>',
           '<desc id="d">Share of 250 development chat messages answered right: v1 20%, query builder 37%, '
           'action step on gpt-4o-mini 52%, on gpt-6-luna 79%, after fixes 82%, with grounding and checks 89%.</desc>',
           '<rect width="%d" height="%d" rx="12" fill="#FAF8F4"/>' % (w, h),
           '<text x="30" y="40" font-size="20" font-weight="700" fill="%s">/chat answers graded right, '
           'development set (250 messages)</text>' % INK]
    fills = {"neutral": "#F2F0EC", "peach": "#F8B79B"}
    for pct in (0, 25, 50, 75, 100):
        gx = x0 + pct * scale
        out.append('<line x1="%g" y1="%d" x2="%g" y2="%d" stroke="#E6E3DE"/>' % (gx, top - 8, gx, h - 52))
        out.append('<text x="%g" y="%d" font-size="13" text-anchor="middle" fill="%s">%d%%</text>' % (gx, h - 34, INK2, pct))
    for i, (label, pct, role) in enumerate(rows):
        y = top + i * (bar_h + gap)
        out.append('<text x="%d" y="%g" font-size="15" text-anchor="end" fill="%s">%s</text>' % (x0 - 12, y + bar_h / 2 + 5, INK, label))
        out.append('<rect x="%d" y="%d" width="%g" height="%d" rx="4" fill="%s" stroke="%s" stroke-width="1.5"/>'
                   % (x0, y, pct * scale, bar_h, fills[role], INK))
        out.append('<text x="%g" y="%g" font-size="15" font-weight="600" fill="%s">%d%%</text>' % (x0 + pct * scale + 8, y + bar_h / 2 + 5, INK, pct))
    out.append('<text x="30" y="%d" font-size="13" fill="%s">Tuned on this set; graders changed between stages. '
               'Held-out and unseen numbers are in docs/results.md.</text>' % (h - 10, INK2))
    out.append('</svg>')
    with open(os.path.join(ASSETS, "chat-accuracy.svg"), "w") as fh:
        fh.write("\n".join(out) + "\n")
    print("wrote chat-accuracy.svg")


if __name__ == "__main__":
    pipeline()
    accuracy()
