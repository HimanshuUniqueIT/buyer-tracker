"""Buyer Tracker demo server: serves this folder (demo at /v2/) and the Ask your data API at /api/ask.
Run: python3 ask_server.py   then open http://127.0.0.1:4900/v2/"""
import os, sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from functools import partial
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "api"))
import ask as api

class H(SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        if self.path != "/api/ask":
            return self.send_error(404)
        api.handler.do_POST(self)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 4900))
    print(f"Buyer Tracker on http://127.0.0.1:{port}/v2/", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), partial(H, directory=HERE)).serve_forever()
