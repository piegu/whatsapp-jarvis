#!/usr/bin/env python3
"""Generate a one-time private form link for a site credential.

The model calls this to obtain a link to send to the user. The link is
single-use and expires in 10 minutes. The model only ever sees the link URL,
never the credentials.

The token is issued by the running webvault server (same process that consumes
it), so it is guaranteed to be valid.

Usage:
  issue_link.py <handle> --site <site> --origin <origin> --base-url <public_base>
                         [--server http://127.0.0.1:8787]
"""
from __future__ import annotations

import argparse
import sys
import urllib.parse
import urllib.request


def main() -> None:
    p = argparse.ArgumentParser(description="Issue a one-time vault form link")
    p.add_argument("handle")
    p.add_argument("--site", required=True)
    p.add_argument("--origin", required=True)
    p.add_argument("--base-url", required=True,
                   help="Public base, e.g. https://vault.example.com")
    p.add_argument("--server", default="http://127.0.0.1:8787")
    args = p.parse_args()

    qs = urllib.parse.urlencode({
        "handle": args.handle,
        "site": args.site,
        "origin": args.origin,
        "base": args.base_url,
    })
    with urllib.request.urlopen(f"{args.server}/vault/issue?{qs}", timeout=5) as r:
        print(r.read().decode("utf-8").strip())


if __name__ == "__main__":
    main()
