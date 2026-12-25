"""The npm command table against npm's own lib/utils/cmd-list.js.

The fixtures in tests/fixtures/npm hold the `commands` list and the
`aliases` map of npm releases, copied from cmd-list.js on 2026-10-26:
one fixture for each distinct table of npm 10.0.0 to 12.2.1, with the
releases that share it in its `versions` list.
`_npm_deref` below is npm's `deref` and the `abbrev` package it uses,
ported line by line, so the tests read every fixture the way that npm
release reads its first operand, independently of ulak's own table.
"""

from __future__ import annotations

import json
import re
import unittest
import warnings
from pathlib import Path
from typing import Any

from ulak.core import policy as policy_module
from ulak.core.policy import CommandPolicy

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "npm"

# The npm commands that must ask under a broad `npm *` entry: they install
# packages, run package or lifecycle scripts, download and run a package,
# publish, change which install scripts later installs run, or change
# state on the registry or in the registry account. npm 10.x and 11.0 to
# 11.3 name the run command `run-script` (with `run` as its alias); 11.4.0
# swapped them.
CONFIRMING = frozenset(
    {
        "install",
        "ci",
        "exec",
        "run",
        "run-script",
        "install-test",
        "install-ci-test",
        "update",
        "rebuild",
        "explore",
        "init",
        "publish",
        "stage",
        "approve-scripts",
        "deny-scripts",
        "install-scripts",
        "patch",
        "unpublish",
        "deprecate",
        "undeprecate",
        "dist-tag",
        "owner",
        "access",
        "team",
        "org",
        "token",
        "profile",
        "hook",
        "trust",
        "star",
        "unstar",
        "adduser",
        "login",
        "logout",
        "link",
        "edit",
        "dedupe",
        "prune",
        "set",
        "uninstall",
    }
)
# npm commands that only read and stay allowed under `npm *`
# (`find-dupes` is `dedupe` with dry-run forced on).
READ_ONLY = (
    "whoami",
    "stars",
    "view",
    "search",
    "ping",
    "explain",
    "outdated",
    "ls",
    "get",
    "find-dupes",
)


def _load(version: str) -> dict[str, Any]:
    with open(FIXTURES / f"cmd-list-{version}.json", encoding="utf-8") as handle:
        data: dict[str, Any] = json.load(handle)
    return data


def _abbrev(words: list[str]) -> dict[str, str]:
    """The `abbrev` package (2.0.0 to 5.0.0 in npm 10.0.0 to 12.2.1, same algorithm)."""
    ordered = sorted(words)
    table: dict[str, str] = {}
    prev = ""
    for index, current in enumerate(ordered):
        following = ordered[index + 1] if index + 1 < len(ordered) else ""
        next_matches = True
        prev_matches = True
        if current == following:
            continue
        j = 0
        length = len(current)
        while j < length:
            char = current[j]
            next_matches = next_matches and char == following[j : j + 1]
            prev_matches = prev_matches and char == prev[j : j + 1]
            if not next_matches and not prev_matches:
                j += 1
                break
            j += 1
        prev = current
        if j == length:
            table[current] = current
            continue
        name = current[:j]
        while j <= length:
            table[name] = current
            name += current[j : j + 1]
            j += 1
    return table


def _npm_deref(text: str, tables: dict[str, Any]) -> str | None:
    """npm's `deref` from lib/utils/cmd-list.js over the tables of a fixture."""
    commands: list[str] = tables["commands"]
    aliases: dict[str, str] = tables["aliases"]
    if not text:
        return None
    if re.search(r"[A-Z]", text):
        text = re.sub(r"([A-Z])", lambda found: "-" + found.group(1).lower(), text)
    if text in commands:
        return text
    if text in aliases:
        return aliases[text]
    name = _abbrev(commands + list(aliases)).get(text)
    while name is not None and name in aliases:
        name = aliases[name]
    return name


def _names(tables: dict[str, Any]) -> list[str]:
    """Every prefix of every command and alias, also in camelCase."""
    names: set[str] = set()
    for word in list(tables["commands"]) + list(tables["aliases"]):
        for end in range(1, len(word) + 1):
            prefix = word[:end]
            names.add(prefix)
            if "-" in prefix.strip("-"):
                names.add(re.sub(r"-([a-z])", lambda found: found.group(1).upper(), prefix))
    return sorted(names)


# One fixture per table generation, oldest first (the name is one release
# of that generation): 10.0.0 to 10.1.0, 10.2.0 to 10.9.9 (adds sbom),
# 11.0.0 (drops hook), 11.1.0 to 11.3.0 (adds undeprecate), 11.4.0 to
# 11.9.0 (run is the command, run-script its alias), 11.10.0 to 11.12.1
# (adds trust), 11.13.0 to 11.14.1 (alias u), 11.15.0 (stage), 11.16.0 to
# 11.17.0 (approve-scripts, deny-scripts), 11.18.0 to 11.21.1
# (install-scripts), 12.0.0 to 12.2.1 (drops adduser, add-user,
# shrinkwrap, star, stars and unstar, adds patch).
VERSIONS = (
    "10.0.0",
    "10.9.9",
    "11.0.0",
    "11.3.0",
    "11.4.0",
    "11.11.0",
    "11.13.0",
    "11.15.0",
    "11.16.0",
    "11.18.0",
    "12.0.0",
)
# The table `_NPM_COMMANDS` and `_NPM_ALIASES` copy; ulak keeps the other
# tables as changes to it.
BASE = "11.18.0"
# The run command's name in each generation.
RUN_COMMAND = {
    "10.0.0": "run-script",
    "10.9.9": "run-script",
    "11.0.0": "run-script",
    "11.3.0": "run-script",
    "11.4.0": "run",
    "11.11.0": "run",
    "11.13.0": "run",
    "11.15.0": "run",
    "11.16.0": "run",
    "11.18.0": "run",
    "12.0.0": "run",
}


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _table_key(tables: dict[str, Any]) -> tuple[frozenset[str], frozenset[tuple[str, str]]]:
    return frozenset(tables["commands"]), frozenset(tables["aliases"].items())


class NpmTableTests(unittest.TestCase):
    def test_abbreviation_tables_emit_no_deprecation_warnings(self) -> None:
        policy_module._npm_abbreviations.cache_clear()
        self.addCleanup(policy_module._npm_abbreviations.cache_clear)
        with warnings.catch_warnings(record=True) as emitted:
            warnings.simplefilter("always", DeprecationWarning)
            for table in policy_module._npm_tables():
                expected = _abbrev(sorted(table.commands | set(table.aliases)))
                self.assertEqual(policy_module._npm_abbreviations(table), expected)
        self.assertEqual([str(item.message) for item in emitted], [])

    def test_fixtures_are_the_distinct_table_generations(self) -> None:
        files = sorted(path.name for path in FIXTURES.glob("cmd-list-*.json"))
        self.assertEqual(files, sorted(f"cmd-list-{version}.json" for version in VERSIONS))
        self.assertEqual(list(VERSIONS), sorted(VERSIONS, key=_version_key))
        self.assertEqual(set(RUN_COMMAND), set(VERSIONS))
        seen: set[str] = set()
        previous: dict[str, Any] | None = None
        last = (0,)
        for version in VERSIONS:
            tables = _load(version)
            with self.subTest(version=version):
                self.assertEqual(tables["npm"], version)
                self.assertIn(version, tables["versions"])
                releases = [_version_key(release) for release in tables["versions"]]
                # releases of one generation are listed in order and come
                # after every release of the generation before it
                self.assertEqual(releases, sorted(releases))
                self.assertGreater(releases[0], last)
                last = releases[-1]
                self.assertFalse(seen & set(tables["versions"]))
                seen.update(tables["versions"])
                if previous is not None:
                    self.assertNotEqual(_table_key(tables), _table_key(previous))
            previous = tables

    def test_port_of_deref_matches_known_npm_answers(self) -> None:
        # Answers printed by npm's own deref on 2026-10-26 (npm pack of each
        # release in docker node:24-slim; the port gave the same answer as
        # npm for every name _names produces, in every generation).
        expected = {
            "10.0.0": {"run": "run-script", "sb": None, "ho": None, "u": None},
            "10.9.9": {
                "run": "run-script",
                "rum": "run-script",
                "urn": "run-script",
                "run-s": "run-script",
                "runScript": "run-script",
                "ho": None,
                "u": None,
                "up": "update",
                "exe": "exec",
                "installTest": "install-test",
                "install-cl": "ci",
            },
            "11.0.0": {"run": "run-script", "sb": "sbom", "ho": "docs", "u": None},
            "11.3.0": {
                "run": "run-script",
                "rum": "run-script",
                "urn": "run-script",
                "run-s": "run-script",
                "ho": "docs",
                "u": None,
            },
            "11.4.0": {"run": "run", "run-script": "run", "rum": "run", "u": None},
            "11.11.0": {"run": "run", "run-script": "run", "u": None, "ho": "docs"},
            "11.13.0": {"u": "update", "stag": None, "ap": None},
            "11.15.0": {"u": "update", "stag": "stage", "ap": None, "den": None},
            "11.16.0": {
                "stag": "stage",
                "ap": "approve-scripts",
                "den": "deny-scripts",
                "install-s": None,
            },
            "11.18.0": {
                "u": "update",
                "stag": "stage",
                "ap": "approve-scripts",
                "den": "deny-scripts",
                "install-s": "install-scripts",
                "installScripts": "install-scripts",
                "sta": None,
                "de": None,
                "ad": None,
                "pat": None,
                "star": "star",
            },
            # npm 12.2.1's own deref (the port gave npm's answer for every
            # name _names produces, in every release of 12.0.0 to 12.2.1).
            "12.0.0": {
                "ad": "install",
                "add": "install",
                "pa": None,
                "pat": "patch",
                "star": "start",
                "sh": "view",
                "u": "update",
                "un": "uninstall",
                "unp": "unpublish",
                "unde": "undeprecate",
                "tr": "trust",
                "ho": "docs",
                "install-s": "install-scripts",
            },
        }
        for version, answers in expected.items():
            tables = _load(version)
            for name, answer in answers.items():
                with self.subTest(version=version, name=name):
                    self.assertEqual(_npm_deref(name, tables), answer)

    def test_base_table_is_the_npm_11_18_table(self) -> None:
        tables = _load(BASE)
        self.assertEqual(policy_module._NPM_COMMANDS, frozenset(tables["commands"]))
        self.assertEqual(policy_module._NPM_ALIASES, tables["aliases"])

    def test_tables_are_every_npm_table(self) -> None:
        ulak_tables = policy_module._npm_tables()
        self.assertEqual(len(ulak_tables), len(VERSIONS))
        for version, table in zip(VERSIONS, ulak_tables):
            fixture = _load(version)
            with self.subTest(version=version):
                self.assertEqual(table.first, fixture["versions"][0])
                self.assertEqual(table.last, fixture["versions"][-1])
                self.assertEqual(table.commands, frozenset(fixture["commands"]))
                self.assertEqual(table.aliases, fixture["aliases"])

    def test_resolution_matches_each_npm(self) -> None:
        fixtures = [_load(version) for version in VERSIONS]
        names: set[str] = set()
        for tables in fixtures:
            names.update(_names(tables))
        ulak_tables = policy_module._npm_tables()
        for name in sorted(names):
            answers = [_npm_deref(name, tables) for tables in fixtures]
            with self.subTest(name=name):
                for table, answer in zip(ulak_tables, answers):
                    self.assertEqual(policy_module._npm_deref(name, table), answer)
                self.assertEqual(
                    policy_module._npm_commands(name),
                    frozenset(answer for answer in answers if answer is not None),
                )

    def test_every_name_of_a_confirming_command_asks_in_each_npm(self) -> None:
        p = CommandPolicy(("npm *",), (), set())
        for version in VERSIONS:
            tables = _load(version)
            asked = 0
            for name in _names(tables):
                if _npm_deref(name, tables) not in CONFIRMING:
                    continue
                asked += 1
                for command in (f"npm {name}", f"npm {name} left-pad", f"npm --silent {name}"):
                    with self.subTest(version=version, command=command):
                        self.assertEqual(p.decide(command), "confirm")
            with self.subTest(version=version):
                self.assertGreater(asked, 50)

    def test_run_and_run_script_decide_the_same_in_npm_10_and_11(self) -> None:
        p = CommandPolicy(("npm *",), (), set())
        names = ("run", "rum", "urn", "run-script", "run-", "run-s", "run-scr", "runScript")
        for version, target in RUN_COMMAND.items():
            tables = _load(version)
            for name in names:
                with self.subTest(version=version, name=name):
                    self.assertEqual(_npm_deref(name, tables), target)
                    self.assertEqual(p.decide(f"npm {name} build"), "confirm")
        # `ru` is ambiguous in every generation (run, rum, run-script).
        for version in VERSIONS:
            with self.subTest(version=version, name="ru"):
                self.assertIsNone(_npm_deref("ru", _load(version)))

    def test_u_asks_whether_npm_reads_it_as_update_or_not(self) -> None:
        p = CommandPolicy(("npm *",), (), set())
        for version in VERSIONS:
            expected = "update" if _version_key(version) >= (11, 13, 0) else None
            with self.subTest(version=version):
                self.assertEqual(_npm_deref("u", _load(version)), expected)
        self.assertEqual(policy_module._npm_commands("u"), frozenset({"update"}))
        for command in ("npm u", "npm u left-pad", "npm --silent u"):
            with self.subTest(command=command):
                self.assertEqual(p.decide(command), "confirm")

    def test_names_npm_12_reads_differently_ask(self) -> None:
        # npm 12 drops adduser, so `ad` is a prefix only `add` has, and adds
        # patch; npm 11 reads `ad` as ambiguous and `star` as star.
        p = CommandPolicy(("npm *",), (), set())
        for command in (
            "npm ad",
            "npm ad left-pad",
            "npm --silent ad left-pad",
            "npm pat left-pad",
            "npm patch add left-pad",
            "npm patch commit edit-dir",
            "npm patch rm left-pad",
            "npm star left-pad",
        ):
            with self.subTest(command=command):
                self.assertEqual(p.decide(command), "confirm")
        for command in ("npm start", "npm show left-pad", "npm pa", "npm stars"):
            with self.subTest(command=command):
                self.assertEqual(p.decide(command), "allow")

    def test_registry_and_account_commands_ask(self) -> None:
        p = CommandPolicy(("npm *",), (), set())
        for command in (
            "npm publish",
            "npm --registry=https://example.invalid publ",
            "npm unpublish left-pad@1.0.0",
            "npm unpub left-pad",
            "npm deprecate left-pad@1 old",
            "npm undeprecate left-pad@1",
            "npm dist-tag add left-pad@1.0.0 next",
            "npm dist-tag rm left-pad next",
            "npm dist-tag ls left-pad",
            "npm dist-tags add left-pad@1.0.0 next",
            "npm distTag add left-pad@1.0.0 next",
            "npm owner add someone left-pad",
            "npm author rm someone left-pad",
            "npm access set status=public left-pad",
            "npm access grant read-write org:team left-pad",
            "npm team create org:team",
            "npm org set org someone admin",
            "npm ogr rm org someone",
            "npm token create",
            "npm token revoke 0000",
            "npm tok list",
            "npm profile set email user@example.invalid",
            "npm profile enable-2fa",
            "npm hook add left-pad https://example.invalid/hook secret",
            "npm hoo ls",
            "npm trust github left-pad --file release.yml",
            "npm trust revoke left-pad",
            "npm star left-pad",
            "npm unstar left-pad",
            "npm adduser",
            "npm add-user",
            "npm login",
            "npm logout",
        ):
            with self.subTest(command=command):
                self.assertEqual(p.decide(command), "confirm")
        for version in VERSIONS:
            tables = _load(version)
            for name in READ_ONLY:
                with self.subTest(version=version, name=name):
                    self.assertNotIn(_npm_deref(name, tables), CONFIRMING)
                    self.assertEqual(p.decide(f"npm {name} left-pad"), "allow")

    def test_tree_and_config_writing_commands_ask(self) -> None:
        # They install or remove packages (Arborist reify), install into the
        # global prefix, or write the npm config that later npm commands
        # read; their read-only forms stay allowed.
        p = CommandPolicy(("npm *",), (), set())
        for command in (
            "npm audit fix",
            "npm audit fix --force",
            "npm --json audit fix",
            "npm aud fix",
            "npm link",
            "npm link left-pad",
            "npm ln left-pad",
            "npm edit left-pad",
            "npm dedupe",
            "npm dedup",
            "npm ddp",
            "npm prune",
            "npm prune --omit=dev",
            "npm uninstall left-pad",
            "npm uninst left-pad",
            "npm un left-pad",
            "npm unlink left-pad",
            "npm remove left-pad",
            "npm r left-pad",
            "npm rm left-pad",
            "npm --save uninstall left-pad",
            "npm config set color=false",
            "npm c set color=false",
            "npm --location=project config set color=false",
            "npm config delete color",
            "npm config rm color",
            "npm config del color",
            "npm config edit",
            "npm config fix",
            "npm set color=false",
        ):
            with self.subTest(command=command):
                self.assertEqual(p.decide(command), "confirm")
        for command in (
            "npm audit",
            "npm audit --json",
            "npm audit signatures",
            "npm config get registry",
            "npm c get registry",
            "npm config list",
            "npm config ls --json",
            "npm get registry",
            "npm find-dupes",
        ):
            with self.subTest(command=command):
                self.assertEqual(p.decide(command), "allow")

    def test_other_commands_stay_allowed_in_each_npm(self) -> None:
        p = CommandPolicy(("npm *",), (), set())
        for version in VERSIONS:
            tables = _load(version)
            for name in (
                "test",
                "t",
                "ls",
                "view",
                "start",
                "stop",
                "restart",
                "audit",
                "outdated",
            ):
                with self.subTest(version=version, name=name):
                    self.assertNotIn(_npm_deref(name, tables), CONFIRMING)
                    self.assertEqual(p.decide(f"npm {name}"), "allow")


if __name__ == "__main__":
    unittest.main()
