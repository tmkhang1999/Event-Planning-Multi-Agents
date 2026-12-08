"""Grounding: what one chat message points to in this event's data, found by code before any model call.

On 250 realistic messages most wrong answers started with the model not seeing the right row. The prompt
listed at most 200 task titles and no expense titles, descriptions or deleted tasks. It left the model to
work out:
- names shared by two people;
- words that are also names ("tuan sau" = next week, "Tuan" = a person);
- relative dates and spoken amounts ("2 cu ruoi", "5 lit").
Here code reads every value of the project and matches the message without accents and with common chat
abbreviations. It hands the model a short list of candidates. The model still decides what the user means;
it no longer has to search.

  index = build_index(db, project_id)       # once per turn; a few small queries
  g = ground(message, index, today, asker_id)
  g.to_prompt()                             # compact lines for the action prompt
  g.people / g.items / g.dates / g.amounts  # structured, for the decision rules

Nothing here raises on odd input: a part that fails is skipped and named in g.problems.
"""
import datetime as dt
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from utils.vn_dates import parse_event_dates
from utils.vn_parsing import normalize_text, parse_vnd_range

from .sql_guard import role_scope

logger = logging.getLogger(__name__)

STATUS = {1: "to do", 2: "in progress", 3: "done"}

# Chat abbreviations and English event words -> words as they appear in (unaccented) titles. Expansions are
# added next to the original token, never instead of it ("led" stays "led").
GLOSSARY = {
    "ks": "khach san", "nh": "nha hang", "cv": "cong viec", "dl": "deadline han", "ds": "danh sach",
    "sdt": "so dien thoai", "dt": "dien thoai", "pic": "phu trach", "nv": "nhan vien", "hd": "hop dong",
    "hdqt": "hoi dong quan tri", "sx": "san xuat", "kb": "kich ban", "tt": "thanh toan", "tk": "thiet ke",
    "hr": "nhan su hr", "ns": "nhan su", "kt": "ke toan ky thuat", "tb": "thiet bi", "vn": "van nghe",
    "bgd": "ban giam doc", "ql": "quan ly", "nhac": "nhac", "mc": "mc", "av": "am thanh anh sang",
    "stage": "san khau", "deposit": "coc", "rehearsal": "tong duyet", "sound": "am thanh",
    "soundcheck": "soundcheck", "light": "anh sang den", "lights": "anh sang den", "lighting": "anh sang den",
    "screen": "man led", "curved": "cong", "guest": "khach", "guests": "khach", "table": "ban", "tables": "ban",
    "gift": "qua", "gifts": "qua", "prize": "giai thuong", "prizes": "giai thuong", "invitation": "thiep moi",
    "venue": "dia diem venue", "decor": "trang tri decor", "decoration": "trang tri", "photo": "chup anh",
    "photographer": "chup anh", "video": "quay phim", "bus": "xe", "shuttle": "xe dua don",
    "payment": "thanh toan", "contract": "hop dong", "budget": "ngan sach", "dance": "nhay", "song": "hat",
    "singing": "hat", "costume": "trang phuc", "costumes": "trang phuc", "script": "kich ban",
    "speech": "phat bieu", "award": "vinh danh giai", "awards": "vinh danh giai", "print": "in",
    "printing": "in", "sample": "mau", "menu": "menu thuc don", "food": "mon an", "vegetarian": "chay",
    "allergy": "di ung", "walkie": "bo dam", "radio": "bo dam", "rider": "rider", "layout": "layout so do",
    "checkin": "check in", "backstage": "backstage", "band": "ban nhac", "music": "nhac", "mic": "micro",
    "mics": "micro", "microphone": "micro", "led": "led", "truss": "truss", "power": "dien", "vendor": "vendor",
    "lucky": "lucky", "draw": "draw quay so", "voucher": "voucher", "staff": "nhan su", "list": "danh sach",
}

# Words that carry no meaning for finding a title (question words, pronouns, particles, status words).
STOP = set("""viec cong task tasks cai vu ben phan khoan chi tien cho va and to hom le nhung cac co ko k khong chua
da dang se roi nhe nha nhi a ah oi e em anh c minh toi tui ai gi j nao bao nhieu bn may khi luc o dau the sao vay
z ha con nua voi vs cua la thi ma de duoc dc lam xong het nay mai qua sap can phai di len xem check giup ho dum
gium ra vao dung lai them kia do day ay trong ngoai tren duoi hay hoac neu thi u uh ok oke dau chu cung moi tat ca toan bo nhieu it hon
nhat ve tu den tre han qua sau truoc tuan thang ngay nam gio h hien dang luon thoi ak nhe nha ne ha hen nhieu
chut xiu biet hoi noi bao tin nhan ten the what which who whom whose when where why how much many is are was
were be been do does did done the a an of for to in on at by with from my me i we our us you your it its this
that these those any anything else please pls thanks thank there have has had got get still yet not no
again up about all left right just one ones some can could would should will has liet ke show""".split())

# The same words as typed with accents. A word typed with accents is checked against this set only, so "v\u00e1y"
# (dress) is kept while "v\u1eady" (particle) is dropped; both are "vay" without accents.
STOP_MARKED = set("""v\u1eady nh\u1ec9 \u1ea5y \u00e0 \u1ea1 \u01a1i nh\u00e9 nh\u00e1 th\u00ec m\u00e0 l\u00e0 c\u1ee7a v\u1edbi v\u00e0 c\u00e1c nh\u1eefng c\u00f3 kh\u00f4ng ch\u01b0a \u0111\u00e3
\u0111ang s\u1ebd r\u1ed3i n\u1eefa c\u00f2n g\u00ec n\u00e0o \u0111\u00e2u sao bao nhi\u00eau m\u1ea5y khi l\u00fac \u1edf anh ch\u1ecb m\u00ecnh t\u00f4i b\u1ea1n \u0111\u01b0\u1ee3c l\u00e0m xong h\u1ebft
n\u00e0y \u0111\u00f3 \u0111\u1ea5y th\u1ebf h\u00f4m ng\u00e0y tu\u1ea7n th\u00e1ng n\u0103m gi\u1edd ph\u1ea3i c\u1ea7n gi\u00fap h\u1ed9 d\u00f9m tr\u01b0\u1edbc sau t\u1edbi \u0111\u1ebfn t\u1eeb trong
ngo\u00e0i tr\u00ean d\u01b0\u1edbi hay ho\u1eb7c n\u1ebfu c\u0169ng m\u1edbi t\u1ea5t c\u1ea3 to\u00e0n b\u1ed9 nhi\u1ec1u \u00edt h\u01a1n nh\u1ea5t v\u1ec1 l\u1ea1i th\u00eam \u0111i l\u00ean ra v\u00e0o hi\u1ec7n
lu\u00f4n th\u00f4i b\u1ecb \u0111\u00fang \u0111\u1ee7 d\u00f9ng vi\u1ec7c c\u00e1i v\u1ee5 b\u00ean ph\u1ea7n kho\u1ea3n ti\u1ec1n bi\u1ebft h\u1ecfi n\u00f3i tr\u1ec5 h\u1ea1n qu\u00e1 ch\u00fat x\u00edu
\u1ea1 li\u1ec7t k\u00ea""".split())

# Vietnamese first names that are also everyday words ("mai" = tomorrow, "tuan" = week, "an" = eat). They
# count as a person only with a cue: typed with the name's own accents, capitalised mid-sentence, or after
# a form of address ("a Quan", "chi Mai").
COMMON_WORD_NAMES = set("""mai tuan an quan trang huy khoa nhi nam dong son ha hai binh minh long thu xuan hoa
hung phong tam thanh vinh hong lan duc tien tai hien ngan ky thi dung hau bao huong vy chi anh hanh nga thao
hoai yen tuyet ngoc""".split())
# Names that are also pronouns when typed plainly ("cua minh" = mine): only a capital letter makes them a name.
PRONOUN_NAMES = {"minh", "em", "anh", "chi", "tui", "to"}
# Places that start with a first name ("Ha Noi" is not Ha).
PLACES = {("ha", "noi"), ("ha", "long"), ("ha", "giang"), ("ha", "tinh"), ("ha", "nam"), ("an", "giang"),
          ("hai", "phong"), ("long", "an"), ("binh", "duong"), ("vinh", "long"), ("quang", "ninh"), ("hoa", "binh"),
          ("thanh", "hoa"), ("nam", "dinh"), ("binh", "dinh"), ("phu", "quoc"), ("da", "lat"), ("vung", "tau")}
ADDRESS = set("a anh c chi e em b ban ong ba co chu bac di cau mr ms mrs miss sir".split())
CUE_BEFORE = ADDRESS | set("cua voi cho giup ho nhac hoi bao goi ping ask with for and tag".split())

# A message made only of these (or of nothing but punctuation) says nothing about the event: a greeting, an
# acknowledgement, thanks, a reaction. Used by no_content(); never used to match titles.
CHAT_WORDS = set("""hi hello hey helo alo chao xin da vang uh um uhm u ok oke okay okie yes yeah yep no nope
dung roi the oh hmm hm thanks thank tks ty cam on nhe nha nhi ha bye tam biet good morning evening gm great
nice cool tot qua lol haha hihi hehe huhu sorry loi ne nhen hic hix haiz haizz ui oi troi wow oops""".split())

# Words a message can be made of and still name no topic ("sao r a", "co gi moi ko", "any news?", "check giup
# em voi"). A message of only these, small talk and forms of address names nothing; one other word (task,
# budget, a name, "tinh hinh") and it does. Used by vague(); never used to match titles.
VAGUE_WORDS = set("""sao the nao ntn gi j co ko k khong hong hok chua roi r da dang van con nua ha nhi nhe nha vay z
moi tin news new update updates any anything what whats s up check xem coi giup ho dum gium voi cho minh toi tui
hoi chut xiu ti duoc dc ae mn nguoi ca nha ben is there are has have been happened happening latest can biet them
for me my i we us our you your know need""".split())

_WORD = re.compile(r"\w+", re.UNICODE)
_VI_MARK = re.compile(r"[\u00c0-\u1ef9]")


def tokens(text: str) -> list:
    return re.findall(r"[a-z0-9]+", normalize_text(text))


# A question about money, in plain text without accents: "het bao nhieu tien", "mat them bn", "cost", "paid"
_MONEY = re.compile(
    r"\b(?:tien|chi phi|gia|coc|thanh toan|chuyen khoan|tra (?:bao nhieu|bn|het)|het (?:bao nhieu|bn|may)"
    r"|mat (?:them )?(?:bao nhieu|bn)|ton (?:bao nhieu|bn)|bao nhieu tien|bn tien"
    r"|cost|costs|paid|pay|spent|spend|price|deposit|how much)\b")
# Words that make a money cue a count of tasks instead ("bao nhieu viec", "how many")
_COUNT = re.compile(r"\b(?:bao nhieu|bn|may) (?:viec|task|dau viec|cong viec)\b|\bhow many\b")


def asks_money(message: str) -> bool:
    text = normalize_text(message or "")
    return bool(_MONEY.search(text)) and not _COUNT.search(text)


def no_content(message: str) -> bool:
    """True when every word is small talk or a form of address ("hi b", "da vangg", "???", "ok thanks").
    Letters held down at the end of a word are read as one ("vangg" = "vang")."""
    for t in tokens(message):
        if t in CHAT_WORDS or t in ADDRESS or re.sub(r"(.)\1+$", r"\1", t) in CHAT_WORDS:
            continue
        return False
    return True


def vague(message: str, grounded=None) -> bool:
    """True when the message asks something but names no topic, item, person or time ("sao r a", "co gi moi
    ko", "any updates?"). A greeting alone is small talk (no_content), not vague."""
    words = tokens(message)
    if not words or no_content(message):
        return False
    for t in words:
        if t not in VAGUE_WORDS and t not in CHAT_WORDS and t not in ADDRESS \
                and re.sub(r"(.)\1+$", r"\1", t) not in CHAT_WORDS:
            return False
    return grounded is None or not grounded.names_something()


def marked_tokens(text: str) -> list:
    """(plain, accented) per word: accented is the lowercase word as typed, or None when it has no accents."""
    out = []
    for w in _WORD.findall((text or "").lower()):
        for plain in re.findall(r"[a-z0-9]+", normalize_text(w)):
            out.append((plain, w if _VI_MARK.search(w) else None))
    return out


def _expand(toks: list) -> list:
    out = []
    for t in toks:
        out.append(t)
        if t in GLOSSARY:
            out += [x for x in GLOSSARY[t].split() if x != t]
    return out


# ---------------------------------------------------------------- index of the project's values

@dataclass
class Person:
    id: int
    first: str
    last: str
    role: str = ""

    @property
    def name(self) -> str:
        return " ".join(p for p in (self.first, self.last) if p)


@dataclass
class Row:
    kind: str           # task, deleted_task, expense, milestone, category
    id: int
    title: str
    info: dict = field(default_factory=dict)
    toks: list = field(default_factory=list)
    desc: str = ""
    desc_toks: list = field(default_factory=list)
    acc: set = field(default_factory=set)        # accented lowercase words of the title
    desc_acc: set = field(default_factory=set)


@dataclass
class ProjectIndex:
    people: list
    rows: list
    idf: dict

    def by_kind(self, kind: str) -> list:
        return [r for r in self.rows if r.kind == kind]


def _q(db, sql, **params) -> list:
    return list(db._execute(sql, parameters=params))


def build_index(db, project_id: int) -> ProjectIndex:
    """Every person on a task, every task (deleted ones apart), expense, milestone and category of the project."""
    tasks = _q(db, "SELECT id, title, description, deadline, assigned_to, collaborators, status_id, deleted, "
                   "status_changed_at FROM planz_tasks WHERE project_id = :p", p=project_id)
    ids = {int(t["assigned_to"]) for t in tasks if t.get("assigned_to")}
    for t in tasks:
        ids |= {int(x) for x in str(t.get("collaborators") or "").split(",") if x.strip().isdigit()}
    people = {}
    for uid in sorted(ids):
        for u in _q(db, "SELECT id, first_name, last_name FROM planz_users WHERE id = :u", u=uid):
            people[u["id"]] = Person(u["id"], (u["first_name"] or "").strip(), (u["last_name"] or "").strip())
    try:
        # Only this project's people, and this project's assignments when the table has a project_id
        by_project = role_scope(db, "rp", "p")
        on_tasks = ", ".join(str(int(i)) for i in sorted(people))
        for r in (_q(db, "SELECT rp.user_id, r.title FROM planz_roles_in_project rp JOIN planz_roles r "
                         f"ON r.id = rp.role_id WHERE rp.user_id IN ({on_tasks}){by_project}",
                     **({"p": project_id} if by_project else {})) if on_tasks else []):
            if r["user_id"] in people and r["title"]:
                people[r["user_id"]].role = r["title"]
    except Exception as e:  # roles only help to tell two people apart; the rest still works
        logger.warning("Roles not loaded for grounding: %s", e)
    rows = []
    for t in tasks:
        who = people.get(t.get("assigned_to"))
        info = {"status": STATUS.get(t.get("status_id"), "other"), "deadline": str(t.get("deadline") or "")[:10],
                "assignee": who.name if who else ""}
        rows.append(Row("deleted_task" if t.get("deleted") else "task", t["id"], t["title"] or "", info,
                        desc=t.get("description") or ""))
    cats = {}
    for b in _q(db, "SELECT id, title, budget FROM planz_budgets WHERE project_id = :p", p=project_id):
        cats[b["id"]] = b["title"]
        rows.append(Row("category", b["id"], b["title"] or "", {"planned": b.get("budget")}))
    for e in _q(db, "SELECT id, title, amount, expense_date, budget_id FROM planz_expenses WHERE project_id = :p",
                p=project_id):
        rows.append(Row("expense", e["id"], e["title"] or "", {
            "amount": e.get("amount"), "date": str(e.get("expense_date") or "")[:10],
            "category": cats.get(e.get("budget_id"), "")}))
    for m in _q(db, "SELECT id, title, due_date FROM planz_milestones WHERE project_id = :p AND deleted = 0",
                p=project_id):
        rows.append(Row("milestone", m["id"], m["title"] or "", {"date": str(m.get("due_date") or "")[:10]}))
    df = {}
    for r in rows:
        r.toks = tokens(r.title)
        r.desc_toks = tokens(r.desc)
        r.acc = {w for w in _WORD.findall(r.title.lower())}
        r.desc_acc = {w for w in _WORD.findall(r.desc.lower())}
        for t in set(r.toks) | set(r.desc_toks):
            df[t] = df.get(t, 0) + 1
    n = max(len(rows), 1)
    idf = {t: math.log(1 + n / c) for t, c in df.items()}
    return ProjectIndex(list(people.values()), rows, idf)


# ---------------------------------------------------------------- result

@dataclass
class PersonHit:
    said: str
    candidates: list      # [Person]
    how: str              # first name, full name, last name
    likely: object = None  # the one candidate the earlier turn named or the message's role words fit


@dataclass
class ItemHit:
    row: Row
    score: float
    matched: list
    where: str            # title or description
    snippet: str = ""
    unique: bool = False  # the one matched word is in no other title of the event ("vest", "backdrop")

    def weak(self) -> bool:
        """One shared word that is less than half the title and that other titles have too: mostly a chance
        match ("loai", "nguoi", "phu"). Shown as such; checks skip it. A word only this title has names it."""
        return (self.where == "title" and len(set(self.matched)) == 1 and not self.unique
                and len(set(self.row.toks)) > 2)

    def strong(self) -> bool:
        """The message says this item's title: two or more of its words, at least half of them. A hit that
        is merely not weak (one rare word, a word in the notes) does not show the message is about it."""
        said = set(self.matched)
        return self.where == "title" and len(said) >= 2 and 2 * len(said) >= len(set(self.row.toks))


@dataclass
class DateHit:
    said: str
    start: str
    end: str
    note: str = ""


@dataclass
class AmountHit:
    said: str
    value: float
    approx: bool
    expenses: list        # [Row]
    threshold: bool = False
    likely: object = None  # the one expense that shares words with the earlier turn, if exactly one


@dataclass
class Grounding:
    asker: Person | None = None
    people: list = field(default_factory=list)
    items: list = field(default_factory=list)
    dates: list = field(default_factory=list)
    amounts: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    near: list = field(default_factory=list)   # [(Row, similarity)] close in meaning, not in words (semantic.py)
    index: object = field(default=None, repr=False)   # the ProjectIndex it was read from, for search_items()

    def shared_names(self) -> list:
        return [p for p in self.people if len(p.candidates) > 1]

    def likely(self) -> list:
        """Names and titles the earlier turn settles among several candidates."""
        return ([p.likely.name for p in self.people if p.likely is not None]
                + [a.likely.title for a in self.amounts if a.likely is not None])

    def names_a_part(self) -> bool:
        """The message names a person or an item (a task, category, milestone or expense title). A date or an
        amount narrows a question but does not say which part of the event it is about."""
        return bool(self.people or any(not h.weak() for h in self.items))

    def names_something(self) -> bool:
        """The message itself names a person, a time, an amount or an item (more than one chance word)."""
        return bool(self.people or self.dates or self.amounts or any(not h.weak() for h in self.items))

    def to_prompt(self) -> str:
        lines = []
        for p in self.people:
            who = "; ".join(f"{c.name}" + (f" ({c.role})" if c.role else "") for c in p.candidates)
            if len(p.candidates) > 1:
                lines.append(f"- '{p.said}' fits {len(p.candidates)} people: {who}"
                             + (f". The earlier turn was about {p.likely.name}, so most likely that one"
                                if p.likely is not None else ""))
            else:
                lines.append(f"- '{p.said}' = {who}")
        for h in self.items:
            r = h.row
            if r.kind in ("task", "deleted_task"):
                i = r.info
                extra = ", ".join(x for x in (i["status"] if r.kind == "task" else "DELETED",
                                              f"due {i['deadline']}" if i["deadline"] else "no deadline",
                                              i["assignee"] or "unassigned") if x)
                head = f"- task '{r.title}' ({extra})"
            elif r.kind == "expense":
                head = (f"- expense '{r.title}' ({_money(r.info['amount'])} on {r.info['date']}"
                        f"{', ' + r.info['category'] if r.info['category'] else ', no category'})")
            elif r.kind == "milestone":
                head = f"- milestone '{r.title}' (due {r.info['date']})"
            else:
                head = f"- budget category '{r.title}' (planned {_money(r.info.get('planned'))})"
            if h.where == "description":
                head += f" - its description says: \"{h.snippet}\""
            elif h.weak():
                head += f" - only the word '{h.matched[0]}' matches"
            lines.append(head)
        for d in self.dates:
            span = d.start if d.start == d.end else f"{d.start} to {d.end}"
            lines.append(f"- '{d.said}' = {span}" + (f" ({d.note})" if d.note else ""))
        for a in self.amounts:
            if a.threshold:
                lines.append(f"- '{a.said}' = {_money(a.value)} (a limit to filter by)")
                continue
            near = "; ".join(f"'{e.title}' {_money(e.info['amount'])}" for e in a.expenses) or "no expense near it"
            lines.append(f"- '{a.said}' = {_money(a.value)}{' (about)' if a.approx else ''}: {near}"
                         + (f". The earlier turn was about '{a.likely.title}', so most likely that one"
                            if a.likely is not None else ""))
        lines += [f"- {n}" for n in self.notes]
        text = ("What the message may point to (found by code from the words; may be incomplete, "
                "you decide what the user means):\n" + "\n".join(lines)) if lines else ""
        if self.near:
            # Kept apart from the word matches: these share no word with the message, so they are a guess
            # about one item and mean nothing for a question about a list or a count.
            close = []
            for r, _ in self.near:
                i = r.info
                extra = ", ".join(x for x in (i.get("status") if r.kind == "task" else "DELETED",
                                              f"due {i['deadline']}" if i.get("deadline") else "no deadline",
                                              i.get("assignee") or "unassigned") if x)
                close.append(f"- task '{r.title}' ({extra})"
                             + (f" - its description says: \"{r.desc.strip()[:NEAR_DESC_CHARS]}\"" if r.desc.strip() else ""))
            text += (("\n" if text else "")
                     + "Tasks close in meaning to the message, in other words or another language (use one only"
                       " when the message asks about that one thing; for a list or a count ignore them):\n"
                     + "\n".join(close))
        return text


def _money(v) -> str:
    try:
        return f"{float(v):,.0f}"
    except (TypeError, ValueError):
        return str(v)


# ---------------------------------------------------------------- people

def _has_marks(text: str) -> bool:
    return bool(_VI_MARK.search(text or ""))


def find_people(message: str, people: list) -> list:
    """Each name the message says, with every person it can mean. 'Linh' with two Linhs gives both."""
    words = _WORD.findall(message or "")
    norm = [normalize_text(w) for w in words]
    marked = _has_marks(message)
    hits, used = [], set()
    # full names first ("Linh Pham Ngoc", "Tuan Le Anh"), then a first name with part of the last name
    for p in people:
        full = tokens(p.name)
        for i in range(len(norm) - len(full) + 1):
            if norm[i:i + len(full)] == full:
                hits.append(PersonHit(" ".join(words[i:i + len(full)]), [p], "full name"))
                used |= set(range(i, i + len(full)))
    for i, w in enumerate(norm):
        if i in used:
            continue
        cands = [p for p in people if tokens(p.first) and tokens(p.first)[0] == w and len(tokens(p.first)) == 1]
        multi = [p for p in people if len(tokens(p.first)) > 1 and norm[i:i + len(tokens(p.first))] == tokens(p.first)]
        cands += multi
        if not cands:
            continue
        span = len(tokens(cands[0].first))
        said = " ".join(words[i:i + span])
        if i + 1 < len(norm) and (w, norm[i + 1]) in PLACES:
            continue
        if w in PRONOUN_NAMES and not (i > 0 and words[i][:1].isupper()):
            continue
        if w in COMMON_WORD_NAMES and not _name_cue(words, norm, i, cands, marked):
            continue
        # a word of the last name right after narrows it ("Linh Pham")
        nxt = set(norm[i + span:i + span + 2])
        narrow = [p for p in cands if nxt & set(tokens(p.last))]
        if narrow:
            cands, said = narrow, " ".join(words[i:i + span + 1])
        hit = PersonHit(said, cands, "first name")
        if len(cands) > 1:
            # and so does a word of one candidate's role ("Linh ben nhan su", "Linh agency")
            one, reach = _by_role(norm[i + span:], cands)
            if one is not None:
                hit = PersonHit(" ".join(words[i:i + span + reach]), [one], "role", likely=one)
        hits.append(hit)
        used |= set(range(i, i + span))
    out, seen = [], set()
    for h in hits:
        key = (normalize_text(h.said), tuple(sorted(p.id for p in h.candidates)))
        if key not in seen:
            seen.add(key)
            out.append(h)
    return out


# Words that link a name to a team ("Linh ben nhan su", "Tuan from production"), and words of a job title that
# are also plain verbs or ranks ("Trang phu trach ve nao" asks what Trang is in charge of, it names no role).
ROLE_LINK = set("ben phong team nhom ban bo phan o cua thuoc tu from in of the".split())
TITLE_WORDS = set("""phu trach truong pho phong nhom ban bo phan chuyen vien nhan quan ly dieu phoi tro thuc tap sinh
giam doc tong lead leader manager head coordinator assistant staff specialist intern director officer team""".split())


def _by_role(after: list, cands: list) -> tuple:
    """The one candidate whose role holds the words said right after the name: "Linh ben nhan su", "Linh agency".

    Left to the model, the same reply to "which Linh?" was answered for the right person in one run and asked
    back in the next. Only words next to the name count (after a linking word at most), as a phrase of the
    role and never a bare title word; a phrase that fits several roles settles nothing.
    Returns (person, words used) or (None, 0)."""
    skip = 0
    while skip < 2 and skip < len(after) and after[skip] in ROLE_LINK:
        skip += 1
    rest = after[skip:skip + 3]
    if not rest:
        return None, 0
    roles = [tokens(p.role) for p in cands]
    phrases = [(rest[:n], skip + n) for n in (3, 2, 1) if len(rest) >= n]
    if rest[0] in GLOSSARY:   # "HR" for a role written in Vietnamese
        phrases.append((tokens(GLOSSARY[rest[0]]), skip + 1))
    for phrase, used in phrases:
        # one word must be a real one; two or more in the order of the role are ("ke toan", both filler alone)
        if not phrase or all(w in TITLE_WORDS for w in phrase) or (
                len(phrase) == 1 and (phrase[0] in STOP or len(phrase[0]) < 2)):
            continue
        fit = [p for p, role in zip(cands, roles)
               if any(role[k:k + len(phrase)] == phrase for k in range(len(role) - len(phrase) + 1))]
        if len(fit) == 1:
            return fit[0], used
        if fit:
            return None, 0
    return None, 0


def _name_cue(words, norm, i, cands, marked) -> bool:
    w = words[i]
    if marked and _has_marks(w):
        return any(w.lower() == p.first.split()[0].lower() for p in cands)
    if marked and not _has_marks(w) and any(_has_marks(p.first) for p in cands):
        return False  # "tuan" typed plainly in an accented message is the word, not "Tuan" with accents
    if i > 0 and w[:1].isupper():
        return True
    if i > 0 and norm[i - 1] in CUE_BEFORE:
        return True
    return False


# ---------------------------------------------------------------- titles and descriptions

def find_items(message: str, index: ProjectIndex, people_hits: list, limit: int = 5) -> list:
    """Titles (tasks, deleted tasks, expenses, milestones, categories) sharing rare words with the message,
    then task descriptions that hold several of the message's words.

    A word typed with accents must match with the same accents ("moc" typed as "m\u1ed1c" is a milestone,
    not the vendor "M\u1ed9c Lam"); a word typed without accents matches any. Weak hits (one common word) are
    dropped: a wrong candidate in the prompt costs more than a missing one, since the model can still name
    the title itself.
    """
    names = {t for h in people_hits for p in h.candidates for t in tokens(p.name)}
    words = marked_tokens(message)
    # A message typed with accents: a word left without one really has none ("ban dau" is not "ban" the
    # table), so it must match a title word spelled the same. Checked as its own "accented" form.
    with_marks = sum(1 for _, acc in words if acc)
    typed_accents = with_marks >= 3 or (words and with_marks / len(words) >= 0.4)
    msg = []
    for plain, acc in words:
        if plain.isdigit() or plain in names or (acc in STOP_MARKED if acc else plain in STOP):
            continue
        if len(plain) == 1:
            continue  # one letter ("b" = "ban", "c" = "chi") is an address or a typo, never a title word
        msg.append((plain, acc or (plain if typed_accents else None)))
        msg += [(x, None) for x in GLOSSARY.get(plain, "").split() if x != plain]
    if not msg:
        return []
    plains = [m[0] for m in msg]
    pairs = set(zip(plains, plains[1:]))
    title_hits, desc_hits = [], []
    # Two fairly rare words in a description; IDF shrinks in small projects, so the bar does too.
    desc_bar = min(6.0, 1.6 * math.log(1 + len(index.rows)))
    for r in index.rows:
        s, matched = _overlap(msg, r.toks, r.acc, index.idf)
        if s:
            s += 1.0 * sum(1 for a, b in zip(r.toks, r.toks[1:]) if (a, b) in pairs)
            cover = len(set(matched)) / max(len(set(r.toks)), 1)
            if s >= 3.0 or cover >= 0.5:
                title_hits.append(ItemHit(r, s, matched, "title"))
        if r.kind in ("task", "deleted_task") and r.desc_toks:
            ds, dmatched = _overlap(msg, r.desc_toks, r.desc_acc, index.idf)
            if len(dmatched) >= 2 and ds >= desc_bar:
                desc_hits.append(ItemHit(r, ds, dmatched, "description", _snippet(r.desc, dmatched)))
    # How many different titles hold each word: a task and its expense often share one title, counted once.
    held = Counter(t for toks in {tuple(sorted(set(r.toks))) for r in index.rows} for t in toks)
    for h in title_hits:
        h.unique = len(set(h.matched)) == 1 and held[h.matched[0]] == 1
    title_hits.sort(key=lambda h: -h.score)
    best = title_hits[0].score if title_hits else 0
    keep = [h for h in title_hits if h.score >= 0.6 * best]
    if len(keep) > limit:  # keep titles tied with the last one shown, up to 8: a cut inside a tie is arbitrary
        last = keep[limit - 1].score
        keep = [h for h in keep if h.score > last] + [h for h in keep if h.score == last]
        keep = keep[:max(limit, 8)]
    have = {h.row.id for h in keep if h.row.kind in ("task", "deleted_task")}
    desc_hits = [h for h in desc_hits if h.row.id not in have]
    desc_hits.sort(key=lambda h: -h.score)
    dbest = desc_hits[0].score if desc_hits else 0
    keep += [h for h in desc_hits if h.score >= 0.75 * dbest][:2]
    return keep


def _overlap(msg: list, toks: list, acc: set, idf: dict) -> tuple:
    """IDF-weighted words of msg found in toks: exact, or one a 4+ letter prefix of the other. A word typed
    with accents must be among the accented words (acc)."""
    if not toks:
        return 0.0, []
    tset = set(toks)
    score, matched, seen = 0.0, [], set()
    for plain, accented in msg:
        if plain in seen:
            continue
        if accented is not None and any(_VI_MARK.search(a) or a == plain for a in acc):
            hit = accented in acc or (len(plain) >= 4 and any(a.startswith(accented) for a in acc))
        else:
            hit = plain in tset or (len(plain) >= 4 and any(t.startswith(plain) or (len(t) >= 4 and plain.startswith(t))
                                                         for t in tset))
        if hit:
            seen.add(plain)
            score += idf.get(plain, 1.0)
            matched.append(plain)
    return score, matched


def _snippet(desc: str, matched: list, width: int = 220) -> str:
    """The sentence of desc holding the most matched words (original accents kept)."""
    parts = [s.strip() for s in re.split(r"(?<=[.!?;])\s+", desc) if s.strip()]
    best = max(parts, key=lambda s: sum(w in tokens(s) for w in matched), default=desc)
    return best[:width]


# ---------------------------------------------------------------- dates

_WD_VN = {"2": 0, "hai": 0, "3": 1, "ba": 1, "4": 2, "tu": 2, "5": 3, "nam": 3, "6": 4, "sau": 4, "7": 5, "bay": 5}
_WD_EN = {d: i for i, d in enumerate(["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"])}


def _month_range(year: int, month: int) -> tuple:
    start = dt.date(year, month, 1)
    end = (start + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
    return start, end


def _nearest_month(month: int, today: dt.date) -> int:
    """Year of the month closest to today ("t10" in December is this year's October, "t1" next January)."""
    best = min((today.year - 1, today.year, today.year + 1),
               key=lambda y: abs((dt.date(y, month, 15) - today).days))
    return best


def find_dates(message: str, today: dt.date) -> list:
    """Relative and loose dates turned into explicit ranges. Absolute and lunar dates come from vn_dates."""
    n = " " + " ".join(tokens(message)) + " "
    out = []
    week_start = today - dt.timedelta(days=today.weekday())

    def add(said, a, b, note=""):
        out.append(DateHit(said, a.isoformat(), b.isoformat(), note))

    simple = [
        (r" (?:hom nay|today) ", today, today),
        (r" (?:ngay mai|sang mai|chieu mai|toi mai|tomorrow) ", today + dt.timedelta(1), today + dt.timedelta(1)),
        (r" (?:hom qua|yesterday) ", today - dt.timedelta(1), today - dt.timedelta(1)),
        (r" (?:tuan nay|this week) ", week_start, week_start + dt.timedelta(6)),
        (r" (?:tuan sau|tuan toi|next week) ", week_start + dt.timedelta(7), week_start + dt.timedelta(13)),
        (r" (?:tuan truoc|last week) ", week_start - dt.timedelta(7), week_start - dt.timedelta(1)),
        (r" (?:cuoi tuan|weekend|this weekend) ", week_start + dt.timedelta(5), week_start + dt.timedelta(6)),
    ]
    for pat, a, b in simple:
        m = re.search(pat, n)
        if m:
            add(m.group(0).strip(), a, b)
    if re.search(r" (?:het tuan sau|den het tuan sau|through next week|by end of next week) ", n):
        add("het tuan sau", today, week_start + dt.timedelta(13), "from today")
    for pat, delta, label in ((r" (?:thang nay|this month) ", 0, None), (r" (?:thang sau|thang toi|next month) ", 1, None),
                              (r" (?:thang truoc|last month) ", -1, None)):
        m = re.search(pat, n)
        if m:
            y, mo = today.year, today.month + delta
            if mo < 1:
                y, mo = y - 1, 12
            if mo > 12:
                y, mo = y + 1, 1
            a, b = _month_range(y, mo)
            add(m.group(0).strip(), a, b)
    if re.search(r" (?:cuoi thang|end of (?:the )?month) ", n) and not re.search(r" cuoi thang \d", n):
        a, b = _month_range(today.year, today.month)
        add("cuoi thang", b - dt.timedelta(6), b, "last week of this month")
    # weekdays: "thu 6 nay", "t6 tuan sau", "chu nhat", "friday", "next friday"
    for m in re.finditer(r" (?:thu (2|3|4|5|6|7|hai|ba|tu|nam|sau|bay)|t([2-7])|(chu nhat|cn))"
                         r"((?: tuan)? (?:nay|sau|toi|truoc))? ", n):
        wd = 6 if m.group(3) else _WD_VN[m.group(1) or m.group(2)]
        if m.group(2) and not m.group(4) and re.search(rf" t{m.group(2)} (?:va|vs|voi|hay) t1[0-2] ", n):
            continue  # "t2 va t10" are months
        when = (m.group(4) or "").strip()
        if m.group(2) and not when:
            # bare "t7" can be Saturday or July: give both
            day = _next_weekday(today, wd)
            y = _nearest_month(int(m.group(2)), today)
            a, b = _month_range(y, int(m.group(2)))
            add(m.group(0).strip(), day, day, f"or the month {a.isoformat()} to {b.isoformat()}")
            continue
        if when.endswith(("sau", "toi")):
            day = week_start + dt.timedelta(7 + wd)
        elif when.endswith("truoc"):
            day = week_start - dt.timedelta(7 - wd)
        elif when.endswith("nay"):
            day = week_start + dt.timedelta(wd)
        else:
            day = _next_weekday(today, wd)
        add(m.group(0).strip(), day, day)
    for m in re.finditer(r" (next |this |last )?(monday|tuesday|wednesday|thursday|friday|saturday|sunday) ", n):
        wd = _WD_EN[m.group(2)]
        kind = (m.group(1) or "").strip()
        day = (week_start + dt.timedelta(7 + wd) if kind == "next" else week_start - dt.timedelta(7 - wd)
               if kind == "last" else week_start + dt.timedelta(wd) if kind == "this" else _next_weekday(today, wd))
        add(m.group(0).strip(), day, day)
    # months: "t10", "thang 11", "october"
    for m in re.finditer(r" (?:thang|t)(1[0-2]|[1-9])(?! \d)(?= )", n):
        mo = int(m.group(1))
        if m.group(0).strip().startswith("t") and not m.group(0).strip().startswith("thang") and 2 <= mo <= 7:
            continue  # handled above as a weekday
        y = _nearest_month(mo, today)
        a, b = _month_range(y, mo)
        add(m.group(0).strip(), a, b)
    for m in re.finditer(r" (?:thang) (1[0-2]|[1-9])(?! nam| \d)(?= )", n):
        if any(d.said == m.group(0).strip() for d in out):
            continue
        mo = int(m.group(1))
        y = _nearest_month(mo, today)
        a, b = _month_range(y, mo)
        add(m.group(0).strip(), a, b)
    # "x ngay nua / toi", "trong x ngay", "next x days", "x ngay truoc"
    for m in re.finditer(r" (?:trong )?(\d{1,3}) (ngay|tuan) (?:nua|toi) | next (\d{1,3}) (days|weeks) ", n):
        k = int(m.group(1) or m.group(3))
        unit = 7 if (m.group(2) or m.group(4)).startswith(("tuan", "week")) else 1
        add(m.group(0).strip(), today, today + dt.timedelta(k * unit))
    # "ngay 11", "hom 11" (no month): the next such day
    for m in re.finditer(r" (?:ngay|hom|mung) (\d{1,2})(?! thang| \d|/)(?= )", n):
        d = int(m.group(1))
        day = _next_day_of_month(today, d)
        if day:
            add(m.group(0).strip(), day, day, "next such day")
    # Tet and absolute / lunar dates
    if re.search(r" tet ", n):
        try:
            from utils.lunar import next_solar_for_lunar
            tet = next_solar_for_lunar(1, 1, today)[0]
            add("Tet", tet, tet, "lunar new year")
        except Exception as e:
            logger.warning("Tet date failed: %s", e)
    try:
        found = parse_event_dates(message, today)
        lunar_said = bool(re.search(r" (?:chap|gieng|am lich|al|lunar) ", n))
        for c in found.get("candidates", []):
            if c.get("read_as") == "lunar" and not lunar_said:
                continue  # "11/12" in chat is a solar date unless the user says lunar
            d = dt.date.fromisoformat(c["solar"])
            if c.get("read_as") != "lunar" and "No year given" in (c.get("note") or "") and (d - today).days > 183:
                d = d.replace(year=d.year - 1)  # "tu 1/11" in December is the past November, not next year's
            note = f"lunar {c['lunar']}" if c.get("read_as") == "lunar" else ""
            if not any(x.start == d.isoformat() for x in out):
                add(f"{c['lunar']} am lich" if note else d.isoformat(), d, d, note)
    except Exception as e:
        logger.warning("Absolute date parse failed for %r: %s", message[:80], e)
    return out


def _next_weekday(today: dt.date, wd: int) -> dt.date:
    return today + dt.timedelta((wd - today.weekday()) % 7)


def _next_day_of_month(today: dt.date, d: int) -> dt.date | None:
    for k in range(0, 3):
        y, mo = today.year + (today.month + k - 1) // 12, (today.month + k - 1) % 12 + 1
        try:
            day = dt.date(y, mo, d)
        except ValueError:
            continue
        if day >= today:
            return day
    return None


# ---------------------------------------------------------------- amounts

# Spoken money: "lit" / "xi" = 100k, "cu" / "chai" = 1 million, "ruoi" = and a half.
_HALF = re.compile(r"\b(\d+)\s*(cu|chai|trieu|tr|ty|ti|lit|xi|nghin|ngan|k)\s+ruoi\b")
_SLANG = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(lit|xi)\b")
_CHAI = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*chai\b")
_AMOUNT = re.compile(r"(?:\b(?:gan|khoang|tam|hon|duoi|tren|chung|around|about|almost|over|under)\s+)?"
                     r"\b\d[\d.,]*\s*(?:ty|ti|trieu|tr|cu|nghin|ngan|k|m|million|billion|vnd|d)\b(?:\s*\d{1,3}\b)?")


def find_amounts(message: str, index: ProjectIndex) -> list:
    """Spoken amounts and the expenses whose amount is that (within 3%, or 12% when 'gan/khoang/about')."""
    n = normalize_text(message)
    n = _HALF.sub(lambda m: f"{m.group(1)}.5 {m.group(2)}", n)
    n = _SLANG.sub(lambda m: f"{float(m.group(1).replace(',', '.')) * 100:g}k", n)
    n = _CHAI.sub(lambda m: f"{m.group(1)}tr", n)
    out = []
    for m in _AMOUNT.finditer(n):
        said = m.group(0).strip()
        if re.fullmatch(r"\d+\s*(?:d|m)", said):
            continue  # "3d", "5m" are rarely money in chat
        rng = parse_vnd_range(said)
        if not rng or rng[0] < 1000:
            continue
        value = rng[0]
        if re.match(r"(duoi|tren|over|under)\b", said):
            out.append(AmountHit(said, value, False, [], threshold=True))
            continue  # "khoan chi tren 20tr" is a filter, not one payment
        approx = bool(re.match(r"(gan|khoang|tam|hon|chung|around|about|almost)\b", said))
        tol = 0.12 if approx else 0.03
        near = [r for r in index.by_kind("expense")
                if r.info.get("amount") and abs(float(r.info["amount"]) - value) <= tol * value]
        near.sort(key=lambda r: abs(float(r.info["amount"]) - value))
        out.append(AmountHit(said, value, approx, near[:4]))
    return out


# ---------------------------------------------------------------- all together

def _settle_by_context(g: Grounding, message: str, context: str) -> None:
    """Among several candidates for one name or one amount, mark the one the earlier turn was about.

    A follow-up ("10tr la coc hay thanh toan het?") is read alone by the finders above, so an amount two
    expenses share looks open although the turn before was about one of them. Only a single candidate
    sharing words with the earlier turn is marked; none or several leaves the choice open."""
    ctx_text = normalize_text(context or "")
    said = set(tokens(message))
    ctx = {t for t in _expand(tokens(context or "")) if len(t) > 1 and not t.isdigit() and t not in STOP} - said
    if not ctx:
        return
    for a in g.amounts:
        if len(a.expenses) > 1:
            fit = [e for e in a.expenses if set(e.toks) & ctx]
            a.likely = fit[0] if len(fit) == 1 else None
    for p in g.people:
        if len(p.candidates) > 1:
            fit = [c for c in p.candidates if normalize_text(c.name) in ctx_text]
            p.likely = fit[0] if len(fit) == 1 else None


NEAR_DESC_CHARS = 320   # of a description shown with a task found by meaning: the fact asked is often in it
SEARCH_LIMIT = 12       # candidates read by the answer step for a question about one item
SEARCH_BY_WORDS = 5     # of them, at most this many clear word matches come first
SEARCH_SHOWN = 3        # then this many items the previous answer showed (a follow-up names nothing)


def search_items(message, index: ProjectIndex, rank=None, shown=None, people_hits=None,
                 limit: int = SEARCH_LIMIT) -> list:
    """Rows of any kind the message may be about, best first, for a question about ONE item.

    message: the user's words, or a list of wordings of the same request (the raw message and the action
    step's stand-alone naming of the thing); a row found under any wording counts.
    Three sources, because each misses what another finds: clear word matches (the user said the title),
    items the previous answer showed (a follow-up says "it"), and the rows nearest in meaning (other words,
    another language, a fact kept in the notes of a task titled otherwise). rank(rows, text, k) -> [(Row,
    similarity)] is semantic.MeaningIndex.rank or None; without it the search is by words alone.
    One-word matches come last: they are mostly chance."""
    texts = [message] if isinstance(message, str) else list(message or [])
    texts = [t for i, t in enumerate(texts) if t and t.strip() and t not in texts[:i]]
    hits = []
    for t in texts:
        if not no_content(t):
            hits += find_items(t, index, people_hits or [], limit=SEARCH_BY_WORDS)
    out, seen = [], set()

    def add(row):
        key = (row.kind, row.id)
        if key not in seen and len(out) < limit:
            seen.add(key)
            out.append(row)
    for h in [h for h in hits if not h.weak()][:SEARCH_BY_WORDS]:
        add(h.row)
    by_title = {}
    for r in index.rows:
        by_title.setdefault(r.title.strip().lower(), r)
    for label in list(shown or [])[:SEARCH_SHOWN]:
        row = by_title.get(str(label).strip().lower())
        if row is not None:
            add(row)
    weak = [h.row for h in hits if h.weak()]
    if rank is not None and texts:
        try:
            rows = [r for r in index.rows if r.title]
            best = {}   # (kind, id) -> (similarity, row): the closest wording decides
            for t in texts:
                for row, sim in rank(rows, t, limit):
                    key = (row.kind, row.id)
                    if key not in best or sim > best[key][0]:
                        best[key] = (sim, row)
            for _, row in sorted(best.values(), key=lambda x: -x[0]):
                if len(out) >= limit - min(len(weak), 2):   # two places kept for one-word matches
                    break
                add(row)
        except Exception as e:  # the word matches still stand
            logger.warning("Search by meaning failed for %r: %s: %s", texts[0][:80], type(e).__name__, e)
    for row in weak:
        add(row)
    return out


def ground(message: str, index: ProjectIndex, today: dt.date, asker_id=None, context: str = "",
           nearest=None) -> Grounding:
    """context: the earlier turn in plain words (its stand-alone question and the items its answer showed).
    nearest(rows, message, skip) -> [(Row, similarity)]: lookup by meaning (semantic.py), or None for none."""
    g = Grounding()
    try:
        g.asker = next((p for p in index.people if str(p.id) == str(asker_id)), None)
    except Exception:
        g.asker = None
    for name, fn in (("people", lambda: find_people(message, index.people)),):
        try:
            g.people = fn()
        except Exception as e:
            g.problems.append(f"{name}: {type(e).__name__}: {e}")
    try:
        # "ok cam on" must not point to the task "Dat qua cam on khach"
        g.items = [] if no_content(message) else find_items(message, index, g.people)
    except Exception as e:
        g.problems.append(f"items: {type(e).__name__}: {e}")
    if nearest is not None and not no_content(message):
        try:
            tasks = [r for r in index.rows if r.kind in ("task", "deleted_task")]
            found = {(h.row.kind, h.row.id) for h in g.items}
            g.near = nearest(tasks, message, found)
        except Exception as e:
            g.problems.append(f"meaning: {type(e).__name__}: {e}")
    try:
        g.dates = find_dates(message, today)
    except Exception as e:
        g.problems.append(f"dates: {type(e).__name__}: {e}")
    try:
        g.amounts = find_amounts(message, index)
    except Exception as e:
        g.problems.append(f"amounts: {type(e).__name__}: {e}")
    try:
        _settle_by_context(g, message, context)
    except Exception as e:
        g.problems.append(f"context: {type(e).__name__}: {e}")
    kinds = {h.row.kind for h in g.items[:3] if h.where == "title"}
    if "task" in kinds and "expense" in kinds:
        # Which of the two is meant is read from the message, so the model does not ask back for it.
        if asks_money(message) or any(not a.threshold for a in g.amounts):
            g.notes.append("The words fit both a task and an expense. The message asks about money, so the "
                           "expense is meant (subject expenses); the task of that name holds the other facts.")
        else:
            g.notes.append("The words fit both a task and an expense. The message has no money word, so the "
                           "task is meant (subject tasks: progress, people, and the facts in its description).")
    if g.problems:
        logger.warning("Grounding skipped parts for %r: %s", message[:80], g.problems)
    return g
