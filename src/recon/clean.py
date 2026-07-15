"""Description normalisation for bank transaction descriptors.

South African bank descriptors typically look like:

    " C*WOOLWORTHS MILNER ROADRONDEBOSCH   ZA "
    "TAKEALOT.COM             WWW.TAKEALOT.ZA 74303949233933417714183"
    "Yoco   *Sentinel Ocean   Muizenberg   ZA 74552004172201020006206"
    " RMB PB      62315999758 439488"

i.e. ``MERCHANT  [LOCATION]  [COUNTRY]  [long reference digits]``.

Two functions, both pure and importable by the offline build *and* the live
upload path so preprocessing matches everywhere:

- ``clean_description`` — a normalised string good for exact/near matching.
- ``canonical_merchant`` — a stable merchant token good for grouping.
"""

from __future__ import annotations

import re

# A run of >=5 digits is almost always a card/reference number, not meaningful.
_LONG_DIGITS = re.compile(r"\b\d{5,}\b")
# Trailing country code (commonly " ZA") at the end of card descriptors.
_TRAILING_COUNTRY = re.compile(r"\bza\b\s*$")
# Card-network prefixes some banks prepend, e.g. "C*", "POS ", "ATM ".
_CARD_PREFIX = re.compile(r"^(c\*|pos\b|card\b)\s*", re.IGNORECASE)
_WS = re.compile(r"\s+")
# Anything that isn't a letter, digit or space (for the canonical token).
_NON_ALNUM = re.compile(r"[^a-z0-9 ]+")

# Generic location / filler words to drop when deriving a canonical merchant.
_STOPWORDS = {
    "za", "rsa", "ltd", "pty", "cc", "the", "co", "www", "com", "card",
    "pos", "cape", "town", "johannesburg", "pretoria", "durban", "sandton",
    "street", "st", "road", "rd", "ave", "avenue", "centre", "center", "mall",
}


def clean_description(s: object) -> str:
    """Normalise a raw descriptor: lowercase, strip reference numbers, country
    codes and card prefixes, collapse whitespace. Returns "" for empty/numeric."""
    if s is None:
        return ""
    text = str(s).strip().lower()
    if not text:
        return ""
    text = _CARD_PREFIX.sub("", text)
    text = _LONG_DIGITS.sub(" ", text)
    text = _TRAILING_COUNTRY.sub("", text)
    text = _WS.sub(" ", text).strip()
    return text


def canonical_merchant(s: object, max_tokens: int = 3) -> str:
    """Reduce a descriptor to a stable merchant key for grouping.

    Drops punctuation, reference digits and common location/filler words, then
    keeps the leading ``max_tokens`` informative tokens.
    """
    cleaned = clean_description(s)
    if not cleaned:
        return ""
    cleaned = _NON_ALNUM.sub(" ", cleaned)
    tokens = [
        t for t in cleaned.split()
        if t not in _STOPWORDS and not t.isdigit() and len(t) > 1
    ]
    if not tokens:
        return ""
    return " ".join(tokens[:max_tokens])
