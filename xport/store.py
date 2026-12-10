"""Crash-safe local checkpoint store with deduplication and order preservation."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from xport.models import (
    Bookmark,
    CollectionMetadata,
    CollectionStatus,
    FailedEntry,
    utc_now_iso,
)


class BookmarkStore:
    """Thread-safe local JSON checkpoint store for bookmarks, failures, and progress."""

    def __init__(self, state_file: Path) -> None:
        self.state_file = Path(state_file)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._bookmarks: list[Bookmark] = []
        self._by_id: dict[str, Bookmark] = {}
        self._failed: list[FailedEntry] = []
        self._failed_keys: set[tuple[str, str]] = set()
        self._metadata = CollectionMetadata()
        self.load()

    def load(self) -> None:
        """Load persisted session state from disk if present."""
        with self._lock:
            if not self.state_file.exists():
                return
            try:
                raw = json.loads(self.state_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                # Preserve corrupt file as backup instead of silently wiping user data
                backup = self.state_file.with_suffix(".corrupt.bak")
                try:
                    os.replace(self.state_file, backup)
                except OSError:
                    pass
                return

            self._bookmarks = []
            self._by_id = {}
            for item in raw.get("bookmarks") or []:
                bm = Bookmark.from_dict(item)
                if bm.post_id and bm.post_id not in self._by_id:
                    self._bookmarks.append(bm)
                    self._by_id[bm.post_id] = bm
            self._renumber_orders()

            self._failed = []
            self._failed_keys = set()
            for item in raw.get("failed_entries") or []:
                fe = FailedEntry.from_dict(item)
                key = (fe.entry_id or fe.post_id, fe.reason)
                if key not in self._failed_keys:
                    self._failed.append(fe)
                    self._failed_keys.add(key)

            meta_raw = raw.get("metadata") or {}
            self._metadata = CollectionMetadata.from_dict(meta_raw)

            # If process crashed while mid-collection, mark honestly as interrupted/paused
            if self._metadata.status == CollectionStatus.COLLECTING.value:
                self._metadata.status = CollectionStatus.PAUSED.value
                self._metadata.is_complete = False
                self._metadata.stop_reason = (
                    "Previous collection session was interrupted before completion. "
                    "Click Resume to continue."
                )
                self._metadata.status_message = (
                    f"Recovered {len(self._bookmarks)} saved bookmarks from an interrupted session."
                )
                self.save()

    def save(self) -> None:
        """Atomically persist full state to disk so interruptions never lose data."""
        with self._lock:
            self._metadata.updated_at = utc_now_iso()
            payload = {
                "schema_version": 1,
                "metadata": self._metadata.to_dict(),
                "bookmarks": [b.to_dict() for b in self._bookmarks],
                "failed_entries": [f.to_dict() for f in self._failed],
            }
            tmp_path = self.state_file.with_suffix(".json.tmp")
            serialized = json.dumps(payload, ensure_ascii=False, indent=2)
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(serialized)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.state_file)

    def _renumber_orders(self) -> None:
        for idx, bm in enumerate(self._bookmarks, start=1):
            bm.bookmark_order = idx

    def _upgrade_if_richer(self, existing: Bookmark, incoming: Bookmark) -> bool:
        """Upgrade a DOM-captured record in-place when richer GraphQL data arrives."""
        changed = False
        if existing.source != "graphql" and incoming.source == "graphql":
            existing.source = "graphql"
            changed = True
        if len(incoming.text) > len(existing.text):
            existing.text = incoming.text
            changed = True
        if incoming.is_long_post and not existing.is_long_post:
            existing.is_long_post = True
            changed = True
        if incoming.author and (not existing.author or existing.author == "Unknown Author"):
            existing.author = incoming.author
            changed = True
        if incoming.username and not existing.username:
            existing.username = incoming.username
            existing.url = incoming.url
            changed = True
        if incoming.published_at and not existing.published_at:
            existing.published_at = incoming.published_at
            changed = True
        if len(incoming.media_urls) > len(existing.media_urls):
            existing.media_urls = list(incoming.media_urls)
            existing.media_types = list(incoming.media_types)
            changed = True
        return changed

    def add_bookmarks(
        self,
        incoming: list[Bookmark],
        *,
        prepend_before_existing: bool = False,
        persist: bool = True,
    ) -> tuple[int, int]:
        """Add bookmarks with strict post_id deduplication and original order preservation.

        Returns (added_count, duplicate_count).
        """
        with self._lock:
            added = 0
            duplicates = 0
            upgraded = False
            new_prefix: list[Bookmark] = []
            seen_existing_in_batch = False

            for bm in incoming:
                if not bm.post_id:
                    continue
                existing = self._by_id.get(bm.post_id)
                if existing is not None:
                    seen_existing_in_batch = True
                    duplicates += 1
                    self._metadata.duplicates_skipped += 1
                    if self._upgrade_if_richer(existing, bm):
                        upgraded = True
                    continue

                self._by_id[bm.post_id] = bm
                added += 1
                if prepend_before_existing and not seen_existing_in_batch and self._bookmarks:
                    new_prefix.append(bm)
                else:
                    self._bookmarks.append(bm)

            if new_prefix:
                self._bookmarks = new_prefix + self._bookmarks

            if added > 0:
                self._renumber_orders()

            if persist and (added > 0 or duplicates > 0 or upgraded):
                self.save()
            return (added, duplicates)

    def add_failed_entries(
        self, entries: list[FailedEntry], *, persist: bool = True
    ) -> int:
        """Record deleted, unavailable, or failed entries without silent loss."""
        with self._lock:
            added = 0
            for entry in entries:
                key = (entry.entry_id or entry.post_id or entry.detail, entry.reason)
                if key in self._failed_keys:
                    continue
                self._failed_keys.add(key)
                self._failed.append(entry)
                added += 1
            if persist and added > 0:
                self.save()
            return added

    def update_metadata(self, persist: bool = True, **kwargs: Any) -> CollectionMetadata:
        """Update run metadata fields safely."""
        with self._lock:
            for key, value in kwargs.items():
                if hasattr(self._metadata, key):
                    setattr(self._metadata, key, value)
            if persist:
                self.save()
            return CollectionMetadata.from_dict(self._metadata.to_dict())

    def increment_pages_loaded(self, delta: int = 1, cursor: str = "") -> None:
        with self._lock:
            self._metadata.pages_loaded += delta
            if cursor:
                self._metadata.last_cursor = cursor
            self.save()

    def clear_collection(self, *, keep_auth: bool = True) -> None:
        """Reset collected bookmarks and run counters while optionally preserving auth status."""
        with self._lock:
            auth = self._metadata.authenticated if keep_auth else False
            handle = self._metadata.authenticated_handle if keep_auth else ""
            self._bookmarks = []
            self._by_id = {}
            self._failed = []
            self._failed_keys = set()
            self._metadata = CollectionMetadata(
                status=CollectionStatus.READY.value if auth else CollectionStatus.IDLE.value,
                authenticated=auth,
                authenticated_handle=handle,
                status_message=(
                    "Ready to start a fresh bookmark collection."
                    if auth
                    else "Sign in to X in the browser window to begin."
                ),
            )
            self.save()

    @property
    def unique_count(self) -> int:
        with self._lock:
            return len(self._bookmarks)

    @property
    def failed_count(self) -> int:
        with self._lock:
            return len(self._failed)

    def has_bookmark(self, post_id: str) -> bool:
        with self._lock:
            return post_id in self._by_id

    def get_bookmarks(self) -> list[Bookmark]:
        with self._lock:
            return [Bookmark.from_dict(b.to_dict()) for b in self._bookmarks]

    def get_failed_entries(self) -> list[FailedEntry]:
        with self._lock:
            return [FailedEntry.from_dict(f.to_dict()) for f in self._failed]

    def get_metadata(self) -> CollectionMetadata:
        with self._lock:
            return CollectionMetadata.from_dict(self._metadata.to_dict())

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            meta = self._metadata.to_dict()
            return {
                "metadata": meta,
                "unique_count": len(self._bookmarks),
                "failed_count": len(self._failed),
                "can_resume": (
                    len(self._bookmarks) > 0
                    and not self._metadata.is_complete
                    and self._metadata.status
                    in (
                        CollectionStatus.PAUSED.value,
                        CollectionStatus.PAUSED_CHALLENGE.value,
                        CollectionStatus.PAUSED_RATE_LIMIT.value,
                        CollectionStatus.SESSION_EXPIRED.value,
                        CollectionStatus.ERROR.value,
                        CollectionStatus.READY.value,
                    )
                ),
            }
