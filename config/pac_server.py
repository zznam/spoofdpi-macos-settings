"""Minimal localhost-only HTTP server for proxy.pac."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PAC_PATH = Path(__file__).with_name("proxy.pac")


class PacHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.headers.get("Host", "").partition(":")[0].lower() not in ("127.0.0.1", "localhost"):
            self.send_error(403)
            return
        if self.path not in ("/proxy.pac", "/"):
            self.send_response(404)
            self.end_headers()
            return
        data = PAC_PATH.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ns-proxy-autoconfig")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 18081), PacHandler).serve_forever()
