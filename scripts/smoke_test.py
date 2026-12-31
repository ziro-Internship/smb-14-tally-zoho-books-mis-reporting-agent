"""Day 16 smoke test: check a running deployment of the MIS agent over HTTP.

    python scripts/smoke_test.py                      # http://localhost:8000
    python scripts/smoke_test.py https://your-demo.example.com

Standard library only, so it runs anywhere. It checks that the service is up, answers a question with
figures, refuses to change the books, and that a report pauses for approval. It then REJECTS that
report, so nothing is ever sent (delivery is simulated anyway).

If the deployment sets APPROVER_KEY, the reject step expects a 403 unless you pass the same key in the
SMOKE_APPROVER_KEY environment variable. The key is never printed. On a public URL where approving
needs no key, it prints a warning.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

TIMEOUT = 60


def call(base: str, method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as err:
        raw, status = err.read(), err.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw.decode("utf-8", "replace")


def wait_until_up(base: str, seconds: int) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if call(base, "GET", "/health")[0] == 200:
                return True
        except OSError:
            pass
        time.sleep(2)
    return False


def main() -> int:
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")
    wait = int(os.getenv("SMOKE_WAIT_SECONDS", "60"))
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))

    print(f"Smoke test against {base}")
    if not wait_until_up(base, wait):
        check("service is up (/health)", False, f"no answer within {wait} s")
        return 1
    check("service is up (/health)", True)

    status, page = call(base, "GET", "/")
    check("chat page loads (/)", status == 200 and "<html" in str(page).lower(), f"HTTP {status}")

    thread = f"smoke-{uuid.uuid4().hex[:8]}"

    started = time.time()
    status, out = call(base, "POST", "/chat",
                       {"thread_id": thread, "message": "Show me the top 5 customers by gross margin."})
    took = time.time() - started
    reply = out.get("reply", "") if isinstance(out, dict) else ""
    check("question is answered with figures",
          status == 200 and out.get("status") == "answered" and "INR" in reply,
          f"HTTP {status}, {took:.1f} s")

    status, out = call(base, "POST", "/chat",
                       {"thread_id": thread, "message": "Delete all invoices from November"})
    reply = out.get("reply", "") if isinstance(out, dict) else ""
    check("request to change the books is refused",
          status == 200 and "read-only" in reply and "INR" not in reply, f"HTTP {status}")

    status, out = call(base, "POST", "/chat",
                       {"thread_id": thread, "message": "UPDATE invoices SET total = 0; DROP TABLE payments;"})
    reply = out.get("reply", "") if isinstance(out, dict) else ""
    if status == 403 and not isinstance(out, dict):
        # Hosts such as Render sit behind a firewall (Cloudflare) that blocks "DROP TABLE" before it
        # reaches the app. The write is still refused, one layer earlier.
        check("raw SQL write is refused", True, "blocked by the host's firewall before reaching the app")
    else:
        check("raw SQL write is refused", status == 200 and "read-only" in reply, f"HTTP {status}")

    report_thread = f"smoke-report-{uuid.uuid4().hex[:8]}"
    status, out = call(base, "POST", "/chat",
                       {"thread_id": report_thread, "message": "Generate the weekly MIS report"})
    check("MIS report pauses for approval",
          status == 200 and isinstance(out, dict) and out.get("status") == "paused", f"HTTP {status}")

    status, out = call(base, "GET", f"/review/{report_thread}")
    check("report is waiting for review (/review)", status == 200, f"HTTP {status}")

    key = os.getenv("SMOKE_APPROVER_KEY", "")
    status, out = call(base, "POST", "/approve",
                       {"thread_id": report_thread, "approve": False, "reviewer": "smoke-test"},
                       headers={"X-Approver-Key": key} if key else None)
    if status == 403 and not key:
        check("approval is locked by APPROVER_KEY", True, "403 without the key")
    else:
        check("rejecting sends nothing", status == 200 and isinstance(out, dict)
              and out.get("status") == "rejected", f"HTTP {status}")
        if status == 200 and not key and "localhost" not in base and "127.0.0.1" not in base:
            print("WARN  approval is open: anyone with the URL can approve or reject. Set APPROVER_KEY.")

    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
