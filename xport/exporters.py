"""Exporters for CSV, XLSX, and JSON with full Unicode, long-post, and honesty safeguards."""

from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from xport import __version__
from xport.models import Bookmark, CollectionMetadata, ExportFileRecord, FailedEntry, utc_now_iso

# Illegal XML 1.0 control characters rejected by openpyxl / Excel
_ILLEGAL_XLSX_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

EXPORT_COLUMNS = [
    "bookmark_order",
    "post_id",
    "url",
    "author",
    "username",
    "text",
    "published_at",
    "media_urls",
    "media_count",
    "is_long_post",
    "source",
    "collected_at",
]


def _sanitize_xlsx_text(value: Any) -> str:
    if value is None:
        return ""
    return _ILLEGAL_XLSX_CHARS_RE.sub("", str(value))


def _build_filename(prefix: str, extension: str, is_complete: bool, timestamp_tag: str) -> str:
    suffix = "" if is_complete else "_PARTIAL"
    return f"{prefix}_{timestamp_tag}{suffix}.{extension}"


def _bookmark_to_flat_row(bm: Bookmark) -> dict[str, Any]:
    return {
        "bookmark_order": bm.bookmark_order,
        "post_id": bm.post_id,
        "url": bm.url,
        "author": bm.author,
        "username": bm.username,
        "text": bm.text,
        "published_at": bm.published_at,
        "media_urls": " | ".join(bm.media_urls),
        "media_count": len(bm.media_urls),
        "is_long_post": bm.is_long_post,
        "source": bm.source,
        "collected_at": bm.collected_at,
    }


def export_csv(
    bookmarks: list[Bookmark],
    metadata: CollectionMetadata,
    output_path: Path,
) -> ExportFileRecord:
    """Export bookmarks to UTF-8-with-BOM CSV so Excel renders Unicode & emojis cleanly."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with open(output_path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=EXPORT_COLUMNS,
            quoting=csv.QUOTE_MINIMAL,
            lineterminator="\n",
        )
        writer.writeheader()
        for bm in bookmarks:
            writer.writerow(_bookmark_to_flat_row(bm))

    return ExportFileRecord(
        format="csv",
        filename=output_path.name,
        path=str(output_path.resolve()),
        record_count=len(bookmarks),
        is_complete=metadata.is_complete,
    )


def export_json(
    bookmarks: list[Bookmark],
    failed_entries: list[FailedEntry],
    metadata: CollectionMetadata,
    output_path: Path,
    *,
    is_sample: bool = False,
) -> ExportFileRecord:
    """Export bookmarks, failure log, and honest completion metadata to UTF-8 JSON."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "metadata": {
            "app": "Xport – X Bookmark Exporter",
            "version": __version__,
            "is_sample_data": is_sample,
            "exported_at": utc_now_iso(),
            "scope": "X Bookmarks only (x.com/i/bookmarks). Browsing history is NOT collected.",
            "media_download_mode": "URLs only (local media-file downloads disabled by default).",
            "collection_status": metadata.status,
            "is_complete": metadata.is_complete,
            "completeness_label": "COMPLETE" if metadata.is_complete else "PARTIAL_INCOMPLETE",
            "stop_reason": metadata.stop_reason,
            "unique_bookmarks": len(bookmarks),
            "duplicates_skipped": metadata.duplicates_skipped,
            "failed_entries_count": len(failed_entries),
            "pages_loaded": metadata.pages_loaded,
        },
        "bookmarks": [bm.to_dict() for bm in bookmarks],
        "failed_entries": [fe.to_dict() for fe in failed_entries],
    }

    with open(output_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)

    return ExportFileRecord(
        format="json",
        filename=output_path.name,
        path=str(output_path.resolve()),
        record_count=len(bookmarks),
        is_complete=metadata.is_complete,
    )


def export_xlsx(
    bookmarks: list[Bookmark],
    failed_entries: list[FailedEntry],
    metadata: CollectionMetadata,
    output_path: Path,
    *,
    is_sample: bool = False,
) -> ExportFileRecord:
    """Export bookmarks to styled XLSX preserving 19-digit post IDs as text strings."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "Bookmarks"

    header_fill = PatternFill(start_color="18181B", end_color="18181B", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=11, color="111827")
    link_font = Font(name="Calibri", size=11, color="1D4ED8", underline="single")
    wrap_top = Alignment(vertical="top", wrap_text=True)
    top_left = Alignment(vertical="top", horizontal="left")

    # Header row
    ws.append(EXPORT_COLUMNS)
    for col_idx in range(1, len(EXPORT_COLUMNS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center", horizontal="left")
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"

    # Bookmark rows
    for row_idx, bm in enumerate(bookmarks, start=2):
        row = _bookmark_to_flat_row(bm)
        for col_idx, col_name in enumerate(EXPORT_COLUMNS, start=1):
            cell = ws.cell(row=row_idx, column=col_idx)
            val = row[col_name]

            if col_name == "post_id":
                # Store explicitly as string to avoid Excel 15-digit float truncation
                cell.value = _sanitize_xlsx_text(val)
                cell.data_type = "s"
                cell.number_format = "@"
                cell.font = body_font
                cell.alignment = top_left
            elif col_name == "url":
                clean_url = _sanitize_xlsx_text(val)
                cell.value = clean_url
                if clean_url.startswith(("http://", "https://")):
                    cell.hyperlink = clean_url
                    cell.font = link_font
                else:
                    cell.font = body_font
                cell.alignment = top_left
            elif col_name in ("bookmark_order", "media_count"):
                cell.value = int(val)
                cell.font = body_font
                cell.alignment = top_left
            elif col_name == "is_long_post":
                cell.value = bool(val)
                cell.font = body_font
                cell.alignment = top_left
            elif col_name in ("text", "media_urls"):
                cell.value = _sanitize_xlsx_text(val)
                cell.font = body_font
                cell.alignment = wrap_top
            else:
                cell.value = _sanitize_xlsx_text(val)
                cell.font = body_font
                cell.alignment = top_left

    if bookmarks:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(EXPORT_COLUMNS))}{len(bookmarks) + 1}"

    column_widths = {
        "bookmark_order": 15,
        "post_id": 23,
        "url": 38,
        "author": 24,
        "username": 20,
        "text": 68,
        "published_at": 22,
        "media_urls": 46,
        "media_count": 13,
        "is_long_post": 13,
        "source": 12,
        "collected_at": 22,
    }
    for col_idx, col_name in enumerate(EXPORT_COLUMNS, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = column_widths.get(col_name, 18)

    # Sheet 2: Export Summary (explicit completeness & scope transparency)
    summary_ws = wb.create_sheet(title="Export Summary")
    summary_rows = [
        ("Application", f"Xport – X Bookmark Exporter v{__version__}"),
        ("Dataset Type", "SYNTHETIC SAMPLE DATA" if is_sample else "User Export"),
        ("Exported At (UTC)", utc_now_iso()),
        (
            "Export Completeness",
            "COMPLETE" if metadata.is_complete else "PARTIAL (INCOMPLETE)",
        ),
        ("Collection Status", metadata.status),
        ("Stop / Status Reason", metadata.stop_reason or metadata.status_message),
        ("Unique Bookmarks", len(bookmarks)),
        ("Duplicates Skipped", metadata.duplicates_skipped),
        ("Failed / Unavailable Entries", len(failed_entries)),
        ("Pages Loaded", metadata.pages_loaded),
        ("Data Scope", "X Bookmarks only (x.com/i/bookmarks). Browsing history excluded."),
        ("Media Handling", "Media URLs only. Local media-file downloads disabled by default."),
    ]
    summary_ws.append(["Field", "Value"])
    for col_idx in (1, 2):
        c = summary_ws.cell(row=1, column=col_idx)
        c.fill = header_fill
        c.font = header_font
    for field_name, field_val in summary_rows:
        summary_ws.append([field_name, _sanitize_xlsx_text(field_val)])
    summary_ws.column_dimensions["A"].width = 30
    summary_ws.column_dimensions["B"].width = 76

    # Sheet 3: Failed Entries (included whenever any entries failed or were tombstoned)
    if failed_entries:
        fail_ws = wb.create_sheet(title="Failed Entries")
        fail_headers = ["entry_id", "post_id", "reason", "detail", "recorded_at"]
        fail_ws.append(fail_headers)
        for col_idx in range(1, len(fail_headers) + 1):
            c = fail_ws.cell(row=1, column=col_idx)
            c.fill = header_fill
            c.font = header_font
        for fe in failed_entries:
            fail_ws.append([
                _sanitize_xlsx_text(fe.entry_id),
                _sanitize_xlsx_text(fe.post_id),
                _sanitize_xlsx_text(fe.reason),
                _sanitize_xlsx_text(fe.detail),
                _sanitize_xlsx_text(fe.recorded_at),
            ])
        fail_ws.column_dimensions["A"].width = 28
        fail_ws.column_dimensions["B"].width = 23
        fail_ws.column_dimensions["C"].width = 24
        fail_ws.column_dimensions["D"].width = 56
        fail_ws.column_dimensions["E"].width = 22

    wb.save(output_path)
    return ExportFileRecord(
        format="xlsx",
        filename=output_path.name,
        path=str(output_path.resolve()),
        record_count=len(bookmarks),
        is_complete=metadata.is_complete,
    )


def export_bookmarks(
    bookmarks: list[Bookmark],
    failed_entries: list[FailedEntry],
    metadata: CollectionMetadata,
    exports_dir: Path,
    fmt: str = "csv",
    *,
    prefix: str = "xport_bookmarks",
    is_sample: bool = False,
) -> list[ExportFileRecord]:
    """Export bookmarks in 'csv', 'xlsx', 'json', or 'all' format."""
    fmt_clean = fmt.strip().lower()
    if fmt_clean not in ("csv", "xlsx", "json", "all"):
        raise ValueError(f"Unsupported export format: {fmt}")

    exports_dir = Path(exports_dir)
    exports_dir.mkdir(parents=True, exist_ok=True)
    timestamp_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    formats = ["csv", "xlsx", "json"] if fmt_clean == "all" else [fmt_clean]
    results: list[ExportFileRecord] = []

    for target_fmt in formats:
        filename = _build_filename(prefix, target_fmt, metadata.is_complete, timestamp_tag)
        out_path = exports_dir / filename
        if target_fmt == "csv":
            results.append(export_csv(bookmarks, metadata, out_path))
        elif target_fmt == "xlsx":
            results.append(
                export_xlsx(bookmarks, failed_entries, metadata, out_path, is_sample=is_sample)
            )
        elif target_fmt == "json":
            results.append(
                export_json(bookmarks, failed_entries, metadata, out_path, is_sample=is_sample)
            )

    return results
