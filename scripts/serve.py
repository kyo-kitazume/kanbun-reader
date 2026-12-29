#!/usr/bin/env python3
"""
iPhone Safari 対応（HTTP Range リクエスト対応）の軽量ローカルサーバー。
同じWi-Fi内のiPhoneからそのままアクセスして音声再生・シークができます。

使い方:
  python3 scripts/serve.py
"""

import argparse
import functools
import http.server
import os
import re
import socket
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


class RangeHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    """iOS Safari の <audio> シーク・再生に必須の Byte-Range 応答に対応するハンドラ。"""

    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".m4a": "audio/mp4",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".webmanifest": "application/manifest+json",
    }

    def send_head(self):
        range_header = self.headers.get("Range")
        if not range_header:
            return super().send_head()

        path = self.translate_path(self.path)
        if os.path.isdir(path) or not os.path.exists(path):
            return super().send_head()

        match = re.match(r"bytes=(\d*)-(\d*)", range_header)
        if not match:
            return super().send_head()

        file_size = os.path.getsize(path)
        start_str, end_str = match.groups()
        start = int(start_str) if start_str else 0
        end = int(end_str) if end_str else file_size - 1
        end = min(end, file_size - 1)

        if start > end or start >= file_size:
            self.send_error(416, "Requested Range Not Satisfiable")
            return None

        length = end - start + 1
        f = open(path, "rb")
        f.seek(start)

        self.send_response(206)
        self.send_header("Content-type", self.guess_type(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        self._range_remaining = length
        return f

    def copyfile(self, source, outputfile):
        remaining = getattr(self, "_range_remaining", None)
        if remaining is None:
            return super().copyfile(source, outputfile)
        self._range_remaining = None
        buf_size = 64 * 1024
        while remaining > 0:
            chunk = source.read(min(buf_size, remaining))
            if not chunk:
                break
            outputfile.write(chunk)
            remaining -= len(chunk)

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def main() -> None:
    parser = argparse.ArgumentParser(description="漢文ポッドキャスト・リーダー用ローカルサーバー")
    parser.add_argument("--port", type=int, default=8080, help="ポート番号（既定: 8080）")
    args = parser.parse_args()

    handler = functools.partial(RangeHTTPRequestHandler, directory=str(ROOT_DIR))
    server = http.server.ThreadingHTTPServer(("0.0.0.0", args.port), handler)
    lan_ip = get_lan_ip()

    print("📚 漢文ポッドキャスト・リーダー サーバー起動中")
    print(f"  [ビジネス古典（お父さん用）]")
    print(f"    Mac    : http://localhost:{args.port}/")
    print(f"    スマホ : http://{lan_ip}:{args.port}/")
    print(f"  [漢文スタート（娘さん用）]")
    print(f"    Mac    : http://localhost:{args.port}/student.html")
    print(f"    スマホ : http://{lan_ip}:{args.port}/student.html")
    print("  （同じ Wi-Fi に繋がっていればそのまま開けます。終了は Ctrl+C）")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nサーバーを終了しました。")


if __name__ == "__main__":
    main()
