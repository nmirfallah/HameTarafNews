#!/usr/bin/env python3
"""Build the public website from the saved reports.

  python build_site.py                 # writes the site into ./site
  python build_site.py --out public    # somewhere else

Open site/index.html in a browser to look at it. The daily workflow runs this and publishes the result to GitHub Pages.
"""
import argparse
import sys

from trendwatch.config import load_config
from trendwatch.site import build


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the HameTarafNews website.")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--out", default="site")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    info = build(args.data_dir, args.out, load_config(args.config))
    print(f"Built {info['reports']} report(s) into {info['out_dir']}; latest: {info['latest'] or 'none'}")


if __name__ == "__main__":
    main()
