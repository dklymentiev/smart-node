"""A client per call must not read the CA bundle per call.

30 people at once: three quarters of the CPU of brin, one event loop for everybody, went
into loading the certificate file again for each plain http call to a neighbour service."""
import re
import ssl
import unittest
from pathlib import Path

import httpx

from core.tls import TLS

BRIN = Path(__file__).resolve().parents[1]
SERVED = [BRIN / "main.py", BRIN / "runner.py", BRIN / "mcp_server.py",
          *sorted((BRIN / "core").glob("*.py")), *sorted((BRIN / "services").glob("*.py"))]


class OneSetOfCertificates(unittest.TestCase):
    def test_every_client_names_its_certificates(self):
        bare = []
        for f in SERVED:
            text = f.read_text()
            for m in re.finditer(r"httpx\.AsyncClient\(\s*(\S*)", text):
                if not m[1].startswith(("verify=TLS", "transport=")) and "verify=False" not in text[m.start():m.start() + 90]:
                    bare.append(f"{f.name}:{text[:m.start()].count(chr(10)) + 1}")
        self.assertEqual(bare, [], "give it verify=TLS (core/tls.py)")

    def test_a_client_with_them_reads_no_file(self):
        loaded = []
        real = ssl.SSLContext.load_verify_locations
        ssl.SSLContext.load_verify_locations = lambda self, *a, **k: (loaded.append(1), real(self, *a, **k))[1]
        try:
            httpx.AsyncClient(verify=TLS, timeout=1)
            self.assertEqual(loaded, [])
        finally:
            ssl.SSLContext.load_verify_locations = real

    def test_https_is_still_checked(self):
        self.assertEqual(TLS.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(TLS.check_hostname)


if __name__ == "__main__":
    unittest.main()
