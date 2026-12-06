import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import nest_asyncio

nest_asyncio.apply()

import bot as mm_bot


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

    def log_message(self, format, *args):
        return


def start_health_server() -> None:
    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()


def main() -> None:
    health_thread = threading.Thread(target=start_health_server, daemon=True)
    health_thread.start()
    mm_bot.main()


if __name__ == "__main__":
    main()
