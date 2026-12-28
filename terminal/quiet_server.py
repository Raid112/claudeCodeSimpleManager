"""
ThreadingHTTPServer without the heartbeat.

serve_forever() wakes twice a second to see whether shutdown() was called. The gateway and the mod
bridge serve for as long as the app is open, so that is a wakeup every quarter of a second to
notice something that happens once. This one sleeps until a connection comes, and shutdown()
makes one.
"""

import socket
import threading
from http.server import ThreadingHTTPServer


class QuietHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def serve_forever(self, poll_interval: float = 3600.0) -> None:
        super().serve_forever(poll_interval)

    def shutdown(self) -> None:
        stopped = threading.Event()
        threading.Thread(target=self._knock, args=(stopped,), daemon=True).start()
        try:
            super().shutdown()
        finally:
            stopped.set()

    def _knock(self, stopped: threading.Event) -> None:
        while not stopped.wait(0.01):
            try:
                socket.create_connection(self.server_address[:2], timeout=1).close()
            except OSError:
                pass
