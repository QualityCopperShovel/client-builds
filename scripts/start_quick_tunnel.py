#!/usr/bin/env python3
"""Start a bounded Cloudflare Quick Tunnel without exposing its handoff URL in logs.

The URL is written only to a caller-provided mode-0600 file.  Failed attempts
leave sanitized diagnostics so a hosted-Mac session can distinguish a Cloudflare
connection failure from a relay or URL-parsing failure.
"""
import argparse
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path


URL_RE = re.compile(r"https://([a-z0-9-]+\.trycloudflare\.com)\b", re.I)


def redact(value: str) -> str:
    return URL_RE.sub("https://[quick-tunnel-url]", value)


def read_url(log: Path) -> str | None:
    if not log.exists():
        return None
    for line in log.read_text(errors="replace").splitlines():
        # Error reports sometimes quote a URL; they are not a successful route.
        if re.search(r"\b(err|error|failed)\b", line, re.I):
            continue
        match = URL_RE.search(line)
        if not match:
            continue
        host = match.group(1).lower()
        # Keep the handoff constrained to Cloudflare's ephemeral Quick Tunnel host.
        if re.fullmatch(r"[a-z0-9-]+\.trycloudflare\.com", host):
            return "https://" + host
    return None


def stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--local-url", required=True)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--wait-seconds", type=float, default=45)
    parser.add_argument("--poll-seconds", type=float, default=1)
    parser.add_argument("--url-file", required=True)
    parser.add_argument("--pid-file", required=True)
    parser.add_argument("--log-dir", required=True)
    parser.add_argument("--diagnostics", required=True)
    args = parser.parse_args()
    if args.attempts < 1 or args.wait_seconds <= 0 or args.poll_seconds <= 0:
        parser.error("attempts, wait-seconds, and poll-seconds must be positive")

    url_file, pid_file = Path(args.url_file), Path(args.pid_file)
    log_dir, diagnostics = Path(args.log_dir), Path(args.diagnostics)
    log_dir.mkdir(parents=True, exist_ok=True)
    diagnostics.parent.mkdir(parents=True, exist_ok=True)
    # Automatic transport is the normal path. HTTP/2 is a secure fallback when
    # the hosted runner cannot establish the default QUIC connection.
    transports = [None, "http2", None]
    reports: list[str] = []
    for attempt in range(args.attempts):
        transport = transports[attempt % len(transports)]
        log = log_dir / f"attempt-{attempt + 1}.log"
        command = ["cloudflared", "tunnel", "--no-autoupdate", "--url", args.local_url]
        if transport:
            command.extend(["--protocol", transport])
        with log.open("wb") as stream:
            process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + args.wait_seconds
        while time.monotonic() < deadline:
            url = read_url(log)
            if url:
                url_file.write_text(url + "\n")
                os.chmod(url_file, 0o600)
                pid_file.write_text(str(process.pid) + "\n")
                os.chmod(pid_file, 0o600)
                return 0
            if process.poll() is not None:
                break
            time.sleep(args.poll_seconds)
        exit_code = process.poll()
        stop(process)
        tail = log.read_text(errors="replace")[-2000:] if log.exists() else "no cloudflared output"
        reports.append(f"attempt={attempt + 1} transport={transport or 'auto'} exit={exit_code}\n{redact(tail)}")

    diagnostics.write_text("\n\n".join(reports) + "\n")
    os.chmod(diagnostics, 0o600)
    print("cloudflared did not establish a Quick Tunnel; see sanitized tunnel diagnostics", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
