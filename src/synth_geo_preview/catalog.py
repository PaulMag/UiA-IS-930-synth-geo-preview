"""Demo data catalog: list contracts and show a preview when one has been generated.

    uv run catalog [--contracts contracts] [--out out] [--port 8000]

The page (catalog.html) is part of the package, not of the output folder. The server returns it at "/" and serves
preview files from the output folder. It builds "/index.json" from YAML files in the contract folder, so the
catalog works before any previews exist. Contract files are served directly from their source folder.
The ODCS contract id identifies dataset entries and preview bundles.
"""
import argparse
import functools
import http.server
import json
import os
import threading
from urllib.parse import unquote
import webbrowser
import yaml

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalog.html")


def contracts_by_id(contracts):
    records = {}
    for filename in sorted(os.listdir(contracts)):
        if not filename.lower().endswith((".yaml", ".yml")):
            continue
        path = os.path.join(contracts, filename)
        with open(path, encoding="utf-8") as f:
            contract = yaml.safe_load(f)
        if not isinstance(contract, dict):
            raise ValueError(f"{path} must contain a YAML object")
        key = contract.get("id")
        if not isinstance(key, str) or not key:
            raise ValueError(f"{path} must define a non-empty string id")
        if key in records:
            raise ValueError(f"multiple contract files have the same contract id: {key}")
        records[key] = {"path": path, "filename": filename, "contract": contract}
    return records


def catalog_contracts(contracts, out):
    entries = []
    records = contracts_by_id(contracts)
    for key in sorted(records):
        record = records[key]
        path, contract = record["path"], record["contract"]
        bundle = os.path.join(out, key)
        has_preview = os.path.isfile(os.path.join(bundle, "report.json"))
        snapshot = os.path.join(bundle, "contract.yaml")
        preview_outdated = False
        if has_preview:
            if not os.path.isfile(snapshot):
                preview_outdated = True
            else:
                with open(path, "rb") as source, open(snapshot, "rb") as generated:
                    preview_outdated = source.read() != generated.read()
        entries.append({"key": key, "filename": record["filename"], "name": contract.get("name") or key,
                        "has_preview": has_preview, "preview_outdated": preview_outdated})
    return entries


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, contracts_dir, **kwargs):
        self.contracts_dir = contracts_dir
        super().__init__(*args, **kwargs)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            with open(PAGE, "rb") as f:
                self._send(f.read(), "text/html; charset=utf-8")
        elif path == "/index.json":
            entries = catalog_contracts(self.contracts_dir, self.directory)
            self._send(json.dumps({"contracts": entries}).encode(), "application/json")
        elif path.startswith("/contracts/"):
            key = unquote(path[len("/contracts/"):])
            record = contracts_by_id(self.contracts_dir).get(key)
            if record is None:
                self.send_error(404, "Contract not found")
                return
            with open(record["path"], "rb") as f:
                self._send(f.read(), "application/yaml; charset=utf-8")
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
    ap = argparse.ArgumentParser(description="Serve the data-contract catalog with optional generated previews")
    ap.add_argument("--contracts", default="contracts")
    ap.add_argument("--out", default="out")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    if not os.path.isdir(args.contracts):
        raise SystemExit(f"{args.contracts} does not exist")
    entries = catalog_contracts(args.contracts, args.out)
    handler = functools.partial(Handler, directory=args.out, contracts_dir=args.contracts)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    url = f"http://127.0.0.1:{args.port}/"
    previews = sum(entry["has_preview"] for entry in entries)
    print(f"Serving {len(entries)} datasets ({previews} previews) from {args.contracts} and {args.out} at {url} (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=[url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
