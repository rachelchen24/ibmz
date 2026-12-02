"""Vercel entry point: the RealRole API (api/main.py) plus the lookup site's /resolve (lookup/app.py) as one function.

vercel.json routes /score, /summary, /health, /resolve and /demo* here (with ?route=<path>) and serves the lookup
page and its files statically. Granite is off: torch doesn't fit in a function, so summaries use the template.
Locally, keep using `py api/main.py` and `py lookup/app.py`; this file is only for Vercel.
"""
import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

sys.dont_write_bytecode = True
os.environ.setdefault("RR_GRANITE", "off")
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _provide_libgomp():
    """LightGBM's Linux build needs the system OpenMP library libgomp.so.1, which Vercel's Python runtime doesn't have,
    so loading the model crashed every request (FUNCTION_INVOCATION_FAILED, Dec 2026). scikit-learn's wheel ships its
    own copy under a renamed file (scikit_learn.libs/libgomp-<hash>.so.1.0.0). Load a copy whose library name
    (DT_SONAME) is rewritten to libgomp.so.1, so the dynamic linker hands it to LightGBM. Same byte length (padded with
    NULs), so nothing in the file moves. Does nothing off Linux or when the system already has libgomp."""
    if not sys.platform.startswith("linux"):
        return
    import ctypes
    import glob
    import importlib.util
    try:
        ctypes.CDLL("libgomp.so.1", mode=ctypes.RTLD_GLOBAL)
        return
    except OSError:
        pass
    spec = importlib.util.find_spec("sklearn")
    if not spec or not spec.origin:
        return
    found = glob.glob(str(Path(spec.origin).parents[1] / "scikit_learn.libs" / "libgomp-*.so*"))
    if not found:
        return
    src = Path(found[0])
    data = src.read_bytes().replace(src.name.encode(), b"libgomp.so.1".ljust(len(src.name), b"\0"))
    out = Path("/tmp/realrole-lib/libgomp.so.1")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    ctypes.CDLL(str(out), mode=ctypes.RTLD_GLOBAL)


_provide_libgomp()

from api.main import Handler as ApiHandler, Scorer  # noqa: E402
from lookup.app import resolve  # noqa: E402

ApiHandler.scorer = Scorer(granite=False)   # loaded once per warm instance
ROUTES = ("/score", "/summary", "/health", "/resolve", "/demo", "/demo/posting", "/demo/jobposting")


class handler(ApiHandler):  # Vercel's Python runtime looks for a class named `handler`
    def _route(self):
        """Restore the public path: vercel.json passes it as ?route=..., or the runtime keeps the original path."""
        u = urlparse(self.path)
        q = parse_qs(u.query)
        route = "/" + q.pop("route", [""])[0].strip("/") if "route" in q else u.path
        if route not in ROUTES:
            route = u.path
        rest = urlencode({k: v[0] for k, v in q.items()})
        self.path = route + ("?" + rest if rest else "")

    def do_GET(self):
        self._route()
        super().do_GET()

    def do_POST(self):
        self._route()
        if urlparse(self.path).path != "/resolve":
            return super().do_POST()
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 10_000)
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "expected JSON {url}"})
        self._send(200, resolve(str(body.get("url", ""))))
