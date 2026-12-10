import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "start_quick_tunnel.py"


class QuickTunnelTests(unittest.TestCase):
    def fake_cloudflared(self, directory: Path, body: str) -> None:
        executable = directory / "cloudflared"
        executable.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(body))
        executable.chmod(0o755)

    def run_tunnel(self, directory: Path):
        env = os.environ | {"PATH": str(directory) + os.pathsep + os.environ["PATH"]}
        return subprocess.run([
            sys.executable, str(SCRIPT), "--local-url", "http://127.0.0.1:8765",
            "--attempts", "2", "--wait-seconds", "0.4", "--poll-seconds", "0.02",
            "--url-file", str(directory / "url"), "--pid-file", str(directory / "pid"),
            "--log-dir", str(directory / "logs"), "--diagnostics", str(directory / "diagnostics"),
        ], env=env, text=True, capture_output=True)

    def test_retries_with_http2_and_keeps_url_out_of_output(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            self.fake_cloudflared(directory, """
                import sys, time
                if '--protocol' in sys.argv:
                    print('INF route https://AbC-123.trycloudflare.com established', flush=True)
                    time.sleep(5)
                else:
                    print('ERR quic unreachable', flush=True)
                    raise SystemExit(1)
            """)
            result = self.run_tunnel(directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((directory / "url").read_text(), "https://abc-123.trycloudflare.com\n")
            self.assertEqual((directory / "pid").stat().st_mode & 0o777, 0o600)
            self.assertNotIn("trycloudflare", result.stdout + result.stderr)
            os.kill(int((directory / "pid").read_text()), signal.SIGTERM)

    def test_failure_records_sanitized_diagnostics(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            self.fake_cloudflared(directory, """
                print('ERR upstream https://secret-1.trycloudflare.com unavailable', flush=True)
                raise SystemExit(1)
            """)
            result = self.run_tunnel(directory)
            self.assertEqual(result.returncode, 1)
            diagnostic = (directory / "diagnostics").read_text()
            self.assertIn("transport=http2", diagnostic)
            self.assertIn("[quick-tunnel-url]", diagnostic)
            self.assertNotIn("secret-1.trycloudflare.com", diagnostic)
