"""Strip personal data from a message before it leaves this server.

Order matters: emails first, then card-like numbers (13-19 digits), then phone
numbers, so a card number is never half-matched as a phone number.
"""
from __future__ import annotations

import re

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Card-like: 13-19 unbroken digits, groups of four (4-4-4-1..7), or Amex 4-6-5.
# Other groupings (e.g. +234 803 123 4567) are left for the phone pattern.
CARD = re.compile(
    r"(?<![\d+])(?:\d{13,19}|\d{4}(?:[ -]\d{4}){2}[ -]\d{1,7}|\d{4}[ -]\d{6}[ -]\d{5})(?!\d)"
)
# Optional +country code, then digits with common separators; checked for 9-15 digits below.
PHONE = re.compile(r"(?<![\w+])\+?\(?\d[\d\s().-]{6,}\d(?!\w)")


def _phone(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group(0))
    return "[PHONE]" if 9 <= len(digits) <= 15 else match.group(0)


def redact(text: str) -> str:
    text = EMAIL.sub("[EMAIL]", text)
    text = CARD.sub("[CARD]", text)
    text = PHONE.sub(_phone, text)
    return text
