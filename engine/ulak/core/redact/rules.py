"""Secret detection rule table and the never-send file list.

DESIGN.md section 11.5 and ADR 0011. The table is seeded from the public rule
sets of gitleaks (MIT) and detect-secrets (Apache-2.0); see docs/CREDITS.md.
TruffleHog patterns are not used.

Each `Rule` is one compiled pattern. A rule name with several patterns appears
as several entries with the same name; placeholders and hit counts are kept per
name, not per entry. `group` is the capture group whose span is replaced
(0 means the whole match). `keyword`, when set, is a lower-case word that must
occur within 200 characters of the match (case-insensitively) for the rule to
run at all; the redactor applies that prefilter.

Every candidate match is passed through `accept_match` before it is replaced.
It rejects the documented example values, placeholder values on the three
generic assignment rules, connection-string passwords that are not on a
connection-string line, and values that already contain a redaction
placeholder.

Patterns use only the `re` module. Quantifiers over "any character" are
bounded; open-ended quantifiers are only used over narrow character classes
where a vendor documents tokens as opaque or variable length. Long lines are
cut into windows by the redactor, which bounds where a match may start. `\\b`
is ASCII-only in every pattern, as in gitleaks, while `\\w` and `\\s` keep
their Unicode meaning.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

RULES_VERSION = "2026-10-26.3"


# The secret-like keywords of `generic_assignment`, DESIGN.md section 11.5.
# The redactor reuses them for its long-line opener and the entropy rule.
GENERIC_ASSIGNMENT_KEYWORDS = (
    r"api[_-]?key|apikey|secret[_-]?access[_-]?key|secret[_-]?key|access[_-]?key"
    r"|secret|token|password|passwd|pwd|auth[_-]?token|access[_-]?token"
    r"|client[_-]?secret|private[_-]?key"
)
# The keywords that may also end a name joined by "_" (DB_PASSWORD,
# DJANGO_SECRET_KEY, AWS_SECRET_ACCESS_KEY, STRIPE_API_KEY). A bare
# "token" or "pwd" after "_" is left out: a corpus measurement on
# 2026-10-26 (the plan deviations of that day) found tokenizer tokens
# (image_break_token), documentation examples, a test cookie and a
# working directory (prev_pwd) there, and no secret; csrf_token and
# next_page_token are the same kind. Known token formats have their own
# rules.
GENERIC_ASSIGNMENT_PREFIXED_KEYWORDS = (
    r"api[_-]?key|apikey|secret[_-]?access[_-]?key|secret[_-]?key|access[_-]?key"
    r"|secret|password|passwd|auth[_-]?token|access[_-]?token"
    r"|client[_-]?secret|private[_-]?key"
)
# Any keyword at the start of a name: no ASCII letter, digit or "_" before
# it, which is the ASCII-only `\b` of 0.1.3. So it may follow "." or "-"
# (app.secret_key, my-api-key) or a non-ASCII letter (`kullanıcıToken`),
# while `mypassword` and camelCase `dbPassword` are left alone. The class
# sits in `(?-i:...)`: under IGNORECASE `[A-Za-z]` would also match "ı",
# "İ", "ſ" and the Kelvin sign, which fold to ASCII letters. Or one of the
# keywords above after "_". The pattern that follows must put the operator
# right after the keyword, so the keyword ends the name: TOKEN_URL and
# max_tokens do not match.
GENERIC_ASSIGNMENT_NAME = (
    rf"(?:(?-i:(?<![A-Za-z0-9_]))(?:{GENERIC_ASSIGNMENT_KEYWORDS})"
    rf"|(?<=_)(?:{GENERIC_ASSIGNMENT_PREFIXED_KEYWORDS}))"
)


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    group: int
    note: str
    keyword: str | None


# Never-send file patterns, DESIGN.md section 11.5. Plain names are matched
# case-insensitively on the final path segment; patterns with "/" are globs on
# the path. Matching lives in ulak/core/policy.py and ulak/core/context/ignore.py.
SECRET_FILE_PATTERNS: tuple[str, ...] = (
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

_I = re.IGNORECASE
_M = re.MULTILINE


def _rule(
    name: str, pattern: str, group: int, note: str, keyword: str | None = None, flags: int = 0
) -> Rule:
    # `\b` is made ASCII-only, as in gitleaks (Go RE2), so a token directly
    # next to a non-ASCII letter ("anahtar:ghp_...dır") still has a word
    # boundary. `\w` and `\s` keep their Unicode meaning, so key names with
    # Turkish letters still match the generic rules.
    ascii_pattern = pattern.replace(r"\b", r"(?a:\b)")
    return Rule(
        name=name,
        pattern=re.compile(ascii_pattern, flags),
        group=group,
        note=note,
        keyword=keyword,
    )


# Order: vendor-specific rules first, the generic assignment rules after them,
# so that a value both a vendor rule and a generic rule match is reported under
# the vendor rule when the redactor resolves overlaps in table order.
RULES: tuple[Rule, ...] = (
    _rule(
        "aws_access_key",
        r"\b((?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16})\b",
        1,
        "AWS access key id",
    ),
    _rule(
        "aws_secret_key",
        r"aws.{0,20}?(?:key|pwd|pw|password|pass|token).{0,20}?['\"]([0-9a-zA-Z/+]{40})['\"]",
        1,
        "AWS secret access key in a quoted assignment",
        "aws",
        _I,
    ),
    _rule(
        "github_token",
        r"\b((?:ghp|gho|ghu|ghs|ghr)_[0-9a-zA-Z]{36,255})\b",
        1,
        "GitHub personal, OAuth, user, server or refresh token",
    ),
    _rule(
        "github_token",
        r"\b(github_pat_[0-9a-zA-Z_]{80,})\b",
        1,
        "GitHub fine-grained personal access token",
    ),
    _rule(
        "github_token",
        r"\b(ghs_[0-9]+_[A-Za-z0-9._-]{100,})\b",
        1,
        "GitHub app installation token (2026 format)",
    ),
    _rule(
        "gitlab_token",
        r"\b(gl(?:pat|dt|ft|soat|rt|oas|cbt|ptt|imt|agent)-[0-9A-Za-z_-]{20,})\b",
        1,
        "GitLab token",
    ),
    _rule(
        "slack_token",
        r"\b(xox[abeprs]-[0-9A-Za-z-]{10,})\b",
        1,
        "Slack bot, user or legacy token",
    ),
    _rule(
        "slack_token",
        r"\b(xapp-\d-[A-Z0-9]+-\d+-[a-z0-9]+)\b",
        1,
        "Slack app-level token",
    ),
    _rule(
        "slack_webhook",
        r"https://hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9+/_-]{20,}",
        0,
        "Slack incoming webhook URL",
    ),
    _rule(
        "google_api_key",
        r"\b(AIza[0-9A-Za-z_-]{35})\b",
        1,
        "Google API key",
    ),
    _rule(
        "openai_key",
        r"\b(sk-[A-Za-z0-9_-]{0,256}?T3BlbkFJ[A-Za-z0-9_-]{20,})\b",
        1,
        "OpenAI API key (legacy format with the T3BlbkFJ marker)",
    ),
    _rule(
        "openai_key",
        r"\b(sk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{40,})\b",
        1,
        "OpenAI project, service account or admin key",
    ),
    _rule(
        "anthropic_key",
        r"\b(sk-ant-(?:api03|admin01)-[A-Za-z0-9_-]{80,})\b",
        1,
        "Anthropic API or admin key",
    ),
    _rule(
        "stripe_key",
        r"\b((?:sk|rk)_(?:live|test|prod)_[A-Za-z0-9]{10,99})\b",
        1,
        "Stripe secret or restricted key",
    ),
    _rule(
        "sendgrid_key",
        r"\b(SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43})\b",
        1,
        "SendGrid API key",
    ),
    _rule(
        "twilio_key",
        r"\b(SK[0-9a-fA-F]{32})\b",
        1,
        "Twilio API key sid",
        "twilio",
    ),
    _rule(
        "npm_token",
        r"\b(npm_[A-Za-z0-9]{36})\b",
        1,
        "npm access token",
    ),
    _rule(
        "pypi_token",
        r"\b(pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,})\b",
        1,
        "PyPI upload token",
    ),
    _rule(
        "huggingface_token",
        r"\b(hf_[A-Za-z]{34})\b",
        1,
        "Hugging Face access token",
    ),
    _rule(
        "databricks_token",
        r"\b(dapi[a-f0-9]{32}(?:-\d)?)\b",
        1,
        "Databricks personal access token",
    ),
    _rule(
        "azure_storage_key",
        r"AccountKey=([A-Za-z0-9+/=]{86,88})",
        1,
        "Azure storage account key in a connection string",
        None,
        _I,
    ),
    _rule(
        "azure_client_secret",
        # The boundaries are lookarounds: a consumed separator would hide the
        # second of two values one space apart.
        r"(?:^|(?<=[\s'\"=:,(]))([a-zA-Z0-9_~.]{3}\dQ~[a-zA-Z0-9_~.-]{31,34})(?=$|[\s'\"<),])",
        1,
        "Microsoft Entra ID client secret",
        None,
        _M,
    ),
    _rule(
        "azure_sas",
        r"[?&]sig=([A-Za-z0-9%+/=]{40,})",
        1,
        "Azure shared access signature",
        None,
        _I,
    ),
    _rule(
        "private_key_block",
        r"-----BEGIN[ A-Z0-9_-]{0,100}PRIVATE KEY(?: BLOCK)?-----[\s\S]{64,20000}?"
        r"-----END[ A-Z0-9_-]{0,100}PRIVATE KEY(?: BLOCK)?-----",
        0,
        "PEM or OpenSSH private key block (whole block)",
    ),
    _rule(
        "private_key_block",
        r"PuTTY-User-Key-File-\d+:[\s\S]{0,20000}?Private-MAC:[ \t]*[0-9A-Fa-f]{0,128}",
        0,
        "PuTTY private key file (whole block)",
    ),
    _rule(
        "jwt",
        r"\b(ey[A-Za-z0-9]{17,}\.ey[A-Za-z0-9/_-]{17,}\.[A-Za-z0-9/_-]{10,}={0,2})\b",
        1,
        "JSON Web Token",
    ),
    _rule(
        "bearer_header",
        r"\bbearer\s+([A-Za-z0-9._~+/=-]{20,})",
        1,
        "Bearer token in an Authorization header",
        None,
        _I,
    ),
    _rule(
        "basic_auth_url",
        r"://[^{}\s/:@]{1,256}:([^{}\s/@]{1,256})@",
        1,
        "password in a URL with user information",
    ),
    _rule(
        "connection_string_password",
        r"\b(?:password|pwd)\s*=\s*([^;'\"\s]{4,})",
        1,
        "password in a connection string",
        None,
        _I,
    ),
    _rule(
        "generic_assignment",
        GENERIC_ASSIGNMENT_NAME + r"\s*(?:[:=]|=>|:=)\s*['\"]([^'\"\s]{8,})['\"]",
        1,
        "quoted value assigned to a secret-like name",
        None,
        _I,
    ),
    _rule(
        "generic_assignment_unquoted",
        r"^[ \t]*[\w.-]{0,100}(?:key|secret|token|password|passwd|pwd)[\w.-]{0,100}[ \t]*[:=]"
        r"[ \t]*([^\s'\"#;]{8,})[ \t]*(?:[#;][^\r\n]{0,2000})?\r?$",
        1,
        "unquoted value in YAML, INI, properties or KEY=value lines",
        None,
        _I | _M,
    ),
    _rule(
        "generic_assignment_json",
        r"['\"][\w-]{0,100}(?:key|secret|token|password)[\w-]{0,100}['\"]\s*:\s*"
        r"['\"]([^'\"\r\n]{8,})['\"]",
        1,
        "JSON or dict pair with a secret-like key",
        None,
        _I,
    ),
    _rule(
        "telegram_bot_token",
        r"\b(\d{8,10}:[A-Za-z0-9_-]{35})\b",
        1,
        "Telegram bot token",
    ),
    _rule(
        "discord_bot_token",
        r"\b([MNO][A-Za-z0-9_-]{23,25}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,})\b",
        1,
        "Discord bot token",
    ),
)

# Canonical documentation examples. Built from pieces so that no complete
# token-like literal sits in the source. Rejected for every rule.
_AWS_SECRET_EXAMPLE = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCY" + "EXAMPLEKEY"
_AZURITE_KEY = (
    "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsu" + "Fq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="
)
_DOC_EXAMPLES = frozenset({_AWS_SECRET_EXAMPLE, _AZURITE_KEY})

_GENERIC_RULES = frozenset(
    {"generic_assignment", "generic_assignment_unquoted", "generic_assignment_json"}
)

_REDACTION_PLACEHOLDER = re.compile(r"__REDACTED_[a-z0-9_]{1,64}_\d{1,9}__")

# The placeholder filter of DESIGN.md section 11.5 for the generic rules:
# words only, or a template.
_PLACEHOLDER_WORDS = re.compile(r"[A-Za-z_.-]+")  # your_api_key, settings.SECRET
_PLACEHOLDER_FULL = re.compile(
    r"<.*>"  # <api-key>
    r"|\{.*\}"  # {api_key}
    r"|%.*%"  # %API_KEY%
    r"|@.*@"  # @API_KEY@
    r"|\$[A-Za-z_][A-Za-z0-9_]*"  # $DB_PASS
    r"|\$env:[A-Za-z_][A-Za-z0-9_]*"  # $env:DB_PASS
    r"|true|false|null"
    r"|(.)\1{2,}",  # one character three or more times: ***, xxxxxxxx
    re.IGNORECASE | re.DOTALL,
)
# Passwords every tutorial and default installation uses; knowing them
# protects nothing. basic_auth_url and connection_string_password skip
# them (compared without case).
_DEFAULT_PASSWORDS = frozenset(
    {
        "admin",
        "changeme",
        "default",
        "example",
        "guest",
        "mysql",
        "pass",
        "passwd",
        "password",
        "postgres",
        "redis",
        "root",
        "secret",
        "test",
        "user",
    }
)
_URL_USER = r"://([^{}\s/:@]{1,256}):"
# The key of a JSON or dict pair whose value is `value`; group 1.
_JSON_KEY = r"['\"]([\w-]{0,100})['\"]\s*:\s*['\"]"
# Template interpolation anywhere in the value: the value is not a literal.
_PLACEHOLDER_TEMPLATE = re.compile(r"\$\{[^}]{0,200}\}|\{\{.{0,200}\}\}", re.DOTALL)
# Marker words count only when the rest of the value holds no digit, so a
# random token that happens to contain "xXx" or a password such as
# "MyExamplePass42!" is still redacted.
_PLACEHOLDER_MARKER = re.compile(r"changeme|example|x{3,}|\*{3,}", re.IGNORECASE)
_DIGIT = re.compile(r"[0-9]")

_CONNECTION_PAIR = re.compile(r"[A-Za-z_][\w .-]{0,60}?\s*=\s*[^\s=;'\"]")


def is_placeholder_value(value: str) -> bool:
    """True when value looks like a placeholder rather than a real secret."""
    if _PLACEHOLDER_WORDS.fullmatch(value) is not None:
        return True
    return is_template_value(value)


def is_template_value(value: str) -> bool:
    """True when value is a template or marker, not a literal (`{x}`, `$X`, `***`).

    The placeholder filter without its words-only case, so a password made
    of letters only (`Correcthorsebattery`) still counts as a password.
    """
    if _PLACEHOLDER_FULL.fullmatch(value) is not None:
        return True
    if _PLACEHOLDER_TEMPLATE.search(value) is not None:
        return True
    if _PLACEHOLDER_MARKER.search(value) is None:
        return False
    return _DIGIT.search(_PLACEHOLDER_MARKER.sub("", value)) is None


def is_public_password(value: str) -> bool:
    """True for a template (`{secret}`, `$DB_PASS`) or a well-known default password."""
    return value.casefold() in _DEFAULT_PASSWORDS or is_template_value(value)


def _url_user_is(value: str, line: str) -> bool:
    """True when a URL on line has value as both user name and password (`guest:guest`)."""
    pattern = re.compile(_URL_USER + re.escape(value) + "@")
    return any(m.group(1).casefold() == value.casefold() for m in pattern.finditer(line))


def _prose_for_token_key(value: str, line: str) -> bool:
    """True when value holds whitespace and its key names a token or key, not a password.

    Tokens and API keys never hold spaces, so `"access_token": "the access
    token"` is prose; a password key keeps spaces (passphrases).
    """
    if not any(char.isspace() for char in value):
        return False
    found = re.search(_JSON_KEY + re.escape(value) + "['\"]", line)
    if found is None:
        return False
    key = found.group(1).casefold()
    return "pass" not in key and "pwd" not in key


_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CLOSING = {"(": ")", "[": "]"}


def is_code_expression(value: str) -> bool:
    """True when value is a whole code expression, not a configuration value.

    `generic_assignment_unquoted` sees `key = terminal.read_key(0.0)` in
    source code as a KEY=value line. A value is code when it is a chain of
    names joined by "." with at least one call or index (`a.b(c)[d]`),
    optionally ending in a still open "(" or "[", or a name chain followed
    by "," (an argument line). The brackets must balance. A password that
    is shaped exactly like a call (`Hunter(42)`) is treated as code too.
    """
    text = value.removesuffix(",")
    code = text is not value
    pos = 0
    while True:
        name = _IDENTIFIER.match(text, pos)
        if name is None:
            return False
        pos = name.end()
        while pos < len(text) and text[pos] in _CLOSING:
            end = _group_end(text, pos)
            if end is None:
                # Only a last bracket may stay open: `TokenSet(`.
                return pos == len(text) - 1
            pos = end
            code = True
        if pos == len(text):
            return code
        if text[pos] != ".":
            return False
        pos += 1


def _group_end(text: str, start: int) -> int | None:
    """The position after the bracket group opening at start; None if it never closes."""
    stack: list[str] = []
    for pos in range(start, len(text)):
        char = text[pos]
        if char in _CLOSING:
            stack.append(_CLOSING[char])
        elif char in (")", "]"):
            if not stack or stack.pop() != char:
                return None
            if not stack:
                return pos + 1
    return None


def _on_connection_string_line(value: str, line: str) -> bool:
    if ";" not in line:
        return False
    own = re.compile(r"(?i)\b(?:password|pwd)\s*=\s*" + re.escape(value))
    rest = own.sub(" ", line, count=1)
    return _CONNECTION_PAIR.search(rest) is not None


def accept_match(rule: Rule, value: str, line: str) -> bool:
    """Decide whether a candidate match of rule is a secret to redact.

    value is the text of the rule's group; line is the whole line the match
    starts on. Returns False for documented example values,
    placeholders on the generic rules, code expressions on
    generic_assignment_unquoted, connection-string passwords outside a
    connection string, and values that already hold a redaction placeholder.
    """
    if _REDACTION_PLACEHOLDER.search(value):
        return False
    if value in _DOC_EXAMPLES:
        return False
    if rule.name == "aws_access_key" and value.endswith("EXAMPLE"):
        return False
    if rule.name in _GENERIC_RULES and is_placeholder_value(value):
        return False
    if rule.name == "generic_assignment_unquoted" and is_code_expression(value):
        return False
    if rule.name in ("basic_auth_url", "connection_string_password") and is_public_password(value):
        return False
    if rule.name == "basic_auth_url" and _url_user_is(value, line):
        return False
    if rule.name == "generic_assignment_json" and _prose_for_token_key(value, line):
        return False
    if rule.name == "connection_string_password":
        return _on_connection_string_line(value, line)
    return True
