"""Strict env-file parser (S1-2). Deliberately *not* systemd EnvironmentFile semantics.

systemd silently keeps the last of duplicated keys and accepts many forms. This
parser accepts exactly one form, ``KEY=VALUE``, and reports everything else:

- blank lines and lines whose first non-blank character is ``#`` are ignored;
- ``KEY`` matches ``[A-Z][A-Z0-9_]*``, with no whitespace around ``=``;
- ``VALUE`` is raw text, or wholly wrapped in matching single or double quotes;
- duplicate keys are rejected **even when the values agree**;
- ``export``, line continuations, unbalanced quotes and unquoted `` #`` (an
  ambiguous inline comment) are malformed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Tuple

_LINE_RE = re.compile(r"^(?P<key>[A-Z][A-Z0-9_]*)=(?P<value>.*)$")


@dataclass(frozen=True)
class Violation:
    """One configuration problem. ``message`` never contains a secret value."""

    code: str
    key: str
    message: str
    line: int = 0

    def __str__(self) -> str:
        where = f" (line {self.line})" if self.line else ""
        return f"{self.code} {self.key or '-'}{where}: {self.message}"


def _unquote(value: str):
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        inner = value[1:-1]
        if value[0] in inner:
            return None
        return inner
    if value[:1] in ("'", '"') or value[-1:] in ("'", '"'):
        return None
    if " #" in value or value.endswith("\\"):
        return None
    return value


def parse_env_text(text: str) -> Tuple[Dict[str, str], List[Violation]]:
    """Parse env-file text. Returns (values, violations); values exclude bad lines."""
    values: Dict[str, str] = {}
    first_line: Dict[str, int] = {}
    violations: List[Violation] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _LINE_RE.match(raw.rstrip("\r"))
        if not match:
            violations.append(Violation("E_MALFORMED", "", "expected KEY=VALUE with no surrounding whitespace", lineno))
            continue
        key = match.group("key")
        value = _unquote(match.group("value"))
        if value is None:
            violations.append(Violation("E_MALFORMED", key, "unbalanced quotes, continuation or ambiguous inline comment", lineno))
            continue
        if key in first_line:
            violations.append(
                Violation("E_DUPLICATE", key, f"duplicate key (first defined on line {first_line[key]}); duplicates are never allowed", lineno)
            )
            continue
        first_line[key] = lineno
        values[key] = value
    return values, violations
