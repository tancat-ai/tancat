"""Recognise price amounts written with common currency symbols and codes (d-0354).

A price check used to know only ``$``, ``EUR`` (the euro sign) and ``GBP`` (the
pound sign), with no space allowed between some forms. That failed a valid
``Rs. 500`` price on automationexercise.com and reported the section text as a
raw whitespace dump. One pattern now covers the common ways a page writes an
amount, and one clean-text helper keeps failure messages readable.
"""

from __future__ import annotations

import re

#: Common currency symbols, written as escapes so the source stays ASCII.
#: $, EUR, GBP, INR, JPY, KRW, RUB, TRY, ILS, VND, PHP, THB, UAH, NGN, CRC,
#: GHS, cedi, tenge, manat, lari, taka, riel.
_CURRENCY_SYMBOLS = "\u0024\u20ac\u00a3\u20b9\u00a5\u20a9\u20bd\u20ba\u20aa\u20ab\u20b1\u0e3f\u20b4\u20a6\u20a1\u20b2\u20b5\u20b8\u20bc\u20be\u09f3\u17db"

#: ISO codes and the common rupee short form. The code must stand alone, so
#: ``USD`` in ``USDA`` does not match and ``Rs.`` may carry its trailing dot.
_CURRENCY_CODES: tuple[str, ...] = (
    "Rs\\.?",
    "INR",
    "USD",
    "EUR",
    "GBP",
    "JPY",
    "CNY",
    "RMB",
    "AUD",
    "CAD",
    "NZD",
    "SGD",
    "HKD",
    "CHF",
    "SEK",
    "NOK",
    "DKK",
    "PLN",
    "BRL",
    "MXN",
    "KRW",
    "RUB",
    "TRY",
    "ZAR",
    "AED",
    "SAR",
    "MYR",
    "IDR",
    "PHP",
    "THB",
    "VND",
    "PKR",
    "BDT",
    "LKR",
    "NGN",
    "EGP",
)

_SYMBOL_CLASS = "[" + re.escape(_CURRENCY_SYMBOLS) + "]"
_CODE = "(?:" + "|".join(_CURRENCY_CODES) + ")"
#: A currency marker: a symbol, or a code that stands alone as a word.
_CURRENCY_MARK = rf"(?:{_SYMBOL_CLASS}|(?<![A-Za-z]){_CODE}(?![A-Za-z]))"
#: An amount: digits with optional thousands/decimal separators. It must not
#: be part of a longer number or word.
_AMOUNT = r"\d+(?:[.,]\d+)*"

#: A currency marker before the amount (``Rs. 500``, ``$10``, ``USD 10``) or a
#: code/symbol after it (``500 INR``, ``10 EUR``, ``500\u20b9``). A bare number
#: with no currency marker is not a price - it may be a quantity or a count.
PRICE_AMOUNT_RE = re.compile(
    rf"{_CURRENCY_MARK}\s*{_AMOUNT}"
    rf"|(?<![\d.,]){_AMOUNT}\s*{_CURRENCY_MARK}",
    re.IGNORECASE,
)

#: Plain words the failure message uses so a tester knows what was looked for.
PRICE_EXAMPLES = '"$10", "EUR 10", "GBP 10", "INR 10", "Rs. 500" or "\u20b9500"'


def has_price_amount(text: str | None) -> bool:
    """Return True when *text* contains an amount written with a currency marker."""
    return bool(text and PRICE_AMOUNT_RE.search(str(text)))


def find_price_amount(text: str | None) -> str | None:
    """Return the first price text found in *text*, or None."""
    if not text:
        return None
    match = PRICE_AMOUNT_RE.search(str(text))
    return match.group(0).strip() if match else None


def clean_whitespace(text: str | None, limit: int | None = None) -> str:
    """Collapse tabs/newlines/runs of spaces into one readable line."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    return cleaned if limit is None else cleaned[:limit]
