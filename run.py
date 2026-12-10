"""Simple local launcher for Xport – X Bookmark Exporter."""

from __future__ import annotations

import argparse
import threading
import time
import webbrowser

import uvicorn

from xport.config import XportConfig
from xport.server import create_app


def _open_browser_when_ready(url: str, delay_seconds: float = 1.2) -> None:
    def _worker() -> None:
        time.sleep(delay_seconds)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Launch Xport – X Bookmark Exporter local web interface."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Local port (default: 8765)")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Start server without automatically opening your default browser.",
    )
    args = parser.parse_args()

    config = XportConfig(host=args.host, port=args.port)
    app = create_app(config)
    url = f"http://{config.host}:{config.port}"

    print("=" * 60)
    print("  Xport – X Bookmark Exporter")
    print(f"  Local UI: {url}")
    print(f"  Exports:  {config.exports_dir}")
    print("  Privacy:  100% local loopback only. Press Ctrl+C to stop.")
    print("=" * 60)

    if not args.no_browser:
        _open_browser_when_ready(url)

    uvicorn.run(app, host=config.host, port=config.port, log_level="warning")


if __name__ == "__main__":
    main()
