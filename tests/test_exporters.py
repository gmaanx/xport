"""Tests for CSV, XLSX, and JSON exporters (Unicode, long posts, 19-digit IDs, partial honesty)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from openpyxl import load_workbook

from xport.exporters import export_bookmarks
from xport.models import Bookmark, CollectionMetadata, CollectionStatus, FailedEntry


def _sample_records() -> tuple[list[Bookmark], list[FailedEntry]]:
    bookmarks = [
        Bookmark(
            post_id="1894567890123456789",  # 19-digit snowflake ID (tests Excel precision safety!)
            url="https://x.com/linh_ai/status/1894567890123456789",
            author="Linh Trần 🌟",
            username="linh_ai",
            text="Line 1: Xin chào thế giới 🚀\nLine 2: 日本語 & العربية & \"quotes\", commas\nLine 3: End\x07",
            published_at="2026-03-15T09:12:00Z",
            media_urls=[
                "https://pbs.twimg.com/media/img1.jpg",
                "https://video.twimg.com/clip1.mp4",
            ],
            bookmark_order=1,
            source="graphql",
            is_long_post=True,
            media_types=["photo", "video"],
        ),
        Bookmark(
            post_id="1894567890123456790",
            url="https://x.com/dev_notes/status/1894567890123456790",
            author="Dev Notes",
            username="dev_notes",
            text="A" * 600,
            published_at="2026-03-14T18:00:00Z",
            media_urls=[],
            bookmark_order=2,
            source="graphql",
            is_long_post=True,
        ),
    ]
    failed = [
        FailedEntry(
            entry_id="tweet-1894567890123456791",
            post_id="1894567890123456791",
            reason="deleted_or_unavailable",
            detail="This Post was deleted by the Post author.",
        )
    ]
    return bookmarks, failed


def test_export_all_formats_complete_and_roundtrip(tmp_path: Path):
    bookmarks, failed = _sample_records()
    meta = CollectionMetadata(
        status=CollectionStatus.COMPLETED.value,
        is_complete=True,
        stop_reason="Reached end of accessible X bookmarks feed.",
        pages_loaded=2,
        duplicates_skipped=1,
    )

    records = export_bookmarks(bookmarks, failed, meta, tmp_path, fmt="all")
    assert len(records) == 3
    by_fmt = {r.format: r for r in records}
    assert all("_PARTIAL" not in r.filename for r in records)

    # 1. Verify CSV (UTF-8 BOM + exact Unicode & multiline round-trip)
    csv_path = Path(by_fmt["csv"].path)
    raw_bytes = csv_path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2
    assert rows[0]["post_id"] == "1894567890123456789"
    assert rows[0]["author"] == "Linh Trần 🌟"
    assert "Xin chào thế giới 🚀" in rows[0]["text"]
    assert "日本語 & العربية" in rows[0]["text"]
    assert "\n" in rows[0]["text"]
    assert rows[0]["media_urls"] == (
        "https://pbs.twimg.com/media/img1.jpg | https://video.twimg.com/clip1.mp4"
    )
    assert rows[1]["text"] == "A" * 600

    # 2. Verify XLSX (19-digit ID stored as exact string, illegal control char sanitized, summary & failed sheets)
    xlsx_path = Path(by_fmt["xlsx"].path)
    wb = load_workbook(xlsx_path)
    assert wb.sheetnames == ["Bookmarks", "Export Summary", "Failed Entries"]
    ws = wb["Bookmarks"]
    assert ws.cell(row=2, column=2).value == "1894567890123456789"
    assert ws.cell(row=2, column=2).data_type == "s"
    assert ws.cell(row=2, column=3).hyperlink is not None
    assert "Xin chào thế giới 🚀" in ws.cell(row=2, column=6).value
    assert "\x07" not in ws.cell(row=2, column=6).value  # XML control char safely stripped
    assert ws.cell(row=3, column=6).value == "A" * 600

    summary_dict = {
        wb["Export Summary"].cell(row=r, column=1).value: wb["Export Summary"].cell(row=r, column=2).value
        for r in range(2, wb["Export Summary"].max_row + 1)
    }
    assert summary_dict["Export Completeness"] == "COMPLETE"
    assert "Browsing history excluded" in summary_dict["Data Scope"]
    assert wb["Failed Entries"].max_row == 2

    # 3. Verify JSON
    json_path = Path(by_fmt["json"].path)
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["metadata"]["is_complete"] is True
    assert data["metadata"]["completeness_label"] == "COMPLETE"
    assert data["metadata"]["unique_bookmarks"] == 2
    assert data["metadata"]["failed_entries_count"] == 1
    assert data["bookmarks"][0]["post_id"] == "1894567890123456789"
    assert data["bookmarks"][0]["author"] == "Linh Trần 🌟"
    assert len(data["failed_entries"]) == 1


def test_partial_export_is_explicitly_labeled(tmp_path: Path):
    bookmarks, failed = _sample_records()
    meta = CollectionMetadata(
        status=CollectionStatus.PAUSED_RATE_LIMIT.value,
        is_complete=False,
        stop_reason="X rate limit reached (HTTP 429).",
    )
    records = export_bookmarks(bookmarks, failed, meta, tmp_path, fmt="all")
    assert all("_PARTIAL" in r.filename for r in records)
    assert all(r.is_complete is False for r in records)

    json_rec = next(r for r in records if r.format == "json")
    data = json.loads(Path(json_rec.path).read_text(encoding="utf-8"))
    assert data["metadata"]["is_complete"] is False
    assert data["metadata"]["completeness_label"] == "PARTIAL_INCOMPLETE"

    xlsx_rec = next(r for r in records if r.format == "xlsx")
    wb = load_workbook(xlsx_rec.path)
    summary_dict = {
        wb["Export Summary"].cell(row=r, column=1).value: wb["Export Summary"].cell(row=r, column=2).value
        for r in range(2, wb["Export Summary"].max_row + 1)
    }
    assert summary_dict["Export Completeness"] == "PARTIAL (INCOMPLETE)"
