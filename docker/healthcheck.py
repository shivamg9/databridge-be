"""Container health check: GET /api/v1/health/ (database reachable). Exit 0 when healthy."""

import os
import sys
import urllib.request

port = os.environ.get("BACKEND_PORT", "8000")
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health/", timeout=5) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
