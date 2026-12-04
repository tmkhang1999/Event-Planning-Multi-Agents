"""The plan's language is decided in code, not left to the model.

gemma4 wrote English plans for 'dam cuoi' and 'tat nien cong ty' (Vietnamese typed without accents), while
gpt-4o-mini guessed Vietnamese. Written before the code (test-first).
"""
import pytest

from utils.vn_parsing import detect_language, language_instruction

CASES = [
    ({"purpose": "dam cuoi", "guests": "300 khach", "budget": "350tr", "location": "Da Nang"}, "vi"),
    ({"purpose": "tat nien cong ty", "guests": "40", "budget": "40tr"}, "vi"),
    ({"purpose": "dam gio ong noi", "budget": "1tr5 moi mam, 5 mam", "deadline": "ram thang 7"}, "vi"),
    ({"purpose": "sinh nhat be", "guests": "20"}, "vi"),
    ({"purpose": "đám cưới"}, "vi"),  # accented: always Vietnamese
    ({"purpose": "wedding", "guests": "80 guests", "budget": "40,000 EUR", "location": "Lyon, France"}, "en"),
    ({"purpose": "company offsite, 2 days", "guests": "25 people", "location": "Singapore"}, "en"),
    ({"purpose": "Tet party for the Vietnamese student association", "location": "Paris, France"}, "en"),
    ({"purpose": "wedding", "location": "Da Nang"}, "en"),  # a Vietnamese place name is not Vietnamese text
]


@pytest.mark.parametrize("details,expect", CASES, ids=[c[0]["purpose"].encode("ascii", "replace").decode()
                                                        for c in CASES])
def test_detect_language(details, expect):
    assert detect_language(details) == expect


def test_unknown_when_nothing_to_go_on():
    assert detect_language({}) is None
    assert detect_language({"guests": "40", "budget": "40tr"}) is None
    assert language_instruction(None) == ""


def test_instruction_names_the_language():
    assert "Vietnamese" in language_instruction("vi") and "English" in language_instruction("en")
    assert language_instruction("vi").isascii()
