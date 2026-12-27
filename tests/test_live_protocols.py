"""Live protocol tests: zlib FlateDecode compressed PDF reading & real SMTP socket wire protocol."""

import os
import socket
import sys
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.computer import extract_document
from aro_core.email_io import send_email


def _build_compressed_pdf(path: Path, lines: list[str]) -> None:
    """Create a real /FlateDecode zlib-compressed PDF 1.4 file."""
    raw_ops = "BT\n/F1 12 Tf\n50 750 Td\n" + "\n".join(f"({ln}) Tj\n0 -14 Td" for ln in lines) + "\nET"
    compressed = zlib.compress(raw_ops.encode("latin-1"))
    pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R >> endobj\n"
        + f"4 0 obj << /Filter /FlateDecode /Length {len(compressed)} >> stream\n".encode("ascii")
        + compressed
        + b"\nendstream endobj\n%%EOF\n"
    )
    path.write_bytes(pdf)


class _MiniSMTPServer:
    """Minimal real TCP SMTP server to verify wire protocol, STARTTLS-free plain test, and threading headers."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(1)
        self.received_data = b""
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _serve(self) -> None:
        try:
            conn, _ = self.sock.accept()
            with conn:
                conn.sendall(b"220 localhost MiniSMTP ready\r\n")
                buf = b""
                in_data = False
                while True:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    if in_data:
                        if b"\r\n.\r\n" in buf:
                            body, buf = buf.split(b"\r\n.\r\n", 1)
                            self.received_data = body
                            in_data = False
                            conn.sendall(b"250 OK queued\r\n")
                        continue
                    while b"\r\n" in buf:
                        line, buf = buf.split(b"\r\n", 1)
                        cmd = line.decode("ascii", errors="ignore").upper()
                        if cmd.startswith("EHLO") or cmd.startswith("HELO"):
                            conn.sendall(b"250-localhost\r\n250 AUTH PLAIN\r\n")
                        elif cmd.startswith("STARTTLS"):
                            conn.sendall(b"454 TLS not available\r\n")
                        elif cmd.startswith("AUTH"):
                            conn.sendall(b"235 Auth ok\r\n")
                        elif cmd.startswith("MAIL FROM") or cmd.startswith("RCPT TO"):
                            conn.sendall(b"250 OK\r\n")
                        elif cmd.startswith("DATA"):
                            in_data = True
                            conn.sendall(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                            break
                        elif cmd.startswith("QUIT"):
                            conn.sendall(b"221 Bye\r\n")
                            return
                        else:
                            conn.sendall(b"250 OK\r\n")
        finally:
            self.sock.close()


class TestLiveProtocols(unittest.TestCase):
    def test_flatedecode_compressed_pdf_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "compressed.pdf"
            _build_compressed_pdf(pdf_path, ["Compressed Report 2026", "Total Profit: $98,400"])
            doc = extract_document(pdf_path)
            self.assertEqual(doc["format"], "pdf")
            self.assertEqual(doc["extractor"], "stdlib-flate")
            self.assertIn("Compressed Report 2026", doc["text"])
            self.assertIn("98,400", doc["text"])

    def test_smtp_wire_protocol_and_threading_headers(self) -> None:
        srv = _MiniSMTPServer()
        srv.start()
        env = {
            "SMTP_HOST": "127.0.0.1",
            "SMTP_PORT": str(srv.port),
            "SMTP_USER": "aro@localhost",
            "SMTP_PASSWORD": "test-password",
            "SMTP_FROM": "aro@localhost",
        }
        with patch.dict(os.environ, env, clear=False), patch("smtplib.SMTP.starttls", return_value=(220, b"ok")):
            res = send_email(
                "owner@example.com",
                "Project Update",
                "Namaste! Kaam done hai.",
                in_reply_to="<msg-123@example.com>",
            )
        srv._thread.join(timeout=3)
        self.assertTrue(res["ok"])
        self.assertEqual(res["subject"], "Re: Project Update")
        wire = srv.received_data.decode("utf-8", errors="replace")
        self.assertIn("In-Reply-To: <msg-123@example.com>", wire)
        self.assertIn("References: <msg-123@example.com>", wire)
        self.assertIn("Namaste", wire)


if __name__ == "__main__":
    unittest.main()
