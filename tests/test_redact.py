"""Masking: values that must be masked, and ordinary text that must not."""

import random
import secrets
import string
import unittest

from session import load_tool

ce = load_tool()


def masked(text: str) -> str:
    return ce.Redactor(True).text(text)


def rand(n: int) -> str:
    return "".join(random.choice(string.ascii_letters + string.digits) for _ in range(n))


class Masked(unittest.TestCase):
    def assertHidden(self, template: str, value: str):
        out = masked(template % value)
        self.assertNotIn(value, out, template)

    def test_basic_auth_anywhere(self):
        for _ in range(10):
            p = "Kj7hG" + rand(3) + "fD3s"
            for f in ("<bash-input>echo -n admin:%s | base64</bash-input>", 'echo -n "admin:%s" | base64',
                      "I ran `echo -n ci-bot:%s | base64`", 'AUTH=$(echo -n "admin:%s" | base64)'):
                self.assertHidden(f, p)

    def test_recovery_codes(self):
        for _ in range(10):
            c = [secrets.token_hex(3)[:5] + "-" + secrets.token_hex(3)[:5] for _ in range(3)]
            out = masked("my recovery codes, store them:\n\n%s\n%s\n%s\n\nok" % tuple(c))
            for v in c:
                self.assertNotIn(v, out)
        self.assertHidden("backup codes: %s, 29384756", "84729163")
        self.assertHidden("recovery code: %s", "a7b2c-9d3e1")

    def test_pw_shorthand(self):
        for _ in range(10):
            p = "Kj7hG" + rand(3) + "fD3s"
            for f in ("root pw %s", "ssh root@10.0.0.5 (pw %s)", "login is admin, pass %s"):
                self.assertHidden(f, p)

    def test_hex_after_token_label(self):
        for _ in range(10):
            h = secrets.token_hex(16)
            for f in ("Twilio auth token %s", "and access token %s", "Access token %s", "here it is: auth token %s",
                      "Secret key %s", "and secret key %s", "bearer token %s"):
                self.assertHidden(f, h)

    def test_yaml_plain_password(self):
        for w in ("marmalade", "letmein", "Marmalade-Sky", "fluffybunny"):
            self.assertHidden("production:\n  adapter: postgresql\n  username: deploy\n  password: %s\n", w)
            self.assertHidden("     1\tdb:\n     2\t  user: x\n     3\t  password: %s\n", w)

    def test_hex_key_list_items(self):
        for _ in range(200):
            key, h = "Kk8zLm3P" + rand(8), secrets.token_hex(8)
            while h.isdigit():
                h = secrets.token_hex(8)  # (digits only: a number, kept, as in Kept)
            out = masked("API keys for staging: %s, %s" % (key, h))
            self.assertNotIn(key, out)
            self.assertNotIn(h, out)


class LearnedUnshown(unittest.TestCase):
    """Secrets named in a transcript that isn't shown (a subagent's) are
    masked where the shown one quotes them bare."""

    def test_forms(self):
        for text in ("./.env:DB_PASSWORD=%s", "password: %s", "  password: %s\n  user: deploy", "export API_TOKEN='%s'",
                     "auth token %s", "Credentials:\n  user: admin\n  password: %s", "root pw %s"):
            v = "Zq7Lm3Np9Rt5Vx" + rand(4)
            r = ce.Redactor(True)
            record = {"message": {"role": "user", "content": [{"type": "tool_result", "content": "line one\n" + text % v + "\nmore"}]}}
            ce.learn_named(r, record, set())
            self.assertNotIn(v, r.echo(r.text("The agent found %s." % v)), text)


class NotLearnedUnshown(unittest.TestCase):
    """Words, labels and code in an unshown transcript are never learned."""

    def test_plain(self):
        for text in ("password: python3", "password: letmein", "    pattern = r'[A-Za-z0-9_+/=.@!#$%^&*~-]{9,}'", "TOKEN=+data64.b64encode(x)",
                     "password:\n  min_length: 12", "secret_key: settings.SECRET_KEY", "auth token: v1.2.3"):
            r = ce.Redactor(True)
            ce.learn_named(r, {"message": {"role": "user", "content": [{"type": "tool_result", "content": text}]}}, set())
            for word in ("python3", "letmein", "A-Za-z0-9_", "data64", "min_length", "settings", "v1.2.3"):
                self.assertEqual(r.echo("see " + word + " here"), "see " + word + " here", (text, word))


class Round100Secrets(unittest.TestCase):
    def test_forms(self):
        for t, v in (('PASSWORD = os.environ.get("X", "%s")', "fallbackSecret99!"), ('api_key: str = os.getenv("K", "%s")', "Zq7Lm3Np9Rt5Vx"),
                     ("%s is my password", "hunter2"), ("ssh user:%s@host", "Pa$$w0rd"), ("scp -P 22 deploy:%s@10.0.0.5:/tmp/x .", "Xk9mQ2vL")):
            self.assertNotIn(v, masked(t % v), t)

    def test_no_doubled_masks(self):
        out = masked("HRKU-aB3dE5gH7jK9mN1pQ3sT5vX7zB9dF1h\nnpm_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789")
        self.assertNotIn(ce.MASK + ce.MASK, out)

    def test_round102_forms(self):
        for t, v in (('"password": os.environ.get("PG", "%s")', "Hunter2Pass!"), ('DB_PASS = os.environ.get("DB_PASS", default="%s")', "Qw3rtyUiop"),
                     ('SECRET_KEY_BASE = os.environ.get("SKB", "%s")', "a8f9d7e6c5b4a3f2e1d0"), ("Recovery codes:\n%s  7d1e-0a3f", "4f8a-2b9c"),
                     ("keys:\n- %s\n- 9f8e7d6c5b4a3210", "0a1b2c3d4e5f6789"), ("$ echo admin:Hunter22pw | base64\n%s", "YWRtaW46SHVudGVyMjJwdwo=")):
            self.assertNotIn(v, masked(t % v), t)
        for t in ("ssh host 'docker pull node:20-alpine@sha256:abc'", "$ echo hello | base64\naGVsbG8K", "keys: ctrl, alt, shift", "monkeys: 0a1b2c3d4e5f6789",
                  "keys:\n- a60ddfb4bb64e3456\n- aa0f717e55d145d4b"):
            self.assertEqual(masked(t), t, t)

    def test_round103_forms(self):
        for t, v in (("GitHub recovery codes\n\n%s    f6g7h-8i9j0", "a1b2c-3d4e5"), ("SECRET_KEY = config('SECRET_KEY', default='%s')", "django-insecure-9x8c7v6b5n4m3"),
                     ("api_key: str = Field(default='%s')", "ak_live_7h6g5f4d3s2a1"), ("+ printf 'deploy:%%s' %s\n+ base64 -w0\nZGVwbG95Olp6OVl5OFh4N1d3Ng==", "Zz9Yy8Xx7Ww6")):
            self.assertNotIn(v, masked(t % v), t)
        for t in ("Sort keys: createdAt2024Index, updatedTimestampV2", "The recovery codes\nare printed once.", "name: str = Field(default='hello world')", "PORT = config('PORT', default='8080')"):
            self.assertEqual(masked(t), t, t)

    def test_round104_forms(self):
        for t, v in (('api_key: str = Field("%s", description="key")', "Qm7vX2pLk9RtW4zN8sYc"), ('secret_key: str = Field(default_factory=lambda: "%s")', "h8Kd92LmQp0ZxV7c"),
                     ("+ printf '%%s:%%s' svc %s\n+ tr -d '\\n'\n+ base64 -w0\nc3ZjOk5wN1FzMlZ4", "Np7Qs2Vx"), ("backup codes:\n%s\n1029 3847", "7364 9182"),
                     ("Recovery codes for GitHub:\n%s\nw3r8t-y6u1i", "k9x2m-p4q7z")):
            self.assertNotIn(v, masked(t % v), t)
        for t in ("Recovery codes\n1. ipv6\n2. utf8\n3. md5sum", "The 2fa code is handled here:\nsha256 abcd1234", "Backup code for the release:\nrelease 20241201\nbuild 4512",
                  "backup codes:\nissue 1234", "Generate backup codes\nlinux amd64", "Recovery code flow:\n- step1\n- step2", "We store recovery codes in the table: users2fa, codes2024",
                  "+ echo 'environment: production'\n+ base64\nZW52aXJvbm1lbnQ6IHByb2R1Y3Rpb24K", "name: str = Field('hello world')"):
            self.assertEqual(masked(t), t, t)

    def test_round105_forms(self):
        for t, vs in (("GitHub recovery codes:\n\nf2db1-9a098\nfbcda-e1bcd\nabcde-fabcd\n\nok then", ("fbcda-e1bcd", "abcde-fabcd")),
                      ("BACKUP VERIFICATION CODES\n\n1. 2345 6789        6. 3456 7890\n\nKeep them safe.", ("2345 6789", "3456 7890")),
                      ("My backup codes:\n\n| # | Code |\n|---|------|\n| 1 | 84729163 |\n| 2 | 29384756 |\n\nThat's all.", ("84729163", "29384756")),
                      ("Recovery codes:\n* `4f2a1-9c3b7`\n* `8d6e0-1b5a2`", ("4f2a1-9c3b7", "8d6e0-1b5a2")),
                      ('secret_key: SecretStr = Field(SecretStr("Hq83KdLm29PzXv"))', ("Hq83KdLm29PzXv",))):
            out = masked(t)
            for v in vs:
                self.assertNotIn(v, out, t)
        for t in ("+ echo 'http://example.com:8080'\n+ base64\naHR0cDovL2V4YW1wbGUuY29tOjgwODA=", "Recovery codes:\n| 1 | 12 |\n| 2 | 13 |"):
            self.assertEqual(masked(t), t, t)

    def test_round106_forms(self):
        for t, vs in (("GitHub recovery codes:\n```\n3f9a2-7c1e4\n8b2d1-9e7a3\n```", ("3f9a2-7c1e4", "8b2d1-9e7a3")),
                      ("> Recovery codes:\n> 3f9a2-7c1e4\n> 8b2d1-9e7a3", ("3f9a2-7c1e4", "8b2d1-9e7a3")),
                      ("BACKUP CODES\n=====\n84729163\n29384756", ("84729163", "29384756")),
                      ("Backup codes:\n1. 8472 9163\n\n2. 2938 4756", ("8472 9163", "2938 4756")),
                      ("Recovery codes:\n| 3f9a2-7c1e4 | no |\n| 8b2d1-9e7a3 | used |", ("3f9a2-7c1e4", "8b2d1-9e7a3")),
                      ("Backup codes:\n3f9a2-7c1e4 (used)\n8b2d1-9e7a3", ("3f9a2-7c1e4", "8b2d1-9e7a3")),
                      ("Recovery codes:\n7f3a9b2c\n48b1c9a2", ("7f3a9b2c", "48b1c9a2")),
                      ("Backup codes:\nABCD-EFGH-1234\nWXYZ-QRST-5678", ("ABCD-EFGH-1234", "WXYZ-QRST-5678")),
                      ("2FA backup codes saved in 1Password:\n84729163\n29384756", ("84729163", "29384756")),
                      ("+ printf %s admin:12345\n+ base64\nYWRtaW46MTIzNDU=", ("YWRtaW46MTIzNDU=",)),
                      ("+ echo -n 'deploy:correct horse battery'\n+ base64\nZGVwbG95OmNvcnJlY3QgaG9yc2UgYmF0dGVyeQ==", ("ZGVwbG95OmNvcnJlY3QgaG9yc2UgYmF0dGVyeQ==",)),
                      ('$ echo -n "$U:$P" | base64\nZGVwbG95Okh4N2tRMm1Qejl3', ("ZGVwbG95Okh4N2tRMm1Qejl3",)),
                      ('api_key: SecretStr = Field(default=SecretStr("Hx7#kQ2mPz9w"))\npassword = SecretStr("Qm4!zR8vTb2n")', ("Hx7#kQ2mPz9w", "Qm4!zR8vTb2n")),
                      ("## Backup codes\n\n84729163\n29384756", ("84729163", "29384756"))):
            out = masked(t)
            for v in vs:
                self.assertNotIn(v, out, t)
        for t in ("PRs touching recovery codes\n\n- #123456\n- #123457", "Fixed the bug in the 2FA code\n1. 1234567\n2. 7654321",
                  "## Backup codes\n\n| Issue | Count |\n|---|---|\n| 1001234 | 12 |", "MFA codes:\n- 2024-10-07T12:30", "Recovery codes:\n- 1.2.3-beta1",
                  "+ printf %s db.example.com:5432\n+ base64\nZGIuZXhhbXBsZS5jb206NTQzMg=="):
            self.assertEqual(masked(t), t, t)

    def test_round107_forms(self):
        for t, vs in (("Recovery codes:\n- 4f7a2-9c1e8\n- 9a8b7-6c5d4 \u2014 unused\n- 1b2c3-4d5e6", ("4f7a2-9c1e8", "9a8b7-6c5d4", "1b2c3-4d5e6")),
                      ("Recovery codes\n------\n4f7a2 9c1e8\n7b3d1 0e9f2", ("9c1e8", "0e9f2")),
                      ("Recovery codes:\nabcd-efgh-ijkl\nmnop-qrst-uvwx", ("abcd-efgh-ijkl", "mnop-qrst-uvwx")),
                      ('    admin_pw: str = Field(default="Velvet!Crane?Fog31")', ("Velvet!Crane?Fog31",)),
                      ('    password: SecretStr = SecretStr("Velvet!Crane?Fog31")', ("Velvet!Crane?Fog31",)),
                      ('    password: str = Field(\n        default="Velvet!Crane?Fog31",\n    )', ("Velvet!Crane?Fog31",)),
                      ('    db_password: SecretStr = Field(\n        default=SecretStr("Velvet!Crane?Fog31"),\n    )', ("Velvet!Crane?Fog31",)),
                      ("curl https://me@example.com:Hunter-Grass-88@host.example.com/", ("Hunter-Grass-88",))):
            out = masked(t)
            for v in vs:
                self.assertNotIn(v, out, t)
        for t in ("see https://me@example.com:8080/path and git@github.com:org/repo.git", "https://user@host.com/a@b",
                  "Recovery codes:\n- dead beef", "build ids: 4f7a2 9c1e8 were fine"):
            self.assertEqual(masked(t), t, t)

    def test_round108_forms(self):
        for t, vs in (("recovery codes: 3f9a2\u20137c1e4, 8b2d1\u20149e4f7", ("3f9a2", "7c1e4", "8b2d1", "9e4f7")),
                      ("recovery codes: QWER-TYUI-OPAS ZXCV-BNMQ-WERT", ("QWER-TYUI-OPAS", "ZXCV-BNMQ-WERT")),
                      ('password = SecretStr(value="Pz9vKq2mWx7t")', ("Pz9vKq2mWx7t",)),
                      ('client = Client(SecretStr("Pz9vKq2mWx7t"))', ("Pz9vKq2mWx7t",)),
                      ('key = pydantic.SecretStr("Pz9vKq2mWx7t")', ("Pz9vKq2mWx7t",)),
                      ("https://me@corp.com:hunterblue@git.example.com/x", ("hunterblue",)),
                      ("my password: correct horse battery staple", ("correct horse battery staple",))):
            out = masked(t)
            for v in vs:
                self.assertNotIn(v, out, t)
        for t in ("See https://google.com:login@evil.com for the trick", "the password: must be long enough to hold", "my password: changed it yesterday",
                  "steps: 2024\u20132025 plan", 'x = SecretStr("changeme")', "ABCD-EFGH-IJKL is the format", "password: stored in the vault",
                  "password: see below for details", "Year range 1999\u20132004"):
            self.assertEqual(masked(t), t, t)

    def test_round109_forms(self):
        for t, vs in (("export AWS_SECRET_ACCESS_KEY=wJalrXUtnF…", ("wJalrXUtnF",)),
                      ('{"token": "9f8e7d6c5b4a3928…', ("9f8e7d6c5b4a3928",)),
                      ("token ghp_AbCdEfGhIjKl…", ("AbCdEfGhIjKl",)),
                      ('password = "Hx9qL…', ("Hx9qL",)),
                      ("postgres://admin:Sup3rS3c…", ("Sup3rS3c",)),
                      ("Authorization: Bearer abcd12…", ("abcd12",)),
                      ("Wi-Fi password: purple monkey dishwasher lamp", ("purple monkey",)),
                      ("password for the db: purple monkey dishwasher lamp", ("purple monkey",)),
                      ("my passphrase is purple monkey dishwasher lamp", ("purple monkey",)),
                      ("recovery codes: ABCDE\u201312345 FGHIJ\u201367890", ("ABCDE", "67890")),
                      ("recovery codes: ABCDE\u2014FGHIJ KLMNO\u2014PQRST", ("ABCDE", "PQRST")),
                      ("postgres://svc@team@corp:Pw9xQ7mZk2@db/x", ("Pw9xQ7mZk2",)),
                      ("SecretBytes(b'Kq8zN2pW7vLm')", ("Kq8zN2pW7vLm",))):
            out = masked(t)
            for v in vs:
                self.assertNotIn(v, out, t)
            if t.endswith("…"):
                self.assertTrue(out.endswith(ce.MASK + "…"), out)
        for t in ("and then we went home…", "see commit 3f2a9c…", "the build at https://ci.example.com/job/12…", "version 1.2.3…",
                  "the password is never sent over http", "The password is stored in the vault", "Password for the db: see the vault entry",
                  "Forgot password: send them the reset email", "recovery codes: build-12345 is the ticket", "x = SecretBytes(data)",
                  "git@github.com:org/repo.git"):
            self.assertEqual(masked(t), t, t)

    def test_punctuation_kept(self):
        self.assertEqual(masked("(Xk9mPq2rT7vL) is my password"), "(%s) is my password" % ce.MASK)
        self.assertEqual(masked("Xk9mPq2rT7vL, is my password"), "%s, is my password" % ce.MASK)

    def test_kept(self):
        for t in ("OAuth2 is the password grant type", "bcrypt12 was the password algorithm", "python3 is the password checker script we run",
                  'secret_manager_region = os.getenv("SECRET_REGION", "us-east-1")', "rsync -av src/ remote:backups@host", "scp build.tar web:releases@latest"):
            self.assertEqual(masked(t), t, t)
        for t in ('HOST = os.environ.get("HOST", "localhost")', 'PASSWORD = os.environ.get("PW", "")', "this is my password manager",
                  "that is the password field", "ssh git@github.com", "see user:group@host for docs", "The token is the password"):
            self.assertEqual(masked(t), t, t)


class Kept(unittest.TestCase):
    def test_unchanged(self):
        for t in (
            'echo -n "user:PASS" | base64', 'echo -n "admin:\\$PASS" | base64', 'echo -n "admin:$PASS" | base64',
            "echo hello:world | base64 -d", "echo -n admin:password | base64",
            "backup codes: stored in /tmp/claude-1000/s/x", "Recovery codes:\\nUse the following code\\ 9",
            "2FA backup codes saved to ~/codes-2024.txt", "recovery codes: see docs/mfa-2024.md for details",
            "the access token 0123456789 expires", "auth token expired at 2024-01-01",
            "commit 1f8e7d6c5b4a39281706f5e4d3c2b1a0e1f2a3b4 changed the auth token handling",
            "refresh token rotation (see PR #4821)", "Password: required", "password:\n  min_length: 12\n  require: symbols",
            "API keys for staging: 2024010112345678", "tokens: 1234567890123456, 9876543210987654",
            "wifis:\n  wlan0:\n    password: abcdefgh\n    hidden: true",
        ):
            self.assertEqual(masked(t), t, t)

    def test_yaml_field_words(self):
        for v in ("string", "hidden", "varchar", "write-only", "encrypted", "required", "${DB_PASSWORD}", "changeme", "true"):
            t = "username: string\npassword: %s\nemail: string" % v
            self.assertEqual(masked(t), t, v)


if __name__ == "__main__":
    unittest.main()


class Round110Secrets(unittest.TestCase):
    def check(self, masked, kept):
        for text in masked:
            out = ce.Redactor(True).text(text)
            self.assertIn("[REDACTED", out, text)
        for text in kept:
            self.assertEqual(ce.Redactor(True).text(text), text)

    def test_cut_values(self):
        self.check(
            ["Wi-Fi password: correct horse batt…", "recovery codes: ABCDE-FGHIJ…", "recovery codes: ABCDE-123…",
             "Recovery codes:\nABCDE-12345\nFGHIJ-67…", '"password":"Zq8m\\"Nv2Lk7…'],
            ["The password is very…", "I changed the password to something…", "password: hmm…", "API key: wait…",
             "The secret is that…", "the password is password…", "PASSWORD=${DB_PASS…", "SecretBytes(b'test…",
             "token=…", "https://user:…", "curl -u admin:…", "sk-…"],
        )

    def test_cut_word_a_masked_value_starts_with(self):
        r = ce.Redactor(True)
        r.text("DB_PASSWORD=Development2024!x")
        self.assertEqual(r.text("We changed the Development…"), "We changed the Development…")
        self.assertIn("[REDACTED", r.text("DB_PASSWORD=Developmen…") + r.text("now Development2024!…"))

    def test_lone_hyphenated_word_after_a_codes_label(self):
        self.check(
            ["Recovery codes: ABCDE-12345 FGHIJ-67890", "recovery codes: ABCDE-FGHIJ KLMNO-PQRST"],
            ["recovery codes: README-UPDATE", "the backup codes: HELLO-WORLD", "backup code for PROJ: SETUP-FIRST", "recovery code: ISSUE-12345"],
        )

    def test_passphrases_after_a_passphrase_label(self):
        self.check(
            ["my passphrase is purple monkey dishwasher", "my passphrase is CorrectHorseBatteryStaple", "password: correct horse battery staple"],
            ["the passphrase is still being changed", "My passphrase is too long", "passphrase is stored elsewhere now", "password: purple monkey dishwasher"],
        )


class Round111Secrets(unittest.TestCase):
    def test_hex_keys_of_few_digits_in_a_list(self):
        for h in ("ddbfaecabd4eee1f", "fadebcafe2bdacef", "eeaf1bcdadfe9bca"):
            out = masked("API keys for staging: Kk8zLm3PaB3dE5fG, %s" % h)
            self.assertNotIn(h, out)
        self.assertIn("2024010112345678", masked("API keys for staging: 2024010112345678"))

    def test_forms(self):
        for text in ["Your recovery codes:\nQWERT-YUIOP\nASDFG-HJKLZ\nPOIUY-TR…", "The passphrase: correct horse battery staple, keep it safe",
                     "passphrase = correct horse battery staple", '{"private_key": "%s"}' % rand(5000), "client-key-data: %s" % rand(4400)]:
            out = masked(text)
            self.assertIn("[REDACTED", out, text[:60])
            self.assertNotIn("POIUY-TR", out)
        for text in ["see ticket PROJ-12…", "release v1.2-rc…", "the passphrase is still being changed, sorry", "password: keep it safe, okay"]:
            self.assertEqual(masked(text), text)


class Round120Secrets(unittest.TestCase):
    def test_short_password_under_auth_and_made_up_env_secret(self):
        for text, value in (('{"host": "cache", "auth": "Zq8!mN2#vB7x"}', "Zq8!mN2#vB7x"), ("JWT_SECRET=my-super-secret-jwt-key-2024", "my-super-secret-jwt-key-2024")):
            self.assertNotIn(value, masked(text))
        for text in ('"auth": "Bearer"', '"auth": "oauth2"', "secret: my-k8s-secret-name", "SECRET_NAME=my-app-secret-name"):
            self.assertEqual(masked(text), text)

    def test_password_from_a_config_line_masked_where_it_is_repeated(self):
        r = ce.Redactor(True)
        first = r.text("config:\npassword = hunter2horse\n")
        self.assertNotIn("hunter2horse", first)
        self.assertNotIn("hunter2horse", r.echo(r.text("Done: I see hunter2horse is now set.")))


class Round121Secrets(unittest.TestCase):
    def test_passphrase_in_quotes_in_prose_and_odd_aws_key_id(self):
        for text, value in (
            ('use passphrase "blue anchor tiger 77"', "blue anchor tiger"),
            ('use password "blue anchor tiger 77"', "blue anchor tiger"),
            ('use passphrase "hunter2"', "hunter2"),
            ("aws_access_key_id = AKIAQX7Z3MPLW4NRT2VBX", "AKIAQX7Z3MPLW4NRT2VBX"),
        ):
            self.assertNotIn(value, masked(text))
        for text in ('use password "you set earlier"', 'use the password "from the vault"', 'enter password "as shown below"', 'with password "same as above"', "aws_access_key_id = AKIAIOSFODNN7EXAMPLE", "use password field instead"):
            self.assertEqual(masked(text), text)


class Round122Secrets(unittest.TestCase):
    def test_quoted_random_letters_and_more_token_formats(self):
        for text, value in (
            ("SESSION_SECRET='wkNhFdnXsiVq'", "wkNhFdnXsiVq"),
            ('APP_SECRET="wkNhFdnXsiVq"', "wkNhFdnXsiVq"),
            ("APP_TOKEN='wkNhFdnXsiVq'", "wkNhFdnXsiVq"),
            ("client_secret='wkNhFdnXsiVq'", "wkNhFdnXsiVq"),
            ("SESSION_SECRET='wkNhF dnXsiV!'", "dnXsiV"),
            ("password = 'wkNhF dnXsiV!'", "dnXsiV"),
            ("AC" "3f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c / auth 9b8c7d6e5f4a3b2c1d0e9f8a7b6c5d4e", "9b8c7d6e5f4a3b2c1d0e9f8a7b6c5d4e"),
            ("square secret sq0csp" "-Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7cDe0fGh", "Ab3dEf6hIj9kLm2nOp5q"),
            ("token EAA" "CEdEose0cBAZBq7xY2kLmN9pQrS3tUvWx4YzAbCdEfGhIjKlMnOpQrStUv", "EAACEdEose0cBAZBq7xY2"),
            ("seed: abandon ability able about above absent absorb abstract absurd abuse access accident", "absorb abstract"),
        ):
            self.assertNotIn(value, masked(text), text)
        for text in (
            "SECRET='HelloWorld'",
            "secret = 'Hello World'",
            "the seed: random words go here for a test of how the tool reads a long line",
            "EAA" "DEFAULTVALUESFORTHECONFIGURATIONOFTHESYSTEMANDMORETEXT",
            "auth 9b8c7d6e5f4a3b2c1d0e9f8a7b6c5d4e",
        ):
            self.assertEqual(masked(text), text)


class Round123Secrets(unittest.TestCase):
    def test_key_after_a_label_on_its_line(self):
        for text, value in (
            ('case0: "apiKey": "Lp7oKi3jUh9yGt5r"', "Lp7oKi3jUh9yGt5r"),
            ('note: "api_key": "Lp2oKi3jUh9yGt5r"', "Lp2oKi3jUh9yGt5r"),
            ('step 2: "accessToken": "Mq5wNe8rBt2yVu6i"', "Mq5wNe8rBt2yVu6i"),
            ("case11: pwd:Kj7hGf4dSa1qWe9r", "Kj7hGf4dSa1qWe9r"),
            ("case10: password: correct horse battery staple", "battery staple"),
            ("case12: secret: |\n  Lm4nB7vC2xZ9qW5e", "Lm4nB7vC2xZ9qW5e"),
        ):
            self.assertNotIn(value, masked(text), text)
        for text in (
            "note: the api key is set in settings",
            "step 2: open the password page and click reset",
            "todo: rename secret_name to vault_name",
        ):
            self.assertEqual(masked(text), text)


class Round124Secrets(unittest.TestCase):
    def test_value_followed_by_a_redirect_or_heredoc(self):
        for text, value in (
            ("password=Zq8xVb3nLm2Kp9 <E", "Zq8xVb3nLm2Kp9"),
            ("token=Zq8xVb3nLm2Kp9 <EOF", "Zq8xVb3nLm2Kp9"),
            ("PASSWORD=Zq8xVb3nLm2Kp9 <<EOF", "Zq8xVb3nLm2Kp9"),
            ("PASSWORD=Zq8xVb3nLm2Kp9 <<-'END'", "Zq8xVb3nLm2Kp9"),
            ("set PGPASSWORD=WinSetPw321 <E", "WinSetPw321"),
            ("ENV MYSQL_ROOT_PASSWORD DockerfilePw22 <E", "DockerfilePw22"),
        ):
            self.assertNotIn(value, masked(text), text)
        for text in (
            "cat <<EOF",
            "read -r password <<EOF",
            "the password field <E",
        ):
            self.assertEqual(masked(text), text)


class Round125Secrets(unittest.TestCase):
    def test_three_word_passphrase_and_a_word_given_to_a_secret(self):
        for text, value in (
            ("my wifi password is purple-monkey-dishwasher", "purple-monkey-dishwasher"),
            ("SECRET=plainword", "plainword"),
            ("JWT_SECRET=mysecretword", "mysecretword"),
        ):
            self.assertNotIn(value, masked(text), text)
        for text in (
            "the password is case-sensitive-ish",
            "the password is user-defined-value",
            "password is auto-generated-later",
            "SECRET=changeme",
        ):
            self.assertEqual(masked(text), text)


class Round126Secrets(unittest.TestCase):
    def test_secrets_reviewer_b_found_in_round_126(self):
        for text, value in (
            ("private_key = <<EOF\nHd8kWq2LmZp\nEOF", "Hd8kWq2LmZp"),
            ("aws configure set aws_secret_access_key Kq2mW9xLp4Tz", "Kq2mW9xLp4Tz"),
            ("ldap_bind_pw Wq7LdapBnd44", "Wq7LdapBnd44"),
            ("api-key Zx9SpaceKey48", "Zx9SpaceKey48"),
            ("https://discord.com/api/webhooks/1234/Dq5Wm9Xz7Lp2Kd0", "Dq5Wm9Xz7Lp2Kd0"),
            ('password: "Hq3R pass with spaces U6"', "Hq3R pass with spaces U6"),
            ("AWS_SECRET_ACCESS_KEY=Hq3RawsKeyBBB2xyzQWERTYuiop1234567890ab", "Hq3RawsKeyBBB2xyzQWERTYuiop1234567890ab"),
            ("aws_secret_access_key = Hq3RawsA9xyzQWERTYuiop1234567890abcdEFGH", "Hq3RawsA9xyzQWERTYuiop1234567890abcdEFGH"),
            ("token: Hq3RtokRRR18abcdefghijkl", "Hq3RtokRRR18abcdefghijkl"),
            ("password: Summer123456789!", "Summer123456789!"),
        ):
            self.assertNotIn(value, masked(text), text)
        for text in (
            "API_KEY=sk" "-test-1234567890",
            "token: abcdefghijklmnop",
            'password: "must be 8 chars long"',
            'password: "use sha256 hashing"',
            "ldap_bind_pw /etc/ldap.secret",
            "api-key rotation",
            "cert = <<EOF\nHd8kWq2LmZp\nEOF",
        ):
            self.assertEqual(masked(text), text)
