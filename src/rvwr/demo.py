"""Loopback HTTP preview of the review UI, serving only bundled sample assets."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import sys
from urllib.parse import urlsplit
import webbrowser


ASSETS = {
    "/demo/": ("index.html", "text/html"),
    "/demo/review.css": ("review.css", "text/css"),
    "/demo/review.js": ("review.js", "text/javascript"),
    "/demo/demo-data.js": ("demo-data.js", "text/javascript"),
    "/demo/icon.svg": ("icon.svg", "image/svg+xml"),
}


class DemoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/", "/demo"):
            self.send_response(302)
            self.send_header("Location", "/demo/")
            self.end_headers()
            return
        asset = ASSETS.get(path)
        if asset is None:
            self.send_error(404)
            return
        name, mime = asset
        body = files("rvwr").joinpath("web", name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def serve(port, open_browser):
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), DemoHandler)
    except OSError as error:
        print(f"rvwr: could not start demo on port {port}: {error}. Try --port 0 for a free port.", file=sys.stderr)
        return 3
    with server:
        url = f"http://127.0.0.1:{server.server_port}/demo/"
        print(url, flush=True)
        if open_browser:
            try:
                if not webbrowser.open(url):
                    print("Open the printed demo URL in your browser.", file=sys.stderr)
            except (OSError, webbrowser.Error) as error:
                print(f"Open the printed demo URL in your browser: {error}", file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
