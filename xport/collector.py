"""Resilient Playwright collector for X Bookmarks with GraphQL interception and DOM fallback."""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
import threading
import time
from concurrent.futures import Future
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import (
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Playwright,
    Response,
    async_playwright,
)

from xport.config import XportConfig
from xport.models import CollectionStatus, FailedEntry, utc_now_iso
from xport.parser import (
    parse_bookmarks_graphql_response,
    parse_dom_tweet_record,
)
from xport.store import BookmarkStore

logger = logging.getLogger("xport.collector")

# JS snippet to inspect current page auth / challenge / loading / scroll state safely
_PAGE_STATE_JS = r"""
() => {
  const url = window.location.href || "";
  const pathname = window.location.pathname || "";
  const bodyText = (document.body ? document.body.innerText : "").toLowerCase();

  // Check for CAPTCHA / anti-bot / account verification challenge (NEVER bypass)
  const challengeIframe = document.querySelector(
    'iframe[src*="arkoselabs"], iframe[src*="funcaptcha"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], iframe[src*="recaptcha"], iframe[src*="challenges.cloudflare"]'
  );
  const challengePhrases = [
    "verify you are human",
    "confirm your identity",
    "unusual login activity",
    "your account is locked",
    "suspicious login prevented",
    "complete a quick challenge",
    "authenticate your account"
  ];
  const hasChallengePhrase = challengePhrases.some(p => bodyText.includes(p));
  const isChallengeUrl = /\/account\/access|\/i\/flow\/consent_flow|captcha|challenge/i.test(pathname);
  if (challengeIframe || hasChallengePhrase || isChallengeUrl) {
    return { state: "challenge", handle: "", scrollHeight: 0, scrollTop: 0, clientHeight: 0, hasSpinner: false, articleCount: 0, emptyBookmarks: false };
  }

  // Check for login wall / expired session (including X's 2026 /i/jf/onboarding/web?mode=login flow)
  const search = window.location.search || "";
  const isLoginUrl = (
    /^\/(i\/flow\/login|login|i\/flow\/signup|account\/login|i\/jf\/onboarding)/i.test(pathname) ||
    /[?&](mode=login|redirect_after_login=)/i.test(search)
  );
  const hasLoginInput = !!document.querySelector('input[autocomplete="username"], input[name="text"][autocapitalize="sentences"], input[placeholder*="Email or username" i]');
  const hasLoginCopy = bodyText.includes("email or username") && bodyText.includes("continue with google");
  const accountSwitcher = document.querySelector('[data-testid="SideNav_AccountSwitcher_Button"]');
  const articles = document.querySelectorAll('article[data-testid="tweet"]');
  const primaryCol = document.querySelector('[data-testid="primaryColumn"]');

  if (isLoginUrl || ((hasLoginInput || hasLoginCopy) && !accountSwitcher && articles.length === 0)) {
    return { state: "login_required", handle: "", scrollHeight: 0, scrollTop: 0, clientHeight: 0, hasSpinner: false, articleCount: 0, emptyBookmarks: false };
  }

  // Check for explicit rate-limit UI banner
  if (bodyText.includes("rate limit exceeded")) {
    return { state: "rate_limited", handle: "", scrollHeight: document.documentElement.scrollHeight, scrollTop: window.scrollY, clientHeight: window.innerHeight, hasSpinner: false, articleCount: articles.length, emptyBookmarks: false };
  }

  // Detect authenticated handle if present in sidebar
  let handle = "";
  if (accountSwitcher) {
    const match = (accountSwitcher.innerText || "").match(/@([A-Za-z0-9_]+)/);
    if (match) handle = match[1];
  }

  // Detect empty bookmarks state
  const emptyBookmarks = (
    articles.length === 0 &&
    (bodyText.includes("save posts for later") || bodyText.includes("don't let the good ones fly away") || bodyText.includes("no bookmarks yet"))
  );

  // Detect loading spinner inside main column
  const spinner = document.querySelector('[data-testid="primaryColumn"] [role="progressbar"], [role="progressbar"]');
  const hasSpinner = !!spinner && spinner.offsetParent !== null;

  // Detect transient "Something went wrong" error banner
  const hasErrorBanner = bodyText.includes("something went wrong") && bodyText.includes("try reloading");

  const isBookmarksPath = pathname.toLowerCase().includes("bookmarks");
  const isAuthenticated = Boolean(accountSwitcher || articles.length > 0 || emptyBookmarks || (isBookmarksPath && primaryCol && !hasLoginInput));

  return {
    state: isAuthenticated ? (hasErrorBanner ? "transient_error" : "authenticated") : "loading",
    handle,
    url,
    scrollHeight: document.documentElement.scrollHeight || document.body.scrollHeight || 0,
    scrollTop: window.scrollY || document.documentElement.scrollTop || 0,
    clientHeight: window.innerHeight || document.documentElement.clientHeight || 0,
    hasSpinner,
    articleCount: articles.length,
    emptyBookmarks
  };
}
"""

# JS snippet to extract DOM tweets cleanly (with Unicode emoji restoration from <img alt="...">)
_EXTRACT_DOM_TWEETS_JS = r"""
() => {
  const articles = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
  const results = [];

  function extractTextWithEmojis(node) {
    if (!node) return "";
    let out = "";
    for (const child of node.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) {
        out += child.textContent || "";
      } else if (child.nodeType === Node.ELEMENT_NODE) {
        const tag = child.tagName.toLowerCase();
        if (tag === "br") {
          out += "\n";
        } else if (tag === "img") {
          out += child.getAttribute("alt") || "";
        } else {
          out += extractTextWithEmojis(child);
        }
      }
    }
    return out;
  }

  for (const article of articles) {
    // Prefer the status link containing the <time> element (avoids picking quoted tweet links)
    let timeEl = null;
    const allTimes = Array.from(article.querySelectorAll("time"));
    for (const t of allTimes) {
      if (!t.closest('[role="link"][tabindex="0"]')) {
        timeEl = t;
        break;
      }
    }
    if (!timeEl && allTimes.length > 0) timeEl = allTimes[0];

    let statusLink = timeEl ? timeEl.closest('a[href*="/status/"]') : null;
    if (!statusLink) {
      statusLink = article.querySelector('a[href*="/status/"]');
    }
    if (!statusLink) continue;

    const href = statusLink.getAttribute("href") || "";
    const match = href.match(/\/([^/]+)\/status\/(\d+)/);
    if (!match) continue;

    const username = match[1] === "i" ? "" : match[1];
    const postId = match[2];

    // Author display name
    let author = username;
    const userNameEl = article.querySelector('[data-testid="User-Name"]');
    if (userNameEl) {
      const firstLine = (userNameEl.innerText || "").split("\n").map(s => s.trim()).filter(Boolean)[0];
      if (firstLine && !firstLine.startsWith("@")) {
        author = firstLine;
      }
    }

    // Tweet text (first tweetText belonging to this article, not a nested quote card)
    let text = "";
    const textEl = article.querySelector('[data-testid="tweetText"]');
    if (textEl) {
      text = extractTextWithEmojis(textEl).trim();
    }

    const publishedAt = timeEl ? (timeEl.getAttribute("datetime") || "") : "";

    // Media URLs
    const mediaUrls = [];
    const mediaTypes = [];
    const imgs = Array.from(article.querySelectorAll('[data-testid="tweetPhoto"] img[src]'));
    for (const img of imgs) {
      const src = img.getAttribute("src") || "";
      if (src && !src.includes("profile_images") && !src.includes("emoji")) {
        if (!mediaUrls.includes(src)) {
          mediaUrls.push(src);
          mediaTypes.push("photo");
        }
      }
    }
    const videos = Array.from(article.querySelectorAll("video"));
    for (const vid of videos) {
      const src = vid.getAttribute("src") || vid.getAttribute("poster") || "";
      if (src && !src.startsWith("blob:") && !mediaUrls.includes(src)) {
        mediaUrls.push(src);
        mediaTypes.push("video");
      }
    }

    results.push({
      post_id: postId,
      url: href.startsWith("http") ? href : ("https://x.com" + href),
      author,
      username,
      text,
      published_at: publishedAt,
      media_urls: mediaUrls,
      media_types: mediaTypes
    });
  }
  return results;
}
"""


class BookmarkCollector:
    """Manages a persistent local Chromium session and collects X bookmarks safely."""

    def __init__(self, config: XportConfig, store: BookmarkStore) -> None:
        self.config = config
        self.store = store

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._op_lock = threading.Lock()

        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

        self._collect_task: asyncio.Task[None] | None = None
        self._auth_watch_task: asyncio.Task[None] | None = None
        self._stop_requested = False

        # Per-run response interception signals
        self._graphql_pages_in_run = 0
        self._last_graphql_time = 0.0
        self._last_bottom_cursor = ""
        self._repeated_cursor_count = 0
        self._graphql_empty_page = False
        self._graphql_no_bottom_cursor = False
        self._rate_limit_hit = False
        self._rate_limit_wait_seconds = 0
        self._auth_expired_hit = False
        self._is_resume_top_sweep = False
        self._response_handler_attached = False
        self._seen_existing_during_resume = False
        self._pending_response_tasks: set[asyncio.Task[None]] = set()

        self._start_worker_thread()

    def _start_worker_thread(self) -> None:
        def _runner() -> None:
            if sys.platform.startswith("win"):
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._ready_event.set()
            try:
                loop.run_forever()
            finally:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()

        self._thread = threading.Thread(target=_runner, name="xport-playwright-loop", daemon=True)
        self._thread.start()
        self._ready_event.wait(timeout=10)

    def _submit(self, coro: Any) -> Future[Any]:
        if self._loop is None or self._loop.is_closed():
            raise RuntimeError("Playwright background loop is not running.")
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    @property
    def is_collecting(self) -> bool:
        return self._collect_task is not None and not self._collect_task.done()

    # ------------------------------------------------------------------
    # Public synchronous control API (safe from FastAPI / CLI / tests)
    # ------------------------------------------------------------------

    def open_sign_in(self) -> dict[str, Any]:
        """Launch visible persistent Chromium browser and navigate to X bookmarks for user login."""
        with self._op_lock:
            if self.is_collecting:
                return self.store.get_snapshot()
            fut = self._submit(self._open_sign_in_async())
            return fut.result(timeout=45)

    def check_auth_state(self) -> dict[str, Any]:
        """Inspect whether the open browser page is signed in to X."""
        fut = self._submit(self._check_auth_state_async())
        return fut.result(timeout=15)

    def start_collection(self, *, resume: bool = True) -> dict[str, Any]:
        """Start or resume bookmark collection asynchronously in the Playwright worker."""
        with self._op_lock:
            if self.is_collecting:
                return self.store.get_snapshot()
            self._stop_requested = False
            fut = self._submit(self._launch_collection_task(resume=resume))
            return fut.result(timeout=20)

    def pause_collection(self) -> dict[str, Any]:
        """Request graceful pause/stop; all collected bookmarks remain safely checkpointed."""
        self._stop_requested = True
        if self.is_collecting:
            self.store.update_metadata(
                status=CollectionStatus.PAUSED.value,
                is_complete=False,
                stop_reason="Paused by user. Partial progress has been saved locally.",
                status_message="Pausing collection and saving checkpoint...",
            )
        return self.store.get_snapshot()

    def wait_for_collection(self, timeout: float = 120.0) -> dict[str, Any]:
        """Block until the active collection task finishes (useful for CLI and automated tests)."""
        deadline = time.monotonic() + timeout
        while self.is_collecting and time.monotonic() < deadline:
            time.sleep(0.1)
        return self.store.get_snapshot()

    def close_browser(self) -> None:
        """Close the Playwright browser context cleanly without deleting the saved profile."""
        self._stop_requested = True
        try:
            self._submit(self._close_browser_async()).result(timeout=15)
        except Exception:
            pass

    def reset_session(self, *, clear_browser_profile: bool = False) -> dict[str, Any]:
        """Clear saved bookmarks & checkpoint state; optionally clear local browser profile too."""
        self._stop_requested = True
        if self.is_collecting:
            self.wait_for_collection(timeout=10.0)
        if clear_browser_profile:
            self.close_browser()
            profile_dir = self.config.browser_profile_dir
            if profile_dir.exists():
                shutil.rmtree(profile_dir, ignore_errors=True)
            profile_dir.mkdir(parents=True, exist_ok=True)
            self.store.clear_collection(keep_auth=False)
        else:
            self.store.clear_collection(keep_auth=self.store.get_metadata().authenticated)
        return self.store.get_snapshot()

    def shutdown(self) -> None:
        """Gracefully close Playwright and stop the worker thread."""
        self._stop_requested = True
        if self._loop and not self._loop.is_closed():
            try:
                self._submit(self._shutdown_async()).result(timeout=15)
            except Exception:
                pass
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)

    # ------------------------------------------------------------------
    # Internal async Playwright lifecycle
    # ------------------------------------------------------------------

    async def _ensure_browser_page(self) -> Page:
        if self._page is not None and not self._page.is_closed():
            return self._page

        await self._close_browser_async()
        self._playwright = await async_playwright().start()
        self._context = await self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(self.config.browser_profile_dir),
            headless=self.config.headless,
            viewport={"width": 1280, "height": 900},
            locale="en-US",
        )
        self._context.set_default_timeout(self.config.request_timeout_ms)
        self._page = (
            self._context.pages[0] if self._context.pages else await self._context.new_page()
        )
        self._response_handler_attached = False
        self._attach_response_listener(self._page)
        return self._page

    async def _close_browser_async(self) -> None:
        if self._auth_watch_task and not self._auth_watch_task.done():
            self._auth_watch_task.cancel()
        self._auth_watch_task = None
        self._response_handler_attached = False
        self._page = None
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    async def _shutdown_async(self) -> None:
        if self._collect_task and not self._collect_task.done():
            self._collect_task.cancel()
            try:
                await self._collect_task
            except BaseException:
                pass
        await self._close_browser_async()

    def _attach_response_listener(self, page: Page) -> None:
        if self._response_handler_attached:
            return

        async def _handle_response(response: Response) -> None:
            try:
                url = response.url
                url_lower = url.lower()
                is_graphql = "/i/api/graphql/" in url_lower or "/graphql/" in url_lower
                is_bookmark_endpoint = (
                    (is_graphql and "bookmark" in url_lower)
                    or "/api/bookmarks" in url_lower
                )
                if not is_bookmark_endpoint:
                    return

                status = response.status
                if status == 429:
                    self._rate_limit_hit = True
                    retry_after = response.headers.get("retry-after")
                    reset_epoch = response.headers.get("x-rate-limit-reset")
                    wait_sec = 0
                    if retry_after and retry_after.isdigit():
                        wait_sec = int(retry_after)
                    elif reset_epoch and reset_epoch.isdigit():
                        wait_sec = max(1, int(reset_epoch) - int(time.time()))
                    self._rate_limit_wait_seconds = wait_sec
                    logger.warning("X returned HTTP 429 rate limit (wait=%ss)", wait_sec)
                    return

                if status in (401, 403):
                    self._auth_expired_hit = True
                    logger.warning("X returned HTTP %s (session expired or unauthorized)", status)
                    return

                if status != 200:
                    return

                content_type = (response.headers.get("content-type") or "").lower()
                if "json" not in content_type:
                    return

                payload = await response.json()
                parsed = parse_bookmarks_graphql_response(payload)
                if not parsed.is_bookmarks_payload:
                    return

                self._graphql_pages_in_run += 1
                self._last_graphql_time = time.monotonic()

                if parsed.bookmarks:
                    prepend = self._is_resume_top_sweep and not self._seen_existing_during_resume
                    added, dups = self.store.add_bookmarks(
                        parsed.bookmarks,
                        prepend_before_existing=prepend,
                    )
                    if dups > 0:
                        self._seen_existing_during_resume = True
                    logger.info(
                        "Captured GraphQL page %d: +%d new, %d duplicates, %d failed",
                        self._graphql_pages_in_run,
                        added,
                        dups,
                        len(parsed.failed_entries),
                    )
                if parsed.failed_entries:
                    self.store.add_failed_entries(parsed.failed_entries)

                if parsed.bottom_cursor:
                    if parsed.bottom_cursor == self._last_bottom_cursor:
                        self._repeated_cursor_count += 1
                    else:
                        self._repeated_cursor_count = 0
                        self._last_bottom_cursor = parsed.bottom_cursor
                else:
                    self._graphql_no_bottom_cursor = True

                if len(parsed.bookmarks) == 0 and len(parsed.failed_entries) == 0:
                    self._graphql_empty_page = True

                self.store.increment_pages_loaded(1, cursor=parsed.bottom_cursor)
            except Exception as exc:
                logger.debug("Ignoring non-parseable response: %s", exc)

        def _on_response(resp: Response) -> None:
            task = asyncio.create_task(_handle_response(resp))
            self._pending_response_tasks.add(task)
            task.add_done_callback(self._pending_response_tasks.discard)

        page.on("response", _on_response)
        self._response_handler_attached = True

    async def _flush_pending_responses(self) -> None:
        if self._pending_response_tasks:
            await asyncio.gather(*list(self._pending_response_tasks), return_exceptions=True)

    async def _inspect_page_state(self, page: Page) -> dict[str, Any]:
        try:
            return await page.evaluate(_PAGE_STATE_JS)
        except Exception:
            return {
                "state": "error",
                "handle": "",
                "scrollHeight": 0,
                "scrollTop": 0,
                "clientHeight": 0,
                "hasSpinner": False,
                "articleCount": 0,
                "emptyBookmarks": False,
            }

    async def _extract_dom_fallback(self, page: Page) -> tuple[int, int]:
        try:
            raw_items = await page.evaluate(_EXTRACT_DOM_TWEETS_JS)
        except Exception:
            return (0, 0)

        bookmarks = []
        for raw in raw_items or []:
            bm = parse_dom_tweet_record(raw)
            if bm is not None:
                bookmarks.append(bm)
        if not bookmarks:
            return (0, 0)

        # Only add items not already captured by GraphQL to avoid noisy duplicate counts
        unseen = [bm for bm in bookmarks if not self.store.has_bookmark(bm.post_id)]
        if not unseen:
            return (0, 0)
        prepend = self._is_resume_top_sweep and not self._seen_existing_during_resume
        return self.store.add_bookmarks(unseen, prepend_before_existing=prepend)

    async def _open_sign_in_async(self) -> dict[str, Any]:
        self.store.update_metadata(
            status=CollectionStatus.SIGNING_IN.value,
            status_message="Opening browser window to X.com. Sign in directly in that window.",
            last_error="",
        )
        try:
            page = await self._ensure_browser_page()
            await page.bring_to_front()
            await page.goto(
                self.config.bookmarks_url,
                wait_until="domcontentloaded",
                timeout=self.config.request_timeout_ms,
            )
            await asyncio.sleep(1.5)
            await self._update_auth_from_page(page)
            if self._auth_watch_task is None or self._auth_watch_task.done():
                self._auth_watch_task = asyncio.create_task(self._watch_auth_loop())
        except Exception as exc:
            self.store.update_metadata(
                status=CollectionStatus.ERROR.value,
                is_complete=False,
                last_error=str(exc),
                stop_reason=f"Could not open X sign-in browser: {exc}",
                status_message=f"Browser launch failed: {exc}",
            )
        return self.store.get_snapshot()

    async def _update_auth_from_page(self, page: Page) -> dict[str, Any]:
        info = await self._inspect_page_state(page)
        state = info.get("state", "loading")
        handle = info.get("handle", "")

        if state == "authenticated":
            msg = (
                f"Signed in as @{handle}. Ready to collect bookmarks."
                if handle
                else "Signed in to X. Ready to collect bookmarks."
            )
            self.store.update_metadata(
                status=CollectionStatus.READY.value,
                authenticated=True,
                authenticated_handle=handle or self.store.get_metadata().authenticated_handle,
                status_message=msg,
                last_error="",
            )
        elif state == "challenge":
            self.store.update_metadata(
                status=CollectionStatus.PAUSED_CHALLENGE.value,
                authenticated=False,
                status_message=(
                    "X requested human verification / CAPTCHA. Complete it directly "
                    "in the X browser window; Xport will never bypass verification checks."
                ),
            )
        elif state == "login_required":
            self.store.update_metadata(
                status=CollectionStatus.SIGNING_IN.value,
                authenticated=False,
                status_message=(
                    "Waiting for you to sign in to X in the opened browser window..."
                ),
            )
        return info

    async def _watch_auth_loop(self) -> None:
        """Background watcher that updates UI automatically once user finishes signing in."""
        while self._page is not None and not self._page.is_closed():
            if self.is_collecting:
                return
            try:
                info = await self._update_auth_from_page(self._page)
                if info.get("state") == "authenticated":
                    return
            except Exception:
                return
            await asyncio.sleep(1.5)

    async def _check_auth_state_async(self) -> dict[str, Any]:
        if self._page is not None and not self._page.is_closed():
            await self._update_auth_from_page(self._page)
        return self.store.get_snapshot()

    async def _launch_collection_task(self, *, resume: bool) -> dict[str, Any]:
        if not resume:
            self.store.clear_collection(keep_auth=self.store.get_metadata().authenticated)

        self.store.update_metadata(
            status=CollectionStatus.COLLECTING.value,
            is_complete=False,
            stop_reason="",
            last_error="",
            started_at=self.store.get_metadata().started_at or utc_now_iso(),
            status_message=(
                "Resuming bookmark collection..."
                if resume and self.store.unique_count > 0
                else "Starting bookmark collection from X.com..."
            ),
        )
        self._collect_task = asyncio.create_task(self._collect_loop(resume=resume))
        return self.store.get_snapshot()

    def _reset_run_signals(self, *, resume_from_top: bool) -> None:
        self._graphql_pages_in_run = 0
        self._last_graphql_time = 0.0
        self._last_bottom_cursor = ""
        self._repeated_cursor_count = 0
        self._graphql_empty_page = False
        self._graphql_no_bottom_cursor = False
        self._rate_limit_hit = False
        self._rate_limit_wait_seconds = 0
        self._auth_expired_hit = False
        self._is_resume_top_sweep = resume_from_top
        self._seen_existing_during_resume = False

    async def _collect_loop(self, *, resume: bool) -> None:
        had_existing = self.store.unique_count > 0
        try:
            page = await self._ensure_browser_page()
            self._attach_response_listener(page)

            # Decide whether we can continue from the live page position or navigate fresh
            current_url = page.url or ""
            current_path = urlparse(current_url).path.lower()
            on_bookmarks_already = (
                "bookmarks" in current_path
                and current_url.startswith(("http://", "https://"))
            )
            info_before = await self._inspect_page_state(page) if on_bookmarks_already else {}
            stay_in_place = (
                resume
                and had_existing
                and on_bookmarks_already
                and info_before.get("state") == "authenticated"
                and info_before.get("scrollTop", 0) > 0
            )

            self._reset_run_signals(resume_from_top=(resume and had_existing and not stay_in_place))

            if not stay_in_place:
                self.store.update_metadata(
                    status_message="Loading your X Bookmarks page...",
                    persist=False,
                )
                await page.goto(
                    self.config.bookmarks_url,
                    wait_until="domcontentloaded",
                    timeout=self.config.request_timeout_ms,
                )
                # Allow initial GraphQL payload and DOM hydration to settle
                await self._wait_for_initial_load(page)
                await self._flush_pending_responses()

            # Verify auth / challenge before scrolling
            state_info = await self._inspect_page_state(page)
            if not await self._handle_guard_states(state_info):
                return

            if state_info.get("handle"):
                self.store.update_metadata(
                    authenticated=True,
                    authenticated_handle=state_info["handle"],
                )
            else:
                self.store.update_metadata(authenticated=True)

            # Capture any already-rendered DOM items as fallback
            await self._extract_dom_fallback(page)

            # Handle legitimately empty bookmarks account
            if state_info.get("emptyBookmarks") and self.store.unique_count == 0:
                self.store.update_metadata(
                    status=CollectionStatus.COMPLETED.value,
                    is_complete=True,
                    reached_end_of_feed=True,
                    completed_at=utc_now_iso(),
                    stop_reason="Verified empty bookmarks list on X.",
                    status_message="Collection complete: 0 bookmarks found in this X account.",
                )
                return

            idle_scrolls = 0
            rate_limit_retries = 0
            prev_scroll_height = state_info.get("scrollHeight", 0)
            prev_scroll_top = state_info.get("scrollTop", 0)
            was_at_bottom = False
            needs_scroll_nudge = False

            # Position pointer over the primary timeline column so wheel events scroll it reliably
            try:
                await page.mouse.move(640, 450)
            except Exception:
                pass

            while True:
                if self._stop_requested:
                    self.store.update_metadata(
                        status=CollectionStatus.PAUSED.value,
                        is_complete=False,
                        stop_reason="Stopped by user before reaching the end of bookmarks.",
                        status_message=(
                            f"Paused at {self.store.unique_count} unique bookmarks. "
                            "You can resume anytime or export partial results."
                        ),
                    )
                    return

                if self.config.max_bookmarks and self.store.unique_count >= self.config.max_bookmarks:
                    self.store.update_metadata(
                        status=CollectionStatus.PAUSED.value,
                        is_complete=False,
                        stop_reason=(
                            f"Stopped at configured safety limit ({self.config.max_bookmarks} bookmarks). "
                            "Export is partial."
                        ),
                        status_message=(
                            f"Reached configured cap of {self.config.max_bookmarks} bookmarks (partial)."
                        ),
                    )
                    return

                # Check network-level auth expiry
                if self._auth_expired_hit:
                    self.store.update_metadata(
                        status=CollectionStatus.SESSION_EXPIRED.value,
                        authenticated=False,
                        is_complete=False,
                        stop_reason=(
                            "X session expired (HTTP 401/403). Sign in again and click Resume."
                        ),
                        status_message=(
                            f"Session expired after collecting {self.store.unique_count} bookmarks. "
                            "Sign in to X again, then click Resume."
                        ),
                    )
                    return

                # Check network-level HTTP 429 rate limit
                if self._rate_limit_hit:
                    rate_limit_retries += 1
                    wait_sec = self._rate_limit_wait_seconds or 15
                    if (
                        rate_limit_retries <= self.config.max_rate_limit_retries
                        and wait_sec <= self.config.max_auto_rate_limit_wait_seconds
                    ):
                        self._rate_limit_hit = False
                        self.store.update_metadata(
                            status_message=(
                                f"X rate limit reached (HTTP 429). Waiting {wait_sec}s before retry "
                                f"({rate_limit_retries}/{self.config.max_rate_limit_retries})..."
                            ),
                        )
                        if not await self._interruptible_sleep(wait_sec):
                            continue
                        needs_scroll_nudge = True
                        idle_scrolls = 0
                    else:
                        self.store.update_metadata(
                            status=CollectionStatus.PAUSED_RATE_LIMIT.value,
                            is_complete=False,
                            stop_reason=(
                                f"X rate limit reached (HTTP 429; suggested cooldown ~{wait_sec}s). "
                                "Partial progress saved. Wait a few minutes and click Resume."
                            ),
                            status_message=(
                                f"Paused due to X rate limit after {self.store.unique_count} bookmarks. "
                                "Wait a few minutes, then click Resume."
                            ),
                        )
                        return

                # Check DOM-level auth / challenge / rate-limit state
                state_info = await self._inspect_page_state(page)
                if not await self._handle_guard_states(state_info):
                    return

                count_before = self.store.unique_count
                pages_before = self._graphql_pages_in_run
                failed_before = self.store.failed_count

                # Update live human-friendly status message
                if self._is_resume_top_sweep and count_before == self.store.unique_count and self._seen_existing_during_resume:
                    self.store.update_metadata(
                        status_message=(
                            f"Resuming — scrolling past previously saved bookmarks "
                            f"({self.store.unique_count} saved so far)..."
                        ),
                        persist=False,
                    )
                else:
                    self.store.update_metadata(
                        status_message=(
                            f"Collecting bookmarks... {self.store.unique_count} unique collected "
                            f"({self.store.get_metadata().pages_loaded} pages loaded)."
                        ),
                        persist=False,
                    )

                # Polite scroll down using real browser wheel input (triggers native scroll & IntersectionObserver)
                if needs_scroll_nudge or (was_at_bottom and idle_scrolls > 0):
                    await page.mouse.wheel(0, -320)
                    await asyncio.sleep(0.15)
                    needs_scroll_nudge = False

                await page.mouse.wheel(0, self.config.scroll_step_px)
                if not await self._interruptible_sleep(self.config.scroll_delay_seconds):
                    continue

                # If a loading spinner is visible, patiently wait for it to finish
                await self._wait_while_spinner_visible(page)
                await self._flush_pending_responses()

                # DOM fallback capture for newly rendered tweets
                await self._extract_dom_fallback(page)

                post_info = await self._inspect_page_state(page)
                new_scroll_height = post_info.get("scrollHeight", 0)
                new_scroll_top = post_info.get("scrollTop", 0)
                at_bottom = (
                    new_scroll_top + post_info.get("clientHeight", 0)
                    >= max(0, new_scroll_height - 24)
                )
                was_at_bottom = at_bottom

                made_progress = (
                    self.store.unique_count > count_before
                    or self._graphql_pages_in_run > pages_before
                    or self.store.failed_count > failed_before
                    or new_scroll_height > prev_scroll_height + 20
                    or new_scroll_top > prev_scroll_top + 20
                )
                prev_scroll_height = max(prev_scroll_height, new_scroll_height)
                prev_scroll_top = new_scroll_top

                if made_progress:
                    idle_scrolls = 0
                else:
                    idle_scrolls += 1

                # Verified end-of-timeline conditions (NEVER declare complete prematurely!)
                timeline_verified = (
                    post_info.get("state") == "authenticated"
                    and (
                        self._graphql_pages_in_run > 0
                        or self.store.unique_count > 0
                        or post_info.get("emptyBookmarks")
                    )
                )
                graphql_signals_end = (
                    self._graphql_pages_in_run > 0
                    and (
                        self._graphql_empty_page
                        or self._repeated_cursor_count >= 2
                        or self._graphql_no_bottom_cursor
                    )
                )
                dom_confirmed_end = (
                    timeline_verified
                    and at_bottom
                    and not post_info.get("hasSpinner")
                    and idle_scrolls >= self.config.max_idle_scrolls
                )
                graphql_confirmed_end = (
                    timeline_verified
                    and graphql_signals_end
                    and at_bottom
                    and not post_info.get("hasSpinner")
                    and idle_scrolls >= 2
                )

                if not timeline_verified and idle_scrolls >= self.config.max_idle_scrolls:
                    self.store.update_metadata(
                        status=CollectionStatus.ERROR.value,
                        is_complete=False,
                        last_error="Unable to verify authenticated X Bookmarks timeline.",
                        stop_reason=(
                            "Bookmarks timeline did not load or session could not be verified. "
                            "Sign in to X and retry."
                        ),
                        status_message=(
                            "Could not load bookmarks from X. Check your connection/login and retry."
                        ),
                    )
                    return

                if graphql_confirmed_end or dom_confirmed_end:
                    # One final flush and fallback sweep before completing
                    await self._flush_pending_responses()
                    await self._extract_dom_fallback(page)
                    self.store.update_metadata(
                        status=CollectionStatus.COMPLETED.value,
                        is_complete=True,
                        reached_end_of_feed=True,
                        completed_at=utc_now_iso(),
                        stop_reason="Reached end of accessible X bookmarks feed.",
                        status_message=(
                            f"Collection complete! Collected {self.store.unique_count} unique bookmarks"
                            + (
                                f" ({self.store.failed_count} unavailable/deleted entries logged)."
                                if self.store.failed_count
                                else "."
                            )
                        ),
                    )
                    return

        except asyncio.CancelledError:
            self.store.update_metadata(
                status=CollectionStatus.PAUSED.value,
                is_complete=False,
                stop_reason="Collection task cancelled before completion.",
                status_message=f"Paused with {self.store.unique_count} saved bookmarks.",
            )
            raise
        except PlaywrightError as exc:
            err_msg = str(exc).splitlines()[0]
            self.store.add_failed_entries(
                [
                    FailedEntry(
                        entry_id=f"system-{int(time.time())}",
                        reason="browser_or_network_error",
                        detail=err_msg,
                    )
                ]
            )
            self.store.update_metadata(
                status=CollectionStatus.ERROR.value,
                is_complete=False,
                last_error=err_msg,
                stop_reason=(
                    f"Interrupted by browser or network error: {err_msg}. "
                    "Saved progress is preserved; click Resume to continue."
                ),
                status_message=(
                    f"Interrupted ({err_msg}). {self.store.unique_count} bookmarks safely saved."
                ),
            )
        except Exception as exc:
            err_msg = str(exc)
            self.store.update_metadata(
                status=CollectionStatus.ERROR.value,
                is_complete=False,
                last_error=err_msg,
                stop_reason=f"Unexpected error: {err_msg}. Saved progress is preserved.",
                status_message=f"Error: {err_msg}. {self.store.unique_count} bookmarks saved.",
            )

    async def _handle_guard_states(self, info: dict[str, Any]) -> bool:
        """Handle login wall, CAPTCHA/challenge, rate limit, or error banners cleanly.

        Returns True if collection may proceed, False if halted/paused.
        """
        state = info.get("state", "loading")
        if state == "challenge":
            self.store.update_metadata(
                status=CollectionStatus.PAUSED_CHALLENGE.value,
                is_complete=False,
                stop_reason=(
                    "X displayed a CAPTCHA or verification challenge. Complete it manually "
                    "in the browser window, then click Resume."
                ),
                status_message=(
                    "Action needed: Complete verification in the X browser window, then click Resume."
                ),
            )
            return False

        if state == "login_required":
            self.store.update_metadata(
                status=CollectionStatus.SESSION_EXPIRED.value,
                authenticated=False,
                is_complete=False,
                stop_reason=(
                    "Not signed in or X session expired. Click 'Sign in to X', complete login, "
                    "then click Resume."
                ),
                status_message=(
                    "Sign-in required: Log in via the X browser window, then click Start / Resume."
                ),
            )
            return False

        if state == "rate_limited":
            self.store.update_metadata(
                status=CollectionStatus.PAUSED_RATE_LIMIT.value,
                is_complete=False,
                stop_reason="X displayed a rate-limit notice. Wait a few minutes, then click Resume.",
                status_message=(
                    f"Paused due to X rate limit after {self.store.unique_count} bookmarks."
                ),
            )
            return False

        if state == "transient_error":
            self.store.update_metadata(
                status=CollectionStatus.ERROR.value,
                is_complete=False,
                stop_reason=(
                    "X displayed 'Something went wrong. Try reloading.' Partial progress saved. "
                    "Click Resume to retry."
                ),
                status_message=(
                    f"X feed error encountered at {self.store.unique_count} bookmarks. Click Resume to retry."
                ),
            )
            return False

        return True

    async def _wait_for_initial_load(self, page: Page) -> None:
        """Wait for initial GraphQL response or tweet DOM rendering after navigating to bookmarks."""
        deadline = time.monotonic() + self.config.loading_wait_seconds
        while time.monotonic() < deadline and not self._stop_requested:
            if self._graphql_pages_in_run > 0 or self._auth_expired_hit or self._rate_limit_hit:
                await asyncio.sleep(0.4)
                return
            info = await self._inspect_page_state(page)
            if info.get("state") in ("login_required", "challenge", "rate_limited"):
                return
            if info.get("articleCount", 0) > 0 or info.get("emptyBookmarks"):
                await asyncio.sleep(0.4)
                return
            await asyncio.sleep(0.35)

    async def _wait_while_spinner_visible(self, page: Page) -> None:
        """Patiently wait while X's loading spinner is active (bounded by loading_wait_seconds)."""
        deadline = time.monotonic() + self.config.loading_wait_seconds
        while time.monotonic() < deadline and not self._stop_requested:
            info = await self._inspect_page_state(page)
            if not info.get("hasSpinner"):
                return
            await asyncio.sleep(0.4)

    async def _interruptible_sleep(self, seconds: float) -> bool:
        """Sleep in short slices so Pause/Stop reacts immediately. Returns False if stopped."""
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            if self._stop_requested:
                return False
            await asyncio.sleep(min(0.2, end - time.monotonic()))
        return True
