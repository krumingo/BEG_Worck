"""
RC90 WP-09 / Р92 — what is sent to the AI is minimised first.

Anything that LOOKS like an IBAN or a ЕГН/ЛНЧ (or a longer personal digit id)
is replaced before the text reaches the model — checksum valid or not, any
case, with spaces, NBSP, dashes, dots, underscores or slashes between the
groups. Over-redaction (a 10-digit phone or invoice number in the TEXT sent to
the model) is accepted; a leaked personal id is not.

Taken over from the SEC-03 draft (#90, ``ai_provider.redact_personal``, FG-517,
FG-535, FG-604, R92) unchanged in behaviour.
"""
from __future__ import annotations

import re

REDACTED = "[скрито]"

# R92 (Krum): also . _ / between the groups ("BG80.BNBG.9661…", "FR76_3000_…").
_SEP = r"[ \t  \-._/]"
_IBAN_START = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2}\d{2}")
_IBAN_GROUP = re.compile(r"(%s*)([A-Za-z0-9]+)" % _SEP)
IBAN_MIN_LEN, IBAN_MAX_LEN = 15, 34


def _redact_ibans(text: str) -> str:
    """From every possible IBAN start, take the following alphanumeric groups up
    to the LAST group that contains a digit; redact when the compact length is
    IBAN-like (15–34). No checksum: a mistyped IBAN is still personal."""
    out, pos = [], 0
    for m in _IBAN_START.finditer(text):
        if m.start() < pos:
            continue
        compact, end_ok, i = m.group(0), m.end(), m.end()
        while len(compact) < IBAN_MAX_LEN:
            g = _IBAN_GROUP.match(text, i)
            if not g or not g.group(2).isascii():
                break
            compact += g.group(2)
            i = g.end()
            if any(ch.isdigit() for ch in g.group(2)):
                end_ok = i
        compact_ok = re.sub(r"[^A-Za-z0-9]", "", text[m.start():end_ok])
        if IBAN_MIN_LEN <= len(compact_ok):
            out.append(text[pos:m.start()])
            out.append(REDACTED)
            pos = end_ok
    out.append(text[pos:])
    return "".join(out)


#: One switch for EVERY ЕГН-shaped form. False (default, Р92): everything
#: ЕГН-shaped is hidden. True: only those whose month + checksum are valid.
REDACT_EGN_REQUIRE_CHECKSUM = False

_UNICODE_SPACES = re.compile("[   -   　]")
_INVISIBLE = re.compile("[​‌‍⁠⁡⁢⁣⁤﻿­᠎]")
# Any run of digits with single separators between them. Exactly 10 digits =
# ЕГН/ЛНЧ-shaped; 11 or more = a long id, always hidden.
_ID_RUN = re.compile(r"(?<!\d)\d(?:[ .\-/_]?\d)*(?!\d)")
_EGN_WEIGHTS = (2, 4, 8, 5, 10, 9, 7, 3, 6)


def egn_checksum_valid(digits: str) -> bool:
    if len(digits) != 10 or not digits.isdigit():
        return False
    month = int(digits[2:4])
    if not (1 <= month <= 12 or 21 <= month <= 32 or 41 <= month <= 52):
        return False
    check = sum(int(d) * w for d, w in zip(digits, _EGN_WEIGHTS)) % 11
    return (0 if check == 10 else check) == int(digits[9])


def _redact_digit_ids(text: str) -> str:
    def repl(m):
        digits = re.sub(r"\D", "", m.group(0))
        if len(digits) > 10:
            return REDACTED
        if len(digits) == 10 and (not REDACT_EGN_REQUIRE_CHECKSUM or egn_checksum_valid(digits)):
            return REDACTED
        return m.group(0)
    return _ID_RUN.sub(repl, text)


def redact_personal(text: str) -> str:
    """Replace anything IBAN-like and any ЕГН/ЛНЧ-shaped or longer digit id."""
    if not text:
        return text
    text = _UNICODE_SPACES.sub(" ", _INVISIBLE.sub("", text))
    return _redact_digit_ids(_redact_ibans(text))
