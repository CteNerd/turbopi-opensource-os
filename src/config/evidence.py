"""One parser for JARVIS_EVIDENCE_IDS (#146): comma-separated identifiers, shared by config validation, the board HAL
and the updater gate so they can never disagree about the format."""
import re
from typing import List

_ENTRY = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$')


def parse_evidence_ids(text) -> List[str]:
    """Return the ids, in order. Empty or absent -> []. Raises ValueError (naming the rule, never the value) on a
    non-string, an empty segment, a malformed entry or a duplicate."""
    if text is None or text == '':
        return []
    if not isinstance(text, str):
        raise ValueError('evidence ids must be a string')
    if not text.strip():
        return []
    ids = [part.strip() for part in text.split(',')]
    if any(not _ENTRY.match(i) for i in ids):
        raise ValueError('evidence ids must be comma-separated entries of 1-128 characters [A-Za-z0-9_.:-], without empty segments')
    if len(set(ids)) != len(ids):
        raise ValueError('evidence ids must not repeat')
    return ids
