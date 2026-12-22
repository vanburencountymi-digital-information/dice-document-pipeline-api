"""Sanitizes text from an untrusted export zip so it is safe to print (ADR 0048).

A name or a message that came from the zip may hold control characters, such as the escape
sequences that change what a terminal shows. Everything from the zip goes through here before it
reaches a message, so there is one rule for what may be printed.
"""

import re
from typing import Any

# Longest piece of text from the zip that a message will show.
MAX_SHOWN_TEXT = 200
_NOT_PRINTABLE_ASCII = re.compile(r"[^\x20-\x7e]")


def printable(text: str) -> str:
    """Takes: text that came from the bundle. Returns: it cut short, with anything but printable
    ASCII turned into `?`."""
    # Cut first: each character becomes one character, so the result is the same, and a huge
    # text is not scanned whole.
    return _NOT_PRINTABLE_ASCII.sub("?", text[:MAX_SHOWN_TEXT])


def quoted(text: str) -> str:
    """Takes: a name from the bundle. Returns: it as a quoted, printable string for a message."""
    return repr(printable(text))


def printable_repr(value: Any) -> str:
    """Takes: any value from the bundle. Returns: its `repr`, printable and cut short."""
    return printable(repr(value))
