"""Formats a list of problems into one message: the first few, then how many more (ADR 0048).
Used for the import's checks and for the CSV manifest's."""

from typing import Any

from backfill.sanitize_text import printable

# One round of fixing a file should be enough, but a wrong file should not print thousands of
# problems.
MAX_REPORTED_PROBLEMS = 10


def cap_problems(problems: list[str], *, limit: int = MAX_REPORTED_PROBLEMS) -> list[str]:
    """Takes: a list of problems and how many to show (default `MAX_REPORTED_PROBLEMS`).
    Returns: a new list of the first `limit`, then `...and N more problems.` if there were
    others."""
    shown_problems = problems[:limit]
    if len(problems) > len(shown_problems):
        shown_problems.append(f"...and {len(problems) - len(shown_problems)} more problems.")
    return shown_problems


def describe_problems(errors: Any, heading: str, *, limit: int = MAX_REPORTED_PROBLEMS) -> str:
    """Takes: a serializer's `errors`, a heading, and how many problems to show (default
    `MAX_REPORTED_PROBLEMS`). Returns: a message that says where each of the first few problems
    is, such as `remediations[2].status: Must be a finished status.`, then how many more there
    were."""
    lines = cap_problems(_flatten(errors, ""), limit=limit)
    return f"{heading}\n" + "\n".join(f"  {line}" for line in lines)


def _flatten(errors: Any, where: str) -> list[str]:
    """Takes: nested errors and the path to them. Returns: one `path: message` line for each."""
    if isinstance(errors, dict):
        return [
            line
            for key, value in errors.items()
            for line in _flatten(value, _extend_path(where, key))
        ]
    if isinstance(errors, list):
        lines: list[str] = []
        for index, value in enumerate(errors):
            if isinstance(value, dict | list):
                lines += _flatten(value, _extend_path(where, index))
            else:
                lines.append(f"{printable(where)}: {printable(str(value))}")
        return lines
    return [f"{printable(where)}: {printable(str(errors))}"]


def _extend_path(where: str, key: str | int) -> str:
    """Takes: a path and the next key. Returns: the longer path. A whole-number key is a
    position in a list, which is how DRF reports a bad list item."""
    if isinstance(key, int):
        return f"{where}[{key}]"
    return f"{where}.{key}" if where else key
