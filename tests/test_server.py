"""API tests for the local Xport FastAPI server."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from xport.config import XportConfig
from xport.models import Bookmark, CollectionStatus, FailedEntry
from xport.server import create_app
from xport.store import BookmarkStore


class _StubCollector:
    """Lightweight stub collector for isolated API route testing."""

    def __init__(self, store: BookmarkStore) -> None:
        self.store = store
        self.is_collecting = False

    def open_sign_in(self):
        self.store.update_metadata(status=CollectionStatus.SIGNING_IN.value)
        return self.store.get_snapshot()

    def check_auth_state(self):
        return self.store.get_snapshot()

    def start_collection(self, *, resume: bool = True):
        return self.store.get_snapshot()

    def pause_collection(self):
        return self.store.get_snapshot()

    def reset_session(self, *, clear_browser_profile: bool = False):
        self.store.clear_collection(keep_auth=not clear_browser_profile)
        return self.store.get_snapshot()

    def shutdown(self):
        pass


def test_server_status_preview_export_and_download(tmp_path: Path):
    cfg = XportConfig(data_dir=tmp_path / "data", exports_dir=tmp_path / "exports")
    store = BookmarkStore(cfg.state_file)
    collector = _StubCollector(store)
    app = create_app(cfg, store=store, collector=collector, manage_collector_lifecycle=False)
    client = TestClient(app)

    # Index HTML serves cleanly
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Xport" in resp.text
    assert "Sign in to X" in resp.text

    # Empty export rejected honestly
    resp = client.post("/api/export", json={"format": "csv"})
    assert resp.status_code == 400

    # Populate bookmarks & failed entry
    store.add_bookmarks(
        [
            Bookmark(
                post_id="1901000000000000001",
                url="https://x.com/alice/status/1901000000000000001",
                author="Alice 🚀",
                username="alice",
                text="Python Playwright automation guide",
                published_at="2026-03-10T10:00:00Z",
                media_urls=["https://pbs.twimg.com/media/1.jpg"],
            ),
            Bookmark(
                post_id="1901000000000000002",
                url="https://x.com/bob/status/1901000000000000002",
                author="Bob",
                username="bob",
                text="Second bookmark about spreadsheets",
                published_at="2026-03-09T09:00:00Z",
            ),
        ]
    )
    store.add_failed_entries(
        [FailedEntry(entry_id="tweet-99", post_id="99", reason="deleted_or_unavailable")]
    )
    store.update_metadata(status=CollectionStatus.COMPLETED.value, is_complete=True)

    status = client.get("/api/status").json()
    assert status["unique_count"] == 2
    assert status["failed_count"] == 1
    assert status["metadata"]["is_complete"] is True

    # Search filtering works
    filtered = client.get("/api/bookmarks", params={"q": "Playwright"}).json()
    assert filtered["total"] == 2
    assert filtered["filtered_total"] == 1
    assert filtered["items"][0]["username"] == "alice"

    # Export all formats and download one
    exp = client.post("/api/export", json={"format": "all"})
    assert exp.status_code == 200
    payload = exp.json()
    assert payload["is_complete"] is True
    assert len(payload["files"]) == 3

    csv_file = next(f for f in payload["files"] if f["format"] == "csv")
    dl = client.get(csv_file["download_url"])
    assert dl.status_code == 200
    assert "Python Playwright automation guide" in dl.text

    # Path traversal blocked
    bad = client.get("/api/exports/..%2Fsession_state.json")
    assert bad.status_code in (400, 404)
