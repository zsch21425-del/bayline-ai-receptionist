"""scripts/provision_twilio.py with a fake Twilio client: dry run touches nothing, --yes is idempotent."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import provision_twilio as P  # noqa: E402

ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_API_KEY": "SKtest", "TWILIO_API_SECRET": "super-secret-value",
       "PUBLIC_BASE_URL": "https://bayline.example.com"}


class Num:
    def __init__(self, phone, **kw):
        self.sid, self.phone_number = "PN" + phone[-4:], phone
        self.friendly_name = kw.get("friendly_name", "")
        for k in ("voice_url", "voice_method", "sms_url", "sms_method"):
            setattr(self, k, kw.get(k))


class FakeClient:
    def __init__(self, numbers=(), available=("+15555550188",)):
        self.numbers, self.available, self.log = list(numbers), list(available), []
        outer = self

        class Incoming:
            def list(self, limit=50):
                return list(outer.numbers)

            def create(self, phone_number, **kw):
                outer.log.append(("buy", phone_number))
                n = Num(phone_number, **kw)
                outer.numbers.append(n)
                return n

            def __call__(self, sid):
                class One:
                    def update(self_inner, **kw):
                        outer.log.append(("update", sid, tuple(sorted(kw))))
                        n = next(x for x in outer.numbers if x.sid == sid)
                        for k, v in kw.items():
                            setattr(n, k, v)
                return One()

        self.incoming_phone_numbers = Incoming()

    def available_phone_numbers(self, country):
        outer = self

        class Local:
            def list(self, **kw):
                outer.log.append(("search", country, kw.get("area_code")))
                return [type("A", (), {"phone_number": p})() for p in outer.available]
        return type("C", (), {"local": Local()})()


class Provision(unittest.TestCase):
    def run_it(self, argv, client, env=ENV):
        lines = []
        code = P.main(argv, client=client, env=env, out=lines.append)
        return code, "\n".join(lines)

    def test_dry_run_touches_nothing_and_prints_no_secrets(self):
        c = FakeClient()
        code, text = self.run_it([], c)
        self.assertEqual(code, 0)
        self.assertEqual(c.log, [])
        self.assertIn("DRY RUN", text)
        self.assertIn("https://bayline.example.com/twilio/voice", text)
        self.assertNotIn("super-secret-value", text)
        self.assertNotIn("SKtest", text)

    def test_buys_once_then_is_idempotent(self):
        c = FakeClient()
        code, text = self.run_it(["--yes", "--area-code", "555"], c)
        self.assertEqual(code, 0)
        self.assertEqual(c.log[:2], [("search", "US", "555"), ("buy", "+15555550188")])
        n = c.numbers[0]
        self.assertEqual((n.voice_url, n.sms_url, n.friendly_name),
                         ("https://bayline.example.com/twilio/voice", "https://bayline.example.com/twilio/sms",
                          P.NAME))
        c.log.clear()
        code, text = self.run_it(["--yes"], c)                 # second run: finds it by name, changes nothing
        self.assertEqual(c.log, [])
        self.assertIn("Nothing to change", text)

    def test_existing_number_only_differences_are_updated_never_buys(self):
        c = FakeClient([Num("+15555550100", voice_url="https://old.example.com/x", voice_method="POST",
                            sms_url="https://bayline.example.com/twilio/sms", sms_method="POST")])
        code, _ = self.run_it(["--yes"], c, {**ENV, "TWILIO_PHONE_NUMBER": "+15555550100"})
        self.assertEqual(code, 0)
        self.assertEqual(c.log, [("update", "PN0100", ("friendly_name", "voice_url"))])
        code, text = self.run_it(["--yes"], FakeClient(), {**ENV, "TWILIO_PHONE_NUMBER": "+15555550199"})
        self.assertEqual(code, 3)                               # not on the account: never buys instead

    def test_refuses_without_https_or_creds(self):
        self.assertEqual(self.run_it(["--yes"], FakeClient(), {**ENV, "PUBLIC_BASE_URL": "http://x"})[0], 2)
        self.assertEqual(self.run_it(["--yes"], FakeClient(), {"PUBLIC_BASE_URL": "https://x.example.com"})[0], 2)
