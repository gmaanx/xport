"""Unit tests for X Bookmarks GraphQL and DOM fallback parsers."""

from __future__ import annotations

from tests.conftest import (
    make_graphql_bookmarks_payload,
    make_graphql_tombstone_entry,
    make_graphql_tweet_entry,
)
from xport.parser import (
    normalize_timestamp,
    parse_bookmarks_graphql_response,
    parse_dom_tweet_record,
)


def test_parse_standard_and_legacy_user_schemas():
    e1 = make_graphql_tweet_entry(
        "1900000000000000001",
        author="Minh Nguyễn 🚀",
        username="minh_vn",
        text="Kiểm tra Unicode &amp; biểu tượng cảm xúc 🔥✨\nDòng thứ hai &lt;ok&gt;",
        use_core_user_schema=True,
    )
    e2 = make_graphql_tweet_entry(
        "1900000000000000002",
        author="田中 太郎",
        username="tanaka_jp",
        text="日本語のブックマークテスト\n改行あり！",
        use_core_user_schema=False,
    )
    payload = make_graphql_bookmarks_payload([e1, e2], bottom_cursor="CURSOR_PAGE_2")
    parsed = parse_bookmarks_graphql_response(payload)

    assert parsed.is_bookmarks_payload is True
    assert parsed.bottom_cursor == "CURSOR_PAGE_2"
    assert len(parsed.bookmarks) == 2
    assert len(parsed.failed_entries) == 0

    b1, b2 = parsed.bookmarks
    assert b1.post_id == "1900000000000000001"
    assert b1.url == "https://x.com/minh_vn/status/1900000000000000001"
    assert b1.author == "Minh Nguyễn 🚀"
    assert b1.username == "minh_vn"
    assert b1.text == "Kiểm tra Unicode & biểu tượng cảm xúc 🔥✨\nDòng thứ hai <ok>"
    assert b1.published_at == "2026-03-18T14:30:00Z"

    assert b2.author == "田中 太郎"
    assert b2.username == "tanaka_jp"
    assert "改行あり！" in b2.text


def test_parse_long_note_tweet_and_url_expansion():
    long_text = (
        "Long-form Note Tweet line 1:\n\n"
        + ("Detailed analysis with emojis 📊🧠 and Unicode café naïve. " * 12)
        + "\nRead more at https://t.co/abc123"
    )
    entry = make_graphql_tweet_entry(
        "1900000000000000010",
        text="Truncated preview... https://t.co/abc123",
        long_note_text=long_text,
        visibility_wrapped=True,
        url_entities=[
            {"url": "https://t.co/abc123", "expanded_url": "https://example.com/research/report"}
        ],
    )
    parsed = parse_bookmarks_graphql_response(make_graphql_bookmarks_payload([entry]))
    assert len(parsed.bookmarks) == 1
    bm = parsed.bookmarks[0]
    assert bm.is_long_post is True
    assert len(bm.text) > 400
    assert "https://example.com/research/report" in bm.text
    assert "https://t.co/abc123" not in bm.text


def test_parse_media_photos_and_highest_bitrate_video():
    media = [
        {
            "type": "photo",
            "url": "https://t.co/mediaPhoto1",
            "media_url_https": "https://pbs.twimg.com/media/photo_alpha.jpg",
        },
        {
            "type": "video",
            "url": "https://t.co/mediaVid1",
            "media_url_https": "https://pbs.twimg.com/ext_tw_video_thumb/poster.jpg",
            "video_info": {
                "variants": [
                    {"content_type": "application/x-mpegURL", "url": "https://video.twimg.com/stream.m3u8"},
                    {"bitrate": 632000, "content_type": "video/mp4", "url": "https://video.twimg.com/low.mp4"},
                    {"bitrate": 2176000, "content_type": "video/mp4", "url": "https://video.twimg.com/hd.mp4"},
                ]
            },
        },
    ]
    entry = make_graphql_tweet_entry(
        "1900000000000000020",
        text="Look at these visuals! https://t.co/mediaPhoto1 https://t.co/mediaVid1",
        media=media,
    )
    parsed = parse_bookmarks_graphql_response(make_graphql_bookmarks_payload([entry]))
    bm = parsed.bookmarks[0]
    assert bm.text == "Look at these visuals!"
    assert bm.media_urls == [
        "https://pbs.twimg.com/media/photo_alpha.jpg",
        "https://video.twimg.com/hd.mp4",
    ]
    assert bm.media_types == ["photo", "video"]


def test_parse_deleted_tombstone_and_unavailable_entries():
    tomb = make_graphql_tombstone_entry("1900000000000000099")
    empty_entry = {
        "entryId": "tweet-1900000000000000100",
        "content": {
            "entryType": "TimelineTimelineItem",
            "itemContent": {
                "itemType": "TimelineTweet",
                "tweet_results": {},
            },
        },
    }
    parsed = parse_bookmarks_graphql_response(make_graphql_bookmarks_payload([tomb, empty_entry]))
    assert len(parsed.bookmarks) == 0
    assert len(parsed.failed_entries) == 2
    assert parsed.failed_entries[0].post_id == "1900000000000000099"
    assert parsed.failed_entries[0].reason == "deleted_or_unavailable"
    assert "deleted" in parsed.failed_entries[0].detail.lower()
    assert parsed.failed_entries[1].post_id == "1900000000000000100"


def test_parse_dom_fallback_record():
    bm = parse_dom_tweet_record(
        {
            "post_id": "",
            "url": "/builder_x/status/1900000000000000555",
            "author": "Builder X",
            "username": "",
            "text": "Multiline DOM fallback 🎉\nLine 2 &amp; more",
            "published_at": "2026-04-02T08:15:30.000Z",
            "media_urls": ["https://pbs.twimg.com/media/dom_img.png"],
            "media_types": ["photo"],
        }
    )
    assert bm is not None
    assert bm.post_id == "1900000000000000555"
    assert bm.username == "builder_x"
    assert bm.url == "https://x.com/builder_x/status/1900000000000000555"
    assert bm.text == "Multiline DOM fallback 🎉\nLine 2 & more"
    assert bm.published_at == "2026-04-02T08:15:30Z"
    assert bm.source == "dom"


def test_normalize_timestamp_formats():
    assert normalize_timestamp("Wed Jan 01 12:00:00 +0000 2025") == "2025-01-01T12:00:00Z"
    assert normalize_timestamp("2026-05-10T18:45:12.500Z") == "2026-05-10T18:45:12Z"
    assert normalize_timestamp("") == ""
