#!/usr/bin/env python3
"""Point the site at your API: updates window.API_BASE in frontend/js/config.js and the connect-src of each page's
Content-Security-Policy, so the browser is allowed to talk to it.

    python scripts/set_api_base.py https://api.example.com
"""
import pathlib
import re
import sys
from urllib.parse import urlsplit

FRONTEND = pathlib.Path(__file__).resolve().parent.parent / "frontend"


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    url = argv[1].rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.path or parts.query or parts.fragment:
        print("Give the API's origin only, for example https://api.example.com or http://localhost:8000", file=sys.stderr)
        return 2

    config = FRONTEND / "js" / "config.js"
    text = config.read_text(encoding="utf-8")
    text, n = re.subn(r'window\.API_BASE\s*=\s*"[^"]*";', f'window.API_BASE = "{url}";', text)
    if n != 1:
        print("Could not find window.API_BASE in frontend/js/config.js", file=sys.stderr)
        return 1
    config.write_text(text, encoding="utf-8", newline="\n")

    changed = 0
    for page in sorted(FRONTEND.glob("*.html")):
        html = page.read_text(encoding="utf-8")
        new, n = re.subn(r"connect-src [^;\"]*", f"connect-src 'self' {url}", html, count=1)
        if n and new != html:
            page.write_text(new, encoding="utf-8", newline="\n")
            changed += 1
    print(f"API_BASE is now {url}; updated the Content-Security-Policy in {changed} page(s).")
    if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1"):
        print("Note: this is plain http. Serve the API over https before real use.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
