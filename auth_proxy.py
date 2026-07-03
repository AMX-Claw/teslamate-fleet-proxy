#!/usr/bin/env python3
"""Tesla auth proxy for TeslaMate (Fleet API era).

TeslaMate v4.x sends token refresh requests with client_id="ownerapi",
which auth.tesla.com no longer accepts for Fleet API accounts (404/401).
This tiny proxy sits between TeslaMate and auth.tesla.com and rewrites
the client_id to YOUR Fleet API developer app's client_id, forwarding
everything else untouched.

Point TeslaMate at it via docker-compose:
    TESLA_AUTH_HOST=http://<host-running-this-proxy>:8765
    TESLA_AUTH_PATH=/oauth2/v3

Config (env vars):
    TESLA_CLIENT_ID   required - your Fleet API app client id
    AUTH_PROXY_PORT   optional - listen port (default 8765)
"""
from http.server import HTTPServer, BaseHTTPRequestHandler
import urllib.request, urllib.parse, ssl, json, os, sys

CID = os.environ.get("TESLA_CLIENT_ID")
PORT = int(os.environ.get("AUTH_PROXY_PORT", "8765"))

if not CID:
    sys.exit("TESLA_CLIENT_ID env var is required (your Fleet API app client id)")


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        ct = self.headers.get("Content-Type", "")
        print(f"REQ path={self.path} ct={ct}", flush=True)

        if "json" in ct:
            d = json.loads(body)
            old = d.get("client_id", "")
            d["client_id"] = CID
            if old and old != CID:
                print(f"FIX cid={old[:15]} (json)", flush=True)
            elif not old:
                print("ADD cid (json, was missing)", flush=True)
            nb = json.dumps(d).encode()
            fwd_ct = "application/json"
        else:
            p = urllib.parse.parse_qs(body.decode(), keep_blank_values=True)
            old = p.get("client_id", [""])[0]
            p["client_id"] = [CID]
            if old and old != CID:
                print(f"FIX cid={old[:15]} (form)", flush=True)
            elif not old:
                print("ADD cid (form, was missing)", flush=True)
            nb = urllib.parse.urlencode({k: v[0] for k, v in p.items()}).encode()
            fwd_ct = "application/x-www-form-urlencoded"

        rq = urllib.request.Request("https://auth.tesla.com" + self.path, data=nb, method="POST")
        rq.add_header("Content-Type", fwd_ct)
        try:
            r = urllib.request.urlopen(rq, context=ssl.create_default_context(), timeout=30)
            d = r.read()
            print(f"OK {r.status} len={len(d)}", flush=True)
            self.send_response(r.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(d)))
            self.end_headers()
            self.wfile.write(d)
        except urllib.error.HTTPError as e:
            d = e.read()
            print(f"ERR {e.code} {d[:200]}", flush=True)
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(d)))
            self.end_headers()
            self.wfile.write(d)

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    s = HTTPServer(("0.0.0.0", PORT), H)
    s.allow_reuse_address = True
    print(f"auth proxy listening on :{PORT}", flush=True)
    s.serve_forever()
