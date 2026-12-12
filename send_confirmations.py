#!/usr/bin/env python3
"""Email a "confirm your address" message to everyone who signed up on the website and has not had one yet.

Needs SIGNUP_URL and SIGNUP_ADMIN_TOKEN (the sign-up service) plus the SMTP_* settings, like send_report.py.
Addresses are never printed: this repository's logs are public.
"""
import logging
import sys

from trendwatch.emailer import EmailError
from trendwatch.subscribers import SignupError, send_confirmations


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        sent = send_confirmations()
    except (EmailError, SignupError) as e:
        sys.exit(f"Error: {e}")
    print(f"Sent {sent} sign-up email(s) (confirmations and unsubscribe links).")


if __name__ == "__main__":
    main()
