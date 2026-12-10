"""Local-only FastAPI server powering the Xport web interface."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from xport import __version__
from xport.collector import BookmarkCollector
from xport.config import XportConfig
from xport.exporters import export_bookmarks
from xport.store import BookmarkStore

STATIC_DIR = Path(__file__).resolve().parent / "static"


class StartCollectionRequest(BaseModel):
    resume: bool = True


class ResetSessionRequest(BaseModel):
    clear_browser_profile: bool = False


class ExportRequest(BaseModel):
    format: str = "csv"


def create_app(
    config: XportConfig | None = None,
    *,
    store: BookmarkStore | None = None,
    collector: BookmarkCollector | None = None,
    manage_collector_lifecycle: bool = True,
) -> FastAPI:
    """Build the local Xport FastAPI application (loopback-only)."""
    cfg = config or XportConfig()
    bm_store = store or BookmarkStore(cfg.state_file)
    bm_collector = collector or BookmarkCollector(cfg, bm_store)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if manage_collector_lifecycle:
            bm_collector.shutdown()

    app = FastAPI(
        title="Xport – X Bookmark Exporter",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    app.state.config = cfg
    app.state.store = bm_store
    app.state.collector = bm_collector

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_path = STATIC_DIR / "index.html"
        return HTMLResponse(content=html_path.read_text(encoding="utf-8"))

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        snap = bm_store.get_snapshot()
        snap["is_collecting"] = bm_collector.is_collecting
        snap["app_version"] = __version__
        snap["exports_dir"] = str(cfg.exports_dir)
        snap["bookmarks_url"] = cfg.bookmarks_url
        return snap

    @app.get("/api/bookmarks")
    def list_bookmarks(
        q: str = Query(default="", max_length=200),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=25, ge=1, le=200),
    ) -> dict[str, Any]:
        all_bookmarks = bm_store.get_bookmarks()
        failed_entries = bm_store.get_failed_entries()
        query_lower = q.strip().lower()

        if query_lower:
            filtered = [
                bm
                for bm in all_bookmarks
                if query_lower in bm.text.lower()
                or query_lower in bm.author.lower()
                or query_lower in bm.username.lower()
                or query_lower in bm.post_id.lower()
            ]
        else:
            filtered = all_bookmarks

        page_items = filtered[offset : offset + limit]
        return {
            "total": len(all_bookmarks),
            "filtered_total": len(filtered),
            "offset": offset,
            "limit": limit,
            "items": [bm.to_dict() for bm in page_items],
            "failed_entries": [fe.to_dict() for fe in failed_entries],
        }

    @app.post("/api/auth/open")
    def open_sign_in() -> dict[str, Any]:
        snap = bm_collector.open_sign_in()
        snap["is_collecting"] = bm_collector.is_collecting
        return snap

    @app.post("/api/auth/check")
    def check_auth() -> dict[str, Any]:
        snap = bm_collector.check_auth_state()
        snap["is_collecting"] = bm_collector.is_collecting
        return snap

    @app.post("/api/collection/start")
    def start_collection(body: StartCollectionRequest) -> dict[str, Any]:
        snap = bm_collector.start_collection(resume=body.resume)
        snap["is_collecting"] = bm_collector.is_collecting
        return snap

    @app.post("/api/collection/pause")
    def pause_collection() -> dict[str, Any]:
        snap = bm_collector.pause_collection()
        snap["is_collecting"] = bm_collector.is_collecting
        return snap

    @app.post("/api/collection/retry")
    def retry_collection() -> dict[str, Any]:
        snap = bm_collector.start_collection(resume=True)
        snap["is_collecting"] = bm_collector.is_collecting
        return snap

    @app.post("/api/collection/reset")
    def reset_session(body: ResetSessionRequest) -> dict[str, Any]:
        snap = bm_collector.reset_session(clear_browser_profile=body.clear_browser_profile)
        snap["is_collecting"] = bm_collector.is_collecting
        return snap

    @app.post("/api/export")
    def run_export(body: ExportRequest) -> dict[str, Any]:
        if bm_collector.is_collecting:
            raise HTTPException(
                status_code=409,
                detail="Collection is currently running. Pause or wait for completion before exporting.",
            )

        bookmarks = bm_store.get_bookmarks()
        failed_entries = bm_store.get_failed_entries()
        meta = bm_store.get_metadata()

        if len(bookmarks) == 0 and not meta.is_complete:
            raise HTTPException(
                status_code=400,
                detail="No bookmarks collected yet. Sign in to X and start collection first.",
            )

        try:
            records = export_bookmarks(
                bookmarks=bookmarks,
                failed_entries=failed_entries,
                metadata=meta,
                exports_dir=cfg.exports_dir,
                fmt=body.format,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        file_dicts = [
            {
                **rec.to_dict(),
                "download_url": f"/api/exports/{rec.filename}",
            }
            for rec in records
        ]

        completeness_word = "COMPLETE" if meta.is_complete else "PARTIAL (incomplete)"
        names = ", ".join(r.filename for r in records)
        export_status_msg = (
            f"Exported {len(bookmarks)} bookmarks [{completeness_word}] to {names}"
        )
        bm_store.update_metadata(
            last_export_status=export_status_msg,
            last_export_files=file_dicts,
        )

        return {
            "status": "ok",
            "is_complete": meta.is_complete,
            "completeness_label": "COMPLETE" if meta.is_complete else "PARTIAL",
            "message": export_status_msg,
            "files": file_dicts,
            "exports_dir": str(cfg.exports_dir),
        }

    @app.get("/api/exports/{filename}")
    def download_export(filename: str) -> FileResponse:
        # Strict path safety: prevent directory traversal
        if "/" in filename or "\\" in filename or ".." in filename:
            raise HTTPException(status_code=400, detail="Invalid filename.")
        target = (cfg.exports_dir / filename).resolve()
        exports_root = cfg.exports_dir.resolve()
        if exports_root not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="Export file not found.")
        return FileResponse(path=str(target), filename=target.name)

    return app
