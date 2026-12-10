"""Parsers for X Bookmarks GraphQL payloads and rendered DOM fallback entries."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from xport.models import Bookmark, FailedEntry, utc_now_iso

_STATUS_URL_RE = re.compile(r"(?:x\.com|twitter\.com)?/([^/]+)/status/(\d+)", re.IGNORECASE)
_TWEET_ENTRY_ID_RE = re.compile(r"tweet-(\d+)", re.IGNORECASE)


@dataclass
class ParsedTimelinePage:
    """Result of parsing a single X Bookmarks GraphQL response."""

    bookmarks: list[Bookmark] = field(default_factory=list)
    failed_entries: list[FailedEntry] = field(default_factory=list)
    bottom_cursor: str = ""
    top_cursor: str = ""
    raw_entry_count: int = 0
    is_bookmarks_payload: bool = False


def normalize_timestamp(raw_value: str | None) -> str:
    """Convert X RFC-2822 or ISO-8601 date strings to canonical ISO-8601 UTC."""
    if not raw_value:
        return ""
    value = str(raw_value).strip()
    if not value:
        return ""

    # Try ISO-8601 first (e.g. from DOM <time datetime="...">)
    try:
        iso_candidate = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except ValueError:
        pass

    # Try X GraphQL RFC-2822 format ("Wed Jan 01 12:00:00 +0000 2025")
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError):
        return value


def _extract_instructions(payload: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Locate timeline instructions across known X Bookmarks GraphQL roots."""
    data = payload.get("data")
    if not isinstance(data, dict):
        return None

    candidate_roots = (
        "bookmark_timeline_v2",
        "bookmark_timeline",
        "bookmark_collection_timeline",
        "bookmark_search_timeline",
    )
    for key in candidate_roots:
        node = data.get(key)
        if isinstance(node, dict):
            timeline = node.get("timeline")
            if isinstance(timeline, dict) and isinstance(timeline.get("instructions"), list):
                return timeline["instructions"]
            if isinstance(node.get("instructions"), list):
                return node["instructions"]
    return None


def _extract_user_identity(tweet_obj: dict[str, Any]) -> tuple[str, str]:
    """Extract (author_name, username) from both newer `core` and older `legacy` X schemas."""
    user_result = (
        tweet_obj.get("core", {})
        .get("user_results", {})
        .get("result", {})
    )
    if not isinstance(user_result, dict):
        return ("", "")

    if user_result.get("__typename") == "UserUnavailable":
        return ("Unavailable User", "")

    user_core = user_result.get("core") if isinstance(user_result.get("core"), dict) else {}
    user_legacy = user_result.get("legacy") if isinstance(user_result.get("legacy"), dict) else {}

    username = (
        str(user_core.get("screen_name") or user_legacy.get("screen_name") or "")
        .lstrip("@")
        .strip()
    )
    author = str(user_core.get("name") or user_legacy.get("name") or username).strip()
    return (author, username)


def _extract_media(legacy: dict[str, Any]) -> tuple[list[str], list[str], set[str]]:
    """Extract best media URLs, media types, and redundant media t.co short URLs."""
    media_items = (
        legacy.get("extended_entities", {}).get("media")
        or legacy.get("entities", {}).get("media")
        or []
    )
    if not isinstance(media_items, list):
        return ([], [], set())

    urls: list[str] = []
    types: list[str] = []
    short_urls: set[str] = set()
    seen_urls: set[str] = set()

    for item in media_items:
        if not isinstance(item, dict):
            continue
        media_type = str(item.get("type") or "media").lower().strip()
        short_url = str(item.get("url") or "").strip()
        if short_url:
            short_urls.add(short_url)

        chosen_url = ""
        if media_type in ("video", "animated_gif"):
            variants = item.get("video_info", {}).get("variants") or []
            mp4_variants = [
                v for v in variants
                if isinstance(v, dict)
                and v.get("url")
                and str(v.get("content_type", "")).lower() == "video/mp4"
            ]
            if mp4_variants:
                best = max(mp4_variants, key=lambda v: int(v.get("bitrate") or 0))
                chosen_url = str(best["url"]).strip()
            else:
                for v in variants:
                    if isinstance(v, dict) and v.get("url"):
                        chosen_url = str(v["url"]).strip()
                        break

        if not chosen_url:
            chosen_url = str(item.get("media_url_https") or item.get("media_url") or "").strip()

        if chosen_url and chosen_url not in seen_urls:
            seen_urls.add(chosen_url)
            urls.append(chosen_url)
            types.append(media_type)

    return (urls, types, short_urls)


def _extract_text(
    tweet_obj: dict[str, Any],
    legacy: dict[str, Any],
    media_short_urls: set[str],
) -> tuple[str, bool]:
    """Extract full post text (supporting long note_tweets, Unicode, emojis, multiline)."""
    note_result = (
        tweet_obj.get("note_tweet", {})
        .get("note_tweet_results", {})
        .get("result", {})
    )
    is_long_post = False
    url_entities: list[dict[str, Any]] = []

    if isinstance(note_result, dict) and note_result.get("text"):
        raw_text = str(note_result["text"])
        is_long_post = True
        entity_set = note_result.get("entity_set") or note_result.get("entity_payload") or {}
        if isinstance(entity_set, dict) and isinstance(entity_set.get("urls"), list):
            url_entities.extend(entity_set["urls"])
    else:
        raw_text = str(legacy.get("full_text") or legacy.get("text") or "")

    legacy_urls = legacy.get("entities", {}).get("urls") or []
    if isinstance(legacy_urls, list):
        url_entities.extend(legacy_urls)

    # Expand t.co links to their expanded target URLs for readability
    text = raw_text
    for entity in url_entities:
        if not isinstance(entity, dict):
            continue
        short = str(entity.get("url") or "").strip()
        expanded = str(entity.get("expanded_url") or entity.get("unwound_url") or "").strip()
        if short and expanded:
            text = text.replace(short, expanded)

    # Remove redundant trailing media t.co shortlinks already captured in media_urls
    for media_short in media_short_urls:
        text = re.sub(rf"(?:^|\s){re.escape(media_short)}(?=\s|$)", "", text)

    # X HTML-escapes &, <, > in GraphQL text fields
    text = html.unescape(text).strip()
    return (text, is_long_post)


def _extract_entry_post_id(entry_id: str) -> str:
    match = _TWEET_ENTRY_ID_RE.search(entry_id or "")
    return match.group(1) if match else ""


def _parse_tweet_item_content(
    entry_id: str,
    item_content: dict[str, Any],
) -> tuple[Bookmark | None, FailedEntry | None]:
    """Parse a single TimelineTweet itemContent into a Bookmark or FailedEntry."""
    tweet_results = item_content.get("tweet_results")
    if not isinstance(tweet_results, dict):
        fallback_id = _extract_entry_post_id(entry_id)
        if fallback_id:
            return (
                None,
                FailedEntry(
                    entry_id=entry_id,
                    post_id=fallback_id,
                    reason="deleted_or_unavailable",
                    detail="Tweet data missing from bookmark timeline entry.",
                ),
            )
        return (None, None)

    result = tweet_results.get("result")
    if not isinstance(result, dict) or not result:
        return (
            None,
            FailedEntry(
                entry_id=entry_id,
                post_id=_extract_entry_post_id(entry_id),
                reason="deleted_or_unavailable",
                detail="Bookmarked post was deleted or is no longer accessible.",
            ),
        )

    typename = str(result.get("__typename") or "")

    if typename == "TweetTombstone":
        tombstone_text = (
            result.get("tombstone", {}).get("text", {}).get("text")
            or "Bookmarked post is unavailable (tombstone)."
        )
        return (
            None,
            FailedEntry(
                entry_id=entry_id,
                post_id=_extract_entry_post_id(entry_id),
                reason="deleted_or_unavailable",
                detail=str(tombstone_text).strip(),
            ),
        )

    if typename == "TweetUnavailable":
        reason_detail = str(result.get("reason") or "Tweet unavailable").strip()
        return (
            None,
            FailedEntry(
                entry_id=entry_id,
                post_id=_extract_entry_post_id(entry_id),
                reason="unavailable_post",
                detail=reason_detail,
            ),
        )

    tweet_obj = result
    if typename == "TweetWithVisibilityResults":
        inner = result.get("tweet")
        if isinstance(inner, dict):
            tweet_obj = inner
        else:
            return (
                None,
                FailedEntry(
                    entry_id=entry_id,
                    post_id=_extract_entry_post_id(entry_id),
                    reason="visibility_restricted",
                    detail="Visibility-restricted post had no inner tweet payload.",
                ),
            )

    legacy = tweet_obj.get("legacy") if isinstance(tweet_obj.get("legacy"), dict) else {}
    post_id = str(
        tweet_obj.get("rest_id")
        or legacy.get("id_str")
        or _extract_entry_post_id(entry_id)
        or ""
    ).strip()

    if not post_id:
        return (
            None,
            FailedEntry(
                entry_id=entry_id,
                reason="parse_error",
                detail="Could not determine post_id from GraphQL tweet payload.",
            ),
        )

    author, username = _extract_user_identity(tweet_obj)
    media_urls, media_types, media_short_urls = _extract_media(legacy)
    text, is_long_post = _extract_text(tweet_obj, legacy, media_short_urls)
    published_at = normalize_timestamp(legacy.get("created_at"))
    url = (
        f"https://x.com/{username}/status/{post_id}"
        if username
        else f"https://x.com/i/web/status/{post_id}"
    )

    bookmark = Bookmark(
        post_id=post_id,
        url=url,
        author=author or username or "Unknown Author",
        username=username,
        text=text,
        published_at=published_at,
        media_urls=media_urls,
        source="graphql",
        collected_at=utc_now_iso(),
        is_long_post=is_long_post,
        media_types=media_types,
    )
    return (bookmark, None)


def parse_bookmarks_graphql_response(payload: Any) -> ParsedTimelinePage:
    """Parse an X Bookmarks GraphQL JSON payload into structured bookmarks, failures, and cursors."""
    page = ParsedTimelinePage()
    if not isinstance(payload, dict):
        return page

    instructions = _extract_instructions(payload)
    if instructions is None:
        return page

    page.is_bookmarks_payload = True
    entries: list[dict[str, Any]] = []

    for instruction in instructions:
        if not isinstance(instruction, dict):
            continue
        inst_type = str(instruction.get("type") or "")
        if inst_type == "TimelineAddEntries" and isinstance(instruction.get("entries"), list):
            entries.extend(e for e in instruction["entries"] if isinstance(e, dict))
        elif inst_type == "TimelineReplaceEntry" and isinstance(instruction.get("entry"), dict):
            entries.append(instruction["entry"])
        elif inst_type == "TimelineAddToModule" and isinstance(instruction.get("moduleItems"), list):
            for mod_item in instruction["moduleItems"]:
                if isinstance(mod_item, dict):
                    entries.append(mod_item)

    page.raw_entry_count = len(entries)

    for entry in entries:
        entry_id = str(entry.get("entryId") or "")
        content = entry.get("content") if isinstance(entry.get("content"), dict) else {}
        entry_type = str(content.get("entryType") or content.get("__typename") or "")

        # Pagination cursor entry
        if entry_type == "TimelineCursor" or entry_id.startswith("cursor-"):
            cursor_type = str(content.get("cursorType") or "").lower()
            cursor_val = str(content.get("value") or "").strip()
            if cursor_type == "bottom" or entry_id.startswith("cursor-bottom"):
                page.bottom_cursor = cursor_val
            elif cursor_type == "top" or entry_id.startswith("cursor-top"):
                page.top_cursor = cursor_val
            continue

        # Standard single tweet item
        item_content = (
            content.get("itemContent")
            if isinstance(content.get("itemContent"), dict)
            else entry.get("item", {}).get("itemContent")
            if isinstance(entry.get("item"), dict)
            else None
        )

        if isinstance(item_content, dict):
            item_type = str(item_content.get("itemType") or item_content.get("__typename") or "")
            if item_type == "TimelineTombstone":
                tombstone_text = (
                    item_content.get("tombstone", {}).get("text", {}).get("text")
                    or "Bookmarked post was deleted or is unavailable."
                )
                page.failed_entries.append(
                    FailedEntry(
                        entry_id=entry_id,
                        post_id=_extract_entry_post_id(entry_id),
                        reason="deleted_or_unavailable",
                        detail=str(tombstone_text).strip(),
                    )
                )
                continue

            if item_type in ("TimelineTweet", "") or "tweet_results" in item_content:
                bookmark, failed = _parse_tweet_item_content(entry_id, item_content)
                if bookmark is not None:
                    page.bookmarks.append(bookmark)
                elif failed is not None:
                    page.failed_entries.append(failed)
                continue

        # Module containing multiple tweet items
        if isinstance(content.get("items"), list):
            for sub in content["items"]:
                if not isinstance(sub, dict):
                    continue
                sub_entry_id = str(sub.get("entryId") or entry_id)
                sub_content = sub.get("item", {}).get("itemContent") if isinstance(sub.get("item"), dict) else None
                if isinstance(sub_content, dict) and "tweet_results" in sub_content:
                    bookmark, failed = _parse_tweet_item_content(sub_entry_id, sub_content)
                    if bookmark is not None:
                        page.bookmarks.append(bookmark)
                    elif failed is not None:
                        page.failed_entries.append(failed)

    return page


def parse_dom_tweet_record(raw: dict[str, Any]) -> Bookmark | None:
    """Normalize a rendered DOM <article data-testid='tweet'> record as a resilient fallback."""
    if not isinstance(raw, dict):
        return None

    href = str(raw.get("url") or "").strip()
    post_id = str(raw.get("post_id") or "").strip()
    username = str(raw.get("username") or "").lstrip("@").strip()

    if href:
        match = _STATUS_URL_RE.search(href)
        if match:
            if not username and match.group(1).lower() != "i":
                username = match.group(1).strip()
            if not post_id:
                post_id = match.group(2).strip()

    if not post_id or not post_id.isdigit():
        return None

    canonical_url = (
        f"https://x.com/{username}/status/{post_id}"
        if username
        else f"https://x.com/i/web/status/{post_id}"
    )

    author = str(raw.get("author") or username or "Unknown Author").strip()
    text = html.unescape(str(raw.get("text") or "")).strip()
    published_at = normalize_timestamp(raw.get("published_at"))

    raw_media = raw.get("media_urls") or []
    media_urls: list[str] = []
    seen: set[str] = set()
    for url in raw_media:
        u = str(url).strip()
        if u and u not in seen:
            seen.add(u)
            media_urls.append(u)

    media_types = [str(t) for t in (raw.get("media_types") or []) if t]

    return Bookmark(
        post_id=post_id,
        url=canonical_url,
        author=author,
        username=username,
        text=text,
        published_at=published_at,
        media_urls=media_urls,
        source="dom",
        collected_at=utc_now_iso(),
        is_long_post=len(text) > 280,
        media_types=media_types,
    )
