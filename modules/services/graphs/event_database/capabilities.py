"""What the app stores for an event and what the chat can do, as data, with the fixed replies that follow.

The chat reads one event: tasks, people, budgets, expenses, milestones and the event itself. Users also ask
for things nobody entered (guest RSVPs, phone numbers, contracts, invoices, weather) and ask the chat to act
(assign, mark done, remind people). Here the lists are data: to_prompt() gives them to a model, and reply()
is the sentence code sends once the action step has decided the message is one of these kinds, so the reply
is the same on every run and holds nothing the data does not show.

STORED is checked against the SQL of query_builder.py by tests/test_capabilities.py: every column named here
is one a query really reads, so the table cannot promise a field the chat has no way to fetch.

Nothing here decides what a message is. topic_of() only picks the wording after that decision: "who handles
the contract" is a question about a task, and a word match on "contract" must not turn it into a refusal.
"""
import html
import logging
import re

from utils.vn_parsing import normalize_text

logger = logging.getLogger(__name__)

MAX_ABOUT = 80  # 'about' may come from a model or from the user's message: keep it one short phrase

# What the chat can read. columns: (what the user calls it, table.column the queries read).
STORED = (
    {"subject": "tasks", "label": "Tasks",
     "columns": (("title", "planz_tasks.title"), ("description / notes", "planz_tasks.description"),
                 ("deadline", "planz_tasks.deadline"), ("status (to do, in progress, done)", "planz_tasks.status_id"),
                 ("when it was done", "planz_tasks.status_changed_at"), ("assignee", "planz_tasks.assigned_to"),
                 ("collaborators", "planz_tasks.collaborators"), ("priority (low, medium, high)", "planz_tasks.priority_id"),
                 ("milestone", "planz_tasks.milestone_id"), ("budget category", "planz_tasks.budget_id"),
                 ("date created", "planz_tasks.created_date"), ("deleted or not", "planz_tasks.deleted")),
     "derived": "overdue, done late or on time, counts per person / status / milestone / category"},
    {"subject": "expenses", "label": "Expenses (payments made)",
     "columns": (("title", "planz_expenses.title"), ("amount", "planz_expenses.amount"),
                 ("date", "planz_expenses.expense_date"), ("budget category", "planz_expenses.budget_id")),
     "derived": "totals, per category, per month"},
    {"subject": "budgets", "label": "Budget categories",
     "columns": (("name", "planz_budgets.title"), ("planned amount", "planz_budgets.budget")),
     "derived": "spent and remaining per category and for the whole event, categories over budget or unused"},
    {"subject": "milestones", "label": "Milestones",
     "columns": (("name", "planz_milestones.title"), ("date", "planz_milestones.due_date")),
     "derived": "tasks, done and late tasks per milestone"},
    {"subject": "people", "label": "People on the event",
     "columns": (("first name", "planz_users.first_name"), ("last name", "planz_users.last_name"),
                 ("role", "planz_roles.title")),
     "derived": "who is responsible for or helps on a task"},
    {"subject": "event", "label": "The event",
     "columns": (("name", "planz_projects.title"), ("description", "planz_projects.description"),
                 ("start date", "planz_projects.start_date"), ("end date", "planz_projects.deadline")),
     "derived": ""},
)

# What the app does not hold. cues: words (no accents, lower case) that name the topic in a message;
# instead: what the chat CAN offer in its place, so a "no" still helps.
NOT_STORED = (
    {"key": "contacts", "en": "phone numbers, emails or addresses", "vi": "s\u1ed1 \u0111i\u1ec7n tho\u1ea1i, email hay \u0111\u1ecba ch\u1ec9",
     "cues": ("sdt", "so dt", "so dien thoai", "dien thoai", "phone", "mobile", "email", "mail", "zalo", "dia chi",
              "address", "lien he", "contact", "hotline", "whatsapp", "number"),
     "instead": {"en": "I can tell you who is responsible for a task, so you know whom to ask.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 cho bi\u1ebft ai ph\u1ee5 tr\u00e1ch m\u1ed9t c\u00f4ng vi\u1ec7c \u0111\u1ec3 b\u1ea1n h\u1ecfi \u0111\u00fang ng\u01b0\u1eddi."}},
    {"key": "guests", "en": "guest or attendee lists, RSVPs or ticket sales",
     "vi": "danh s\u00e1ch kh\u00e1ch, x\u00e1c nh\u1eadn tham d\u1ef1 hay s\u1ed1 v\u00e9 \u0111\u00e3 b\u00e1n",
     "cues": ("rsvp", "khach moi", "danh sach khach", "guest", "attendee", "nguoi tham du", "khach tham du",
              "xac nhan tham du", "ve da ban", "ban duoc bao nhieu ve", "so ve", "ticket sales", "tickets sold",
              "dang ky tham du", "nguoi dang ky", "registrations", "registered", "check in", "checkin", "khach",
              "danh sach ten", "nhan thiep"),
     "instead": {"en": "I can show the tasks about guests or tickets and what their notes say.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 xem c\u00e1c c\u00f4ng vi\u1ec7c li\u00ean quan \u0111\u1ebfn kh\u00e1ch m\u1eddi hay b\u00e1n v\u00e9 v\u00e0 ghi ch\u00fa trong \u0111\u00f3."}},
    {"key": "files", "en": "contracts, documents or other files", "vi": "h\u1ee3p \u0111\u1ed3ng, t\u00e0i li\u1ec7u hay t\u1ec7p \u0111\u00ednh k\u00e8m",
     "cues": ("hop dong", "contract", "file", "tep", "tai lieu", "document", "pdf", "slide", "ban ky", "bien ban",
              "mou", "dinh kem", "attachment", "hinh anh", "hinh", "photo", "picture", "ban scan", "ban mem"),
     "instead": {"en": "I can show the task about it, with its status, deadline and who is responsible.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 xem c\u00f4ng vi\u1ec7c li\u00ean quan: tr\u1ea1ng th\u00e1i, h\u1ea1n v\u00e0 ng\u01b0\u1eddi ph\u1ee5 tr\u00e1ch."}},
    {"key": "invoices", "en": "invoices, VAT or whether a payment was reconciled",
     "vi": "h\u00f3a \u0111\u01a1n, VAT hay vi\u1ec7c \u0111\u1ed1i so\u00e1t thanh to\u00e1n",
     "cues": ("hoa don", "invoice", "vat", "xuat hd", "bien lai", "receipt", "doi soat", "reconcile", "reconciliation", "chung tu",
              "da chuyen khoan", "chuyen khoan", "bank transfer", "uy nhiem chi"),
     "instead": {"en": "I can show the expenses recorded: title, amount, date and category.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 xem c\u00e1c kho\u1ea3n chi \u0111\u00e3 ghi: t\u00ean, s\u1ed1 ti\u1ec1n, ng\u00e0y v\u00e0 h\u1ea1ng m\u1ee5c."}},
    {"key": "vendors", "en": "vendor contact details, quotes or ratings",
     "vi": "th\u00f4ng tin li\u00ean h\u1ec7, b\u00e1o gi\u00e1 hay \u0111\u00e1nh gi\u00e1 nh\u00e0 cung c\u1ea5p",
     "cues": ("nha cung cap", "ncc", "vendor", "supplier", "bao gia", "quote", "quotation", "danh gia", "rating",
              "review ncc"),
     "instead": {"en": "I can show the tasks and expenses that mention a vendor.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 xem c\u00e1c c\u00f4ng vi\u1ec7c v\u00e0 kho\u1ea3n chi c\u00f3 nh\u1eafc \u0111\u1ebfn nh\u00e0 cung c\u1ea5p \u0111\u00f3."}},
    {"key": "income", "en": "money received (sponsorship, ticket revenue)",
     "vi": "ti\u1ec1n thu v\u1ec1 (t\u00e0i tr\u1ee3, doanh thu b\u00e1n v\u00e9)",
     "cues": ("tien tai tro", "tai tro chuyen", "tai tro da ve", "chuyen ve", "da thu", "doanh thu", "revenue",
              "income", "sponsorship money", "money received", "thu ve", "tien ve"),
     "instead": {"en": "I can show the planned budget and what has been spent.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 xem ng\u00e2n s\u00e1ch d\u1ef1 ki\u1ebfn v\u00e0 s\u1ed1 \u0111\u00e3 chi."}},
    {"key": "weather", "en": "weather information", "vi": "th\u00f4ng tin th\u1eddi ti\u1ebft",
     "cues": ("thoi tiet", "weather", "co mua", "mua khong", "mua ko", "mua k", "troi mua", "rain", "forecast",
              "du bao", "nhiet do", "temperature"),
     "instead": {"en": "I can show the tasks about a rain or backup plan, if there are any.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 xem c\u00e1c c\u00f4ng vi\u1ec7c v\u1ec1 ph\u01b0\u01a1ng \u00e1n d\u1ef1 ph\u00f2ng th\u1eddi ti\u1ebft, n\u1ebfu c\u00f3."}},
    {"key": "outside", "en": "anything outside this event's data", "vi": "th\u00f4ng tin ngo\u00e0i d\u1eef li\u1ec7u c\u1ee7a s\u1ef1 ki\u1ec7n n\u00e0y",
     "cues": (),
     "instead": {"en": "I can look up this event's tasks, people, budgets, expenses and milestones.",
                 "vi": "M\u00ecnh xem \u0111\u01b0\u1ee3c c\u00f4ng vi\u1ec7c, nh\u00e2n s\u1ef1, ng\u00e2n s\u00e1ch, chi ph\u00ed v\u00e0 c\u00e1c m\u1ed1c c\u1ee7a s\u1ef1 ki\u1ec7n n\u00e0y."}},
)

# What the chat cannot do: it only reads. Same shape as NOT_STORED.
CANNOT_DO = (
    {"key": "remind", "en": "send reminders, messages or emails", "vi": "g\u1eedi nh\u1eafc nh\u1edf, tin nh\u1eafn hay email",
     "cues": ("nhac", "remind", "reminder", "ping", "nhan", "nhan tin", "gui tin", "gui mail", "gui email",
              "message", "text", "thong bao", "notify", "bao cho", "goi cho", "call", "giuc", "forward", "send"),
     "instead": {"en": "I can list the open tasks and who is responsible, so you can follow up yourself.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 li\u1ec7t k\u00ea vi\u1ec7c ch\u01b0a xong v\u00e0 ng\u01b0\u1eddi ph\u1ee5 tr\u00e1ch \u0111\u1ec3 b\u1ea1n nh\u1eafc tr\u1ef1c ti\u1ebfp."}},
    {"key": "assign", "en": "assign or reassign tasks", "vi": "giao hay \u0111\u1ed5i ng\u01b0\u1eddi ph\u1ee5 tr\u00e1ch c\u00f4ng vi\u1ec7c",
     "cues": ("giao", "gan", "assign", "reassign", "chuyen cho", "doi nguoi", "doi qua", "phan cong", "them nguoi",
              "hand over"),
     "instead": {"en": "I can show who has the task now and how many open tasks each person has.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 cho bi\u1ebft ai \u0111ang ph\u1ee5 tr\u00e1ch v\u00e0 m\u1ed7i ng\u01b0\u1eddi c\u00f2n bao nhi\u00eau vi\u1ec7c ch\u01b0a xong."}},
    {"key": "edit", "en": "change tasks, deadlines, statuses or amounts",
     "vi": "s\u1eeda c\u00f4ng vi\u1ec7c, h\u1ea1n, tr\u1ea1ng th\u00e1i hay s\u1ed1 ti\u1ec1n",
     "cues": ("sua", "doi han", "doi deadline", "doi lich", "lui han", "doi ngay", "gia han", "cap nhat", "update",
              "danh dau", "mark", "tick", "chuyen trang thai", "change", "move", "edit", "extend", "postpone",
              "rename", "doi ten", "doi"),
     "instead": {"en": "Please change it in the app; I can show its current details.",
                 "vi": "B\u1ea1n s\u1eeda tr\u1ef1c ti\u1ebfp trong \u1ee9ng d\u1ee5ng nh\u00e9; m\u00ecnh c\u00f3 th\u1ec3 xem th\u00f4ng tin hi\u1ec7n t\u1ea1i c\u1ee7a n\u00f3."}},
    {"key": "create", "en": "create tasks, expenses or milestones", "vi": "t\u1ea1o c\u00f4ng vi\u1ec7c, kho\u1ea3n chi hay m\u1ed1c m\u1edbi",
     "cues": ("tao task", "tao viec", "tao khoan", "tao moc", "tao giup", "tao cho", "them task", "them viec",
              "them khoan", "them chi", "them moc", "them giup", "them cho", "create", "add", "new task", "ghi lai",
              "ghi nhan", "record", "len task"),
     "instead": {"en": "Please add it in the app; I can check whether something similar is already there.",
                 "vi": "B\u1ea1n th\u00eam tr\u1ef1c ti\u1ebfp trong \u1ee9ng d\u1ee5ng nh\u00e9; m\u00ecnh c\u00f3 th\u1ec3 ki\u1ec3m tra xem \u0111\u00e3 c\u00f3 m\u1ee5c t\u01b0\u01a1ng t\u1ef1 ch\u01b0a."}},
    {"key": "delete", "en": "delete or restore anything", "vi": "x\u00f3a hay kh\u00f4i ph\u1ee5c d\u1eef li\u1ec7u",
     "cues": ("xoa", "delete", "remove", "bo task", "huy", "cancel", "khoi phuc", "restore"),
     "instead": {"en": "Please do that in the app; I can show the item first.",
                 "vi": "B\u1ea1n thao t\u00e1c tr\u1ef1c ti\u1ebfp trong \u1ee9ng d\u1ee5ng nh\u00e9; m\u00ecnh c\u00f3 th\u1ec3 xem m\u1ee5c \u0111\u00f3 tr\u01b0\u1edbc."}},
    {"key": "export", "en": "export or send files and reports", "vi": "xu\u1ea5t hay g\u1eedi t\u1ec7p, b\u00e1o c\u00e1o",
     "cues": ("xuat file", "export", "download", "tai ve", "excel", "gui file", "gui bao cao", "in ra", "print"),
     "instead": {"en": "I can show the numbers here in the chat.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 \u0111\u01b0a c\u00e1c s\u1ed1 li\u1ec7u ngay trong khung chat n\u00e0y."}},
    {"key": "other", "en": "act in any other way outside reading this event's data",
     "vi": "th\u1ef1c hi\u1ec7n thao t\u00e1c n\u00e0o kh\u00e1c ngo\u00e0i vi\u1ec7c xem d\u1eef li\u1ec7u c\u1ee7a s\u1ef1 ki\u1ec7n",
     "cues": (),
     "instead": {"en": "I can look up tasks, people, budgets, expenses and milestones for you.",
                 "vi": "M\u00ecnh c\u00f3 th\u1ec3 tra c\u00f4ng vi\u1ec7c, nh\u00e2n s\u1ef1, ng\u00e2n s\u00e1ch, chi ph\u00ed v\u00e0 c\u00e1c m\u1ed1c gi\u00fap b\u1ea1n."}},
)

# Questions the chat answers well; shown when a message is too vague to act on.
EXAMPLES = {
    "en": ("which tasks are overdue", "what is due this week", "how much budget is left",
           "how the event is going overall"),
    "vi": ("vi\u1ec7c n\u00e0o \u0111ang qu\u00e1 h\u1ea1n", "tu\u1ea7n n\u00e0y c\u00f3 h\u1ea1n g\u00ec", "ng\u00e2n s\u00e1ch c\u00f2n bao nhi\u00eau",
           "t\u00ecnh h\u00ecnh chung c\u1ee7a s\u1ef1 ki\u1ec7n"),
}

KINDS = ("not_stored", "decline_write", "needs_item", "too_vague")

_TEXT = {
    "not_stored": {
        "en": ("The app does not store {what}, so I can't answer that.", "That is not something the app stores{about}."),
        "vi": ("\u1ee8ng d\u1ee5ng kh\u00f4ng l\u01b0u {what} n\u00ean m\u00ecnh kh\u00f4ng tr\u1ea3 l\u1eddi \u0111\u01b0\u1ee3c.",
               "\u1ee8ng d\u1ee5ng kh\u00f4ng l\u01b0u th\u00f4ng tin n\u00e0y{about}."),
    },
    "decline_write": {
        "en": ("I can only read this event's data, so I can't {what}.",
               "I can only read this event's data, so I can't do that{about}."),
        "vi": ("M\u00ecnh ch\u1ec9 xem \u0111\u01b0\u1ee3c d\u1eef li\u1ec7u c\u1ee7a s\u1ef1 ki\u1ec7n n\u00ean kh\u00f4ng th\u1ec3 {what}.",
               "M\u00ecnh ch\u1ec9 xem \u0111\u01b0\u1ee3c d\u1eef li\u1ec7u c\u1ee7a s\u1ef1 ki\u1ec7n n\u00ean kh\u00f4ng l\u00e0m vi\u1ec7c n\u00e0y \u0111\u01b0\u1ee3c{about}."),
    },
}
_NEEDS_ITEM = {
    "en": ("Which task, expense, person or team do you mean?",
           "I'm not sure which task, expense, person or team \"{about}\" refers to.",
           "A name or a few words from its title is enough."),
    "vi": ("B\u1ea1n \u0111ang h\u1ecfi v\u1ec1 c\u00f4ng vi\u1ec7c, kho\u1ea3n chi, ng\u01b0\u1eddi hay nh\u00f3m n\u00e0o \u1ea1?",
           "M\u00ecnh ch\u01b0a r\u00f5 \"{about}\" \u1edf \u0111\u00e2y l\u00e0 c\u00f4ng vi\u1ec7c, kho\u1ea3n chi, ng\u01b0\u1eddi hay nh\u00f3m n\u00e0o.",
           "B\u1ea1n cho m\u00ecnh t\u00ean ho\u1eb7c v\u00e0i t\u1eeb trong ti\u00eau \u0111\u1ec1 nh\u00e9."),
}
_TOO_VAGUE = {
    "en": ("What would you like to see?", "What would you like to know about {about}?", "For example: {examples}."),
    "vi": ("B\u1ea1n mu\u1ed1n xem g\u00ec \u1ea1?", "B\u1ea1n mu\u1ed1n bi\u1ebft g\u00ec v\u1ec1 {about} \u1ea1?", "V\u00ed d\u1ee5: {examples}."),
}


def _plain(text) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", normalize_text(text or "")))


def topic_of(text, table=NOT_STORED) -> dict | None:
    """The row of table (NOT_STORED or CANNOT_DO) that text names: by key, or by the first cue in the text.

    Only for choosing words after the message was judged; it is not a test of what the message asks."""
    plain = _plain(text)
    if not plain:
        return None
    for row in table:
        if plain == row["key"]:
            return row
    # The cue that comes first in the text wins ("doi nguoi gom nhac sang Phuc" is a reassignment, though
    # 'nhac' is also "remind"); rows earlier in the table win a tie.
    best = None
    for row in table:
        for cue in row["cues"]:
            found = re.search(rf"\b{re.escape(cue)}(?:s|es|d|ed|ing)?\b", plain)
            if found and (best is None or found.start() < best[0]):
                best = (found.start(), row)
    return best[1] if best else None


def to_prompt() -> str:
    """The stored / not stored / cannot do tables as a short block for a model prompt."""
    lines = ["What the app stores for this event (the chat can read all of it, and nothing else):"]
    for row in STORED:
        fields = ", ".join(name for name, _ in row["columns"])
        lines.append(f"- {row['label']}: {fields}" + (f"; also {row['derived']}" if row["derived"] else ""))
    lines.append("Not stored (say so plainly, never guess or invent): "
                 + "; ".join(row["en"] for row in NOT_STORED) + ".")
    lines.append("A fact written in a task's description (a time, a quantity, what was agreed) IS stored: look "
                 "there before saying something is not stored.")
    lines.append("The chat is read only. It cannot: " + "; ".join(row["en"] for row in CANNOT_DO) + ".")
    return "\n".join(lines)


def _clean(about) -> str:
    """about as one short escaped phrase; a model or a user wrote it, so it is never trusted as HTML."""
    text = " ".join(str(about or "").split()).strip(" .?!")
    if len(text) > MAX_ABOUT:
        text = text[:MAX_ABOUT].rsplit(" ", 1)[0] + "..."
    return html.escape(text, quote=False)


def reply(kind: str, lang: str | None, about: str = "") -> str:
    """A fixed one- or two-sentence reply as HTML <p>, in Vietnamese for lang 'vi' and English otherwise.

    kind: not_stored (the app does not hold it), decline_write (a request to change data or to act),
    needs_item ("it" / "that one" with nothing earlier to refer to), too_vague (too little to act on).
    about: what the user asked for, in their words ("so dien thoai cua anh Hung"), or a key of NOT_STORED /
    CANNOT_DO ("contacts", "remind"). It is named in the reply and picks the "what I can do instead" line.
    """
    if kind not in KINDS:
        raise ValueError(f"reply kind {kind!r} is not one of {', '.join(KINDS)}")
    if lang not in ("vi", "en"):
        if lang is not None:
            logger.warning("No %r text for chat reply %r; using English", lang, kind)
        lang = "en"
    said = _clean(about)
    if kind in ("not_stored", "decline_write"):
        table = NOT_STORED if kind == "not_stored" else CANNOT_DO
        row = topic_of(about, table)
        with_topic, generic = _TEXT[kind][lang]
        if row is not None:
            first = with_topic.format(what=row[lang])
        else:
            first = generic.format(about=f" ({said})" if said else "")
            row = table[-1]  # the catch-all row: its "instead" line says what the chat does read
        return f"<p>{first} {row['instead'][lang]}</p>"
    if kind == "needs_item":
        ask, with_about, hint = _NEEDS_ITEM[lang]
        return f"<p>{with_about.format(about=said) if said else ask} {hint}</p>"
    ask, with_about, examples = _TOO_VAGUE[lang]
    first = with_about.format(about=said) if said else ask
    return f"<p>{first} {examples.format(examples=', '.join(EXAMPLES[lang]))}</p>"
