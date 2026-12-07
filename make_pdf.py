#!/usr/bin/env python3
"""Make a PDF of the newest HameTarafNews report (the one send_report.py attaches).

  python make_pdf.py                  # newest report
  python make_pdf.py --date 2026-12-07
Needs Chrome, Chromium or Edge (GitHub's Ubuntu runners have Chrome). Set CHROME_BIN if it is not found.
"""
import argparse
import logging
import sys

from trendwatch.emailer import EmailError, find_report
from trendwatch.pdf import PdfError, make_pdf


def main(argv=None):
    ap = argparse.ArgumentParser(description="Make a PDF of the newest report.")
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--date", help="the report for this date (YYYY-MM-DD) instead of the newest")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        report = find_report(args.data_dir, args.date)
        print("Wrote", make_pdf(report["html"], report["stem"] + ".pdf"))
    except (EmailError, PdfError) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
