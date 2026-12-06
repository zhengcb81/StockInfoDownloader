"""Credential redaction shared by the log sinks and the durable event channel.

This module owns the single redaction rule set.  Both
:mod:`stockinfo_dl.observability.logger` (text sinks, argument diagnostics) and
:mod:`stockinfo_dl.observability.durable_log` (structured JSONL events) import
:func:`redact` from here, so neither has to import the other and no import cycle
or deferred import is needed.
"""

from __future__ import annotations

import re

_QUOTED = r"""(?:"(?:\\[^\r\n]|[^"\\\r\n])*"|'(?:\\[^\r\n]|[^'\\\r\n])*')"""
_VALUE = r'''[^\s,;&"'<>]+'''
# A credential that was folded by a line-oriented writer still owns its
# whitespace-indented continuations; the first unindented line belongs to the
# surrounding diagnostic. Both physical newlines and repr/JSON-escaped newlines
# are folded so wrapped headers cannot leak through a quoted message.
_FOLD = r"(?:[ \t]*\r?\n[ \t]+|(?:\\r\\n|\\n|\r\n)[ \t]+)"
_SEP = rf"(?:\s+(?={_QUOTED})|[ \t]+|{_FOLD})"
_FOLDED_CONTINUATIONS = rf"(?:{_FOLD}[^\r\n]*)*"
_TOKEN = rf"(?:{_QUOTED}|{_VALUE}){_FOLDED_CONTINUATIONS}"
_CREDENTIAL = re.compile(
    r"(?i)((?<![a-z0-9_-])(?:[a-z0-9_-]{1,64}[-_])?"
    r"(?:authorization|api[-_]?key|secret|token|password|credential|signature)"
    r"\b[\"']?[ \t]*[:=]\s*)"
    rf"(?:(?:bearer|basic|token)\s+)?{_TOKEN}"
)
_COOKIE = re.compile(rf"""(?i)(\b(?:set-cookie|cookie)\b["']?[ \t]*:[ \t]*)(?:{_QUOTED}|[^\r\n]+)""")
# Explicit auth headers always carry a credential, whatever scheme follows.
_AUTH_HEADER = re.compile(
    rf"(?i)((?<![a-z0-9_-])(?:proxy-)?authorization[\"']?[ \t]*:[ \t]*)"
    rf"(?:{_FOLD})?(?:(?:bearer|basic|token){_SEP})?{_TOKEN}"
)
# A scheme outside a header needs a credential-shaped value: at least twelve
# characters including a digit or symbol, so prose such as "Basic earnings"
# stays untouched while every synthetic/base64 token is still removed.
_SCHEME_VALUE = r"(?=[A-Za-z0-9._~+/=-]*[\d._~+/=-])[A-Za-z0-9._~+/=-]{12,}"
_AUTH_SCHEME = re.compile(rf"(?i)(\b(?:bearer|basic){_SEP})(?:{_SCHEME_VALUE}|{_QUOTED}){_FOLDED_CONTINUATIONS}")
# GitHub tokens exist for five principal families; one prefix is not enough.
_KEY_PREFIX = re.compile(r"(?i)(?<![a-z0-9_])(?:sk-|tvly-|gh[pousr]_|AIza)[a-z0-9_-]{8,}")
# Only credential-bearing query keys are replaced; a benign URL keeps its
# parameters (B02), unlike the previous whole-query replacement.
_URL_QUERY = re.compile(
    r"(?i)([?&](?:api[_-]?key|apikey|access[_-]?token|token|password|secret"
    r"|client[_-]?secret|signature|credential|auth)=)[^&\s\"'<>]+"
)
# Userinfo is credential material on every URI scheme, not just HTTP(S).
_URL_AUTHORITY = re.compile(r'''(?i)([a-z][a-z0-9+.-]*://)[^\s/@?"'<>]+@''')


def redact(text: str) -> str:
    """Remove credential material from diagnostic and human/wire explanations."""
    text = _COOKIE.sub(r"\g<1><redacted>", text)
    text = _AUTH_HEADER.sub(r"\g<1><redacted>", text)
    text = _CREDENTIAL.sub(r"\g<1><redacted>", text)
    text = _AUTH_SCHEME.sub(r"\g<1><redacted>", text)
    text = _KEY_PREFIX.sub("<redacted>", text)
    text = _URL_AUTHORITY.sub(r"\g<1><redacted>@", text)
    return _URL_QUERY.sub(r"\g<1><redacted>", text)


__all__ = ["redact"]
