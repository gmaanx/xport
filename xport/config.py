"""Local configuration for Xport – X Bookmark Exporter."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _default_base_dir() -> Path:
    return Path(__file__).resolve().parent.parent


@dataclass
class XportConfig:
    """Runtime settings. All paths stay strictly local to the user's machine."""

    base_dir: Path = field(default_factory=_default_base_dir)
    host: str = field(default_factory=lambda: os.environ.get("XPORT_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.environ.get("XPORT_PORT", "8765")))
    bookmarks_url: str = field(
        default_factory=lambda: os.environ.get(
            "XPORT_BOOKMARKS_URL", "https://x.com/i/bookmarks"
        )
    )
    data_dir: Path | None = None
    exports_dir: Path | None = None
    headless: bool = False
    scroll_delay_seconds: float = 1.6
    scroll_step_px: int = 1100
    max_idle_scrolls: int = 5
    loading_wait_seconds: float = 8.0
    max_auto_rate_limit_wait_seconds: int = 35
    max_rate_limit_retries: int = 2
    request_timeout_ms: int = 30000
    max_bookmarks: int | None = None

    def __post_init__(self) -> None:
        self.base_dir = Path(self.base_dir).resolve()
        if self.data_dir is None:
            env_data = os.environ.get("XPORT_DATA_DIR")
            self.data_dir = Path(env_data).resolve() if env_data else self.base_dir / ".xport_data"
        else:
            self.data_dir = Path(self.data_dir).resolve()

        if self.exports_dir is None:
            env_exports = os.environ.get("XPORT_EXPORTS_DIR")
            self.exports_dir = (
                Path(env_exports).resolve() if env_exports else self.base_dir / "exports"
            )
        else:
            self.exports_dir = Path(self.exports_dir).resolve()

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)

    @property
    def browser_profile_dir(self) -> Path:
        path = self.data_dir / "browser_profile"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def state_file(self) -> Path:
        return self.data_dir / "session_state.json"
