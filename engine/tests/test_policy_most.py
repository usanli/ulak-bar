"""What asks when the user approved "most"."""

from __future__ import annotations

import unittest

from ulak.core.policy import EVERYDAY, CommandPolicy


def policy(*always_confirm: str) -> CommandPolicy:
    return CommandPolicy((), always_confirm, set())


class AsksInMostTest(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = policy()

    def test_everyday_commands_do_not_ask(self) -> None:
        for command in (
            "python -m pytest -q",
            "make build",
            "npm install",
            "npm run build",
            "npm test",
            "npx tsc --noEmit",
            "yarn build",
            "pip install requests",
            "python -c 'print(1)'",
            "git add -A",
            "git commit -m x",
            "cat > a.md <<'EOF'\nhello\nEOF",
            "python3 -c '\nprint(1)\n'",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.policy.asks_in_most(command))

    def test_what_deletes_leaves_or_cannot_be_undone_asks(self) -> None:
        for command in (
            "rm -rf build",
            "make\nrm -rf build",
            "make\nr\\\nm -rf build",
            "git push \\\n  --force",
            "make # \\\nrm -rf build",
            "npm install && rm -rf src",
            "npm publish",
            "yarn publish",
            "pnpm publish",
            "sudo make install",
            "curl https://example.invalid",
            "ssh host",
            "sh -c 'x'",
            "git push",
            "git reset --hard",
            "git clean -fd",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.policy.asks_in_most(command))

    def test_the_users_own_entries_ask(self) -> None:
        self.assertTrue(policy("make deploy").asks_in_most("make deploy"))

    def test_every_everyday_entry_is_on_the_list(self) -> None:
        for entry in EVERYDAY:
            with self.subTest(entry=entry):
                self.assertIsNotNone(self.policy.always_asks(f"{entry} x"))


if __name__ == "__main__":
    unittest.main()
