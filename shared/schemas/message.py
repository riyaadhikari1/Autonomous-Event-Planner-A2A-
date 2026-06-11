"""
shared/schemas/message.py

Lightweight key=value string parser.

NOTE: This module is kept for any internal tooling that still uses the
      key=value wire format.  All A2A agent boundaries now use
      shared.schemas.agent_messages (Pydantic JSON) instead.

Bug fixed: regex group was (S+) — capital S — which matched only the
literal letter 'S'.  Corrected to (\\S+) — non-whitespace.
"""

import re
from dataclasses import dataclass, field


# Fixed: (S+) → (\S+)
_PATTERN = re.compile(r'(\w+)=(?:"([^"]*)"|(\\S+))')


class MessageParseError(ValueError):
    pass


@dataclass
class ParsedMessage:
    _raw: str
    _tokens: dict[str, str] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        for m in _PATTERN.finditer(self._raw):
            # group(2) is the quoted value; group(3) is the unquoted value
            self._tokens[m.group(1)] = (
                m.group(2) if m.group(2) is not None else m.group(3)
            )

    def get_int(self, key: str, *, required: bool = False) -> int | None:
        raw = self._tokens.get(key)
        if raw is None:
            if required:
                raise MessageParseError(f"Missing required key: '{key}'")
            return None
        try:
            return int(raw)
        except ValueError:
            raise MessageParseError(
                f"Expected int for '{key}', got '{raw}'"
            ) from None

    def get_str(self, key: str, *, required: bool = False) -> str | None:
        raw = self._tokens.get(key)
        if raw is None:
            if required:
                raise MessageParseError(f"Missing required key: '{key}'")
            return None
        return raw.strip()

    def get_csv(self, key: str) -> list[str]:
        raw = self._tokens.get(key, "")
        return [x.strip() for x in raw.split(",") if x.strip()]


def parse_message(text: str) -> ParsedMessage:
    return ParsedMessage(text)