# Xport – X Bookmark Exporter

A lightweight, 100% local Python + Playwright application for exporting X.com bookmarks to **CSV**, **XLSX**, and **JSON**—built for reliability, privacy, and zero technical friction.

![Xport Local Workflow](docs/workflow.png)

*(Editable diagram source: [`docs/workflow.drawio`](docs/workflow.drawio) · Vector version: [`docs/workflow.svg`](docs/workflow.svg))*

---

## Investigation: X Data-Access Methods (Why Playwright?)

Before writing code, we evaluated all currently supported X.com bookmark access paths:

| Method | Access & Cost | Hard Limits & Trade-offs | Verdict |
|---|---|---|---|
| **Official X API v2** (`GET /2/users/{id}/bookmarks`) | Pay-per-use prepaid credits (~$0.001/post read); requires creating an X Developer app + OAuth 2.0 PKCE (`bookmark.read`). | Hard-capped at the **800 most recent bookmarks**; requires developer account setup & paid credits. | Not suitable for a zero-subscription, low-friction local utility. |
| **X Official Account Data Archive** | Free download from X account settings. | **Excludes bookmarks completely.** | Cannot export bookmarks. |
| **Playwright Persistent Local Browser + Passive GraphQL Interception + DOM Fallback** | Free, local-only, zero developer credentials or external servers. | User signs into `x.com/i/bookmarks` directly in their own visible Chromium window. Passively captures X's `bookmark_timeline_v2` GraphQL JSON (including full `note_tweet` long posts and media variants) with rendered DOM fallback. Respects X rate limits and pauses for any CAPTCHA/verification. | **Selected architecture.** |

---

## Core Capabilities

- **Direct Browser Login (Zero Credential Sharing):** Launches a visible local Chromium window using a persistent profile in `.xport_data/browser_profile/` (gitignored). Passwords, cookies, and tokens never leave your machine.
- **Dual-Layer Capture (`GraphQL` + `DOM Fallback`):**
  - Primary: Passively intercepts `/i/api/graphql/*/Bookmarks` (`bookmark_timeline_v2`) responses for complete fidelity—including untruncated long-form `note_tweet` posts, `TweetWithVisibilityResults` unwrapping, both newer `user.core` and older `user.legacy` schemas, `t.co` URL expansion, and highest-bitrate video/photo media URLs.
  - Fallback: Extracts rendered `<article data-testid="tweet">` DOM cards (restoring emoji `<img alt="...">` back to Unicode text) if a post was rendered outside an intercepted GraphQL batch.
- **Crash-Safe Checkpointing & Resume:** Atomically writes progress after every batch to `.xport_data/session_state.json`. Pause, close, network drop, rate limit, or CAPTCHA? Click **Resume collection** without losing collected bookmarks or duplicating IDs.
- **Deduplication & Order Preservation:** Deduplicates strictly by unique `post_id` while preserving original top-to-bottom bookmark order (`bookmark_order`: 1..N).
- **Honest Completeness & Failure Logging:**
  - Deleted/unavailable/tombstoned bookmarks (`TweetTombstone`, `TweetUnavailable`) are recorded transparently in the **Failed / Unavailable** log.
  - Partial or interrupted exports are **never** silently labeled complete: filenames include `_PARTIAL`, UI banners warn clearly, and JSON/XLSX metadata mark `PARTIAL`.
- **Full Unicode, Emoji, Multiline & Long-Post Exports:**
  - **CSV (`.csv`)**: UTF-8 with BOM (`utf-8-sig`) so Excel opens emojis, Vietnamese, CJK, Arabic, and multiline posts without mojibake.
  - **Excel (`.xlsx`)**: Styled `Bookmarks`, `Export Summary`, and `Failed Entries` sheets; 19-digit `post_id` values stored explicitly as text strings (`@`) to prevent Excel float truncation; clickable post URLs; XML control characters sanitized.
  - **JSON (`.json`)**: UTF-8 structured export with full `metadata`, `bookmarks`, and `failed_entries`.
- **Strict Scope Clarity:** Exports **X Bookmarks only** (`x.com/i/bookmarks`). X browsing history and downloading actual local media files are explicitly excluded unless separately confirmed.

---

## Quick Start (Local Setup & Launch)

### Prerequisites
- Python **3.10+** (tested on Python 3.12)

### Option A — One-Click Launcher
- **Windows:** Double-click `launch_xport.bat`
- **macOS / Linux:**
  ```bash
  chmod +x launch_xport.sh
  ./launch_xport.sh
  ```

### Option B — Manual Setup
```bash
git clone https://github.com/gmaanx/xport.git
cd xport

python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
playwright install chromium

python run.py
```

Open **`http://127.0.0.1:8765`** (launched automatically unless `--no-browser` is passed).

---

## Exported Fields

| Column / Key | Description |
|---|---|
| `bookmark_order` | 1-based original bookmark order from newest-bookmarked to oldest |
| `post_id` | Unique X post ID (preserved as text string in XLSX to prevent 15-digit Excel rounding) |
| `url` | Canonical post URL (`https://x.com/<username>/status/<post_id>`) |
| `author` | Author display name (full Unicode & emoji support) |
| `username` | Author handle (without `@`) |
| `text` | Full untruncated post text (multiline, Unicode, emojis, `note_tweet` support, expanded URLs) |
| `published_at` | Publication timestamp normalized to ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`) |
| `media_urls` | Available photo/video/GIF URLs (` | `-separated in CSV/XLSX, array in JSON) |
| `media_count` | Number of extracted media URLs |
| `is_long_post` | Boolean indicating whether a long-form `note_tweet` payload was captured |
| `source` | Capture source (`graphql` or `dom`) |
| `collected_at` | UTC timestamp when Xport captured the record |

See [`samples/`](samples/) for clearly labeled synthetic sample exports in CSV, XLSX, and JSON.

---

## Testing & Verification Status

Run the automated test suite:

```bash
pytest
```

### What Was Verified (18/18 Automated Tests + Live Smoke Checks)

1. **Unit & Parser Tests (`tests/test_parser.py`):** Verified standard + legacy X user schemas (`core` vs `legacy`), long `note_tweet` extraction, `TweetWithVisibilityResults` unwrapping, `TweetTombstone` / deleted post logging, photo & highest-bitrate MP4 video selection, `t.co` expansion, HTML entity unescaping, Unicode/emoji/multiline handling, and DOM fallback normalization.
2. **Checkpoint Store Tests (`tests/test_store.py`):** Verified strict `post_id` deduplication, original order preservation, in-place DOM→GraphQL enrichment, resume prepending of newer bookmarks, and abrupt-crash recovery marking sessions honestly as interrupted.
3. **Exporter Tests (`tests/test_exporters.py`):** Verified UTF-8 BOM CSV round-trip, XLSX 19-digit string ID preservation + illegal XML character sanitization + summary/failed sheets, JSON schema fidelity, and explicit `_PARTIAL` labeling on incomplete runs.
4. **Local Server API Tests (`tests/test_server.py`):** Verified UI serving, status/search/pagination endpoints, export generation/download, empty-export guards, and path-traversal protection.
5. **Real Playwright Chromium End-to-End Tests (`tests/test_playwright_e2e.py`):** Against a local HTTP/GraphQL harness mirroring X's `/i/bookmarks` + `bookmark_timeline_v2` pagination:
   - Collected **125 unique bookmarks** across 7 paginated infinite-scroll pages, skipped cross-page duplicates, logged 2 deleted tombstones, verified exact 1-to-1 field equality across CSV, XLSX, and JSON exports.
   - Simulated mid-run interruption at 40 bookmarks, verified `_PARTIAL` export labeling, restarted from disk checkpoint in a fresh instance, and resumed cleanly to all **125/125** bookmarks in original order.
   - Verified HTTP `429` rate-limit backoff & recovery, CAPTCHA/challenge immediate pause without bypass, and `/i/jf/onboarding/web?mode=login` expired-session detection.
6. **Live X.com & UI Verification:**
   - Verified `BookmarkCollector` in visible Chromium against live `https://x.com/i/bookmarks`, confirming X's 2026 unauthenticated redirect (`/i/jf/onboarding/web?redirect_after_login=%2Fi%2Fbookmarks&mode=login`) is immediately and honestly detected as `session_expired` (`is_complete=False`).
   - Verified the local FastAPI UI live in Playwright Chromium with zero console errors, responsive layout, modal detail view, failed-entries tab, and live multi-format export downloads.

### Honestly Untested Without a Client Account (Remaining Client Acceptance Check)
- **Live Authenticated 100+ Real X Bookmarks Run:** Because no private X account credentials are held by the developer (by security design), end-to-end collection against **100+ real authorized X bookmarks on a live logged-in account** has **not** been executed in this environment.
- **How to Verify Immediately:** Launch Xport locally, sign into your authorized X account in the opened Chromium window, run **Start collection**, and compare the unique count, order, and exported CSV/XLSX/JSON rows against your live `https://x.com/i/bookmarks` feed.

### Known Platform Limitations
- **X Web Display Wall (~800–1,000+ Bookmarks):** X's own web interface sometimes stops paginating very old bookmarks past ~800–1,000 saves. Xport can only collect bookmarks that X serves to your logged-in browser session.
- **Visible Browser Required:** Live `x.com` blocks headless Chromium rendering; Xport intentionally uses a visible Chromium window (`headless=False`).
- **X GraphQL Changes:** X periodically updates internal GraphQL field names. Xport mitigates this by supporting both `core` and `legacy` user schemas plus an automatic DOM `<article data-testid="tweet">` fallback.

---

## Project Structure

```text
xport/
├── run.py                          # Simple launcher (127.0.0.1:8765)
├── launch_xport.bat                # One-click Windows setup & launch
├── launch_xport.sh                 # One-click macOS/Linux setup & launch
├── requirements.txt                # Minimal Python dependencies
├── pytest.ini
├── xport/
│   ├── config.py                   # Local-only configuration
│   ├── models.py                   # Bookmark, FailedEntry, Metadata dataclasses
│   ├── parser.py                   # X GraphQL bookmark_timeline_v2 + DOM fallback parser
│   ├── store.py                    # Atomic JSON checkpoint store & deduplicator
│   ├── exporters.py                # CSV (UTF-8 BOM), XLSX, and JSON exporters
│   ├── collector.py                # Resilient async Playwright collector
│   ├── server.py                   # Local loopback FastAPI app
│   └── static/                     # Minimal accessible HTML/CSS/JS UI
├── scripts/
│   └── generate_samples.py         # Generates clearly labeled sample exports
├── samples/                        # Synthetic SAMPLE CSV, XLSX, JSON + README
├── docs/
│   ├── CLIENT_HANDOVER_GUIDE.md    # Concise non-technical client guide
│   ├── workflow.drawio             # Editable diagrams.net / draw.io workflow
│   ├── workflow.svg                # Vector workflow diagram
│   └── workflow.png                # Rendered PNG preview
└── tests/                          # Unit, API, and real Playwright E2E test suite
```

See [`docs/CLIENT_HANDOVER_GUIDE.md`](docs/CLIENT_HANDOVER_GUIDE.md) for the concise client handover walkthrough.
