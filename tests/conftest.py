"""Shared fixtures and realistic X GraphQL bookmark payload builders."""

from __future__ import annotations

from typing import Any


def make_graphql_tweet_entry(
    post_id: str,
    *,
    author: str = "Ada Lovelace",
    username: str = "ada_dev",
    text: str = "Hello from X bookmarks!",
    created_at: str = "Wed Mar 18 14:30:00 +0000 2026",
    use_core_user_schema: bool = True,
    long_note_text: str | None = None,
    visibility_wrapped: bool = False,
    media: list[dict[str, Any]] | None = None,
    url_entities: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a realistic X bookmark_timeline_v2 TimelineTweet entry."""
    user_result: dict[str, Any] = {
        "__typename": "User",
        "rest_id": "999888777",
    }
    if use_core_user_schema:
        user_result["core"] = {"name": author, "screen_name": username}
        user_result["legacy"] = {}
    else:
        user_result["legacy"] = {"name": author, "screen_name": username}

    legacy: dict[str, Any] = {
        "id_str": post_id,
        "full_text": text,
        "created_at": created_at,
        "entities": {"urls": url_entities or []},
    }
    if media:
        legacy["extended_entities"] = {"media": media}

    tweet_core: dict[str, Any] = {
        "__typename": "Tweet",
        "rest_id": post_id,
        "core": {"user_results": {"result": user_result}},
        "legacy": legacy,
    }
    if long_note_text is not None:
        tweet_core["note_tweet"] = {
            "is_expandable": True,
            "note_tweet_results": {
                "result": {
                    "text": long_note_text,
                    "entity_set": {"urls": url_entities or []},
                }
            },
        }

    result_node: dict[str, Any]
    if visibility_wrapped:
        result_node = {
            "__typename": "TweetWithVisibilityResults",
            "tweet": tweet_core,
        }
    else:
        result_node = tweet_core

    return {
        "entryId": f"tweet-{post_id}",
        "sortIndex": post_id,
        "content": {
            "entryType": "TimelineTimelineItem",
            "__typename": "TimelineTimelineItem",
            "itemContent": {
                "itemType": "TimelineTweet",
                "__typename": "TimelineTweet",
                "tweet_results": {"result": result_node},
            },
        },
    }


def make_graphql_tombstone_entry(
    post_id: str,
    message: str = "This Post was deleted by the Post author.",
) -> dict[str, Any]:
    return {
        "entryId": f"tweet-{post_id}",
        "sortIndex": post_id,
        "content": {
            "entryType": "TimelineTimelineItem",
            "itemContent": {
                "itemType": "TimelineTweet",
                "tweet_results": {
                    "result": {
                        "__typename": "TweetTombstone",
                        "tombstone": {
                            "text": {"text": message},
                        },
                    }
                },
            },
        },
    }


def make_graphql_bookmarks_payload(
    entries: list[dict[str, Any]],
    *,
    bottom_cursor: str = "",
    top_cursor: str = "",
) -> dict[str, Any]:
    all_entries = list(entries)
    if top_cursor:
        all_entries.append(
            {
                "entryId": "cursor-top-1",
                "content": {
                    "entryType": "TimelineCursor",
                    "__typename": "TimelineCursor",
                    "value": top_cursor,
                    "cursorType": "Top",
                },
            }
        )
    if bottom_cursor:
        all_entries.append(
            {
                "entryId": "cursor-bottom-1",
                "content": {
                    "entryType": "TimelineCursor",
                    "__typename": "TimelineCursor",
                    "value": bottom_cursor,
                    "cursorType": "Bottom",
                },
            }
        )

    return {
        "data": {
            "bookmark_timeline_v2": {
                "timeline": {
                    "instructions": [
                        {
                            "type": "TimelineAddEntries",
                            "entries": all_entries,
                        }
                    ]
                }
            }
        }
    }
