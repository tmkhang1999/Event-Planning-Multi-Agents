"""Chat answers are HTML that a browser will show, so only harmless HTML may leave this service.

Why: the answer is written by a model from stored text (task titles, notes, descriptions) and from the user's
message. Either can carry markup: a task titled "<img src=x onerror=...>" would run in the browser of whoever
asks about it, with that person's session. Asking the model to behave is not a control; this is.

How: the answer is parsed and written again from an allowlist. What comes out holds only the tags in
ALLOWED_TAGS, only the href of a link (and only to a scheme in LINK_SCHEMES), and text that is escaped again,
so no parsing difference between this parser and a browser can turn the output into something else.
A tag that is not allowed is dropped and its text kept; the content of DROP_WITH_CONTENT tags goes with them.

Images are not allowed on purpose: a browser fetches an image without a click, so a model that was steered by
stored text could send data out in the address of one.

The front end should still treat the answer as untrusted (render it in a container without script access, or
run its own sanitizer): two layers, as with the SQL guard and the database account.
"""
import html
import re
from html.parser import HTMLParser

ALLOWED_TAGS = frozenset({
    "p", "br", "hr", "ul", "ol", "li", "strong", "b", "em", "i", "u", "s", "a", "span", "div", "blockquote",
    "code", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tfoot", "tr", "th", "td",
})
VOID_TAGS = frozenset({"br", "hr"})
# Their text is code or hidden content, never something to show.
DROP_WITH_CONTENT = frozenset({
    "script", "style", "iframe", "object", "embed", "svg", "math", "template", "noscript", "title", "head",
    "textarea", "select", "option", "button", "form", "frameset", "applet", "audio", "video", "canvas",
})
LINK_SCHEMES = frozenset({"http", "https", "mailto", "tel"})
MAX_OPEN_TAGS = 200  # a page of nested tags is not an answer; deeper tags are dropped, their text kept

_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.\-]*):")
_URL_NOISE = re.compile(r"[\t\n\r]")


def safe_link(value) -> str | None:
    """The address as a browser will read it, or None when it must not be a link.
    A browser drops tabs and line breaks inside an address and control characters around it before it looks
    at the scheme ("java\\tscript:" runs), so the same is done here first."""
    if not isinstance(value, str):
        return None
    url = _URL_NOISE.sub("", value).strip("".join(chr(c) for c in range(0x21)))
    if not url:
        return None
    scheme = _SCHEME.match(url)
    if scheme and scheme.group(1).lower() not in LINK_SCHEMES:
        return None
    return url


class _Cleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.open = []        # allowed tags written and not closed yet
        self.skipping = []    # DROP_WITH_CONTENT tags we are inside of
        self.removed = {}     # what was taken out -> how many times, for the log

    def _note(self, what: str) -> None:
        self.removed[what] = self.removed.get(what, 0) + 1

    def handle_starttag(self, tag, attrs):
        if tag in DROP_WITH_CONTENT:
            self.skipping.append(tag)
            self._note(f"<{tag}>")
            return
        if self.skipping:
            return
        if tag not in ALLOWED_TAGS:
            self._note(f"<{tag}>")
            return
        for name, _ in attrs:
            if not (tag == "a" and name == "href"):
                self._note(f"{name}=" if not name.startswith("on") else "on*=")
        if tag in VOID_TAGS:
            self.out.append(f"<{tag}>")
            return
        if len(self.open) >= MAX_OPEN_TAGS:
            self._note("nesting")
            return
        if tag == "a":
            given = [value for name, value in attrs if name == "href"]
            link = safe_link(given[0]) if given else None
            if given and link is None and (given[0] or "").strip():  # an empty href is nothing to report
                self._note("link")
            self.out.append(f'<a href="{html.escape(link, quote=True)}">' if link else "<a>")
        else:
            self.out.append(f"<{tag}>")
        self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skipping:
            if tag == self.skipping[-1]:
                self.skipping.pop()
            return
        if tag not in self.open:
            return  # an end tag for nothing we opened
        while self.open:
            closing = self.open.pop()
            self.out.append(f"</{closing}>")
            if closing == tag:
                break

    def handle_data(self, data):
        if not self.skipping:
            self.out.append(html.escape(data, quote=False))

    def handle_comment(self, data):
        self._note("comment")

    def handle_decl(self, decl):
        self._note("declaration")

    def handle_pi(self, data):
        self._note("declaration")

    def unknown_decl(self, data):
        self._note("declaration")

    def result(self) -> str:
        while self.open:
            self.out.append(f"</{self.open.pop()}>")
        return "".join(self.out)


def clean(text) -> tuple[str, dict]:
    """(the answer with only allowed HTML, what was removed -> count). Text that is not a string is returned
    as it is: there is nothing to render. If the parser itself fails, everything is escaped: the user reads
    the markup as text, which is ugly and safe, and the caller logs why."""
    if not isinstance(text, str) or not text:
        return text, {}
    cleaner = _Cleaner()
    try:
        cleaner.feed(text)
        cleaner.close()
        return cleaner.result(), cleaner.removed
    except Exception as e:  # html.parser is lenient; this is for the input nobody thought of
        return html.escape(text, quote=False), {f"parser failed ({type(e).__name__}), all markup escaped": 1}
