"""User-facing text of the budget and schedule checks, in the plan's language.

The checks run in code and their messages reach the user twice: in the plan's Notes, and through the summary,
whose model copied the English budget note word for word into Vietnamese plans. "vi" has full diacritics,
written as unicode escapes so the source stays ASCII; "vi_ascii" is the older unaccented text, still the
default for callers that do not pass a language.
"""
import logging

logger = logging.getLogger(__name__)

MESSAGES = {
    "no_budget": {
        "en": "No budget given, so nothing to check against.",
        "vi_ascii": "Chua co ngan sach nen chua so sanh duoc.",
        "vi": "Ch\u01b0a c\u00f3 ng\u00e2n s\u00e1ch n\u00ean ch\u01b0a so s\u00e1nh \u0111\u01b0\u1ee3c.",
    },
    "budget_per_unit": {
        "en": "Budget '{budget}' looks like a price per table or guest with no count; please give the count or the total.",
        "vi_ascii": "Ngan sach '{budget}' giong gia moi mam hoac moi khach nhung thieu so luong; hay cho biet so luong hoac tong tien.",
        "vi": "Ng\u00e2n s\u00e1ch '{budget}' gi\u1ed1ng gi\u00e1 m\u1ed7i m\u00e2m ho\u1eb7c m\u1ed7i kh\u00e1ch nh\u01b0ng thi\u1ebfu s\u1ed1 l\u01b0\u1ee3ng; h\u00e3y cho bi\u1ebft s\u1ed1 l\u01b0\u1ee3ng ho\u1eb7c t\u1ed5ng ti\u1ec1n.",
    },
    "budget_unreadable": {
        "en": "Budget '{budget}' could not be read as an amount; please enter it as a number.",
        "vi_ascii": "Khong doc duoc ngan sach '{budget}'; hay nhap bang so.",
        "vi": "Kh\u00f4ng \u0111\u1ecdc \u0111\u01b0\u1ee3c ng\u00e2n s\u00e1ch '{budget}'; h\u00e3y nh\u1eadp b\u1eb1ng s\u1ed1.",
    },
    "within_budget": {
        "en": "Planned total is within the budget, {left} left.",
        "vi_ascii": "Tong du kien nam trong ngan sach, con du {left}.",
        "vi": "T\u1ed5ng d\u1ef1 ki\u1ebfn n\u1eb1m trong ng\u00e2n s\u00e1ch, c\u00f2n d\u01b0 {left}.",
    },
    "far_under": {
        "en": " It uses only {pct}% of the budget{unpriced}; check that every task is priced.",
        "vi_ascii": " Ke hoach moi dung {pct}% ngan sach{unpriced}; hay kiem tra moi viec da co gia.",
        "vi": " K\u1ebf ho\u1ea1ch m\u1edbi d\u00f9ng {pct}% ng\u00e2n s\u00e1ch{unpriced}; h\u00e3y ki\u1ec3m tra m\u1ecdi vi\u1ec7c \u0111\u00e3 c\u00f3 gi\u00e1.",
    },
    "unpriced": {
        "en": " and {n} task(s) have no cost",
        "vi_ascii": " va {n} viec chua co gia",
        "vi": " v\u00e0 {n} vi\u1ec7c ch\u01b0a c\u00f3 gi\u00e1",
    },
    "over_budget": {
        "en": "Planned total is over the budget by {over}. Cut or reprice tasks.",
        "vi_ascii": "Tong du kien vuot ngan sach {over}. Hay bot viec hoac giam gia.",
        "vi": "T\u1ed5ng d\u1ef1 ki\u1ebfn v\u01b0\u1ee3t ng\u00e2n s\u00e1ch {over}. H\u00e3y b\u1edbt vi\u1ec7c ho\u1eb7c gi\u1ea3m gi\u00e1.",
    },
    "schedule_ok": {
        "en": "The schedule passed the checks.",
        "vi_ascii": "Lich da qua kiem tra.",
        "vi": "L\u1ecbch \u0111\u00e3 qua ki\u1ec3m tra.",
    },
    "schedule_ok_after": {
        "en": "The schedule passed the checks after {kept} revision(s).",
        "vi_ascii": "Lich da qua kiem tra sau {kept} lan sua.",
        "vi": "L\u1ecbch \u0111\u00e3 qua ki\u1ec3m tra sau {kept} l\u1ea7n s\u1eeda.",
    },
    "schedule_issues_left": {
        "en": "{n} issue(s) still open after {kept} revision(s): {details}.",
        "vi_ascii": "Con {n} van de chua sua duoc sau {kept} lan sua: {details}.",
        "vi": "C\u00f2n {n} v\u1ea5n \u0111\u1ec1 ch\u01b0a s\u1eeda \u0111\u01b0\u1ee3c sau {kept} l\u1ea7n s\u1eeda: {details}.",
    },
    "schedule_after_budget": {
        "en": "{n} issue(s) appeared after the budget changes.",
        "vi_ascii": "Co {n} van de moi sau khi dieu chinh ngan sach.",
        "vi": "C\u00f3 {n} v\u1ea5n \u0111\u1ec1 m\u1edbi sau khi \u0111i\u1ec1u ch\u1ec9nh ng\u00e2n s\u00e1ch.",
    },
    "priced": {
        "en": "Prices added for the tasks that had none: total {total}. ",
        "vi_ascii": "Da them gia cho cac muc con thieu: tong {total}. ",
        "vi": "\u0110\u00e3 th\u00eam gi\u00e1 cho c\u00e1c m\u1ee5c c\u00f2n thi\u1ebfu: t\u1ed5ng {total}. ",
    },
    "adjusted": {
        "en": "Adjusted in {kept} revision(s): total {total}, within the budget of {limit}.",
        "vi_ascii": "Da dieu chinh sau {kept} lan sua: tong {total}, trong ngan sach {limit}.",
        "vi": "\u0110\u00e3 \u0111i\u1ec1u ch\u1ec9nh sau {kept} l\u1ea7n s\u1eeda: t\u1ed5ng {total}, trong ng\u00e2n s\u00e1ch {limit}.",
    },
    "check_cuts": {
        "en": " Check {n} price(s) that were cut sharply.",
        "vi_ascii": " Kiem tra lai {n} gia bi giam manh.",
        "vi": " Ki\u1ec3m tra l\u1ea1i {n} gi\u00e1 b\u1ecb gi\u1ea3m m\u1ea1nh.",
    },
    "cut_warning": {
        "en": "Cut sharply; check that this price is realistic.",
        "vi_ascii": "Giam qua manh, kiem tra lai gia nay co thuc te khong.",
        "vi": "Gi\u1ea3m qu\u00e1 m\u1ea1nh, ki\u1ec3m tra l\u1ea1i gi\u00e1 n\u00e0y c\u00f3 th\u1ef1c t\u1ebf kh\u00f4ng.",
    },
    "still_over": {
        "en": "Still over the budget by {over} after {kept} revision(s). Nothing was cut automatically; you could drop or reduce: {items}.",
        "vi_ascii": "Van vuot ngan sach {over} sau {kept} lan sua. Chua cat gi tu dong; co the bo hoac giam: {items}.",
        "vi": "V\u1eabn v\u01b0\u1ee3t ng\u00e2n s\u00e1ch {over} sau {kept} l\u1ea7n s\u1eeda. Ch\u01b0a c\u1eaft g\u00ec t\u1ef1 \u0111\u1ed9ng; c\u00f3 th\u1ec3 b\u1ecf ho\u1eb7c gi\u1ea3m: {items}.",
    },
    "many_unpriced": {
        "en": " {n} of {tasks} tasks have no cost; check that every task is priced.",
        "vi_ascii": " {n}/{tasks} viec chua co gia; hay kiem tra moi viec da co gia.",
        "vi": " {n}/{tasks} vi\u1ec7c ch\u01b0a c\u00f3 gi\u00e1; h\u00e3y ki\u1ec3m tra m\u1ecdi vi\u1ec7c \u0111\u00e3 c\u00f3 gi\u00e1.",
    },
    "no_reserve": {
        "en": " {left_pct}% of the budget is left for unexpected costs; planners usually keep 5-10% aside.",
        "vi_ascii": " Chi con {left_pct}% ngan sach cho chi phi phat sinh; thuong nen giu 5-10%.",
        "vi": " Ch\u1ec9 c\u00f2n {left_pct}% ng\u00e2n s\u00e1ch cho chi ph\u00ed ph\u00e1t sinh; th\u01b0\u1eddng n\u00ean gi\u1eef 5-10%.",
    },
    "small_budget": {
        "en": "The budget of {budget} looks low for this event: a rough estimate is at least {estimate}. The plan stays within your budget, so some items may be smaller or simpler than usual.",
        "vi_ascii": "Ngan sach {budget} co ve thap cho su kien nay: uoc tinh toi thieu khoang {estimate}. Ke hoach van giu trong ngan sach, nen mot so hang muc co the don gian hon thuong le.",
        "vi": "Ng\u00e2n s\u00e1ch {budget} c\u00f3 v\u1ebb th\u1ea5p cho s\u1ef1 ki\u1ec7n n\u00e0y: \u01b0\u1edbc t\u00ednh t\u1ed1i thi\u1ec3u kho\u1ea3ng {estimate}. K\u1ebf ho\u1ea1ch v\u1eabn gi\u1eef trong ng\u00e2n s\u00e1ch, n\u00ean m\u1ed9t s\u1ed1 h\u1ea1ng m\u1ee5c c\u00f3 th\u1ec3 \u0111\u01a1n gi\u1ea3n h\u01a1n th\u01b0\u1eddng l\u1ec7.",
    },
}


def say(key: str, lang: str | None, default: str, **values) -> str:
    """The message in lang ('en' or 'vi'); default when lang is unknown, so old callers keep their text."""
    texts = MESSAGES[key]
    if lang not in texts:
        if lang is not None:
            logger.warning("No %r text for message %r; using %r", lang, key, default)
        lang = default
    return texts[lang].format(**values)
