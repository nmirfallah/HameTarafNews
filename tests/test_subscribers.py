import unittest
from unittest import mock

import requests

import helpers  # noqa: F401  (puts the project on the path)
from trendwatch import emailer, subscribers


class Resp:
    def __init__(self, data=None, status=200):
        self.data, self.status = data, status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"{self.status} for https://signup.example.org/secret-path")

    def json(self):
        return self.data


class Session:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def get(self, url, **kw):
        self.calls.append(("get", url, kw))
        return self.answers[url.split(".org")[1]]

    def post(self, url, **kw):
        self.calls.append(("post", url, kw))
        return self.answers[url.split(".org")[1]]


BASE = "https://signup.example.org"
ENV = {"SIGNUP_URL": BASE, "SIGNUP_ADMIN_TOKEN": "adm", "SMTP_USERNAME": "me@gmail.com", "SMTP_PASSWORD": "pw"}


def client(answers):
    return subscribers.Client(BASE + "/", "adm", Session(answers))


class ClientTests(unittest.TestCase):
    def test_it_sends_the_admin_token_and_returns_the_lists(self):
        c = client({"/admin/pending": Resp({"pending": [{"email": "a@x.com", "token": "t1"}]}),
                    "/admin/subscribers": Resp({"subscribers": [{"email": "b@x.com", "token": "t2"}]})})
        self.assertEqual(c.pending(), [{"email": "a@x.com", "token": "t1"}])
        self.assertEqual(c.subscribers()[0]["email"], "b@x.com")
        self.assertEqual(c.session.calls[0][2]["headers"], {"Authorization": "Bearer adm"})

    def test_a_failure_is_reported_without_the_address_of_the_service_or_the_token(self):
        c = client({"/admin/pending": Resp(status=500)})
        with self.assertRaises(subscribers.SignupError) as ctx:
            c.pending()
        self.assertNotIn("secret-path", str(ctx.exception))
        self.assertNotIn("adm", str(ctx.exception).replace("admin", ""))

    def test_it_needs_both_settings(self):
        self.assertFalse(subscribers.configured({"SIGNUP_URL": BASE}))
        self.assertTrue(subscribers.configured(ENV))
        with self.assertRaises(subscribers.SignupError):
            subscribers.Client.from_env({})

    def test_recipients_carry_their_own_unsubscribe_link(self):
        c = client({"/admin/subscribers": Resp({"subscribers": [{"email": "b@x.com", "token": "t2"}, {"email": "", "token": "t3"}]})})
        self.assertEqual(subscribers.recipients(c),
                         [{"address": "b@x.com", "name": "", "unsubscribe": f"{BASE}/unsubscribe?t=t2"}])

    def test_masking_hides_most_of_an_address(self):
        self.assertEqual(subscribers.mask("jane.doe@gmail.com"), "j***@gmail.com")
        self.assertEqual(subscribers.mask("nonsense"), "***")


class MessageTests(unittest.TestCase):
    def build(self, recipient):
        return emailer.build_message("me@gmail.com", recipient, "Subject", "plain text",
                                     "<html><body><p>hi</p></body></html>")

    def test_a_subscriber_gets_an_unsubscribe_link_in_the_headers_and_both_bodies(self):
        msg = self.build({"address": "b@x.com", "name": "", "unsubscribe": f"{BASE}/unsubscribe?t=t2"})
        self.assertEqual(msg["List-Unsubscribe"], f"<{BASE}/unsubscribe?t=t2>")
        self.assertEqual(msg["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")
        text = msg.get_body(("plain",)).get_content()
        page = msg.get_body(("html",)).get_content()
        self.assertIn(f"{BASE}/unsubscribe?t=t2", text)
        self.assertLess(page.index("<p>hi</p>"), page.index("Unsubscribe"))
        self.assertLess(page.index("Unsubscribe"), page.index("</body>"))

    def test_other_recipients_get_no_unsubscribe_footer(self):
        msg = self.build({"address": "a@x.com", "name": ""})
        self.assertIsNone(msg["List-Unsubscribe"])
        self.assertNotIn("Unsubscribe", msg.get_body(("html",)).get_content())


class SendConfirmationsTests(unittest.TestCase):
    def setUp(self):
        self.answers = {"/admin/pending": Resp({"pending": [{"email": "a@x.com", "token": "ta"},
                                                            {"email": "not an address", "token": "tb"}]}),
                        "/admin/sent": Resp({"ok": True})}

    def test_each_waiting_address_gets_a_confirm_link_and_is_marked_sent_afterwards(self):
        c = client(self.answers)
        with mock.patch.object(emailer, "deliver") as deliver:
            sent = subscribers.send_confirmations(ENV, c)
        self.assertEqual(sent, 1)                                    # the malformed address is skipped
        message = deliver.call_args[0][0][0]
        self.assertEqual(message["To"], "a@x.com")
        self.assertEqual(message["Subject"], subscribers.CONFIRM_SUBJECT)
        self.assertIn(f"{BASE}/confirm?t=ta", message.get_body(("plain",)).get_content())
        self.assertIsNone(message["List-Unsubscribe"])
        post = [call for call in c.session.calls if call[0] == "post"][0]
        self.assertEqual(post[2]["json"], {"emails": ["a@x.com"]})

    def test_a_subscriber_who_asked_to_leave_gets_an_unsubscribe_link_not_a_confirmation(self):
        c = client({"/admin/pending": Resp({"pending": [{"email": "a@x.com", "token": "ta", "status": "pending"},
                                                        {"email": "b@x.com", "token": "tb", "status": "confirmed"}]}),
                    "/admin/sent": Resp({"ok": True})})
        with mock.patch.object(emailer, "deliver") as deliver:
            self.assertEqual(subscribers.send_confirmations(ENV, c), 2)
        first, second = deliver.call_args[0][0]
        self.assertEqual(first["Subject"], subscribers.CONFIRM_SUBJECT)
        self.assertIn(f"{BASE}/confirm?t=ta", first.get_body(("plain",)).get_content())
        self.assertEqual(second["Subject"], subscribers.UNSUBSCRIBE_SUBJECT)
        body = second.get_body(("plain",)).get_content()
        self.assertIn(f"{BASE}/unsubscribe?t=tb", body)
        self.assertNotIn("/confirm?", body)
        post = [call for call in c.session.calls if call[0] == "post"][0]
        self.assertEqual(post[2]["json"], {"emails": ["a@x.com", "b@x.com"]})

    def test_a_mail_failure_leaves_them_waiting_so_the_next_run_tries_again(self):
        c = client(self.answers)
        with mock.patch.object(emailer, "deliver", side_effect=emailer.EmailError("down")):
            with self.assertRaises(emailer.EmailError):
                subscribers.send_confirmations(ENV, c)
        self.assertFalse([call for call in c.session.calls if call[0] == "post"])

    def test_nothing_waiting_means_nothing_sent_and_no_login_needed(self):
        c = client({"/admin/pending": Resp({"pending": []})})
        self.assertEqual(subscribers.send_confirmations({}, c), 0)


class DailyListTests(unittest.TestCase):
    def test_website_subscribers_are_added_once_to_the_fixed_list(self):
        c = client({"/admin/subscribers": Resp({"subscribers": [{"email": "A@x.com", "token": "t1"},
                                                                 {"email": "b@x.com", "token": "t2"}]})})
        fixed = [{"address": "a@x.com", "name": "Alice"}]
        merged = emailer._with_subscribers(fixed, ENV, c)
        self.assertEqual([r["address"] for r in merged], ["a@x.com", "b@x.com"])
        self.assertNotIn("unsubscribe", merged[0])

    def test_if_the_service_is_down_the_fixed_list_still_gets_the_report(self):
        c = client({"/admin/subscribers": Resp(status=502)})
        fixed = [{"address": "a@x.com", "name": ""}]
        self.assertEqual(emailer._with_subscribers(fixed, ENV, c), fixed)


if __name__ == "__main__":
    unittest.main()
