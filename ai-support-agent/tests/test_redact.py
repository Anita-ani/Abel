import pytest

from app.redact import redact


@pytest.mark.parametrize(
    "text, expected",
    [
        ("email me at jane.doe+clinic@example.co.uk please", "email me at [EMAIL] please"),
        ("card 4111 1111 1111 1111 exp 12/29", "card [CARD] exp 12/29"),
        ("card 4111-1111-1111-1111", "card [CARD]"),
        ("card 4111111111111111", "card [CARD]"),
        ("amex 378282246310005", "amex [CARD]"),
        ("call +44 7700 900123 today", "call [PHONE] today"),
        ("call (020) 7946 0958", "call [PHONE]"),
        ("my number is 07700900123", "my number is [PHONE]"),
        ("nigeria +234 803 123 4567", "nigeria [PHONE]"),
    ],
)
def test_redacts_personal_data(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Are you open at 8:30 on Saturday?",
        "Is a 15-minute appointment 85 pounds?",
        "My appointment is on 12/01/2027",
        "Room 101, floor 2",
    ],
)
def test_leaves_ordinary_text_alone(text):
    assert redact(text) == text


def test_redacts_several_items_in_one_message():
    out = redact("I'm bob@x.io, 07700 900123, card 5555555555554444")
    assert "bob@x.io" not in out and "07700" not in out and "5555" not in out
    assert out.count("[EMAIL]") == 1 and out.count("[PHONE]") == 1 and out.count("[CARD]") == 1
