# Xport – Client Handover Guide

**Xport – X Bookmark Exporter** is a lightweight, 100% local Python desktop/web utility that exports your X.com bookmarks to **CSV**, **Excel (.xlsx)**, and **JSON**—without Chrome extensions, paid API subscriptions, or sharing your password or cookies with anyone.

---

## 1. Scope & Privacy Guarantees

- **Bookmarks Only:** Xport collects **only** your saved X bookmarks (`https://x.com/i/bookmarks`). It does **not** collect your X browsing history.
- **Media URLs Only:** Xport exports links to images and videos attached to each bookmark. Downloading actual media files to disk and collecting browsing history are **not included** and require separate confirmation if ever requested later.
- **100% Local Execution:** Everything runs on your own computer (`http://127.0.0.1:8765`). No passwords, cookies, session tokens, or bookmark data are ever sent to external servers or the developer.
- **No Anti-Bot / CAPTCHA Bypass:** Xport scrolls politely and pauses immediately if X asks for login, human verification, or rate-limit cooldown.

---

## 2. First-Time Setup (2–3 Minutes)

### Requirements
- **Python 3.10 or newer** installed from [python.org](https://www.python.org/downloads/) (on Windows, check **"Add Python to PATH"** during install).

### Windows (Simplest)
1. Unzip or clone the `xport` folder anywhere on your PC.
2. Double-click **`launch_xport.bat`**.
3. On the first launch only, it automatically creates a local `.venv`, installs the required packages, and installs Playwright Chromium (~1–2 minutes).
4. Your browser opens automatically to **`http://127.0.0.1:8765`**.

### macOS / Linux
```bash
chmod +x launch_xport.sh
./launch_xport.sh
```

*(Prefer manual commands? See `README.md` for the 4-line manual setup.)*

---

## 3. Exporting Your Bookmarks (4 Simple Steps)

1. **Click `Sign in to X`**
   - A separate Chromium browser window opens directly to `x.com/i/bookmarks`.
   - Sign into your X account normally (including 2FA or verification if X asks).
   - Once your bookmarks appear in that browser window, Xport's top-right badge turns green: **`Signed in`**.

2. **Click `Start collection`**
   - Xport politely scrolls down your bookmarks feed, capturing full post text (including long Note Tweets, emojis, and multiline posts), author, `@username`, publication date, post URL, and media URLs.
   - Duplicates are automatically skipped using unique post IDs while keeping your original bookmark order.
   - Any deleted or unavailable bookmarked posts are transparently listed in the **Failed / Unavailable** tab.

3. **Review the Preview & Completion Badge**
   - Browse or search your collected bookmarks directly in the **Bookmark Preview** table.
   - Click **View** on any row to inspect long posts and media URLs.
   - Confirm whether the status shows **`Verified Complete`** (green) or **`Partial · Incomplete`** (amber).

4. **Choose Format & Click `Export`**
   - Select **CSV (.csv)**, **Excel (.xlsx)**, **JSON (.json)**, or **All Formats**.
   - Click **Export**. Files are saved locally into the **`exports/`** folder and can be downloaded immediately from the UI.

---

## 4. Handling Interruptions, Rate Limits, or Verification Prompts

Xport saves a crash-safe checkpoint (`.xport_data/session_state.json`) after every batch:

- **Paused / Accidentally Closed:** Re-open Xport and click **`Resume collection`**. Previously collected bookmarks stay safely saved, duplicates are skipped automatically, and collection continues.
- **X asks for CAPTCHA / Identity Check:** Xport pauses automatically (`Action Needed: Verification`). Complete the verification yourself in the opened X browser window, then click **`Resume collection`**.
- **X Rate Limit (HTTP 429):** Xport waits politely or pauses (`Paused: Rate Limit`). Wait a few minutes, then click **`Resume collection`**.
- **Session Expired:** Click **`Sign in to X`** to log back in, then click **`Resume collection`**.
- **Exporting Partial Results:** If you choose to export before collection finishes, Xport warns you and clearly tags filenames with **`_PARTIAL`** (and marks `PARTIAL` inside the JSON/XLSX summary) so an incomplete export is never mistaken for a full one.

---

## 5. Clearing Your Local Session Data

When you are finished (or want to switch X accounts), click **`Clear local X session & data`** in the bottom-right footer. This deletes the local Chromium login profile and temporary checkpoint while keeping all exported files in **`exports/`** intact.

---

## 6. Known X Platform Notes

- **Large Bookmark Libraries (~800–1,000+):** X's web interface occasionally stops serving older bookmarks past ~800–1,000 items (and X's official paid API is hard-capped at 800). Xport collects every bookmark X makes accessible through your logged-in web session.
- **Keep the X Browser Window Open:** Do not minimize/close the X Chromium window while collection is running; X blocks headless scraping, so the visible window is intentional and required.
- **Testing With Your Live Account:** Because Xport never uses developer-held credentials, please run a quick first export on your own X account and verify the exported count and records against your visible X bookmarks feed.
