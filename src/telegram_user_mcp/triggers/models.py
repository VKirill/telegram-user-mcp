"""Domain models for incoming-message trigger rules."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class TriggerRule:
    """Compiled incoming-message trigger rule."""

    name: str
    from_ids: frozenset[int]
    chat_ids: frozenset[int]
    private_only: bool
    pattern: re.Pattern[str]
    argv: tuple[str, ...]
    on_start: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TriggerRule:
        """Build a TriggerRule from a parsed JSON rule dictionary."""
        argv_raw = data.get("argv")
        if not argv_raw:
            raise ValueError(f"rule {data.get('name')}: argv is empty")
        return cls(
            name=str(data["name"]),
            from_ids=frozenset(int(x) for x in data.get("from_ids", ())),
            chat_ids=frozenset(int(x) for x in data.get("chat_ids", ())),
            private_only=bool(data.get("private_only", False)),
            pattern=re.compile(data["pattern"], re.IGNORECASE),
            argv=tuple(str(x) for x in argv_raw),
            on_start=bool(data.get("on_start", False)),
        )

    def matches(
        self,
        sender_id: int | None,
        chat_id: int | None,
        is_private: bool,
        text: str | None,
    ) -> bool:
        """Return True when the incoming message attributes match this rule."""
        if self.from_ids and sender_id not in self.from_ids:
            return False
        if self.chat_ids and chat_id not in self.chat_ids:
            return False
        if self.private_only and not is_private:
            return False
        return bool(self.pattern.search(text or ""))
