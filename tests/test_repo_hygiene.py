"""The repo must be safe to publish: no keys, no real phone numbers, no real emails, no third-party marks.

Scans every file git would commit (tracked + untracked, minus .gitignore'd); falls back to a walk.
"""
import codecs
import os
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "__pycache__", "data", "node_modules", ".venv", "test-artifacts"}
TEXT_EXT = {".py", ".md", ".txt", ".json", ".html", ".css", ".js", ".toml", ".cfg", ".ini", ".yml", ".yaml",
            ".example", ".sh", ""}

KEY_PATTERNS = {
    "xAI key": r"\bxai-[A-Za-z0-9]{20,}",
    "OpenAI-style key": r"\bsk-[A-Za-z0-9_\-]{20,}",
    "Anthropic key": r"\bsk-ant-[A-Za-z0-9_\-]{10,}",
    "Twilio Account SID": r"\bAC[0-9a-f]{32}\b",
    "Twilio API key SID": r"\bSK[0-9a-f]{32}\b",
    "AWS key": r"\bAKIA[0-9A-Z]{16}\b",
    "Resend key": r"\bre_[A-Za-z0-9]{20,}",
    "Google key": r"\bAIza[0-9A-Za-z_\-]{30,}",
    "Slack token": r"\bxox[abp]-[A-Za-z0-9\-]{10,}",
    "GitHub token": r"\bgh[pousr]_[A-Za-z0-9]{30,}",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "webhook secret": r"\bwhsec_[A-Za-z0-9+/=]{24,}",
    "assigned secret": r"(?i)\b(api_key|auth_token|password|secret)\s*=\s*['\"][^'\"\s]{12,}['\"]",
}
E164 = re.compile(r"\+1[\s\-.(]*(\d{3})[\s\-.)]*(\d{3})[\s\-.]*(\d{4})\b")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+)\b")
# Third-party names that must not appear (stored rot13 so this file doesn't trip itself).
MARKS = [codecs.decode(w, "rot13") for w in ("snvejnl", "fhoneh", "sebagvre", "irevmba", "nyyfgne",
                                             "ybpny ynhapu", "ybpnyynhapu", "terraivyyr", "fpuervare")]
ALLOWED_EMAIL_DOMAINS = {"example.com"}


def is_sip_uri(text: str, m) -> bool:
    """'sip:+1NUMBER@host' is a SIP address, not an email."""
    return bool(re.search(r"sips?:\+?[A-Za-z0-9]*$", text[max(0, m.start() - 24):m.start() + m.group(0).index("@")]))


def repo_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout.split("\n")
        files = [ROOT / f for f in out if f]
    except Exception:  # noqa: BLE001
        files = []
        for dp, dns, fns in os.walk(ROOT):
            dns[:] = [d for d in dns if d not in SKIP_DIRS]
            files += [Path(dp) / f for f in fns]
    keep = []
    for p in files:
        if not p.is_file() or any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts):
            continue
        if p.suffix in TEXT_EXT or p.name in ("LICENSE", ".gitignore", ".env.example"):
            keep.append(p)
    return keep


class RepoHygiene(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = {p: p.read_text(errors="replace") for p in repo_files()}

    def test_scanned_something(self):
        names = {p.name for p in self.files}
        self.assertTrue({"README.md", "LICENSE", ".env.example", "server.py"} <= names, names)
        self.assertGreater(len(self.files), 20)

    def test_no_env_files_or_private_notes(self):
        for p in self.files:
            self.assertFalse(p.name == ".env" or (p.name.endswith(".env") and p.name != ".env.example"), p)
            self.assertFalse(p.name.startswith("BRIEF-") or p.suffix == ".log", p)

    def test_no_secrets(self):
        for p, text in self.files.items():
            for label, rx in KEY_PATTERNS.items():
                m = re.search(rx, text)
                self.assertIsNone(m, f"{label} in {p.relative_to(ROOT)}: {m and m.group(0)[:12]}...")

    def test_only_fake_555_phone_numbers(self):
        for p, text in self.files.items():
            for m in E164.finditer(text):
                self.assertEqual(m.group(2), "555", f"real-looking number in {p.relative_to(ROOT)}: {m.group(0)}")

    def test_only_example_com_emails(self):
        for p, text in self.files.items():
            for m in EMAIL.finditer(text):
                if is_sip_uri(text, m):
                    continue
                self.assertIn(m.group(1).lower(), ALLOWED_EMAIL_DOMAINS, f"email in {p.relative_to(ROOT)}: {m.group(0)}")

    def test_no_third_party_names(self):
        for p, text in self.files.items():
            low = text.lower()
            for w in MARKS:
                self.assertNotIn(w, low, f"third-party name in {p.relative_to(ROOT)}")

    def test_scanner_catches_things(self):
        plus1 = "+" + "1"     # split so this file never contains a real-looking number itself
        self.assertTrue(E164.search(plus1 + " 555 555 0100") and E164.search(plus1 + " (212) 867-5309"))
        self.assertEqual(E164.search(plus1 + "2128675309").group(2), "867")
        self.assertTrue(re.search(KEY_PATTERNS["xAI key"], "xai-" + "A" * 30))
        self.assertTrue(re.search(KEY_PATTERNS["Twilio Account SID"], "AC" + "0" * 32))
        self.assertEqual(EMAIL.search("me" + "@" + "mail.test.org").group(1), "mail.test.org")
        t = "write to bob" + "@" + "mail.test.org or sip:+1NUMBER" + "@" + "sip.host.test"
        found = [m for m in EMAIL.finditer(t)]
        self.assertEqual([is_sip_uri(t, m) for m in found], [False, True])


if __name__ == "__main__":
    unittest.main()
