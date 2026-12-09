"""Build the README chat demos: real /chat answers to hard messages, drawn as a chat in the research figure palette.

Run: python assets/figures/build_demo.py
Every message and answer is copied from evals/results/qs-heldout-gpt6luna.json (the code on main, held-out
event, graded right by two reviewers in the v2 answer eval). The event and its people are made up for the
eval. Answers are shortened only where marked: task cards keep the title and deadline, and "... N more" stands
for cards left out. Two figures: one in Vietnamese as users type it, one from the English-speaking users.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from svg_anim import Anim, esc  # noqa: E402

ASSETS = os.path.dirname(HERE)
# Research palette (visual-figure-style), not the PlanZ product colours: user lavender, assistant paper tint.
INK, INK2, USER, AVATAR, TAG, TINT, WHITE = "#292724", "#625C56", "#D9CBEF", "#A7DFC1", "#F7E4A1", "#FAF8F4", "#FFFFFF"
FONT = "-apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
SIZE, GLOSS, LINE = 14, 12.5, 19


def xml(s):
    # SVG files stay ASCII: Vietnamese letters become character references.
    return esc(s).encode("ascii", "xmlcharrefreplace").decode("ascii")


def wrap(text, width, size):
    """Greedy wrap on an average glyph width; the system sans fonts stay within it."""
    per = max(8, int(width / (size * 0.56)))
    lines, cur = [], ""
    for word in text.split():
        if cur and len(cur) + 1 + len(word) > per:
            lines.append(cur)
            cur = word
        else:
            cur = (cur + " " + word).strip()
    return lines + ([cur] if cur else [])


class Chat:
    """One chat column: header, then bubbles that appear one by one."""

    def __init__(self, anim, x, w, title, tag):
        self.a, self.x, self.w, self.out = anim, x, w, []
        self.y = 20
        self.out.append('<rect x="%d" y="%d" width="%d" height="{H}" rx="16" fill="%s" stroke="%s" stroke-width="1.2"/>'
                        % (x, self.y, w, WHITE, INK))
        self.out.append('<circle cx="%d" cy="%d" r="15" fill="%s" stroke="%s" stroke-width="1.2"/>'
                        '<text x="%d" y="%d" font-size="12" font-weight="700" text-anchor="middle" fill="%s">PA</text>'
                        % (x + 30, self.y + 30, AVATAR, INK, x + 30, self.y + 34, INK))
        self.out.append('<text x="%d" y="%d" font-size="15" font-weight="700" fill="%s">%s</text>'
                        % (x + 54, self.y + 27, INK, xml(title)))
        self.out.append('<text x="%d" y="%d" font-size="12" fill="%s">text-to-SQL agent</text>'
                        % (x + 54, self.y + 45, INK2))
        tw = int(len(tag) * 12 * 0.6) + 24
        self.out.append('<rect x="%d" y="%d" width="%d" height="26" rx="13" fill="%s" stroke="%s"/>'
                        '<text x="%d" y="%d" font-size="12" font-weight="600" text-anchor="middle" fill="%s">%s</text>'
                        % (x + w - tw - 14, self.y + 17, tw, TAG, INK, x + w - tw / 2 - 14, self.y + 34, INK, xml(tag)))
        self.out.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-dasharray="5 4"/>'
                        % (x + 14, self.y + 62, x + w - 14, self.y + 62, INK))
        self.y += 80

    def bubble(self, who, t, parts):
        """parts: list of (kind, text) with kind in vi, en, item, note, read, orig (the text as typed, small)."""
        maxw = int(self.w * 0.78)
        inner = maxw - 28
        lines = []
        for kind, text in parts:
            size = GLOSS if kind in ("en", "note", "orig") else SIZE
            for ln in wrap(text, inner, size):
                lines.append((kind, ln))
        widest = max(len(ln) * (GLOSS if k in ("en", "note", "orig") else SIZE) * 0.56 for k, ln in lines)
        bw = int(min(maxw, widest + 30))
        h = 16 + sum(LINE - (3 if k in ("en", "note", "orig") else 0) for k, _ in lines) + 2
        bx = self.x + self.w - bw - 16 if who == "user" else self.x + 16
        cls = self.a.light(t, {"opacity": "0"}, {"opacity": "1"})
        g = ['<g class="%s">' % cls]
        if who == "user":
            g.append('<rect x="%d" y="%d" width="%d" height="%d" rx="14" fill="%s"/>' % (bx, self.y + 2, bw, h, INK))
            g.append('<rect x="%d" y="%d" width="%d" height="%d" rx="14" fill="%s" stroke="%s" stroke-width="1.2"/>'
                     % (bx, self.y, bw, h, USER, INK))
        else:
            g.append('<rect x="%d" y="%d" width="%d" height="%d" rx="14" fill="%s" stroke="%s" stroke-width="1.2"/>'
                     % (bx, self.y, bw, h, TINT, INK))
        ty = self.y + 22
        gloss = INK if who == "user" else INK2  # secondary ink is too light on the user colour
        for kind, ln in lines:
            if kind == "en":
                g.append('<text x="%d" y="%d" font-size="%s" font-style="italic" fill="%s">%s</text>' % (bx + 14, ty - 2, GLOSS, gloss, xml(ln)))
                ty += LINE - 3
            elif kind == "orig":
                # Ink, not secondary ink: secondary ink is too light on the user colour
                g.append('<text x="%d" y="%d" font-size="%s" fill="%s">%s</text>' % (bx + 14, ty - 2, GLOSS, INK, xml(ln)))
                ty += LINE - 3
            elif kind == "note":
                g.append('<text x="%d" y="%d" font-size="%s" fill="%s">%s</text>' % (bx + 14, ty - 2, GLOSS, INK2, xml(ln)))
                ty += LINE - 3
            else:
                style = ' font-style="italic"' if kind == "read" else ""
                weight = ' font-weight="600"' if kind == "item" else ""
                g.append('<text x="%d" y="%d" font-size="%s" fill="%s"%s%s>%s</text>' % (bx + 14, ty, SIZE, INK, style, weight, xml(ln)))
                ty += LINE
        g.append("</g>")
        self.out.extend(g)
        self.y += h + 12

    def finish(self):
        self.y += 8
        return self.y


def save(path, w, chats, title, desc, anim, foot):
    h = max(c.finish() for c in chats) + 40
    body = []
    for c in chats:
        body.extend(s.replace("{H}", str(h - 60)) for s in c.out)
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" font-family="%s" role="img" aria-labelledby="t d">\n'
           '<title id="t">%s</title>\n<desc id="d">%s</desc>\n<style>\n%s\n</style>\n'
           '<rect width="%d" height="%d" rx="12" fill="%s"/>\n%s\n'
           '<text x="20" y="%d" font-size="12" fill="%s">%s</text>\n</svg>\n'
           % (w, h, FONT, xml(title), xml(desc), anim.style(), w, h, TINT, "\n".join(body), h - 14, INK2, xml(foot)))
    svg.encode("ascii")
    with open(path, "w") as fh:
        fh.write(svg)
    print("wrote", path)


FOOT = "Real answers from a held-out run on a made-up event. Task cards cut to title and deadline."


def vietnamese():
    a = Anim(loop=16.0)
    left = Chat(a, 20, 420, "PlanAsk", "Hai người tên Linh")
    left.bubble("user", 0.4, [("vi", "Linh còn những việc gì chưa hoàn thành?")])
    left.bubble("ai", 1.4, [("vi", "Bạn muốn hỏi Linh Trần Khánh hay Linh Phạm Ngọc?")])
    left.bubble("user", 2.6, [("vi", "Linh bên nhân sự công ty nhé, chỉ lấy những việc đến hạn từ giờ đến hết tuần sau thôi")])
    left.bubble("ai", 3.8, [("read", "Mình hiểu câu này là: Linh = Linh Trần Khánh."),
                            ("vi", "Linh Trần Khánh có 2 việc chưa hoàn thành, đến hạn từ hôm nay đến hết tuần sau:"),
                            ("item", "1. Tổng hợp size trang phục văn nghệ, 07/12"),
                            ("item", "2. Theo dõi RSVP đợt 1, 11/12")])
    right = Chat(a, 460, 420, "PlanAsk", "Viết tắt, không dấu")
    right.bubble("user", 6.0, [("vi", "check ds cv qua han chua xong")])
    right.bubble("ai", 7.0, [("vi", "Có 26 công việc quá hạn và chưa hoàn thành:"),
                             ("item", "1. Chốt menu tiệc chay, 30/11"),
                             ("item", "2. Xác nhận phí phục vụ ngoài giờ, 30/11"),
                             ("note", "... +24")])
    right.bubble("user", 8.4, [("vi", "ai bi nhieu nhat")])
    right.bubble("ai", 9.2, [("vi", "Tuấn Lê Anh có nhiều công việc quá hạn nhất, với 6 công việc: 4 đang thực hiện và 2 chưa bắt đầu.")])
    right.bubble("user", 10.4, [("vi", "con bn cv tre ma chua co pic")])
    right.bubble("ai", 11.2, [("vi", "Hiện không có công việc nào vừa quá hạn vừa chưa được phân công PIC.")])
    right.bubble("user", 12.2, [("vi", "nhac het may b dang tre giup a")])
    right.bubble("ai", 13.0, [("vi", "Mình chỉ xem được dữ liệu của sự kiện nên không thể gửi nhắc nhở, tin nhắn hay email. Mình có thể liệt kê việc chưa xong và người phụ trách để bạn nhắc trực tiếp.")])
    save(os.path.join(ASSETS, "chat-demo-vi.svg"), 900, [left, right], "Chat demo in Vietnamese",
         "Left: asked what Linh still has open, the assistant asks which of two people named Linh is meant, then "
         "states its reading and lists 2 tasks for the Linh in HR due by next week. Right: a manager types shorthand "
         "without accents; the assistant lists 26 overdue tasks, names Tuan Le Anh as having the most (6), says no "
         "late task lacks an owner, and declines to send reminders because it can only read the event's data.",
         a, FOOT)


def english():
    a = Anim(loop=15.0)
    left = Chat(a, 20, 420, "PlanAsk", "My tasks, my role")
    left.bubble("user", 0.4, [("vi", "what have I got due next week on production")])
    left.bubble("ai", 1.4, [("vi", "You lead 1 task due next week in production and help with 2 others."),
                            ("item", "1. Power distribution plan"),
                            ("item", "2. Duyệt sơ đồ ánh sáng"),
                            ("item", "3. Chốt vị trí bàn FOH")])
    left.bubble("user", 2.8, [("vi", "anything I'm helping with but not actually owning?")])
    left.bubble("ai", 3.8, [("read", "I read this as: What production tasks am I helping with next week but not responsible for."),
                            ("vi", "You're helping with 2 production tasks next week without being responsible for them:"),
                            ("item", "1. Duyệt sơ đồ ánh sáng"),
                            ("item", "2. Chốt vị trí bàn FOH"),
                            ("vi", "If you meant the whole event, tell me and I will check that instead.")])
    left.bubble("user", 5.4, [("vi", "who else is on the FOH layout with me")])
    left.bubble("ai", 6.4, [("vi", "On Chốt vị trí bàn FOH, the other collaborator is Linh Phạm Ngọc. Tuấn Lê Anh is the assignee, and you, Daniel Morgan, are also listed as a collaborator.")])
    right = Chat(a, 460, 420, "PlanAsk", "Notes and shared names")
    right.bubble("user", 8.0, [("vi", "when's full rehearsal again")])
    right.bubble("ai", 9.0, [("vi", "The full rehearsal is on 15/01/2027. The internal performance run-through asks the four groups to arrive before 17:00, and the cue-to-cue rehearsal runs from 19:00 to 21:30.")])
    right.bubble("user", 10.2, [("vi", "band soundcheck time at Grand Hall pls")])
    right.bubble("ai", 11.0, [("vi", "The Soundcheck ban nhạc at Grand Hall is scheduled from 16:00 to 17:00 on 15/01/2027.")])
    right.bubble("user", 12.0, [("vi", "what's Tuan got to do before rehearsal")])
    right.bubble("ai", 12.8, [("vi", "Which Tuấn do you mean: Tuấn Phạm Minh or Tuấn Lê Anh?")])
    save(os.path.join(ASSETS, "chat-demo-en.svg"), 900, [left, right], "Chat demo in English",
         "Left: a production lead asks what he has due next week; the assistant splits the tasks he leads from those he "
         "helps on, keeps that filter in the follow-up and names who else is on one task. Right: it reads rehearsal and "
         "soundcheck times from task notes, and asks which Tuan is meant because two people share the name.",
         a, "Real answers from a held-out run on a made-up event; task titles are in Vietnamese in its data. Task cards cut to title.")


if __name__ == "__main__":
    vietnamese()
    english()
