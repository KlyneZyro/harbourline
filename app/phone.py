"""Australian phone number handling. Everything is stored and matched in E.164 (+61...)."""
from __future__ import annotations

import re

_DIGITS = re.compile(r"\D")


class InvalidPhone(ValueError):
    pass


def to_e164_au(raw: str) -> str:
    """Normalise common AU mobile formats to E.164.

    0412 345 678, 412345678, +61 412 345 678, 61412345678, (04) 1234 5678 -> +61412345678
    Only mobiles (04xx) are accepted because landlines cannot receive SMS.
    """
    if not raw:
        raise InvalidPhone("empty phone number")
    digits = _DIGITS.sub("", raw)
    if digits.startswith("0061"):
        digits = digits[4:]
    elif digits.startswith("61"):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 9 or not digits.startswith("4"):
        raise InvalidPhone(f"not an Australian mobile number: {raw!r}")
    return "+61" + digits


def display_au(e164: str) -> str:
    """+61412345678 -> 0412 345 678"""
    local = "0" + e164[3:]
    return f"{local[:4]} {local[4:7]} {local[7:]}"
