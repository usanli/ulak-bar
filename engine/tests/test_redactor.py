"""Tests for the redaction rule table and the redactor.

Every rule name has one test_rule_<name>_hit with a fake value the rule must
catch and one test_rule_<name>_miss with a near value it must leave alone.

Every fake secret is built at run time from short pieces so that no complete
token-like literal sits in the repository (push protection scans it).
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import stat
import sys
import time
import unittest
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal
from unittest import mock

from tests.support.tempdir import TemporaryDirectory
from ulak.core.policy import match_secret_pattern
from ulak.core.redact import redactor as redactor_module
from ulak.core.redact.redactor import Redactor, RedactResult, RestoreResult
from ulak.core.redact.rules import (
    RULES,
    RULES_VERSION,
    SECRET_FILE_PATTERNS,
    Rule,
    accept_match,
)
from ulak.platform import secretstore

# Every fake secret is built at run time so that no complete token-like
# literal sits in the repository (push protection scans it).
AWS_KEY = "AKIA" + "Q2Z3" * 4
AWS_KEY_2 = "AKIA" + "W4X5" * 4
GITHUB_TOKEN = "ghp_" + "a1" * 18
STRONG_VALUE = "Zx81" + "kq0P" + "lmW3"


def aws_key(n: int) -> str:
    """A distinct fake AWS access key id for every n below 32 ** 4."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    digits = ""
    for _ in range(4):
        digits = alphabet[n % 32] + digits
        n //= 32
    return "AKIA" + "QQQQ" * 3 + digits


def make(
    *,
    enabled: bool = True,
    mode: Literal["placeholder", "block"] = "placeholder",
    disabled: Sequence[str] = (),
    allow_paths: Sequence[str] = (),
    entropy: bool = False,
    map_path: Path | None = None,
) -> Redactor:
    return Redactor(
        enabled=enabled,
        mode=mode,
        disabled=disabled,
        allow_paths=allow_paths,
        entropy=entropy,
        map_path=map_path,
    )


def placeholders(text: str) -> list[str]:
    return re.findall(r"__REDACTED_[a-z0-9_]+?_\d+__", text)


def short_known_originals() -> mock._patch[Any]:
    """Replace one-character known originals wherever they occur.

    The pass skips originals under KNOWN_MIN_LENGTH and takes those under
    SHORT_ORIGINAL_LENGTH only as whole tokens; the tests of its span
    bookkeeping use one-character values inside other text because they
    overlap most.
    """
    return mock.patch.multiple(redactor_module, KNOWN_MIN_LENGTH=1, SHORT_ORIGINAL_LENGTH=1)


def shannon(data: str) -> float:
    counts = Counter(data)
    return -sum(c / len(data) * math.log2(c / len(data)) for c in counts.values())


class PlaceholderTests(unittest.TestCase):
    def test_placeholder_format(self) -> None:
        result = make().redact(f"key id {AWS_KEY} here\n", "src/a.py")
        self.assertIsInstance(result, RedactResult)
        self.assertEqual(result.text, "key id __REDACTED_aws_access_key_1__ here\n")
        self.assertEqual(result.hits, (("aws_access_key", 1),))
        self.assertFalse(result.blocked)

    def test_counter_per_rule(self) -> None:
        r = make()
        result = r.redact(f"{AWS_KEY} {GITHUB_TOKEN} {AWS_KEY_2}\n", "x")
        self.assertEqual(
            result.text,
            "__REDACTED_aws_access_key_1__ __REDACTED_github_token_1__ "
            "__REDACTED_aws_access_key_2__\n",
        )
        self.assertEqual(dict(result.hits), {"aws_access_key": 2, "github_token": 1})

    def test_same_value_same_placeholder(self) -> None:
        r = make()
        first = r.redact(f"a {AWS_KEY}\nb {AWS_KEY}\n", "one.txt")
        self.assertEqual(
            first.text, "a __REDACTED_aws_access_key_1__\nb __REDACTED_aws_access_key_1__\n"
        )
        self.assertEqual(first.hits, (("aws_access_key", 2),))
        second = r.redact(f"again {AWS_KEY} and {AWS_KEY_2}", "two.txt")
        self.assertEqual(
            second.text, "again __REDACTED_aws_access_key_1__ and __REDACTED_aws_access_key_2__"
        )

    def test_known_original_replaced_in_any_context(self) -> None:
        glued = f"prefix{AWS_KEY}suffix"
        # The rule alone does not see the value when it is glued to letters.
        self.assertEqual(make().redact(glued, "out").text, glued)
        r = make()
        r.redact(f"id {AWS_KEY}\n", "src/a.py")
        result = r.redact(glued, "command output")
        self.assertEqual(result.text, "prefix__REDACTED_aws_access_key_1__suffix")
        self.assertEqual(result.hits, (("aws_access_key", 1),))
        # A value found by a generic rule also never leaves in the clear later.
        r.redact(f'password = "{STRONG_VALUE}"\n', "settings.py")
        later = r.redact(f"echo {STRONG_VALUE}", "run")
        self.assertNotIn(STRONG_VALUE, later.text)
        self.assertEqual(len(placeholders(later.text)), 1)

    def test_short_originals_leave_words_and_paths_whole(self) -> None:
        for value in ("a", "x", "ab", "a.b", "abcd", "abcdefg"):
            with self.subTest(value=value):
                r = make()
                url = f"https://u:{value}@example.invalid/"
                first = r.redact(url, "probe")
                self.assertEqual(len(placeholders(first.text)), 1)
                text = (
                    f"ulak text src/x.py src/{value}/file {value}.py x-{value} "
                    f"prefix{value}suffix C:\\{value}\\b {value}_v"
                )
                result = r.redact(text, "request")
                self.assertEqual(result.text, text)
                self.assertEqual(result.hits, ())
                again = r.redact(url, "probe")
                self.assertEqual(again.text, first.text)
                self.assertEqual(r.restore(again.text).text, url)

    def test_short_originals_are_hidden_where_they_stand_alone(self) -> None:
        for value in ("abcd", "a.bc", "abcdefg", "p4!x"):
            with self.subTest(value=value):
                r = make()
                r.redact(f"https://u:{value}@example.invalid/", "probe")
                placeholder = "__REDACTED_basic_auth_url_1__"
                for text in (
                    f"redis-cli -a {value} ping",
                    f"PASSWORD={value};",
                    f"the password is {value}.",
                    f'"{value}"',
                    f"({value})",
                    value,
                    f"{value}\r\nmore",
                ):
                    result = r.redact(text, "out")
                    self.assertEqual(result.text, text.replace(value, placeholder), text)
                    self.assertEqual(r.restore(result.text).text, text)

    def test_originals_under_four_characters_stay_in_their_rules(self) -> None:
        # A URL password "a" from a test fixture used to replace the article
        # "a" in every English sentence the model read.
        for value in ("a", "x", "pw", "xgh"):
            with self.subTest(value=value):
                r = make()
                url = f"https://u:{value}@example.invalid/"
                first = r.redact(url, "probe")
                self.assertEqual(
                    first.text, "https://u:__REDACTED_basic_auth_url_1__@example.invalid/"
                )
                for text in (f"Every path {value} model names.", f"-p {value}", value):
                    self.assertEqual(r.redact(text, "out").text, text)
                self.assertEqual(r.redact(url, "probe").text, first.text)
                self.assertEqual(r.restore(first.text).text, url)

    def test_reported_short_password_leaves_paths_and_words_alone(self) -> None:
        r = make()
        r.redact("https://u:a@example.invalid/", "probe")
        text = "ulak/core/step_collect.py ve normal yanit"
        self.assertEqual(r.redact(text, "probe").text, text)

    def test_known_originals_from_the_short_length_are_replaced_everywhere(self) -> None:
        value = "k" * (redactor_module.SHORT_ORIGINAL_LENGTH - 1) + "Q"
        r = make()
        r.redact(f"https://u:{value}@example.invalid/", "probe")
        later = r.redact(f"export PGPASSFILE_HINT={value} x{value}x", "request")
        self.assertNotIn(value, later.text)
        self.assertEqual(set(placeholders(later.text)), {"__REDACTED_basic_auth_url_1__"})

    def test_short_password_fields_are_still_redacted_by_their_rules(self) -> None:
        r = make()
        url = r.redact("redis://u:x@cache.example.invalid:6379", "conf")
        conn = r.redact("Server=db;User Id=u;Password=abcd;", "conf")
        self.assertNotIn(":x@", url.text)
        self.assertNotIn("abcd", conn.text)
        self.assertEqual(
            r.restore(url.text + conn.text).text,
            "redis://u:x@cache.example.invalid:6379Server=db;User Id=u;Password=abcd;",
        )

    def test_known_originals_longest_first(self) -> None:
        r = make()
        short = "Qw3rty" + "Zx81kq"
        long = short + "Plm9"
        # The long value first: once the short one is known, it would be
        # replaced inside the long one before any rule runs.
        r.redact(f'password = "{long}"\n', "a")
        r.redact(f'password = "{short}"\n', "b")
        result = r.redact(f"{short} {long} {short}", "c")
        self.assertEqual(
            result.text,
            "__REDACTED_generic_assignment_2__ __REDACTED_generic_assignment_1__ "
            "__REDACTED_generic_assignment_2__",
        )

    def test_existing_placeholder_not_redacted_again(self) -> None:
        r = make()
        text = 'token = "__REDACTED_generic_assignment_1__"\napi_key: __REDACTED_github_token_3__\n'
        result = r.redact(text, "reply")
        self.assertEqual(result.text, text)
        self.assertEqual(result.hits, ())

    def test_known_original_not_replaced_inside_placeholder(self) -> None:
        # A one-character URL password is a known original; redacting text
        # that already holds placeholders (the rendered request) must not
        # cut those placeholders apart.
        r = make()
        first = r.redact("url = https://u:a@db.example.invalid/x\n", "conf")
        self.assertEqual(
            first.text, "url = https://u:__REDACTED_basic_auth_url_1__@db.example.invalid/x\n"
        )
        again = r.redact(first.text + "data\n", "request")
        self.assertEqual(again.text, first.text + "data\n")
        # With short originals let into the pass, the four free "a" are
        # replaced and the placeholder still stays whole.
        r = make()
        with short_known_originals():
            first = r.redact("url = https://u:a@db.example.invalid/x\n", "conf")
            again = r.redact(first.text + "data\n", "request")
        self.assertIn("https://u:__REDACTED_basic_auth_url_1__@", again.text)
        self.assertEqual(again.text.count("__REDACTED_basic_auth_url_1__"), 5)
        self.assertEqual(
            r.restore(again.text).text, "url = https://u:a@db.example.invalid/x\ndata\n"
        )

    def test_disabled_redactor_returns_text_unchanged(self) -> None:
        text = f"{AWS_KEY} {GITHUB_TOKEN}"
        result = make(enabled=False).redact(text, "x")
        self.assertEqual(result.text, text)
        self.assertEqual(result.hits, ())
        self.assertFalse(result.blocked)

    def test_text_without_secrets_unchanged(self) -> None:
        text = "def f(x: int) -> int:\r\n    return x * 2  # çğıöşü İ\r\n"
        result = make().redact(text, "src/f.py")
        self.assertEqual(result.text, text)
        self.assertEqual(result.hits, ())

    def test_turkish_text_keeps_offsets(self) -> None:
        # str.lower() changes the length of "İ"; offsets must not shift.
        text = "İİİİ twilio İİİİ SK" + "0123456789abcdef" * 2 + " İ\n"
        result = make().redact(text, "x")
        self.assertEqual(result.text, "İİİİ twilio İİİİ __REDACTED_twilio_key_1__ İ\n")


class RestoreTests(unittest.TestCase):
    def test_restore_roundtrip(self) -> None:
        r = make()
        text = (
            f"aws = {AWS_KEY}\r\n"
            f'password = "{STRONG_VALUE}"\r\n'
            f"gh {GITHUB_TOKEN} gh {GITHUB_TOKEN}\r\n"
            "plain line şğü\r\n"
        )
        redacted = r.redact(text, "src/a.py")
        self.assertNotIn(AWS_KEY, redacted.text)
        self.assertNotIn(STRONG_VALUE, redacted.text)
        self.assertNotIn(GITHUB_TOKEN, redacted.text)
        restored = r.restore(redacted.text)
        self.assertIsInstance(restored, RestoreResult)
        self.assertEqual(restored.text, text)
        self.assertEqual(restored.unknown_placeholders, 0)

    def test_restore_unknown_placeholder_passthrough_counted(self) -> None:
        r = make()
        r.redact(f"{AWS_KEY}", "x")
        text = (
            "a __REDACTED_aws_access_key_1__ b __REDACTED_github_token_9__ "
            "c __REDACTED_aws_access_key_2__"
        )
        restored = r.restore(text)
        self.assertEqual(
            restored.text,
            f"a {AWS_KEY} b __REDACTED_github_token_9__ c __REDACTED_aws_access_key_2__",
        )
        self.assertEqual(restored.unknown_placeholders, 2)

    def test_restore_without_placeholders(self) -> None:
        restored = make().restore("nothing here\n")
        self.assertEqual(restored.text, "nothing here\n")
        self.assertEqual(restored.unknown_placeholders, 0)

    def test_restore_longest_placeholder_first(self) -> None:
        r = make()
        keys = [aws_key(i) for i in range(12)]
        redacted = r.redact(" ".join(keys), "x").text
        self.assertIn("__REDACTED_aws_access_key_11__", redacted)
        text = (
            "__REDACTED_aws_access_key_1____REDACTED_aws_access_key_11__ "
            "__REDACTED_aws_access_key_11____REDACTED_aws_access_key_1__"
        )
        restored = r.restore(text)
        self.assertEqual(restored.text, f"{keys[0]}{keys[10]} {keys[10]}{keys[0]}")
        self.assertEqual(restored.unknown_placeholders, 0)
        self.assertEqual(r.restore(redacted).text, " ".join(keys))


class ExemptionTests(unittest.TestCase):
    def test_allow_paths_skips_content(self) -> None:
        text = f"id {AWS_KEY}\n"
        r = make(allow_paths=["tests/fixtures/**", "*.sample"])
        self.assertEqual(r.redact(text, "tests/fixtures/a.txt").text, text)
        self.assertEqual(r.redact(text, "tests/fixtures/deep/b/c.py").text, text)
        self.assertEqual(r.redact(text, "tests\\fixtures\\win.txt").text, text)
        self.assertEqual(r.redact(text, "./tests/fixtures/a.txt").text, text)
        self.assertEqual(r.redact(text, "config/app.sample").text, text)
        self.assertEqual(r.redact(text, "tests/fixtures/a.txt").hits, ())
        for origin in ("src/a.py", "other/tests/fixtures/a.txt", "tests/fixturesX/a.txt"):
            with self.subTest(origin=origin):
                self.assertNotIn(
                    AWS_KEY, make(allow_paths=["tests/fixtures/**"]).redact(text, origin).text
                )

    def test_allow_paths_star_does_not_cross_slash(self) -> None:
        text = f"id {AWS_KEY}\n"
        r = make(allow_paths=["fixtures/*.txt"])
        self.assertEqual(r.redact(text, "fixtures/a.txt").text, text)
        self.assertNotIn(AWS_KEY, r.redact(text, "fixtures/sub/a.txt").text)

    def test_allow_paths_invalid_class_is_literal(self) -> None:
        # A glob class that is not a valid range neither raises nor is dropped.
        text = f"id {AWS_KEY}\n"
        r = make(allow_paths=["data/[z-a].txt"])
        self.assertEqual(r.redact(text, "data/[z-a].txt").text, text)
        self.assertNotIn(AWS_KEY, r.redact(text, "data/q.txt").text)

    def test_known_originals_replaced_even_where_exempt(self) -> None:
        r = make(allow_paths=["tests/fixtures/**"])
        r.redact(f"id {AWS_KEY}\n", "src/a.py")
        exempt_path = r.redact(f"id {AWS_KEY}\n", "tests/fixtures/a.txt")
        self.assertEqual(exempt_path.text, "id __REDACTED_aws_access_key_1__\n")
        exempt_line = r.redact(f"id {AWS_KEY}  # ulak:allow-secret\n", "src/b.py")
        self.assertEqual(
            exempt_line.text, "id __REDACTED_aws_access_key_1__  # ulak:allow-secret\n"
        )

    def test_allow_comments_all_three_forms(self) -> None:
        r = make()
        markers = ("# ulak:allow-secret", "// gitleaks:allow", "# pragma: allowlist secret")
        for marker in markers:
            with self.subTest(marker=marker):
                line = f"key = {AWS_KEY}  {marker}\n"
                self.assertEqual(make().redact(line, "a.py").text, line)
        text = (
            f"one = {AWS_KEY}  # ulak:allow-secret\r\n"
            f"two = {AWS_KEY_2}\r\n"
            f"three = {GITHUB_TOKEN}  # gitleaks:allow\r\n"
        )
        result = r.redact(text, "a.py")
        self.assertEqual(
            result.text,
            f"one = {AWS_KEY}  # ulak:allow-secret\r\n"
            "two = __REDACTED_aws_access_key_1__\r\n"
            f"three = {GITHUB_TOKEN}  # gitleaks:allow\r\n",
        )
        self.assertEqual(result.hits, (("aws_access_key", 1),))

    def test_disabled_rule(self) -> None:
        r = make(disabled=["aws_access_key"])
        result = r.redact(f"{AWS_KEY} {GITHUB_TOKEN}", "x")
        self.assertEqual(result.text, f"{AWS_KEY} __REDACTED_github_token_1__")
        self.assertEqual(result.hits, (("github_token", 1),))

    def test_block_mode_sets_blocked(self) -> None:
        r = make(mode="block")
        result = r.redact(f"id {AWS_KEY}\n", "x")
        self.assertTrue(result.blocked)
        self.assertNotIn(AWS_KEY, result.text)
        self.assertEqual(result.hits, (("aws_access_key", 1),))
        clean = r.redact("nothing secret here\n", "x")
        self.assertFalse(clean.blocked)
        # A known original found again also blocks.
        self.assertTrue(r.redact(f"x{AWS_KEY}x", "x").blocked)

    def test_unknown_mode_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Redactor(
                enabled=True,
                mode="loud",  # type: ignore[arg-type]
                disabled=(),
                allow_paths=(),
                entropy=False,
                map_path=None,
            )


class SecretFileTests(unittest.TestCase):
    def test_secret_file_patterns(self) -> None:
        for name in (".env", ".env.local", "id_rsa", "x.pem", "terraform.tfvars", ".npmrc"):
            with self.subTest(hit=name):
                self.assertIsNotNone(match_secret_pattern(name, SECRET_FILE_PATTERNS))
                self.assertIsNotNone(match_secret_pattern("sub/dir/" + name, SECRET_FILE_PATTERNS))
        self.assertIsNotNone(match_secret_pattern("X.PEM", SECRET_FILE_PATTERNS))
        for name in ("env.py", "pemdas.txt"):
            with self.subTest(miss=name):
                self.assertIsNone(match_secret_pattern(name, SECRET_FILE_PATTERNS))

    def test_secret_file_list_matches_design(self) -> None:
        design = (
            ".env",
            ".env.*",
            "*.env",
            ".envrc",
            "*.pem",
            "*.key",
            "*.p12",
            "*.pfx",
            "*.jks",
            "*.keystore",
            "*.kdbx",
            "*.ppk",
            "id_rsa",
            "id_rsa.*",
            "id_dsa*",
            "id_ecdsa*",
            "id_ed25519*",
            "*.tfvars",
            "*.tfstate",
            "*.tfstate.backup",
            ".npmrc",
            ".pypirc",
            ".netrc",
            "_netrc",
            ".git-credentials",
            "credentials",
            "credentials.json",
            "credentials.xml",
            "client_secret*.json",
            "service-account*.json",
            "service_account*.json",
            "kubeconfig",
            ".kube/config",
            ".aws/credentials",
            ".azure/accessTokens.json",
            ".docker/config.json",
            "secrets.yml",
            "secrets.yaml",
            "secrets.json",
            "*.secret",
            "*.secrets",
        )
        self.assertEqual(sorted(SECRET_FILE_PATTERNS), sorted(design))


class GenericRuleTests(unittest.TestCase):
    def test_generic_assignment_skips_placeholders(self) -> None:
        for line in (
            'password = "changeme"\n',
            'password = "${DB_PASSWORD}"\n',
            'api_key = "<your-api-key>"\n',
            'secret = "xxxxxxxxxxxx"\n',
            'token = "{{ vault_token }}"\n',
            'password = "%DB_PASSWORD%"\n',
            'password = "************"\n',
            'auth_token = "not_a_real_value"\n',
        ):
            with self.subTest(line=line):
                result = make().redact(line, "a.py")
                self.assertEqual(result.text, line)
                self.assertEqual(result.hits, ())
        result = make().redact(f'password = "{STRONG_VALUE}"\n', "a.py")
        self.assertEqual(result.text, 'password = "__REDACTED_generic_assignment_1__"\n')

    def test_quoted_assignment_with_name_prefix(self) -> None:
        # Every keyword may start the name or follow "." or "-"; only the
        # unambiguous secret words may also end a name joined by "_"
        # The corpus measurement
        # of 2026-10-26 kept these.
        lines = (
            f'password = "{STRONG_VALUE}"\n',
            f'PASSWORD = "{STRONG_VALUE}"\n',
            f'DB_PASSWORD = "{STRONG_VALUE}"\n',
            f"db_password: '{STRONG_VALUE}'\n",
            f'db.password = "{STRONG_VALUE}"\n',
            f'ADMIN_PASSWD = "{STRONG_VALUE}"\n',
            f"SECRET_KEY = '{STRONG_VALUE}'\n",
            f'DJANGO_SECRET_KEY = "{STRONG_VALUE}"\n',
            f'app.secret_key = "{STRONG_VALUE}"\n',
            f'AWS_SECRET_ACCESS_KEY = "{STRONG_VALUE}"\n',
            f'MINIO_ACCESS_KEY = "{STRONG_VALUE}"\n',
            f'cookie_secret = "{STRONG_VALUE}"\n',
            f'GITHUB_CLIENT_SECRET = "{STRONG_VALUE}"\n',
            f'STRIPE_API_KEY = "{STRONG_VALUE}"\n',
            f'my-api-key = "{STRONG_VALUE}"\n',
            f'JWT_PRIVATE_KEY = "{STRONG_VALUE}"\n',
            f'x_auth_token = "{STRONG_VALUE}"\n',
            f'GITHUB_ACCESS_TOKEN = "{STRONG_VALUE}"\n',
            f'self._password = "{STRONG_VALUE}"\n',
            f'token = "{STRONG_VALUE}"\n',
            f'app.token = "{STRONG_VALUE}"\n',
            f'pwd = "{STRONG_VALUE}"\n',
            f'DB_PASSWORD="{STRONG_VALUE}"\r\n',
        )
        for line in lines:
            with self.subTest(line=line):
                result = make().redact(line, "a.py")
                self.assertEqual(result.hits, (("generic_assignment", 1),))
                self.assertEqual(
                    result.text,
                    line.replace(STRONG_VALUE, "__REDACTED_generic_assignment_1__"),
                )

    def test_quoted_assignment_with_name_prefix_keeps_non_secrets(self) -> None:
        # The keyword must end the name and be followed by the operator; the
        # placeholder, template and code filters still apply. README
        # "Limits" names the mypassword, PASSWORD_PLAIN and camelCase gaps:
        # change it with the rule.
        for line in (
            'TOKEN_URL = "https://example.invalid/oauth/token"\n',
            'PASSWORD_HASH = "pbkdf2_sha256$600000$abcdef"\n',
            f'mypassword = "{STRONG_VALUE}"\n',
            f'PASSWORD_PLAIN = "{STRONG_VALUE}"\n',
            f'dbPassword = "{STRONG_VALUE}"\n',
            f'const cfg = {{ githubToken: "{STRONG_VALUE}" }};\n',
            'max_tokens = "4096"\n',
            f'max_tokens = "{STRONG_VALUE}"\n',
            'DB_PASSWORD = "changeme"\n',
            'DB_PASSWORD = "${DB_PASSWORD}"\n',
            "DB_PASSWORD = '${DB_PASSWORD}'\n",
            "TOKEN=$GITHUB_TOKEN\n",
            "cache_key = make_key(user_id)\n",
        ):
            with self.subTest(line=line):
                result = make().redact(line, "a.py")
                self.assertEqual(result.hits, ())
                self.assertEqual(result.text, line)

    def test_quoted_assignment_prefix_leaves_token_and_pwd_names(self) -> None:
        # "token" and "pwd" after a "_" prefix name tokenizer tokens,
        # pagination cursors, CSRF values and working directories more
        # often than secrets: the corpus measurement of 2026-10-26 found
        # only such values and test fixtures there.
        # Known token formats have their own rules (github_token, jwt and
        # others). README "Limits" names this gap: change it with the rule.
        for line in (
            f'csrf_token = "{STRONG_VALUE}"\n',
            f'next_page_token = "{STRONG_VALUE}"\n',
            f'page_token = "{STRONG_VALUE}"\n',
            'image_break_token = "[IMG_BREAK]"\n',
            f'export GITHUB_TOKEN="{STRONG_VALUE}"\n',
            'prev_pwd = "/home/x/project"\n',
            f'OLD_PWD = "{STRONG_VALUE}"\n',
            f'max_tokens = "{STRONG_VALUE}"\n',
            'TOKEN_URL = "https://example.invalid/oauth/token"\n',
        ):
            with self.subTest(line=line):
                result = make().redact(line, "a.py")
                self.assertEqual(result.hits, ())
                self.assertEqual(result.text, line)

    def test_quoted_assignment_keyword_after_a_non_ascii_letter(self) -> None:
        # The keyword starts the name at an ASCII-only `\b`, as in 0.1.3:
        # an ASCII letter or digit before it blocks the match (`mypassword`,
        # camelCase `dbPassword`), a non-ASCII letter does not, so Turkish
        # and other names stay covered. "\u0131", "\u0130" and the Kelvin
        # sign fold to ASCII letters under IGNORECASE and must not block
        # either.
        for line in (
            f'g\u00fc\u00e7l\u00fcToken = "{STRONG_VALUE}"\n',
            f'kullan\u0131c\u0131Token = "{STRONG_VALUE}"\n',
            f'\u0131password="{STRONG_VALUE}"\n',
            f'\u0130password="{STRONG_VALUE}"\n',
            f'\u00e9password = "{STRONG_VALUE}"\n',
            f'\u03a9token="{STRONG_VALUE}"\n',
            f'\u540d\u524dtoken="{STRONG_VALUE}"\n',
            f'\u212apassword="{STRONG_VALUE}"\n',
            f'VER\u0130TABANI_PASSWORD = "{STRONG_VALUE}"\n',
        ):
            with self.subTest(line=line):
                result = make().redact(line, "a.py")
                self.assertEqual(result.hits, (("generic_assignment", 1),))
                self.assertNotIn(STRONG_VALUE, result.text)
        # The long-line opener starts where the rule starts.
        line = "x" * 20000 + f' kullan\u0131c\u0131Token = "{STRONG_VALUE}"\n'
        self.assertNotIn(STRONG_VALUE, make().redact(line, "a.py").text)

    def test_quoted_prefixed_assignment_on_a_long_line(self) -> None:
        # The long-line opener must start where the rule starts.
        value = "Qz7" + "vLp2Wn9xK" * 170
        for pad in (0, 900, 1500):
            with self.subTest(pad=pad):
                text = "z" * pad + ' DB_PASSWORD = "' + value + '" ' + "z" * 1000 + "\n"
                result = make().redact(text, "x")
                self.assertNotIn(value[-30:], result.text)
                self.assertNotIn(value[800:830], result.text)
                self.assertEqual(result.hits, (("generic_assignment", 1),))

    def test_unquoted_assignment_forms(self) -> None:
        forms = (
            f"api_key: {STRONG_VALUE}\n",  # YAML
            f"secret={STRONG_VALUE}\n",  # INI
            f"API_TOKEN={STRONG_VALUE}\r\n",  # .env style
            f"db.password = {STRONG_VALUE}  # note\n",  # properties with a comment
        )
        for line in forms:
            with self.subTest(line=line):
                result = make().redact(line, "conf")
                self.assertNotIn(STRONG_VALUE, result.text)
                self.assertEqual(result.hits, (("generic_assignment_unquoted", 1),))
                self.assertEqual(
                    result.text,
                    line.replace(STRONG_VALUE, "__REDACTED_generic_assignment_unquoted_1__"),
                )
        for line in ("password: changeme\n", "api_key: ${API_KEY}\n"):
            with self.subTest(line=line):
                self.assertEqual(make().redact(line, "conf").text, line)

    def test_json_pair_form(self) -> None:
        text = '{"client_secret": "' + STRONG_VALUE + '", "name": "demo"}\n'
        result = make().redact(text, "config.json")
        self.assertEqual(
            result.text,
            '{"client_secret": "__REDACTED_generic_assignment_json_1__", "name": "demo"}\n',
        )
        printed = "environ({'HOME': '/home/x', 'SERVICE_API_KEY': '" + STRONG_VALUE + "'})"
        result = make().redact(printed, "run")
        self.assertNotIn(STRONG_VALUE, result.text)
        self.assertEqual(result.hits, (("generic_assignment_json", 1),))
        self.assertEqual(make().redact('{"password": "changeme"}', "x").hits, ())


class PersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.map_path = self.dir / "sessions" / "s1" / "redaction-map.json"

    def test_map_saved_through_secretstore(self) -> None:
        r = make(map_path=self.map_path)
        redacted = r.redact(f"{AWS_KEY} {GITHUB_TOKEN}", "x").text
        with mock.patch.object(
            secretstore, "write_protected", wraps=secretstore.write_protected
        ) as spy:
            r.save()
        spy.assert_called_once()
        self.assertEqual(Path(spy.call_args.args[0]), self.map_path)
        self.assertTrue(self.map_path.is_file())
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(os.stat(self.map_path).st_mode), 0o600)
        data = json.loads(secretstore.read_protected(self.map_path).decode("utf-8"))
        self.assertIn(AWS_KEY, json.dumps(data))

        other = make(map_path=self.map_path)
        with mock.patch.object(
            secretstore, "read_protected", wraps=secretstore.read_protected
        ) as spy_read:
            other.load()
        spy_read.assert_called_once()
        self.assertEqual(other.restore(redacted).text, f"{AWS_KEY} {GITHUB_TOKEN}")
        # Counters continue after load and known originals are still replaced.
        again = other.redact(f"x{AWS_KEY}x {AWS_KEY_2}", "y")
        self.assertEqual(
            again.text, "x__REDACTED_aws_access_key_1__x __REDACTED_aws_access_key_2__"
        )

    @unittest.skipUnless(sys.platform == "win32", "DPAPI exists only on Windows")
    def test_map_encrypted_on_windows(self) -> None:
        r = make(map_path=self.map_path)
        r.redact(AWS_KEY, "x")
        r.save()
        self.assertNotIn(AWS_KEY.encode("ascii"), self.map_path.read_bytes())

    def test_load_missing_map_is_empty(self) -> None:
        r = make(map_path=self.map_path)
        r.load()
        self.assertEqual(r.restore("__REDACTED_aws_access_key_1__").unknown_placeholders, 1)

    def test_load_rejects_a_file_that_is_not_a_map(self) -> None:
        for data in (b"not json", b"[]", b'{"placeholders": {"a": 1}}'):
            with self.subTest(data=data):
                secretstore.write_protected(self.map_path, data)
                with self.assertRaises(ValueError):
                    make(map_path=self.map_path).load()

    def test_map_keeps_unicode_and_crlf(self) -> None:
        value = "Şifre" + "9xQ!" + "ğü"
        r = make(map_path=self.map_path)
        result = r.redact(f'password = "{value}"\r\n', "x")
        self.assertNotIn(value, result.text)
        r.save()
        other = make(map_path=self.map_path)
        other.load()
        self.assertEqual(other.restore(result.text).text, f'password = "{value}"\r\n')

    def test_loaded_short_originals_restore_but_do_not_replace_words(self) -> None:
        # A map saved by an older ulak holds a one-character URL password.
        legacy = {
            "version": 1,
            "rules_version": RULES_VERSION,
            "placeholders": {
                "__REDACTED_basic_auth_url_1__": "a",
                "__REDACTED_aws_access_key_1__": AWS_KEY,
            },
            "reserved": [],
        }
        secretstore.write_protected(self.map_path, json.dumps(legacy).encode("utf-8"))
        r = make(map_path=self.map_path)
        r.load()
        self.assertEqual(r.restore("__REDACTED_basic_auth_url_1__").text, "a")
        text = "ulak/core/step_collect.py ve normal yanit"
        self.assertEqual(r.redact(text, "x").text, text)
        self.assertEqual(r.redact("-p a", "x").text, "-p a")
        self.assertEqual(r.redact(f"k {AWS_KEY}", "x").text, "k __REDACTED_aws_access_key_1__")
        again = r.redact("https://u:a@example.invalid/", "probe")
        self.assertEqual(again.text, "https://u:__REDACTED_basic_auth_url_1__@example.invalid/")

    def test_loaded_code_from_the_unquoted_rule_is_not_replaced(self) -> None:
        # An older ulak redacted `key = terminal.read_key(0.0)`; the map
        # keeps that entry, but the code is no longer replaced elsewhere.
        legacy = {
            "version": 1,
            "rules_version": RULES_VERSION,
            "placeholders": {
                "__REDACTED_generic_assignment_unquoted_1__": "terminal.read_key(0.0)",
                "__REDACTED_generic_assignment_unquoted_2__": "Tr0ub4dor3x",
            },
            "reserved": [],
        }
        secretstore.write_protected(self.map_path, json.dumps(legacy).encode("utf-8"))
        r = make(map_path=self.map_path)
        r.load()
        text = "x = terminal.read_key(0.0)\n"
        self.assertEqual(r.redact(text, "src/a.py").text, text)
        self.assertEqual(
            r.restore("__REDACTED_generic_assignment_unquoted_1__").text, "terminal.read_key(0.0)"
        )
        self.assertEqual(
            r.redact("echo Tr0ub4dor3x", "run").text,
            "echo __REDACTED_generic_assignment_unquoted_2__",
        )

    def test_loaded_defaults_and_templates_are_not_replaced(self) -> None:
        # Maps from before the filters of basic_auth_url and
        # connection_string_password hold "password" and "{secret}".
        legacy = {
            "version": 1,
            "rules_version": RULES_VERSION,
            "placeholders": {
                "__REDACTED_basic_auth_url_1__": "password",
                "__REDACTED_connection_string_password_1__": "{secret}",
                "__REDACTED_basic_auth_url_2__": "S3cr3tPa55w0rd",
            },
            "reserved": [],
        }
        secretstore.write_protected(self.map_path, json.dumps(legacy).encode("utf-8"))
        r = make(map_path=self.map_path)
        r.load()
        text = "Enter the password; f-string {secret} stays.\n"
        self.assertEqual(r.redact(text, "docs/a.md").text, text)
        self.assertEqual(r.restore("__REDACTED_basic_auth_url_1__").text, "password")
        self.assertEqual(
            r.redact("echo S3cr3tPa55w0rd", "run").text, "echo __REDACTED_basic_auth_url_2__"
        )

    def test_save_and_load_without_map_path(self) -> None:
        r = make(map_path=None)
        r.redact(AWS_KEY, "x")
        r.save()
        r.load()
        self.assertEqual(r.restore("__REDACTED_aws_access_key_1__").text, AWS_KEY)
        self.assertEqual(list(self.dir.iterdir()), [])


class EntropyTests(unittest.TestCase):
    def setUp(self) -> None:
        rng = random.Random(20261017)
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        self.value = "".join(rng.choice(alphabet) for _ in range(48))
        self.assertGreater(shannon(self.value), 4.5)
        self.hex_value = "".join(rng.choice("0123456789abcdef") for _ in range(40))
        self.assertGreater(shannon(self.hex_value), 3.0)

    def test_entropy_off_by_default(self) -> None:
        text = f'# the session token follows\nvalue = "{self.value}"\n'
        result = make().redact(text, "x")
        self.assertEqual(result.text, text)
        self.assertEqual(result.hits, ())

    def test_entropy_on_needs_keyword(self) -> None:
        with_keyword = f'# the session token follows\nvalue = "{self.value}"\n'
        result = make(entropy=True).redact(with_keyword, "x")
        self.assertEqual(
            result.text, '# the session token follows\nvalue = "__REDACTED_high_entropy_1__"\n'
        )
        self.assertEqual(result.hits, (("high_entropy", 1),))
        hex_text = f"# signing secret\nvalue = '{self.hex_value}'\n"
        self.assertEqual(make(entropy=True).redact(hex_text, "x").hits, (("high_entropy", 1),))
        without = f'value = "{self.value}"\nother = "{self.hex_value}"\n'
        self.assertEqual(make(entropy=True).redact(without, "x").text, without)
        far = "# token\n" + "z" * 150 + "\n" + f'value = "{self.value}"\n'
        self.assertEqual(make(entropy=True).redact(far, "x").text, far)

    def test_entropy_low_values_and_exemptions(self) -> None:
        low = '# token\nvalue = "' + "ab" * 20 + '"\n'
        self.assertEqual(make(entropy=True).redact(low, "x").text, low)
        # 3.17 bits per character, below 3.0 after the digits-only penalty.
        digits = '# token\nvalue = "' + "123456789" * 4 + '"\n'
        self.assertEqual(make(entropy=True).redact(digits, "x").text, digits)
        allowed = f'# token\nvalue = "{self.value}"  # ulak:allow-secret\n'
        self.assertEqual(make(entropy=True).redact(allowed, "x").text, allowed)
        text = f'# token\nvalue = "{self.value}"\n'
        self.assertEqual(make(entropy=True, disabled=["high_entropy"]).redact(text, "x").text, text)


class MultilineAndWindowTests(unittest.TestCase):
    def _key_block(self, eol: str) -> str:
        body = [("MIIEow" + "IBAAKCAQEA" + "q1W2e3R4" * 6)[:64] for _ in range(6)]
        return eol.join(["-----BEGIN RSA PRIVATE KEY-----", *body, "-----END RSA PRIVATE KEY-----"])

    def test_private_key_block_multiline(self) -> None:
        for eol in ("\n", "\r\n"):
            with self.subTest(eol=repr(eol)):
                block = self._key_block(eol)
                text = f"before{eol}{block}{eol}after{eol}"
                r = make()
                result = r.redact(text, "deploy/notes.txt")
                self.assertEqual(
                    result.text, f"before{eol}__REDACTED_private_key_block_1__{eol}after{eol}"
                )
                self.assertEqual(result.hits, (("private_key_block", 1),))
                self.assertEqual(r.restore(result.text).text, text)

    def test_long_line_windowed(self) -> None:
        tokens = ["ghp_" + format(i, "02d") * 18 for i in range(6)]
        positions = [0, 1990, 2985, 3999, 7000, 9958]
        line = list("x," * 5000)
        for token, pos in zip(tokens, positions):
            line[pos] = " "
            line[pos + 1 : pos + 1 + len(token)] = list(token)
            line[pos + 1 + len(token)] = " "
        text = "head\n" + "".join(line) + "\ntail " + AWS_KEY + "\n"
        self.assertGreater(len(text.splitlines()[1]), 2000)
        r = make()
        result = r.redact(text, "dist/app.min.js")
        for token in tokens:
            self.assertNotIn(token, result.text)
        self.assertNotIn(AWS_KEY, result.text)
        self.assertEqual(dict(result.hits), {"github_token": 6, "aws_access_key": 1})
        self.assertEqual(r.restore(result.text).text, text)

    def test_long_token_on_window_edge_fully_hidden(self) -> None:
        token = "ghp_" + "Ab9" * 60
        text = "y" * 1950 + " " + token + " " + "y" * 3000
        result = make().redact(text, "x")
        self.assertEqual(result.text, "y" * 1950 + " __REDACTED_github_token_1__ " + "y" * 3000)


RULE_NAMES = (
    "aws_access_key",
    "aws_secret_key",
    "github_token",
    "gitlab_token",
    "slack_token",
    "slack_webhook",
    "google_api_key",
    "openai_key",
    "anthropic_key",
    "stripe_key",
    "sendgrid_key",
    "twilio_key",
    "npm_token",
    "pypi_token",
    "huggingface_token",
    "databricks_token",
    "azure_storage_key",
    "azure_client_secret",
    "azure_sas",
    "private_key_block",
    "jwt",
    "bearer_header",
    "basic_auth_url",
    "connection_string_password",
    "generic_assignment",
    "generic_assignment_unquoted",
    "generic_assignment_json",
    "telegram_bot_token",
    "discord_bot_token",
)

# Pieces used to build fake values. None of them is a real credential.
_B40 = "Zq8/vR3k" * 5  # 40 characters over [0-9a-zA-Z/+]
_PEM_BODY = "\n".join(["MIIEow" + "Ab3Cd4Ef5Gh6" * 5 + "Ij"] * 4)
_PRIVATE = "PRIVATE" + " KEY"


def _redact(text: str, origin: str = "src/app.py") -> RedactResult:
    redactor = Redactor(
        enabled=True,
        mode="placeholder",
        disabled=(),
        allow_paths=(),
        entropy=False,
        map_path=None,
    )
    return redactor.redact(text, origin)


class RuleTestCase(unittest.TestCase):
    def assert_hit(self, rule: str, text: str, secret: str) -> RedactResult:
        result = _redact(text)
        self.assertIn(rule, dict(result.hits), f"{rule} did not fire on {text!r}")
        self.assertNotIn(secret, result.text)
        self.assertIn(f"__REDACTED_{rule}_1__", result.text)
        self.assertFalse(result.blocked)
        return result

    def assert_miss(self, rule: str, text: str, *, unchanged: bool = True) -> None:
        result = _redact(text)
        self.assertNotIn(rule, dict(result.hits), f"{rule} fired on {text!r}")
        self.assertNotIn(f"__REDACTED_{rule}_", result.text)
        if unchanged:
            self.assertEqual(result.text, text)
            self.assertEqual(tuple(result.hits), ())


class RuleTableShapeTests(unittest.TestCase):
    def test_every_documented_rule_name_present(self) -> None:
        names = {rule.name for rule in RULES}
        self.assertEqual(names, set(RULE_NAMES))
        self.assertGreaterEqual(len(RULES), 26)

    def test_rule_fields(self) -> None:
        for rule in RULES:
            with self.subTest(rule=rule.name):
                self.assertIsInstance(rule, Rule)
                self.assertRegex(rule.name, r"^[a-z0-9_]+$")
                self.assertLessEqual(rule.group, rule.pattern.groups)
                self.assertTrue(rule.note)
                if rule.keyword is not None:
                    self.assertEqual(rule.keyword, rule.keyword.lower())

    def test_only_documented_keywords(self) -> None:
        keywords = {rule.name: rule.keyword for rule in RULES if rule.keyword is not None}
        self.assertEqual(keywords, {"aws_secret_key": "aws", "twilio_key": "twilio"})

    def test_rules_version_is_a_string(self) -> None:
        self.assertIsInstance(RULES_VERSION, str)
        self.assertTrue(RULES_VERSION)

    def test_accept_match_rejects_existing_placeholder(self) -> None:
        rule = next(r for r in RULES if r.name == "generic_assignment_unquoted")
        value = "__REDACTED_jwt_1__"
        self.assertFalse(accept_match(rule, value, "token = " + value))

    def test_accept_match_generic_placeholder_filter(self) -> None:
        rule = next(r for r in RULES if r.name == "generic_assignment")
        for value in (
            "changeme",
            "your_api_key",
            "my-example-key",
            "xxxxxxxx",
            "<api-key-goes-here>",
            "{api_key_1}",
            "${API_KEY_1}",
            "%API_KEY_1%",
            "{{ api_key_1 }}",
            "@API_KEY_1@",
            "true",
            "NULL",
            "11111111",
            "abc***def",
            "sk_test_xxxxxxxxxxxx",
        ):
            with self.subTest(value=value):
                self.assertFalse(accept_match(rule, value, f'password = "{value}"'))
        # Markers inside a value that also holds digits do not make it a
        # placeholder: random tokens contain "xXx" and real passwords "Example".
        for value in ("Tr0ub4dor&3x", "k9XxX2mQ7pLr4Tz8", "MyExamplePass42!", "abc***def123"):
            with self.subTest(value=value):
                self.assertTrue(accept_match(rule, value, f'password = "{value}"'))


class RuleHitMissTests(RuleTestCase):
    # aws_access_key

    def test_rule_aws_access_key_hit(self) -> None:
        for prefix in ("AKIA", "ASIA", "A3T" + "X"):
            secret = prefix + "Q3VX7Z2MQ3VX7Z2M"
            with self.subTest(prefix=prefix):
                self.assert_hit("aws_access_key", f'key_id = "{secret}"\n', secret)

    def test_rule_aws_access_key_miss(self) -> None:
        # 15 characters after the prefix, and the documented example.
        self.assert_miss("aws_access_key", 'key_id = "' + "AKIA" + "Q3VX7Z2MQ3VX7Z2" + '"\n')
        self.assert_miss("aws_access_key", 'key_id = "' + "AKIA" + "IOSFODNN7" + "EXAMPLE" + '"\n')

    # aws_secret_key

    def test_rule_aws_secret_key_hit(self) -> None:
        self.assert_hit("aws_secret_key", f'AWS_KEY = "{_B40}"\n', _B40)
        self.assert_hit("aws_secret_key", f"aws_token: '{_B40}'\n", _B40)

    def test_rule_aws_secret_key_miss(self) -> None:
        # 39 characters.
        self.assert_miss("aws_secret_key", f'AWS_KEY = "{_B40[:39]}"\n')
        # No "aws" keyword near the value.
        self.assert_miss("aws_secret_key", f'cloud_key = "{_B40}"\n')
        # The canonical documentation example.
        example = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCY" + "EXAMPLEKEY"
        self.assert_miss("aws_secret_key", f'AWS_KEY = "{example}"\n')

    # github_token

    def test_rule_github_token_hit(self) -> None:
        cases = (
            "ghp_" + "a1B2" * 9,
            "gho_" + "a1B2" * 9,
            "github_" + "pat_" + "11AbCdEfG" + "_a1B2c3D4e5" * 7 + "x",
            "ghs_" + "12345_" + "Ab1.Cd2-Ef3_" * 9,
        )
        for secret in cases:
            with self.subTest(secret=secret[:8]):
                self.assert_hit("github_token", f"push with {secret} now\n", secret)

    def test_rule_github_token_miss(self) -> None:
        self.assert_miss("github_token", "push with " + "ghp_" + "a1B2" * 8 + "a1B" + " now\n")
        self.assert_miss("github_token", "push with " + "ghx_" + "a1B2" * 9 + " now\n")

    # gitlab_token

    def test_rule_gitlab_token_hit(self) -> None:
        for prefix in ("glpat-", "gldt-", "glrt-"):
            secret = prefix + "x9Yz" * 5
            with self.subTest(prefix=prefix):
                self.assert_hit("gitlab_token", f"use {secret} here\n", secret)

    def test_rule_gitlab_token_miss(self) -> None:
        self.assert_miss("gitlab_token", "use " + "glpat-" + "x9Yz" * 4 + "x9Y" + " here\n")
        self.assert_miss("gitlab_token", "use " + "glxyz-" + "x9Yz" * 5 + " here\n")

    # slack_token

    def test_rule_slack_token_hit(self) -> None:
        cases = (
            "xox" + "b-" + "1234567890-" + "abcdEFGH12",
            "xox" + "p-" + "1234567890-1234567890-" + "abcdEFGH12",
            "xapp" + "-1-" + "A0123BCDE45-" + "1234567890123-" + "abcdef0123456789" * 4,
        )
        for secret in cases:
            with self.subTest(secret=secret[:5]):
                self.assert_hit("slack_token", f"SLACK = {secret!r}\n", secret)

    def test_rule_slack_token_miss(self) -> None:
        self.assert_miss("slack_token", "slack: " + "xox" + "z-" + "1234567890-abcd" + "\n")
        self.assert_miss("slack_token", "slack: " + "xox" + "b-" + "12345" + "\n")

    # slack_webhook

    def test_rule_slack_webhook_hit(self) -> None:
        secret = "https://hooks.slack.com/services/" + "T0000/B0000/" + "Xy12" * 6
        result = self.assert_hit("slack_webhook", f"url = {secret}\n", secret)
        self.assertEqual(result.text, "url = __REDACTED_slack_webhook_1__\n")

    def test_rule_slack_webhook_miss(self) -> None:
        self.assert_miss("slack_webhook", "url = https://hooks.slack.com/services/T0000\n")
        self.assert_miss("slack_webhook", "url = https://hooks.slack.com/apps/" + "Xy12" * 6 + "\n")

    # google_api_key

    def test_rule_google_api_key_hit(self) -> None:
        secret = "AIza" + "Sy" + "Ab3_-Cd4" * 4 + "x"
        self.assert_hit("google_api_key", f'maps("{secret}")\n', secret)

    def test_rule_google_api_key_miss(self) -> None:
        self.assert_miss("google_api_key", 'maps("' + "AIza" + "Sy" + "Ab3_-Cd4" * 4 + '")\n')

    # openai_key

    def test_rule_openai_key_hit(self) -> None:
        cases = (
            "sk-" + "proj-" + "Ab12Cd34" * 5,
            "sk-" + "svcacct-" + "Ab12Cd34" * 6,
            "sk-" + "abc123" * 3 + "T3Blbk" + "FJ" + "def456" * 4,
        )
        for secret in cases:
            with self.subTest(secret=secret[:8]):
                self.assert_hit("openai_key", f"client({secret})\n", secret)

    def test_rule_openai_key_miss(self) -> None:
        self.assert_miss(
            "openai_key", "client(" + "sk-" + "proj-" + "Ab12Cd34" * 4 + "Ab12Cd3" + ")\n"
        )
        self.assert_miss("openai_key", "client(" + "sk-" + "abc123" * 3 + "def456" * 4 + ")\n")

    # anthropic_key

    def test_rule_anthropic_key_hit(self) -> None:
        for kind in ("api03-", "admin01-"):
            secret = "sk-" + "ant-" + kind + "Ab1_Cd2x" * 10
            with self.subTest(kind=kind):
                self.assert_hit("anthropic_key", f"client({secret})\n", secret)

    def test_rule_anthropic_key_miss(self) -> None:
        near = "sk-" + "ant-" + "api03-" + "Ab1_Cd2x" * 9 + "Ab1_Cd2"
        self.assert_miss("anthropic_key", f"client({near})\n")
        other = "sk-" + "ant-" + "api99-" + "Ab1_Cd2x" * 10
        self.assert_miss("anthropic_key", f"client({other})\n")

    # stripe_key

    def test_rule_stripe_key_hit(self) -> None:
        for kind in ("sk_" + "live_", "rk_" + "test_"):
            secret = kind + "Zx9Qw8Er7Ty6" * 2
            with self.subTest(kind=kind):
                self.assert_hit("stripe_key", f"charge({secret})\n", secret)

    def test_rule_stripe_key_miss(self) -> None:
        self.assert_miss("stripe_key", "charge(" + "sk_" + "live_" + "abc123" + ")\n")
        self.assert_miss("stripe_key", "charge(" + "pk_" + "live_" + "Zx9Qw8Er7Ty6" * 2 + ")\n")

    # sendgrid_key

    def test_rule_sendgrid_key_hit(self) -> None:
        secret = "SG." + "Ab3dEf6hIj" * 2 + "Kl" + "." + "Mn2pQr5tUv" * 4 + "Wx3"
        self.assert_hit("sendgrid_key", f"mail({secret})\n", secret)

    def test_rule_sendgrid_key_miss(self) -> None:
        near = "SG." + "Ab3dEf6hIj" * 2 + "Kl" + "." + "Mn2pQr5tUv" * 4 + "Wx"
        self.assert_miss("sendgrid_key", f"mail({near})\n")

    # twilio_key

    def test_rule_twilio_key_hit(self) -> None:
        secret = "SK" + "0123456789abcdef" * 2
        self.assert_hit("twilio_key", f'twilio_sid = "{secret}"\n', secret)

    def test_rule_twilio_key_miss(self) -> None:
        # Same shape, but no "twilio" keyword within 200 characters.
        secret = "SK" + "0123456789abcdef" * 2
        self.assert_miss("twilio_key", f'sid = "{secret}"\n')

    def test_rule_twilio_key_keyword_distance(self) -> None:
        secret = "SK" + "0123456789abcdef" * 2
        self.assert_hit("twilio_key", "twilio" + "." * 150 + " " + secret + "\n", secret)
        self.assert_hit("twilio_key", secret + " " + "." * 150 + "twilio\n", secret)
        self.assert_miss("twilio_key", "twilio" + "." * 250 + " " + secret + "\n")
        self.assert_miss("twilio_key", secret + " " + "." * 250 + "twilio\n")

    # npm_token

    def test_rule_npm_token_hit(self) -> None:
        secret = "npm_" + "Ab3Cd4Ef5G" * 3 + "h6Ij7K"
        self.assert_hit("npm_token", f"//registry/:_auth {secret}\n", secret)

    def test_rule_npm_token_miss(self) -> None:
        near = "npm_" + "Ab3Cd4Ef5G" * 3 + "h6Ij7"
        self.assert_miss("npm_token", f"//registry/:_auth {near}\n")

    # pypi_token

    def test_rule_pypi_token_hit(self) -> None:
        secret = "pypi-" + "AgEIcHlwaS5vcmc" + "Ab3_Cd4-" * 6 + "Ef"
        self.assert_hit("pypi_token", f"upload {secret}\n", secret)

    def test_rule_pypi_token_miss(self) -> None:
        near = "pypi-" + "AgEIcHlwaS5vcmc" + "Ab3_Cd4-" * 6 + "E"
        self.assert_miss("pypi_token", f"upload {near}\n")

    # huggingface_token

    def test_rule_huggingface_token_hit(self) -> None:
        secret = "hf_" + "AbCdEfGhIj" * 3 + "KlMn"
        self.assert_hit("huggingface_token", f"login({secret})\n", secret)

    def test_rule_huggingface_token_miss(self) -> None:
        self.assert_miss("huggingface_token", "login(" + "hf_" + "AbCdEfGhIj" * 3 + "KlM" + ")\n")

    # databricks_token

    def test_rule_databricks_token_hit(self) -> None:
        for suffix in ("", "-2"):
            secret = "dapi" + "0123456789abcdef" * 2 + suffix
            with self.subTest(suffix=suffix):
                self.assert_hit("databricks_token", f"connect({secret})\n", secret)

    def test_rule_databricks_token_miss(self) -> None:
        near = "dapi" + "0123456789abcdef" + "0123456789abcde"
        self.assert_miss("databricks_token", f"connect({near})\n")

    # azure_storage_key

    def test_rule_azure_storage_key_hit(self) -> None:
        secret = "Zm9vYmFy" * 10 + "Ab3+Cd" + "=="
        text = (
            "DefaultEndpointsProtocol=https;AccountName=acct;"
            f"AccountKey={secret};EndpointSuffix=example.invalid\n"
        )
        self.assert_hit("azure_storage_key", text, secret)

    def test_rule_azure_storage_key_miss(self) -> None:
        short = "Zm9vYmFy" * 10 + "Ab3+C"
        self.assert_miss(
            "azure_storage_key",
            f"DefaultEndpointsProtocol=https;AccountName=acct;AccountKey={short};X=y\n",
        )
        azurite = (
            "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsu"
            + "Fq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="
        )
        self.assert_miss(
            "azure_storage_key",
            f"DefaultEndpointsProtocol=http;AccountName=devstoreaccount1;AccountKey={azurite};\n",
        )

    # azure_client_secret

    def test_rule_azure_client_secret_hit(self) -> None:
        secret = "abc" + "8" + "Q~" + "Ab1.Cd2_Ef3~" * 2 + "Gh4.Ij5_Kl"
        self.assert_hit("azure_client_secret", f'client_cred = "{secret}"\n', secret)

    def test_rule_azure_client_secret_two_values_one_space_apart(self) -> None:
        # The boundary before the second value is the space after the first.
        first = "abc" + "8" + "Q~" + "Ab1.Cd2_Ef3~" * 2 + "Gh4.Ij5_Kl"
        second = "xyz" + "7" + "Q~" + "Zy9.Xw8_Vu7~" * 2 + "Ts6.Rq5_Po"
        result = _redact(f"{first} {second}\n")
        self.assertNotIn(first, result.text)
        self.assertNotIn(second, result.text)
        self.assertEqual(dict(result.hits).get("azure_client_secret"), 2)

    def test_rule_azure_client_secret_miss(self) -> None:
        near = "abc" + "8" + "Q~" + "Ab1.Cd2_Ef3~" * 2 + "Gh4.Ij"
        self.assert_miss("azure_client_secret", f'client_cred = "{near}"\n')

    # azure_sas

    def test_rule_azure_sas_hit(self) -> None:
        secret = "Zm9vYmFy" * 5 + "%3D"
        url = f"https://example.invalid/c/b?sv=2022-11-02&sp=r&sig={secret}"
        self.assert_hit("azure_sas", f"fetch {url}\n", secret)

    def test_rule_azure_sas_miss(self) -> None:
        url = "https://example.invalid/c/b?sv=2022-11-02&sp=r&sig=" + "Zm9vYmFy" * 4 + "Zm9vYmF"
        self.assert_miss("azure_sas", f"fetch {url}\n")
        self.assert_miss(
            "azure_sas", "fetch https://example.invalid/?design=" + "Zm9vYmFy" * 6 + "\n"
        )

    # private_key_block

    def test_rule_private_key_block_hit(self) -> None:
        for kind in ("RSA ", "", "OPENSSH "):
            for eol in ("\n", "\r\n"):
                body = _PEM_BODY.replace("\n", eol)
                block = f"-----BEGIN {kind}{_PRIVATE}-----{eol}{body}{eol}-----END {kind}{_PRIVATE}-----"
                with self.subTest(kind=kind, eol=eol):
                    result = self.assert_hit(
                        "private_key_block", f"key:{eol}{block}{eol}tail{eol}", block
                    )
                    self.assertEqual(
                        result.text, f"key:{eol}__REDACTED_private_key_block_1__{eol}tail{eol}"
                    )
                    self.assertNotIn("MIIEow", result.text)

    def test_rule_private_key_block_putty_hit(self) -> None:
        block = (
            "PuTTY-User-Key-File-3: ssh-ed25519\n"
            "Encryption: none\n"
            "Comment: fake\n"
            "Public-Lines: 2\n" + "AAAAC3Nza" + "Ab3Cd4Ef5Gh6" * 5 + "\n"
            "Private-Lines: 1\n" + "AAAAIB" + "Ij7Kl8Mn9Op0" * 3 + "\n"
            "Private-MAC: " + "0123456789abcdef" * 4
        )
        result = self.assert_hit("private_key_block", block + "\n", block)
        self.assertEqual(result.text, "__REDACTED_private_key_block_1__\n")

    def test_rule_private_key_block_miss(self) -> None:
        public = f"-----BEGIN PUBLIC KEY-----\n{_PEM_BODY}\n-----END PUBLIC KEY-----\n"
        self.assert_miss("private_key_block", public)
        # A header with a body shorter than 64 characters.
        short = f"-----BEGIN {_PRIVATE}-----\nAb3Cd4\n-----END {_PRIVATE}-----\n"
        self.assert_miss("private_key_block", short)

    # jwt

    def test_rule_jwt_hit(self) -> None:
        secret = (
            "ey" + "JhbGciOiJIUzI1NiJ9" + ".ey" + "JzdWIiOiIxMjM0NTY3ODkwIn0" + ".Ab3_Cd4-Ef5_Gh6x"
        )
        self.assert_hit("jwt", f'session = "{secret}"\n', secret)

    def test_rule_jwt_miss(self) -> None:
        near = "ey" + "JhbGci" + ".ey" + "JzdWIiOiIxMjM0NTY3ODkwIn0" + ".Ab3_Cd4-Ef5_Gh6x"
        self.assert_miss("jwt", f'session = "{near}"\n')

    # bearer_header

    def test_rule_bearer_header_hit(self) -> None:
        secret = "Zx9Qw8Er7Ty6Ui5Op4As3"
        result = self.assert_hit("bearer_header", f"Authorization: Bearer {secret}\n", secret)
        self.assertEqual(result.text, "Authorization: Bearer __REDACTED_bearer_header_1__\n")

    def test_rule_bearer_header_miss(self) -> None:
        self.assert_miss("bearer_header", "Authorization: Bearer abc123\n")
        self.assert_miss("bearer_header", "Send a bearer token in the header.\n")

    # basic_auth_url

    def test_rule_basic_auth_url_hit(self) -> None:
        secret = "S3cr3tPa55w0rd"
        result = self.assert_hit(
            "basic_auth_url", f"git clone https://alice:{secret}@example.invalid/r.git\n", secret
        )
        self.assertIn("https://alice:__REDACTED_basic_auth_url_1__@example.invalid/", result.text)

    def test_rule_basic_auth_url_miss(self) -> None:
        self.assert_miss("basic_auth_url", "git clone https://alice@example.invalid/r.git\n")
        self.assert_miss(
            "basic_auth_url", "git clone https://alice:{password}@example.invalid/r.git\n"
        )

    def test_rule_basic_auth_url_skips_templates_and_defaults(self) -> None:
        for text in (
            # Templates and placeholders.
            "url = postgres://app:$DB_PASS@db.example.invalid/app\n",
            "url = postgres://app:<password>@db.example.invalid/app\n",
            "url = postgres://app:%DB_PASS%@db.example.invalid/app\n",
            "url = postgres://app:********@db.example.invalid/app\n",
            # Well-known defaults, in any case.
            "DATABASE_URL: postgres://app:password@db:5432/app\n",
            "proxy (http://user:password@host:port), or use the clipboard backend\n",
            "url = redis://default:Secret@cache.example.invalid\n",
            # The user name repeated as the password.
            "url = postgres://postgres:postgres@localhost/app\n",
            "url = amqp://deploy:deploy@mq.example.invalid/\n",
        ):
            with self.subTest(text=text):
                self.assert_miss("basic_auth_url", text)

    def test_rule_basic_auth_url_keeps_real_passwords(self) -> None:
        for secret in ("Z7-tail", "p4ssword", "Correcthorsebattery", "postgres2026"):
            with self.subTest(secret=secret):
                self.assert_hit(
                    "basic_auth_url", f"url = postgres://app:{secret}@db.example.invalid/\n", secret
                )

    # connection_string_password

    def test_rule_connection_string_password_hit(self) -> None:
        secret = "Hunt3r2Xyz"
        text = f"Server=db.example.invalid;Database=app;User Id=app;Password={secret};\n"
        result = self.assert_hit("connection_string_password", text, secret)
        self.assertIn("Server=db.example.invalid;Database=app;", result.text)

    def test_rule_connection_string_password_miss(self) -> None:
        # No ';' and no other key=value pair on the line.
        self.assert_miss("connection_string_password", "login with Password=Hunt3r2Xyz today\n")
        # A ';' but no other key=value pair.
        self.assert_miss("connection_string_password", "String pwd = getPwd2();\n")

    def test_rule_connection_string_password_skips_templates_and_defaults(self) -> None:
        for value in ("{secret}", "${DB_PASS}", "<password>", "%DB_PASS%", "password", "Admin"):
            with self.subTest(value=value):
                self.assert_miss(
                    "connection_string_password",
                    f"Server=db.example.invalid;User Id=app;Password={value};\n",
                )

    # generic_assignment

    def test_rule_generic_assignment_hit(self) -> None:
        secret = "Tr0ub4dor&3x"
        for text in (
            f'password = "{secret}"\n',
            f"api_key: '{secret}'\n",
            f"$token => '{secret}',\n",
            f'client_secret := "{secret}"\n',
        ):
            with self.subTest(text=text):
                self.assert_hit("generic_assignment", text, secret)

    def test_rule_generic_assignment_miss(self) -> None:
        for text in (
            'password = "changeme"\n',
            'password = "${DB_PASSWORD}"\n',
            'api_key = "your_api_key"\n',
            'token = "xxxxxxxxxxxx"\n',
            'secret = "<put-secret-here>"\n',
            'password = "Sh0rt1"\n',
        ):
            with self.subTest(text=text):
                self.assert_miss("generic_assignment", text)

    # generic_assignment_unquoted

    def test_rule_generic_assignment_unquoted_hit(self) -> None:
        secret = "Tr0ub4dor3x"
        for text in (
            f"DB_PASSWORD={secret}\n",
            f"  api_token: {secret}\n",
            f"secret = {secret} ; comment\n",
            f"db.password={secret} # comment\r\n",
        ):
            with self.subTest(text=text):
                self.assert_hit("generic_assignment_unquoted", text, secret)

    def test_rule_generic_assignment_unquoted_miss(self) -> None:
        for text in (
            "DB_PASSWORD=changeme\n",
            "password: ${DB_PASSWORD}\n",
            "db_password=sh0rt1\n",
            "secret_key = settings.SECRET_KEY\n",
            "description = Tr0ub4dor3x\n",
        ):
            with self.subTest(text=text):
                self.assert_miss("generic_assignment_unquoted", text)

    def test_rule_generic_assignment_unquoted_skips_code(self) -> None:
        # Lines of ulak's own source that a session redacted before the
        # code filter: calls, indexes, argument lines and open calls.
        for text in (
            "        key = terminal.read_key(0.0)\n",
            "        tokens = self.device_auth().login()\n",
            "            token = self.auth.token(force_refresh=True)\n",
            "    api_key = profiles.ProfileStore(global_dir).stored_key(config.profile)\n",
            "            token = self.tokens[j]\n",
            "        tokens = index.tokens[start:]\n",
            "    GLOBAL_ONLY_KEYS: frozenset[str]\n",
            "        tokens = argparse.Namespace(expires_at=1)\n",
            "    tokens = m365_auth.TokenSet(\n",
            "            read_key=scripted(keys),\n",
            "        KEY_ENV: API_KEY,\n",
            "            secret_patterns=SECRET_FILE_PATTERNS,\n",
            "    read_key: ReadKey,\n",
            "        key = tuple(block)\r\n",
        ):
            with self.subTest(text=text):
                self.assert_miss("generic_assignment_unquoted", text)

    def test_rule_generic_assignment_unquoted_code_filter_keeps_secrets(self) -> None:
        for secret in (
            "Tr0ub4dor3x",
            "Zq81_" + "kq0Plm9",
            "abc+/def==ghi",
            "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl",
            "Pass(word)9x!",
            "token[1]extra",
        ):
            with self.subTest(secret=secret):
                self.assert_hit("generic_assignment_unquoted", f"API_KEY={secret}\n", secret)

    # generic_assignment_json

    def test_rule_generic_assignment_json_hit(self) -> None:
        secret = "Tr0ub4dor&3xyz"
        for text in (
            f'{{"apiKey": "{secret}"}}\n',
            f"{{'AWS_SECRET_ACCESS_KEY': '{secret}'}}\n",
            f'  "client-secret" : "{secret}",\n',
        ):
            with self.subTest(text=text):
                self.assert_hit("generic_assignment_json", text, secret)

    def test_rule_generic_assignment_json_miss(self) -> None:
        for text in (
            '{"apiKey": "changeme-please"}\n',
            '{"apiKey": "${API_KEY}"}\n',
            '{"apiKey": "short1"}\n',
            '{"username": "Tr0ub4dor&3xyz"}\n',
        ):
            with self.subTest(text=text):
                self.assert_miss("generic_assignment_json", text)

    def test_rule_generic_assignment_json_skips_prose_for_tokens_and_keys(self) -> None:
        for text in (
            '        "access_token": "the access token",\n',
            '        "refresh_token": "the refresh token",\n',
            '        "calibration_key": "(self) -> str | None",\n',
            "{'api_key': 'your api key here'}\n",
            '{"client_secret": "set in the portal"}\n',
        ):
            with self.subTest(text=text):
                self.assert_miss("generic_assignment_json", text)

    def test_rule_generic_assignment_json_keeps_passphrases(self) -> None:
        secret = "correct horse battery staple"
        for text in (
            f'{{"password": "{secret}"}}\n',
            f"{{'db_password': '{secret}'}}\n",
        ):
            with self.subTest(text=text):
                self.assert_hit("generic_assignment_json", text, secret)

    # telegram_bot_token

    def test_rule_telegram_bot_token_hit(self) -> None:
        secret = "123456789:" + "AAHd1Xy2Zw3Vu4Ts5Rq6Po7Nm8Lk9Ji0Hgx"
        self.assert_hit("telegram_bot_token", f"bot({secret})\n", secret)

    def test_rule_telegram_bot_token_miss(self) -> None:
        self.assert_miss(
            "telegram_bot_token",
            "bot(" + "123456789:" + "AAHd1Xy2Zw3Vu4Ts5Rq6Po7Nm8Lk9Ji0Hg" + ")\n",
        )
        self.assert_miss(
            "telegram_bot_token",
            "bot(" + "1234567:" + "AAHd1Xy2Zw3Vu4Ts5Rq6Po7Nm8Lk9Ji0Hgx" + ")\n",
        )

    # discord_bot_token

    def test_rule_discord_bot_token_hit(self) -> None:
        secret = "M" + "Ab3_Cd4-Ef5" * 2 + "G" + ".Gh6_Ij" + "." + "Kl7-Mn8_Op9" * 2 + "Qr1St"
        self.assert_hit("discord_bot_token", f"bot.run({secret})\n", secret)

    def test_rule_discord_bot_token_miss(self) -> None:
        near = "X" + "Ab3_Cd4-Ef5" * 2 + "G" + ".Gh6_Ij" + "." + "Kl7-Mn8_Op9" * 2 + "Qr1St"
        self.assert_miss("discord_bot_token", f"bot.run({near})\n")


def _jwt(payload_chars: int, sig_chars: int = 342) -> str:
    """A fake JWT with a payload and signature of the given lengths."""
    payload = ("Ab3Cd4Ef5Gh6" * (payload_chars // 12 + 1))[:payload_chars]
    signature = ("Zy9-Xw8_Vu7" * (sig_chars // 11 + 1))[:sig_chars]
    return "ey" + "JhbGciOiJSUzI1NiJ9" + ".ey" + payload + "." + signature


def _escaped_pem(body_chars: int) -> tuple[str, str]:
    """A PEM block written with JSON \\n escapes on one line, and its body."""
    body = ("MIIEow" + "Ab3Cd4Ef5Gh6" * (body_chars // 12 + 1))[:body_chars]
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    header = "-----BEGIN RSA " + _PRIVATE + "-----"
    footer = "-----END RSA " + _PRIVATE + "-----"
    return "\\n".join([header, *lines, footer]) + "\\n", body


class KnownOriginalAndRuleTests(unittest.TestCase):
    """The known-original pass must not hide later secrets from the rules."""

    def test_short_known_original_does_not_hide_later_secrets(self) -> None:
        r = make()
        r.redact("REDIS_URL=redis://u:x@cache.example.invalid:6379\n", "conf")
        token = "ghp_" + "x1" * 18
        result = r.redact(f"token: {token}\n", "out")
        self.assertEqual(result.text, "token: __REDACTED_github_token_1__\n")
        self.assertEqual(result.hits, (("github_token", 1),))
        jwt = _jwt(60, 40).replace("Ab3", "xb3")
        self.assertIn("x", jwt)
        result = r.redact(f"Authorization: Bearer {jwt}\n", "out")
        self.assertNotIn(jwt[:30], result.text)
        self.assertNotIn(jwt[-20:], result.text)
        self.assertEqual(len(placeholders(result.text)), 1)
        self.assertEqual(r.restore(result.text).text, f"Authorization: Bearer {jwt}\n")
        body = "\n".join(["MIIEow" + "xQ3Cd4Ef5Gh6" * 5 + "Ij"] * 25)
        block = f"-----BEGIN RSA {_PRIVATE}-----\n{body}\n-----END RSA {_PRIVATE}-----"
        result = r.redact(f"key:\n{block}\nend\n", "out")
        self.assertEqual(result.text, "key:\n__REDACTED_private_key_block_1__\nend\n")
        self.assertEqual(r.restore(result.text).text, f"key:\n{block}\nend\n")

    def test_known_original_does_not_remove_rule_keyword(self) -> None:
        r = make()
        r.redact("DATABASE_URL: postgres://app:apikey@db:5432/app\n", "compose.yml")
        secret = "Qz7vLp2Wn9xK"
        text = f'apikey = "{secret}"\n'
        result = r.redact(text, "settings.py")
        self.assertNotIn(secret, result.text)
        self.assertEqual(
            result.text,
            '__REDACTED_basic_auth_url_1__ = "__REDACTED_generic_assignment_1__"\n',
        )
        self.assertEqual(r.restore(result.text).text, text)

    def test_known_original_inside_longer_secret(self) -> None:
        r = make()
        r.redact("url = postgres://app:pgsecret@db.example.invalid/app\n", "conf")
        text = 'api_key = "pgsecret_Pr0d!2026xyz"\n'
        result = r.redact(text, "settings.py")
        self.assertEqual(result.text, 'api_key = "__REDACTED_generic_assignment_1__"\n')
        self.assertEqual(result.hits, (("generic_assignment", 1),))
        self.assertEqual(r.restore(result.text).text, text)

    def test_known_original_across_rule_edge_merged(self) -> None:
        with short_known_originals():
            r = make()
            r.redact("url = https://u:Z7-tail@h.example.invalid/\n", "conf")
            text = "t ghp_" + "a1" * 18 + "Z7-tail end\n"
            result = r.redact(text, "out")
            self.assertEqual(result.text, "t __REDACTED_github_token_1__ end\n")
            self.assertEqual(r.restore(result.text).text, text)

    def test_known_originals_overlapping_at_their_ends(self) -> None:
        # A short known original that starts earlier and runs into a longer
        # known original must not win: the longer one is hidden whole.
        with short_known_originals():
            token = "ghp_" + "Zq8" * 12
            r = make()
            r.redact("u = postgres://app:xgh@db.example.invalid/x\n", "conf")
            r.redact(f"t = {token}\n", "out")
            text = f"blob=x{token}\n"
            result = r.redact(text, "out")
            self.assertEqual(result.text, "blob=x__REDACTED_github_token_1__\n")
            self.assertEqual(r.restore(result.text).text, text)
            # The other way round: the short original starts inside the long one.
            long = "Qw3rty" + "Zx81kq" + "Plm9"
            short = "Plm9" + "Tail77"
            r2 = make()
            r2.redact(f'password = "{short}"\n', "a")
            r2.redact(f'password = "{long}"\n', "b")
            text = "v=" + long + "Tail77 end\n"
            result = r2.redact(text, "c")
            self.assertEqual(result.text, "v=__REDACTED_generic_assignment_2__Tail77 end\n")
            self.assertEqual(r2.restore(result.text).text, text)

    def test_many_occurrences_of_short_known_originals_stay_linear(self) -> None:
        # Two one-character URL passwords that occur on every other
        # character. Overlap bookkeeping that inserts into a sorted list is
        # quadratic here (about 20 s for this size). C1: the linear pass
        # still took 1.5 s on a fast machine and 9.0 s on a Windows CI
        # runner, from Python work per occurrence; with the bulk path and
        # C-level sorts it takes 0.8 s there, about half of it the rule
        # scan of the 1.6 MB line. The bound stays 8.0 s.
        with short_known_originals():
            r = make()
            r.redact("u = postgres://app:a@db.example.invalid/x\n", "conf")
            r.redact("u = postgres://app:b@db.example.invalid/x\n", "conf")
            pair = 800_000
            started = time.perf_counter()
            result = r.redact("ab" * pair, "out")
            elapsed = time.perf_counter() - started
            first = "__REDACTED_basic_auth_url_1__"
            second = "__REDACTED_basic_auth_url_2__"
            self.assertEqual(result.text, (first + second) * pair)
            self.assertEqual(result.hits, (("basic_auth_url", 2 * pair),))
            self.assertLess(elapsed, 8.0)

    def test_bulk_known_spans_agree_with_the_scan(self) -> None:
        # C1: an original that occurs often is taken in bulk when none of
        # its occurrences overlaps a taken character. Random texts over a
        # small alphabet, with overlapping originals, placeholders already
        # in the text and a rule match, must redact the same with the bulk
        # path always tried and never tried, and the known-only join must
        # equal the merging one.
        with short_known_originals():
            originals = ("a", "b", "ab", "aba", "bab", "aa", "xa")
            noise = ("a", "b", "x", "ab", "ba", " ", "__REDACTED_basic_auth_url_9__")
            secret = " u = postgres://app:" + "pw" + "Zq81@db.example.invalid/x\n"
            rng = random.Random(20261018)

            def fresh() -> Redactor:
                r = make()
                for n, original in enumerate(originals, start=1):
                    r._add(f"__REDACTED_basic_auth_url_{n}__", original)
                return r

            for trial in range(300):
                text = "".join(rng.choice(noise) for _ in range(rng.randrange(1, 120)))
                if trial % 3 == 0:
                    text += secret + text
                answers = []
                for bulk_min in (1, 10**9):
                    with mock.patch.object(redactor_module, "_BULK_MIN", bulk_min):
                        result = fresh().redact(text, "out")
                    answers.append((result.text, result.hits))
                self.assertEqual(answers[0], answers[1], text)
                r = fresh()
                r._refresh()
                spans = r._known_spans(
                    text, [m.span() for m in redactor_module.PLACEHOLDER_RE.finditer(text)]
                )
                merged = r._replace(text, list(spans), Counter(), merge=True)
                self.assertEqual(r._replace(text, list(spans), Counter(), merge=False), merged)

    def test_empty_original_is_skipped(self) -> None:
        # An empty original (only a hand-edited map holds one) used to
        # loop forever in the scan, and `str.split` refuses it.
        with short_known_originals():
            r = make()
            r._add("__REDACTED_basic_auth_url_1__", "")
            r._add("__REDACTED_basic_auth_url_2__", "a")
            for text in ("xax", "xa" * 300):
                result = r.redact(text, "out")
                self.assertEqual(result.text, text.replace("a", "__REDACTED_basic_auth_url_2__"))

    def test_bulk_known_spans_fall_back_on_overlap(self) -> None:
        # "aa" is taken first; the bulk occurrences of "a" overlap it, so
        # the scan decides, and "a" still takes the free characters.
        with short_known_originals():
            r = make()
            r._add("__REDACTED_basic_auth_url_1__", "aa")
            r._add("__REDACTED_basic_auth_url_2__", "a")
            with mock.patch.object(redactor_module, "_BULK_MIN", 1):
                result = r.redact("a" * 9 + " xa", "out")
            one, two = "__REDACTED_basic_auth_url_1__", "__REDACTED_basic_auth_url_2__"
            self.assertEqual(result.text, one * 4 + two + " x" + two)
            self.assertEqual(result.hits, (("basic_auth_url", 6),))


class LongLineTests(unittest.TestCase):
    """Secrets on lines over 2000 characters, longer than the window overlap."""

    def test_escaped_pem_in_one_line_json(self) -> None:
        pem, body = _escaped_pem(1800)
        for pad in (0, 100, 400, 700, 900, 1500):
            with self.subTest(pad=pad):
                line = (
                    '{"type": "service_account", "pad": "'
                    + "p" * pad
                    + '", "private_key": "'
                    + pem
                    + '", "client_email": "a@example.invalid"}\n'
                )
                self.assertGreater(len(line), 2000)
                r = make()
                result = r.redact(line, "creds/sa.json")
                self.assertTrue(result.hits)
                for i in range(0, len(body) - 20, 64):
                    self.assertNotIn(body[i : i + 20], result.text)
                self.assertEqual(r.restore(result.text).text, line)

    def test_long_unquoted_value_fully_hidden(self) -> None:
        value = "QUJD" + "LS0tLS1CRUdJTi" * 214
        line = f"    client-key-data: {value}\n"
        self.assertGreater(len(line), 3000)
        result = make().redact(line, "kubeconfig.yaml")
        self.assertEqual(
            result.text, "    client-key-data: __REDACTED_generic_assignment_unquoted_1__\n"
        )

    def test_long_bearer_jwt_across_window_edges(self) -> None:
        jwt = _jwt(1800)
        self.assertGreater(len(jwt), 2000)
        for pad in (0, 500, 900, 1000, 1900, 2500):
            with self.subTest(pad=pad):
                text = ("x " * pad)[:pad] + ' "Authorization: Bearer ' + jwt + '" ' + "y " * 600
                r = make()
                result = r.redact(text, "log")
                self.assertEqual(len(placeholders(result.text)), 1)
                for i in range(0, len(jwt) - 20, 50):
                    self.assertNotIn(jwt[i : i + 20], result.text)
                self.assertEqual(r.restore(result.text).text, text)

    def test_access_token_json_line(self) -> None:
        jwt = _jwt(1900)
        line = '  "accessToken": "' + jwt + '",' + " " * 10 + '"expiresOn": "2026-10-17"\n'
        result = make().redact(line, "az output")
        self.assertNotIn(jwt[-40:], result.text)
        self.assertNotIn(jwt[1000:1040], result.text)
        self.assertEqual(len(placeholders(result.text)), 1)

    def test_long_quoted_generic_value(self) -> None:
        value = "Qz7" + "vLp2Wn9xK" * 170
        for pad in (0, 900, 1500):
            with self.subTest(pad=pad):
                text = "z" * pad + ' password = "' + value + '" ' + "z" * 1000 + "\n"
                result = make().redact(text, "x")
                self.assertNotIn(value[-30:], result.text)
                self.assertNotIn(value[800:830], result.text)
                self.assertEqual(result.hits, (("generic_assignment", 1),))

    def test_long_line_redacts_like_a_short_one(self) -> None:
        # Windows bound where a match may start; they must not change what
        # is found. Each snippet is redacted alone, then again at offsets
        # around the window edges of a long line padded with ". ".
        pem, _ = _escaped_pem(1800)
        snippets = (
            "gh " + GITHUB_TOKEN,
            "Authorization: Bearer " + _jwt(1500),
            "session " + _jwt(60, 40),
            '"private_key": "' + pem + '"',
            'password = "' + "Qz7" + "vLp2Wn9xK" * 150 + '"',
            '"client_secret": "' + STRONG_VALUE + '"',
            "id " + AWS_KEY,
            "https://acct.blob.core.windows.net/c?sv=2020&sig=" + "Ab3Cd4Ef5Gh6%2B" * 4,
            "https://hooks.slack.com/services/" + "T0B1C2D3E4/" + "Fg5Hi6Jk7L" * 3,
        )
        for snippet in snippets:
            alone = make().redact(snippet, "x")
            self.assertTrue(alone.hits, snippet[:40])
            for pad in (0, 1, 998, 999, 1000, 1001, 1500, 1999, 2000, 2001, 2999):
                with self.subTest(snippet=snippet[:30], pad=pad):
                    before = (". " * pad)[:pad] + " "
                    after = " " + ". " * 1500
                    result = make().redact(before + snippet + after, "x")
                    self.assertEqual(result.text, before + alone.text + after)
                    self.assertEqual(result.hits, alone.hits)

    def test_unquoted_value_before_long_comment_hidden(self) -> None:
        # The comment runs past the window edge and past the rule's own
        # 2000-character bound for it; the value must still be hidden.
        value = "Secr3t" + "Value123"
        for length in (1500, 2500, 6000):
            with self.subTest(length=length):
                text = f"API_TOKEN={value} # " + "c" * length + "\n"
                r = make()
                result = r.redact(text, "x")
                self.assertFalse(value in result.text, "value in clear")
                self.assertEqual(
                    result.text,
                    "API_TOKEN=__REDACTED_generic_assignment_unquoted_1__ # " + "c" * length + "\n",
                )
                self.assertEqual(r.restore(result.text).text, text)

    def test_key_block_ending_on_long_line(self) -> None:
        body = [("MIIEow" + "IBAAKCAQEA" + "q1W2e3R4" * 6)[:64] for _ in range(5)]
        header = "-----BEGIN RSA " + _PRIVATE + "-----"
        footer = "-----END RSA " + _PRIVATE + "-----"
        tails = (
            " " + "q" * 2100,
            "\r" + "".join(f"progress {i}%\r" for i in range(200)),
        )
        for eol in ("\n", "\r\n"):
            for tail in tails:
                with self.subTest(eol=repr(eol), tail=tail[:12]):
                    text = "key:" + eol + eol.join([header, *body, footer]) + tail + "\nend\n"
                    self.assertGreater(len(text.split("\n")[-3]), 2000)
                    r = make()
                    result = r.redact(text, "out")
                    self.assertEqual(
                        result.text,
                        "key:" + eol + "__REDACTED_private_key_block_1__" + tail + "\nend\n",
                    )
                    self.assertEqual(r.restore(result.text).text, text)

    def test_multiline_match_next_to_long_line(self) -> None:
        # Matches that cross a line break redact the same when the line
        # before or after them is longer than 2000 characters.
        pem = "\n".join(
            ["-----BEGIN RSA " + _PRIVATE + "-----", *(["MIIEow" + "Ab3Cd4Ef5Gh6" * 4] * 3)]
            + ["-----END RSA " + _PRIVATE + "-----"]
        )
        snippets = (
            "Authorization: Bearer\n" + "Ab3Cd4Ef5Gh6" * 4,
            "Authorization: Bearer\n" + "Ab3Cd4Ef5Gh6" * 300,
            'password =\n"' + STRONG_VALUE + '"',
            '"api_key":\n"' + STRONG_VALUE + '"',
            "Password =\n" + STRONG_VALUE + ";Server=db.example.invalid",
            pem,
        )
        before = "p" * 2500 + " "
        after = " " + "q" * 2500
        for snippet in snippets:
            alone = make().redact(snippet, "x")
            self.assertTrue(alone.hits, snippet[:40])
            for prefix, suffix in (("", after), (before, ""), (before, after)):
                with self.subTest(snippet=snippet[:30], prefix=len(prefix), suffix=len(suffix)):
                    text = "head\n" + prefix + snippet + suffix + "\ntail\n"
                    r = make()
                    result = r.redact(text, "x")
                    self.assertEqual(
                        result.text, "head\n" + prefix + alone.text + suffix + "\ntail\n"
                    )
                    self.assertEqual(result.hits, alone.hits)
                    self.assertEqual(r.restore(result.text).text, text)

    def test_window_start_is_not_a_word_boundary(self) -> None:
        # The full text has no boundary before "ghp_"; a window that starts
        # there must not invent one.
        text = "x" * 999 + "Zghp_" + "a1" * 18 + " " * 1500
        result = make().redact(text, "x")
        self.assertEqual(result.text, text)
        self.assertEqual(result.hits, ())


class PlaceholderCollisionTests(unittest.TestCase):
    def test_literal_placeholder_in_input_is_not_reused(self) -> None:
        r = make()
        text = 'expected = "__REDACTED_github_token_1__"\nreal = "' + GITHUB_TOKEN + '"\n'
        result = r.redact(text, "tests/test_x.py")
        self.assertEqual(
            result.text,
            'expected = "__REDACTED_github_token_1__"\nreal = "__REDACTED_github_token_2__"\n',
        )
        restored = r.restore(result.text)
        self.assertEqual(restored.text, text)
        self.assertEqual(restored.unknown_placeholders, 1)

    def test_literal_placeholder_seen_earlier_is_not_reused(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        map_path = Path(tmp.name) / "redaction-map.json"
        r = make(map_path=map_path)
        r.redact('doc = "__REDACTED_aws_access_key_1__"\n', "DESIGN.md")
        r.save()
        other = make(map_path=map_path)
        other.load()
        result = other.redact(f"id {AWS_KEY}\n", "src/a.py")
        self.assertEqual(result.text, "id __REDACTED_aws_access_key_2__\n")
        self.assertEqual(
            other.restore("__REDACTED_aws_access_key_1__").text, "__REDACTED_aws_access_key_1__"
        )


class OriginTests(unittest.TestCase):
    def test_allow_paths_origin_with_dotdot_not_exempt(self) -> None:
        text = f"id {AWS_KEY}\n"
        allow = ["tests/fixtures/**"]
        for origin in (
            "tests/fixtures/../../src/settings.py",
            "tests\\fixtures\\..\\..\\src\\settings.py",
            "tests/fixtures/../fixtures/a.txt",
            "/tests/fixtures/a.txt",
            "C:/repo/tests/fixtures/a.txt",
            "tests/fixtures/a.txt\nsrc/b.py",
        ):
            with self.subTest(origin=origin):
                self.assertNotIn(AWS_KEY, make(allow_paths=allow).redact(text, origin).text)
        for origin in ("tests/fixtures/./a.txt", "tests//fixtures/a.txt"):
            with self.subTest(origin=origin):
                self.assertEqual(make(allow_paths=allow).redact(text, origin).text, text)


class AsciiBoundaryTests(unittest.TestCase):
    def test_token_next_to_non_ascii_letters(self) -> None:
        for text, rule in (
            ("anahtar:" + GITHUB_TOKEN + "dır\n", "github_token"),
            ("token是" + GITHUB_TOKEN + "的\n", "github_token"),
            ("x " + AWS_KEY + "ı\n", "aws_access_key"),
            ("x é" + AWS_KEY + "\n", "aws_access_key"),
        ):
            with self.subTest(text=text):
                result = make().redact(text, "x")
                self.assertEqual(result.hits, ((rule, 1),))
                self.assertNotIn(GITHUB_TOKEN, result.text)
                self.assertNotIn(AWS_KEY, result.text)


class EveryRuleHasTestsTests(unittest.TestCase):
    def test_hit_and_miss_test_exist_for_every_rule(self) -> None:
        for name in RULE_NAMES:
            with self.subTest(rule=name):
                self.assertTrue(hasattr(RuleHitMissTests, f"test_rule_{name}_hit"))
                self.assertTrue(hasattr(RuleHitMissTests, f"test_rule_{name}_miss"))


if __name__ == "__main__":
    unittest.main()
