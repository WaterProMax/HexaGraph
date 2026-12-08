"""A loopback-only static preview that never serves dotfiles or source trees."""

from __future__ import annotations

import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


class PreviewHandler(SimpleHTTPRequestHandler):
    def send_head(self):
        root = Path(self.directory).resolve()
        parts = Path(unquote(urlsplit(self.path).path).lstrip("/")).parts
        target = (root / Path(*parts)).resolve()
        allowed = {".html", ".htm", ".js", ".mjs", ".css", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".wasm", ".mp4", ".webm", ".mp3"}
        if not target.is_relative_to(root) or any(part.startswith(".") or part in {"secrets", "node_modules", "runs", "environment"} for part in parts):
            self.send_error(403)
            return None
        if target.is_dir():
            target = (target / "index.html").resolve()
        if not target.is_relative_to(root) or target.suffix.lower() not in allowed:
            self.send_error(403)
            return None
        return super().send_head()

    def list_directory(self, path):
        self.send_error(403)
        return None


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    server = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), partial(PreviewHandler, directory=str(root)))
    server.serve_forever()
