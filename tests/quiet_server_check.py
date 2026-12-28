"""QuietHTTPServer (terminal/quiet_server.py): serves, sleeps while idle, stops at once.

python tests/quiet_server_check.py
"""
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from terminal.quiet_server import QuietHTTPServer  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


class Counting(QuietHTTPServer):
    beats = 0

    def service_actions(self):   # once per turn of serve_forever
        self.beats += 1


server = Counting(("127.0.0.1", 0), Handler)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
url = f"http://127.0.0.1:{server.server_address[1]}/"
for _ in range(3):
    assert urllib.request.urlopen(url, timeout=5).read() == b"ok"

time.sleep(0.3)
beats = server.beats
time.sleep(1.5)
assert server.beats == beats, f"woke {server.beats - beats}x with nobody calling"

started = time.perf_counter()
server.shutdown()
thread.join(5)
took = time.perf_counter() - started
server.server_close()
assert not thread.is_alive() and took < 3, took
print(f"quiet_server: ok (stopped in {took * 1000:.0f} ms)")
