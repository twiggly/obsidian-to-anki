"""Window-local request state, independent of Tk and widget labels."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class RefreshRequest:
    url: str
    note_type: str | None = None


@dataclass
class Refresh:
    pending: RefreshRequest | None = None
    loaded: RefreshRequest | None = None

    @property
    def loading(self) -> bool:
        return self.pending is not None

    def begin(self, url: str, note_type: str | None = None) -> RefreshRequest:
        self.pending = RefreshRequest(url, note_type)
        return self.pending

    def succeed(self) -> None:
        self.loaded = self.pending
        self.pending = None

    def clear(self) -> None:
        self.pending = self.loaded = None


@dataclass
class AnkiState:
    connection: Refresh = field(default_factory=Refresh)
    catalog: Refresh = field(default_factory=Refresh)
    fields: Refresh = field(default_factory=Refresh)
    configuration: Literal["note_type", "deck_settings"] | None = None
    focus_timer: str | None = None
    poll_timer: str | None = None
    observed_url: str | None = None
    observed_note_type: str | None = None

    def invalidate(self, *, fields_only: bool = False) -> None:
        self.fields.clear()
        if not fields_only:
            self.connection.clear()
            self.catalog.clear()
