"""Data models for Xport bookmarks, failures, run state, and exports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with trailing Z."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class CollectionStatus(str, Enum):
    IDLE = "idle"
    SIGNING_IN = "signing_in"
    READY = "ready"
    COLLECTING = "collecting"
    PAUSED = "paused"
    PAUSED_CHALLENGE = "paused_challenge"
    PAUSED_RATE_LIMIT = "paused_rate_limit"
    SESSION_EXPIRED = "session_expired"
    ERROR = "error"
    COMPLETED = "completed"


@dataclass
class Bookmark:
    post_id: str
    url: str
    author: str
    username: str
    text: str
    published_at: str
    media_urls: list[str] = field(default_factory=list)
    bookmark_order: int = 0
    source: str = "graphql"
    collected_at: str = field(default_factory=utc_now_iso)
    is_long_post: bool = False
    media_types: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Bookmark":
        return cls(
            post_id=str(data.get("post_id", "")).strip(),
            url=str(data.get("url", "")).strip(),
            author=str(data.get("author", "")),
            username=str(data.get("username", "")).lstrip("@").strip(),
            text=str(data.get("text", "")),
            published_at=str(data.get("published_at", "")).strip(),
            media_urls=[str(u) for u in (data.get("media_urls") or []) if u],
            bookmark_order=int(data.get("bookmark_order", 0) or 0),
            source=str(data.get("source", "graphql")),
            collected_at=str(data.get("collected_at") or utc_now_iso()),
            is_long_post=bool(data.get("is_long_post", False)),
            media_types=[str(t) for t in (data.get("media_types") or []) if t],
        )


@dataclass
class FailedEntry:
    entry_id: str
    reason: str
    detail: str = ""
    post_id: str = ""
    recorded_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FailedEntry":
        return cls(
            entry_id=str(data.get("entry_id", "")),
            reason=str(data.get("reason", "unknown_error")),
            detail=str(data.get("detail", "")),
            post_id=str(data.get("post_id", "")),
            recorded_at=str(data.get("recorded_at") or utc_now_iso()),
        )


@dataclass
class ExportFileRecord:
    format: str
    filename: str
    path: str
    record_count: int
    is_complete: bool
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExportFileRecord":
        return cls(
            format=str(data.get("format", "")),
            filename=str(data.get("filename", "")),
            path=str(data.get("path", "")),
            record_count=int(data.get("record_count", 0) or 0),
            is_complete=bool(data.get("is_complete", False)),
            created_at=str(data.get("created_at") or utc_now_iso()),
        )


@dataclass
class CollectionMetadata:
    status: str = CollectionStatus.IDLE.value
    is_complete: bool = False
    stop_reason: str = ""
    status_message: str = "Sign in to X in the browser window to begin."
    started_at: str = ""
    updated_at: str = field(default_factory=utc_now_iso)
    completed_at: str = ""
    pages_loaded: int = 0
    duplicates_skipped: int = 0
    last_cursor: str = ""
    reached_end_of_feed: bool = False
    authenticated: bool = False
    authenticated_handle: str = ""
    last_error: str = ""
    last_export_status: str = ""
    last_export_files: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CollectionMetadata":
        return cls(
            status=str(data.get("status", CollectionStatus.IDLE.value)),
            is_complete=bool(data.get("is_complete", False)),
            stop_reason=str(data.get("stop_reason", "")),
            status_message=str(
                data.get("status_message", "Sign in to X in the browser window to begin.")
            ),
            started_at=str(data.get("started_at", "")),
            updated_at=str(data.get("updated_at") or utc_now_iso()),
            completed_at=str(data.get("completed_at", "")),
            pages_loaded=int(data.get("pages_loaded", 0) or 0),
            duplicates_skipped=int(data.get("duplicates_skipped", 0) or 0),
            last_cursor=str(data.get("last_cursor", "")),
            reached_end_of_feed=bool(data.get("reached_end_of_feed", False)),
            authenticated=bool(data.get("authenticated", False)),
            authenticated_handle=str(data.get("authenticated_handle", "")),
            last_error=str(data.get("last_error", "")),
            last_export_status=str(data.get("last_export_status", "")),
            last_export_files=list(data.get("last_export_files") or []),
        )
