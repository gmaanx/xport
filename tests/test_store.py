"""Tests for crash-safe checkpoint storage, deduplication, and order preservation."""

from __future__ import annotations

from pathlib import Path

from xport.models import Bookmark, CollectionStatus, FailedEntry
from xport.store import BookmarkStore


def _bm(post_id: str, text: str = "sample", source: str = "graphql") -> Bookmark:
    return Bookmark(
        post_id=post_id,
        url=f"https://x.com/user/status/{post_id}",
        author="User",
        username="user",
        text=text,
        published_at="2026-03-01T10:00:00Z",
        media_urls=[],
        source=source,
    )


def test_deduplication_and_order_preservation(tmp_path: Path):
    store = BookmarkStore(tmp_path / "session_state.json")
    added1, dups1 = store.add_bookmarks([_bm("101"), _bm("102"), _bm("103")])
    assert (added1, dups1) == (3, 0)

    added2, dups2 = store.add_bookmarks([_bm("102"), _bm("103"), _bm("104")])
    assert (added2, dups2) == (1, 2)

    bms = store.get_bookmarks()
    assert [b.post_id for b in bms] == ["101", "102", "103", "104"]
    assert [b.bookmark_order for b in bms] == [1, 2, 3, 4]
    assert store.get_metadata().duplicates_skipped == 2


def test_dom_record_upgraded_in_place_by_richer_graphql(tmp_path: Path):
    store = BookmarkStore(tmp_path / "session_state.json")
    store.add_bookmarks([_bm("201", text="Short preview...", source="dom"), _bm("202")])

    rich = _bm("201", text="Full untruncated Note Tweet text from GraphQL " * 10, source="graphql")
    rich.is_long_post = True
    rich.media_urls = ["https://video.twimg.com/hd.mp4"]
    store.add_bookmarks([rich])

    bms = store.get_bookmarks()
    assert len(bms) == 2
    assert bms[0].post_id == "201"
    assert bms[0].bookmark_order == 1
    assert bms[0].source == "graphql"
    assert bms[0].is_long_post is True
    assert bms[0].media_urls == ["https://video.twimg.com/hd.mp4"]


def test_resume_prepends_brand_new_bookmarks_above_existing(tmp_path: Path):
    store = BookmarkStore(tmp_path / "session_state.json")
    store.add_bookmarks([_bm("300"), _bm("299"), _bm("298")])

    # User bookmarked 302 and 301 after pause; resume sweep encounters 302, 301, 300, 297
    store.add_bookmarks(
        [_bm("302"), _bm("301"), _bm("300"), _bm("297")],
        prepend_before_existing=True,
    )
    bms = store.get_bookmarks()
    assert [b.post_id for b in bms] == ["302", "301", "300", "299", "298", "297"]
    assert [b.bookmark_order for b in bms] == [1, 2, 3, 4, 5, 6]


def test_crash_recovery_marks_interrupted_session_honestly(tmp_path: Path):
    state_file = tmp_path / "session_state.json"
    store1 = BookmarkStore(state_file)
    store1.add_bookmarks([_bm("501"), _bm("502")])
    store1.add_failed_entries([FailedEntry(entry_id="tweet-503", post_id="503", reason="deleted_or_unavailable")])
    store1.update_metadata(status=CollectionStatus.COLLECTING.value, is_complete=False)

    # Simulate abrupt process exit & restart by creating a new BookmarkStore instance
    store2 = BookmarkStore(state_file)
    assert store2.unique_count == 2
    assert store2.failed_count == 1
    meta = store2.get_metadata()
    assert meta.status == CollectionStatus.PAUSED.value
    assert meta.is_complete is False
    assert "interrupted" in meta.stop_reason.lower()
    assert store2.get_snapshot()["can_resume"] is True
