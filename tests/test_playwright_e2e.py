"""Real Playwright Chromium end-to-end tests against a local X Bookmarks GraphQL harness.

These tests exercise the actual BookmarkCollector, persistent browser context,
GraphQL response interception, infinite scroll pagination (125+ bookmarks),
deduplication, Unicode/emoji/long-post fidelity, HTTP 429 rate-limit backoff,
interrupted session crash/resume recovery, CAPTCHA/challenge pause (no bypass),
and session expiry detection.
"""

from __future__ import annotations

import csv
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from openpyxl import load_workbook

from tests.conftest import (
    make_graphql_bookmarks_payload,
    make_graphql_tombstone_entry,
    make_graphql_tweet_entry,
)
from xport.collector import BookmarkCollector
from xport.config import XportConfig
from xport.exporters import export_bookmarks
from xport.models import CollectionStatus
from xport.store import BookmarkStore


def _build_125_source_dataset() -> list[dict[str, Any]]:
    """Build 125 diverse realistic bookmarks (Unicode, emojis, multiline, long posts, media)."""
    items = []
    for idx in range(1, 126):
        post_id = str(1910000000000000000 + (1000 - idx))
        username = f"creator_{idx:03d}"
        if idx % 5 == 0:
            author = f"Nguyễn Minh #{idx} 🚀"
            text = f"Bookmark #{idx}: Kiểm tra tiếng Việt &amp; emojis 🔥✨\nDòng 2: multiline note."
            long_note = None
        elif idx % 5 == 1:
            author = f"Dr. Elena Vance"
            text = f"Long post preview #{idx}..."
            long_note = (
                f"Long Note Tweet #{idx} 📖\n\n"
                + ("Deep technical breakdown of local-first automation. " * 10)
                + f"\nReference: https://t.co/ref{idx}"
            )
        elif idx % 5 == 2:
            author = f"佐藤 健"
            text = f"日本語ブックマーク #{idx} — テスト成功！\nhttps://t.co/ref{idx}"
            long_note = None
        elif idx % 5 == 3:
            author = f"Layla Al-Mansoor"
            text = f"ملاحظة عربية #{idx} — اختبار الترميز الموحد 🌍"
            long_note = None
        else:
            author = f"Alex Rivera"
            text = f"Standard bookmark #{idx} with \"quotes\", commas, and &lt;tags&gt;."
            long_note = None

        media = None
        if idx % 4 == 0:
            media = [
                {
                    "type": "photo",
                    "url": f"https://t.co/img{idx}",
                    "media_url_https": f"https://pbs.twimg.com/media/sample_{idx}.jpg",
                }
            ]
        elif idx % 9 == 0:
            media = [
                {
                    "type": "video",
                    "url": f"https://t.co/vid{idx}",
                    "media_url_https": f"https://pbs.twimg.com/thumb_{idx}.jpg",
                    "video_info": {
                        "variants": [
                            {"bitrate": 500000, "content_type": "video/mp4", "url": f"https://video.twimg.com/low_{idx}.mp4"},
                            {"bitrate": 2176000, "content_type": "video/mp4", "url": f"https://video.twimg.com/hd_{idx}.mp4"},
                        ]
                    },
                }
            ]

        items.append(
            {
                "order": idx,
                "post_id": post_id,
                "author": author,
                "username": username,
                "text": text,
                "long_note": long_note,
                "media": media,
                "url_entities": [
                    {"url": f"https://t.co/ref{idx}", "expanded_url": f"https://example.org/post/{idx}"}
                ],
                "visibility_wrapped": (idx % 7 == 0),
                "use_core_user_schema": (idx % 2 == 0),
            }
        )
    return items


class _MockXBookmarksServer:
    """Lightweight local HTTP server emulating X's /i/bookmarks SPA + GraphQL pagination."""

    def __init__(
        self,
        items: list[dict[str, Any]],
        *,
        page_size: int = 20,
        inject_duplicates: bool = True,
        inject_tombstones: bool = True,
        rate_limit_on_page: int | None = None,
        mode: str = "normal",  # normal | challenge | login_redirect
    ) -> None:
        self.items = items
        self.page_size = page_size
        self.inject_duplicates = inject_duplicates
        self.inject_tombstones = inject_tombstones
        self.rate_limit_on_page = rate_limit_on_page
        self.rate_limit_triggered = False
        self.mode = mode
        self.graphql_calls = 0

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:
                parsed = urlparse(self.path)

                if parsed.path == "/i/bookmarks":
                    if server_ref.mode == "login_redirect":
                        self.send_response(302)
                        self.send_header(
                            "Location",
                            "/i/jf/onboarding/web?redirect_after_login=%2Fi%2Fbookmarks&mode=login",
                        )
                        self.end_headers()
                        return
                    if server_ref.mode == "challenge":
                        self._send_html(
                            """<!doctype html><html><body>
                            <h1>Verify you are human</h1>
                            <p>Complete a quick challenge to confirm your identity.</p>
                            </body></html>"""
                        )
                        return
                    self._send_html(_SPA_HTML)
                    return

                if parsed.path in ("/i/flow/login", "/i/jf/onboarding/web"):
                    self._send_html(
                        """<!doctype html><html><body>
                        <h1>Sign in to X</h1>
                        <p>Continue with Google</p>
                        <p>Email or username</p>
                        <input name="text" autocomplete="username" />
                        </body></html>"""
                    )
                    return

                if parsed.path.startswith("/i/api/graphql/") and parsed.path.endswith("/Bookmarks"):
                    qs = parse_qs(parsed.query)
                    variables = json.loads(qs.get("variables", ["{}"])[0])
                    cursor = variables.get("cursor") or "page_0"
                    page_idx = int(cursor.split("_")[1]) if cursor.startswith("page_") else 0

                    if (
                        server_ref.rate_limit_on_page is not None
                        and page_idx == server_ref.rate_limit_on_page
                        and not server_ref.rate_limit_triggered
                    ):
                        server_ref.rate_limit_triggered = True
                        self.send_response(429)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Retry-After", "1")
                        self.end_headers()
                        self.wfile.write(b'{"errors":[{"message":"Rate limit exceeded"}]}')
                        return

                    server_ref.graphql_calls += 1
                    start = page_idx * server_ref.page_size
                    end = start + server_ref.page_size
                    batch = server_ref.items[start:end]

                    entries = []
                    # Inject overlapping duplicate from prior page to verify strict deduplication
                    if server_ref.inject_duplicates and page_idx > 0 and batch:
                        prev_item = server_ref.items[start - 1]
                        entries.append(_item_to_entry(prev_item))

                    for item in batch:
                        entries.append(_item_to_entry(item))

                    # Inject deleted/tombstoned posts on page 1 and page 3
                    if server_ref.inject_tombstones and page_idx == 1:
                        entries.append(make_graphql_tombstone_entry("1910000000000099901"))
                    if server_ref.inject_tombstones and page_idx == 3:
                        entries.append(make_graphql_tombstone_entry("1910000000000099902"))

                    next_cursor = f"page_{page_idx + 1}" if end < len(server_ref.items) else ""
                    payload = make_graphql_bookmarks_payload(entries, bottom_cursor=next_cursor)
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                self.send_response(404)
                self.end_headers()

            def _send_html(self, html_str: str) -> None:
                body = html_str.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def bookmarks_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/i/bookmarks"

    def __enter__(self) -> "_MockXBookmarksServer":
        self._thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def _item_to_entry(item: dict[str, Any]) -> dict[str, Any]:
    return make_graphql_tweet_entry(
        item["post_id"],
        author=item["author"],
        username=item["username"],
        text=item["text"],
        long_note_text=item["long_note"],
        media=item["media"],
        url_entities=item["url_entities"],
        visibility_wrapped=item["visibility_wrapped"],
        use_core_user_schema=item["use_core_user_schema"],
    )


_SPA_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Bookmarks / X</title>
  <style>
    body { font-family: sans-serif; margin: 0; padding: 20px; }
    article { border: 1px solid #ddd; padding: 16px; margin-bottom: 16px; min-height: 110px; }
  </style>
</head>
<body>
  <aside data-testid="SideNav_AccountSwitcher_Button">Test Account @xport_tester</aside>
  <main data-testid="primaryColumn">
    <h1>Bookmarks</h1>
    <div id="feed"></div>
    <div id="spinner" role="progressbar" style="display:none">Loading...</div>
  </main>
  <script>
    let nextCursor = "page_0";
    let loading = false;
    let done = false;
    const feed = document.getElementById("feed");
    const spinner = document.getElementById("spinner");

    async function loadNextPage() {
      if (loading || done) return;
      loading = true;
      spinner.style.display = "block";
      try {
        const vars = encodeURIComponent(JSON.stringify({ count: 20, cursor: nextCursor }));
        const resp = await fetch(`/i/api/graphql/MockQueryId123/Bookmarks?variables=${vars}`);
        if (resp.status === 429) {
          // Simulate browser retry after cooldown on next scroll
          loading = false;
          spinner.style.display = "none";
          return;
        }
        const data = await resp.json();
        const instructions = data.data.bookmark_timeline_v2.timeline.instructions || [];
        let foundBottom = "";
        for (const inst of instructions) {
          for (const entry of (inst.entries || [])) {
            const c = entry.content || {};
            if (c.cursorType === "Bottom") {
              foundBottom = c.value || "";
              continue;
            }
            const res = c.itemContent?.tweet_results?.result;
            const tweet = res?.__typename === "TweetWithVisibilityResults" ? res.tweet : res;
            if (!tweet || !tweet.rest_id) continue;
            const u = tweet.core?.user_results?.result;
            const handle = u?.core?.screen_name || u?.legacy?.screen_name || "unknown";
            const name = u?.core?.name || u?.legacy?.name || handle;
            const text = tweet.note_tweet?.note_tweet_results?.result?.text || tweet.legacy?.full_text || "";
            const art = document.createElement("article");
            art.setAttribute("data-testid", "tweet");
            art.innerHTML = `
              <div data-testid="User-Name">${name}<br>@${handle}</div>
              <a href="/${handle}/status/${tweet.rest_id}"><time datetime="2026-03-18T14:30:00Z">Mar 18</time></a>
              <div data-testid="tweetText"></div>
            `;
            art.querySelector('[data-testid="tweetText"]').textContent = text;
            feed.appendChild(art);
          }
        }
        if (foundBottom) {
          nextCursor = foundBottom;
        } else {
          done = true;
        }
      } finally {
        loading = false;
        spinner.style.display = "none";
      }
    }

    window.addEventListener("scroll", () => {
      if (window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 400) {
        loadNextPage();
      }
    });

    loadNextPage();
  </script>
</body>
</html>
"""


def test_e2e_collect_125_bookmarks_pagination_dedup_unicode_and_export(tmp_path: Path):
    source_items = _build_125_source_dataset()
    with _MockXBookmarksServer(source_items, page_size=20) as srv:
        cfg = XportConfig(
            data_dir=tmp_path / "data",
            exports_dir=tmp_path / "exports",
            bookmarks_url=srv.bookmarks_url,
            headless=True,
            scroll_delay_seconds=0.25,
            scroll_step_px=1800,
            max_idle_scrolls=3,
            loading_wait_seconds=4.0,
        )
        store = BookmarkStore(cfg.state_file)
        collector = BookmarkCollector(cfg, store)
        try:
            collector.start_collection(resume=False)
            snap = collector.wait_for_collection(timeout=45.0)
        finally:
            collector.shutdown()

    assert snap["metadata"]["status"] == CollectionStatus.COMPLETED.value
    assert snap["metadata"]["is_complete"] is True
    assert snap["metadata"]["authenticated_handle"] == "xport_tester"
    assert snap["unique_count"] == 125
    assert snap["failed_count"] == 2  # Two injected deleted/tombstone posts logged honestly
    assert snap["metadata"]["duplicates_skipped"] >= 6  # Injected cross-page duplicates skipped

    collected = store.get_bookmarks()
    assert len(collected) == 125
    # Verify exact original bookmark order 1..125 and exact post_id match
    assert [b.post_id for b in collected] == [item["post_id"] for item in source_items]
    assert [b.bookmark_order for b in collected] == list(range(1, 126))

    # Verify Unicode, emojis, long posts, URL expansion, and media URLs
    assert collected[0].is_long_post is True
    assert "https://example.org/post/1" in collected[0].text
    assert "日本語ブックマーク #2" in collected[1].text
    assert "ملاحظة عربية #3" in collected[2].text
    assert collected[3].media_urls == ["https://pbs.twimg.com/media/sample_4.jpg"]
    assert "Nguyễn Minh #5 🚀" == collected[4].author
    assert collected[8].media_urls == ["https://video.twimg.com/hd_9.mp4"]

    # Export all 3 formats and compare against source records
    exported = export_bookmarks(
        collected,
        store.get_failed_entries(),
        store.get_metadata(),
        cfg.exports_dir,
        fmt="all",
    )
    by_fmt = {r.format: r for r in exported}

    with open(by_fmt["csv"].path, "r", encoding="utf-8-sig", newline="") as fh:
        csv_rows = list(csv.DictReader(fh))
    assert len(csv_rows) == 125
    assert [r["post_id"] for r in csv_rows] == [item["post_id"] for item in source_items]

    wb = load_workbook(by_fmt["xlsx"].path)
    ws = wb["Bookmarks"]
    assert ws.max_row == 126  # header + 125 bookmarks
    assert ws.cell(row=2, column=2).value == source_items[0]["post_id"]
    assert ws.cell(row=2, column=2).data_type == "s"

    json_data = json.loads(Path(by_fmt["json"].path).read_text(encoding="utf-8"))
    assert json_data["metadata"]["is_complete"] is True
    assert len(json_data["bookmarks"]) == 125
    assert len(json_data["failed_entries"]) == 2


def test_e2e_interrupted_collection_and_resume_recovery(tmp_path: Path):
    source_items = _build_125_source_dataset()
    with _MockXBookmarksServer(source_items, page_size=20, inject_tombstones=False) as srv:
        # Phase 1: Interrupt after reaching ~40 bookmarks (simulated crash / user stop)
        cfg1 = XportConfig(
            data_dir=tmp_path / "data",
            exports_dir=tmp_path / "exports",
            bookmarks_url=srv.bookmarks_url,
            headless=True,
            scroll_delay_seconds=0.25,
            scroll_step_px=1800,
            max_idle_scrolls=3,
            max_bookmarks=40,  # Forces early partial stop
        )
        store1 = BookmarkStore(cfg1.state_file)
        collector1 = BookmarkCollector(cfg1, store1)
        try:
            collector1.start_collection(resume=False)
            snap1 = collector1.wait_for_collection(timeout=30.0)
        finally:
            collector1.shutdown()

        assert snap1["metadata"]["is_complete"] is False
        assert snap1["metadata"]["status"] == CollectionStatus.PAUSED.value
        assert 40 <= snap1["unique_count"] < 125

        # Partial export must be honestly labeled _PARTIAL
        partial_files = export_bookmarks(
            store1.get_bookmarks(),
            store1.get_failed_entries(),
            store1.get_metadata(),
            cfg1.exports_dir,
            fmt="json",
        )
        assert "_PARTIAL" in partial_files[0].filename

        # Phase 2: Fresh app restart loading from disk checkpoint, then Resume to completion!
        cfg2 = XportConfig(
            data_dir=tmp_path / "data",
            exports_dir=tmp_path / "exports",
            bookmarks_url=srv.bookmarks_url,
            headless=True,
            scroll_delay_seconds=0.25,
            scroll_step_px=1800,
            max_idle_scrolls=3,
            max_bookmarks=None,
        )
        store2 = BookmarkStore(cfg2.state_file)
        assert store2.unique_count == snap1["unique_count"]
        assert store2.get_snapshot()["can_resume"] is True

        collector2 = BookmarkCollector(cfg2, store2)
        try:
            collector2.start_collection(resume=True)
            snap2 = collector2.wait_for_collection(timeout=45.0)
        finally:
            collector2.shutdown()

    assert snap2["metadata"]["status"] == CollectionStatus.COMPLETED.value
    assert snap2["metadata"]["is_complete"] is True
    assert snap2["unique_count"] == 125
    assert [b.post_id for b in store2.get_bookmarks()] == [item["post_id"] for item in source_items]


def test_e2e_rate_limit_429_respects_cooldown_and_recovers(tmp_path: Path):
    source_items = _build_125_source_dataset()[:45]
    with _MockXBookmarksServer(
        source_items, page_size=20, inject_tombstones=False, rate_limit_on_page=1
    ) as srv:
        cfg = XportConfig(
            data_dir=tmp_path / "data",
            exports_dir=tmp_path / "exports",
            bookmarks_url=srv.bookmarks_url,
            headless=True,
            scroll_delay_seconds=0.25,
            scroll_step_px=1800,
            max_idle_scrolls=3,
            max_auto_rate_limit_wait_seconds=5,
            max_rate_limit_retries=2,
        )
        store = BookmarkStore(cfg.state_file)
        collector = BookmarkCollector(cfg, store)
        try:
            collector.start_collection(resume=False)
            snap = collector.wait_for_collection(timeout=30.0)
        finally:
            collector.shutdown()

    assert srv.rate_limit_triggered is True
    assert snap["metadata"]["status"] == CollectionStatus.COMPLETED.value
    assert snap["unique_count"] == 45


def test_e2e_challenge_pauses_without_bypass(tmp_path: Path):
    with _MockXBookmarksServer([], mode="challenge") as srv:
        cfg = XportConfig(
            data_dir=tmp_path / "data",
            exports_dir=tmp_path / "exports",
            bookmarks_url=srv.bookmarks_url,
            headless=True,
            scroll_delay_seconds=0.2,
        )
        store = BookmarkStore(cfg.state_file)
        collector = BookmarkCollector(cfg, store)
        try:
            collector.start_collection(resume=False)
            snap = collector.wait_for_collection(timeout=20.0)
        finally:
            collector.shutdown()

    assert snap["metadata"]["status"] == CollectionStatus.PAUSED_CHALLENGE.value
    assert snap["metadata"]["is_complete"] is False


def test_e2e_expired_session_login_redirect_halts_honestly(tmp_path: Path):
    with _MockXBookmarksServer([], mode="login_redirect") as srv:
        cfg = XportConfig(
            data_dir=tmp_path / "data",
            exports_dir=tmp_path / "exports",
            bookmarks_url=srv.bookmarks_url,
            headless=True,
            scroll_delay_seconds=0.2,
        )
        store = BookmarkStore(cfg.state_file)
        collector = BookmarkCollector(cfg, store)
        try:
            collector.start_collection(resume=False)
            snap = collector.wait_for_collection(timeout=20.0)
        finally:
            collector.shutdown()

    assert snap["metadata"]["status"] == CollectionStatus.SESSION_EXPIRED.value
    assert snap["metadata"]["is_complete"] is False
