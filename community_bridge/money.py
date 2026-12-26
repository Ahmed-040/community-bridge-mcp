"""Exact USD amounts: decimal strings outside, whole cents inside (R-13)."""

import re

AMOUNT_PATTERN = r"^(0|[1-9][0-9]{0,8})(\.[0-9]{2})?$"


def parse_usd(text: str) -> int:
    """Turn "300" or "300.00" into 30000. Never goes through a float."""
    match = re.fullmatch(AMOUNT_PATTERN.strip("^$"), text)
    if not match:
        raise ValueError('must be dollars like "300" or "300.00"')
    dollars, cents = match.groups()
    total = int(dollars) * 100 + int(cents[1:] if cents else 0)
    if total == 0:
        raise ValueError("must be greater than zero")
    return total


def format_usd(cents: int) -> str:
    if cents < 0:
        raise ValueError("balances can never be negative")
    return f"{cents // 100}.{cents % 100:02d}"
