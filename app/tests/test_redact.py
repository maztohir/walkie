"""The output filter: no tool reply may carry a secret. mcp_handle runs every reply through redact()."""
import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401  (puts app/ on sys.path)
import server as api


class RedactTests(unittest.TestCase):
    def with_password_file(self, text):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pw = Path(tmp.name) / "password"
        pw.write_text(text)
        saved = api.TOKEN_FILE
        api.TOKEN_FILE = pw
        self.addCleanup(setattr, api, "TOKEN_FILE", saved)

    def test_token_shapes_are_hidden(self):
        samples = ["ghp_" + "a" * 36, "gho_" + "b" * 30, "github_pat_" + "c" * 40, "glpat-" + "d" * 20,
                   "xox" + "b-" + "1" * 12 + "-" + "a" * 12, "pk_12345678_" + "A" * 30,
                   "AKIA" + "B" * 16, "sk-" + "e" * 30, "sk-ant-" + "api03-" + "f" * 30]
        for sample in samples:
            self.assertEqual(api.redact(f"before {sample} after"), "before [hidden] after", sample)

    def test_private_key_blocks_are_hidden(self):
        key = "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAA\nabc\n-----END OPENSSH " + "PRIVATE KEY-----"
        self.assertEqual(api.redact(f"x\n{key}\ny"), "x\n[hidden]\ny")

    def test_ordinary_text_is_left_alone(self):
        text = "the quick brown fox 12345 https://example.com/a?b=c git@github.com:me/x.git"
        self.assertEqual(api.redact(text), text)

    def test_the_password_is_hidden(self):
        self.with_password_file("a-long-enough-secret-password\n")
        self.assertEqual(api.redact("x a-long-enough-secret-password y a-long-enough-secret-password"),
                         "x [hidden] y [hidden]")

    def test_very_short_values_are_not_hidden(self):
        # Known limit: under 8 characters a value is too common to hide safely. install.sh makes a long one.
        self.with_password_file("abc12\n")
        self.assertIn("abc12", api.redact("the code is abc12"))


if __name__ == "__main__":
    unittest.main()
