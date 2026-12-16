#!/usr/bin/env python3
"""Servidor estatico do painel SAR do VPS, SOMENTE 127.0.0.1:8080.

Acesso do Allan via tunel SSH local no OptiPlex (<optiplex-lan>:8081).
/health.json expoe o estado Confluent para o watcher do OptiPlex.
GET / e /index.html sao servidos explicitamente (nunca 404): se o
index.html ainda nao existir, tenta gerar na hora e, em ultimo caso,
devolve pagina placeholder 200 com refresh.
"""
import json
import os
import subprocess
import sys
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse

DASH_DIR = "/home/allan/sar_dashboard"
PORT = 8080

PLACEHOLDER = (
    b"<!DOCTYPE html><html lang=\"pt-br\"><head><meta charset=\"utf-8\">"
    b"<meta http-equiv=\"refresh\" content=\"10\">"
    b"<title>NOC - skyline-vps</title></head><body>"
    b"<p>Gerando painel SAR do VPS, recarrega em instantes...</p>"
    b"</body></html>"
)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DASH_DIR, **kwargs)

    def _send(self, code, data, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _serve_index(self):
        index = os.path.join(DASH_DIR, "index.html")
        try:
            data = open(index, "rb").read()
            if data:
                self._send(200, data, "text/html; charset=utf-8")
                return
        except Exception:
            pass
        # index ausente/vazio: tenta gerar agora, depois reler
        try:
            subprocess.run(
                [sys.executable, os.path.join(DASH_DIR, "generate_sar.py")],
                timeout=60, check=False,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            data = open(index, "rb").read()
            if data:
                self._send(200, data, "text/html; charset=utf-8")
                return
        except Exception:
            pass
        self._send(200, PLACEHOLDER, "text/html; charset=utf-8")

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._serve_index()
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        if path == "/health.json":
            try:
                data = open(os.path.join(DASH_DIR, "confluent_health.json"), "rb").read()
                code = 200
            except Exception:
                data = json.dumps({"status": "unknown", "detail": "sem check ainda"}).encode()
                code = 503
            self._send(code, data, "application/json")
            return
        super().do_GET()

    do_HEAD = do_GET

    def log_message(self, fmt, *args):
        return


def main():
    os.chdir(DASH_DIR)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
