"""Demo data catalog: one page that shows every preview found in the output folder.

    uv run serve [--out out] [--port 8000]

The page (catalog.html) is part of the package, not of the output folder. The server returns it at "/" and serves
the output folder for everything else. Browsers cannot list a folder, so the server also answers "/index.json" with
the list of contract folders (those containing a report.json). A server is needed because browsers block fetch() on
file:// pages.
"""
import argparse
import functools
import http.server
import json
import os
import threading
import webbrowser

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalog.html")


def contract_ids(out):
    return sorted(d for d in os.listdir(out) if os.path.isfile(os.path.join(out, d, "report.json")))


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            with open(PAGE, "rb") as f:
                self._send(f.read(), "text/html; charset=utf-8")
        elif path == "/index.json":
            self._send(json.dumps({"contracts": contract_ids(self.directory)}).encode(), "application/json")
        else:
            super().do_GET()

    def _send(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)


def main():
    ap = argparse.ArgumentParser(description="Serve the preview catalog from the output folder")
    ap.add_argument("--out", default="out")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    if not os.path.isdir(args.out):
        raise SystemExit(f"{args.out} does not exist; run `uv run generate` first")
    handler = functools.partial(Handler, directory=args.out)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Serving {len(contract_ids(args.out))} previews from {args.out} at {url} (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=[url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
