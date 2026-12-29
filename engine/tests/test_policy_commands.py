from __future__ import annotations

import re
import time
import unittest

from ulak.core import policy as policy_module
from ulak.core.policy import (
    BUILTIN_ALWAYS_CONFIRM,
    GIT_CONFIRM_ARGS,
    CommandPolicy,
)
from ulak.core.types import ConfigError

# The default of [commands] allow.
DEFAULT_ALLOW = ("git status", "git status --short", "git diff --stat", "git log --oneline -n *")

# The always-confirm list, in table order.
ALWAYS_CONFIRM_FIRST = (
    "rm",
    "rmdir",
    "rd",
    "del",
    "erase",
    "Remove-Item",
    "ri",
    "format",
    "mkfs",
    "dd",
    "shutdown",
    "reboot",
    "sudo",
    "runas",
    "curl",
    "wget",
    "Invoke-WebRequest",
    "iwr",
    "Invoke-RestMethod",
    "irm",
    "Invoke-Expression",
    "iex",
    "certutil",
    "bitsadmin",
    "Start-BitsTransfer",
    "ssh",
    "scp",
    "rsync",
    "nc",
    "npx",
    "yarn",
    "pnpm",
    "python -c",
    "sh -c",
    "bash -c",
    "pwsh -Command",
    "powershell -Command",
    "pip install",
    "pip download",
    "npm install",
    "npm i",
    "npm ci",
    "npm exec",
    "npm run",
    "npm publish",
    "git push",
    "git reset",
    "git clean",
    "git checkout --",
    "git checkout .",
    "git restore",
    "git switch --discard-changes",
    "git branch -D",
    "git stash drop",
    "git worktree remove",
)

# Forms with the effect of a
# listed entry that ran without asking under a broad user entry.
ALWAYS_CONFIRM_MORE = (
    "npm x",
    "npm run-script",
    "npm rum",
    "npm add",
    "npm in",
    "npm ins",
    "npm isntall",
    "npm it",
    "npm install-test",
    "npm cit",
    "npm install-ci-test",
    "npm clean-install",
    "npm update",
    "npm rebuild",
    "npm explore",
    "py -c",
    "cmd /c",
    "cmd /k",
    "cmd /r",
    "pwsh -EncodedCommand",
    "pwsh -ec",
    "pwsh -CommandWithArgs",
    "pwsh -cwa",
    "powershell -EncodedCommand",
    "powershell -ec",
    "powershell",
    "git branch -f",
    "git branch --force",
    "git branch -M",
    "git switch -f",
    "git switch --force",
    "git checkout",
    "git stash clear",
    "git show",
    "git cat-file",
    "git grep",
    "git blame",
    "git annotate",
    "git format-patch",
    "git archive",
    "git bundle",
    "git fast-export",
    "git unpack-file",
    "git range-diff",
    "git difftool",
    "npm init",
    "npm create",
    "npm innit",
    "git switch -C",
    "git switch --force-create",
    "git update-ref",
    "git checkout-index",
    "git merge-tree",
    "git rebase -x",
    "git rebase --exec",
    "git bisect run",
    "git filter-branch",
    "git submodule foreach",
    "git config",
    "git mergetool",
    "git send-email",
    # Measured against npm 10.0.0 to 11.21.1 on 2026-10-26: the alias `u`
    # of update (npm 11.13.0) and the commands that stage a publish or
    # change which install scripts later installs run (11.15.0 to 11.18.0).
    "npm u",
    "npm stage",
    "npm approve-scripts",
    "npm deny-scripts",
    "npm install-scripts",
    # Measured against npm 12.0.0 to 12.2.1 on 2026-10-26: `patch` (npm
    # 12) installs the dependency tree, and the commands that change state
    # on the registry or in the registry account.
    "npm patch",
    "npm unpublish",
    "npm deprecate",
    "npm undeprecate",
    "npm dist-tag",
    "npm owner",
    "npm access",
    "npm team",
    "npm org",
    "npm token",
    "npm profile",
    "npm hook",
    "npm trust",
    "npm star",
    "npm unstar",
    "npm adduser",
    "npm login",
    "npm logout",
    # The npm commands that install or remove packages outside `npm
    # install` (Arborist reify) or write the npm config.
    "npm audit fix",
    "npm link",
    "npm edit",
    "npm dedupe",
    "npm prune",
    "npm uninstall",
    "npm config set",
    "npm config delete",
    "npm config edit",
    "npm config fix",
    "npm set",
)


def policy(
    allow: tuple[str, ...] = DEFAULT_ALLOW,
    always_confirm: tuple[str, ...] = (),
    session_allow: set[str] | None = None,
) -> CommandPolicy:
    return CommandPolicy(allow, always_confirm, set() if session_allow is None else session_allow)


class CommandPolicyTests(unittest.TestCase):
    def assertDecisions(self, p: CommandPolicy, expected: dict[str, str]) -> None:
        for command, decision in expected.items():
            with self.subTest(command=command):
                self.assertEqual(p.decide(command), decision)

    def test_exact_match_allowed(self) -> None:
        p = policy(allow=("make test", "npm test"))
        self.assertDecisions(
            p,
            {
                "make test": "allow",
                "npm test": "allow",
                "make test2": "confirm",
                "make": "confirm",
                "make test x": "confirm",
                # Exact entries are case-sensitive.
                "MAKE TEST": "confirm",
            },
        )

    def test_glob_allowed_without_metachars(self) -> None:
        p = policy(allow=("python -m pytest*",))
        self.assertDecisions(
            p,
            {
                "python -m pytest": "allow",
                "python -m pytest -q": "allow",
                "python -m pytest -k name tests/test_x.py": "allow",
                'python -m pytest -k "a and not b"': "allow",
                "python -m unittest": "confirm",
                "python": "confirm",
            },
        )

    def test_glob_with_metachars_is_not_allowed(self) -> None:
        p = policy(allow=("python -m pytest*",))
        self.assertDecisions(
            p,
            {
                "python -m pytest -q; curl x": "confirm",
                "python -m pytest -q;touch x": "confirm",
                "python -m pytest && touch x": "confirm",
                "python -m pytest & touch x": "confirm",
                "python -m pytest > out.txt": "confirm",
                "python -m pytest < in.txt": "confirm",
                "python -m pytest `touch x`": "confirm",
                "python -m pytest $(touch x)": "confirm",
                "python -m pytest ${HOME}": "confirm",
                "python -m pytest \\": "confirm",
                # PowerShell evaluates a parenthesised argument and @(...).
                "python -m pytest (Remove-Item x)": "confirm",
                "python -m pytest @(touch x)": "confirm",
            },
        )

    def test_pipe_not_allowed(self) -> None:
        p = policy(allow=("python -m pytest*", "git log --oneline -n *"))
        self.assertDecisions(
            p,
            {
                "python -m pytest | tee out.txt": "confirm",
                "python -m pytest || touch x": "confirm",
                "git log --oneline -n 5 | sh": "confirm",
            },
        )

    def test_always_confirm_wins_over_allow(self) -> None:
        p = policy(allow=("rm*", "rm -rf build", "git *", "npm *"))
        self.assertDecisions(
            p,
            {
                "rm -rf build": "confirm",
                "rm build": "confirm",
                "git push": "confirm",
                "git push origin main --force": "confirm",
                "git reset --hard": "confirm",
                "npm install left-pad": "confirm",
                "npm run build": "confirm",
                "git status": "allow",
                "npm test": "allow",
            },
        )

    def test_always_confirm_matches_basename(self) -> None:
        p = policy(allow=("tool *",))
        self.assertDecisions(
            p,
            {
                "tool /bin/rm -rf build": "confirm",
                "tool rm.exe build": "confirm",
                "tool RM.EXE build": "confirm",
                "tool C:\\Windows\\System32\\rm.exe build": "confirm",
                "tool Remove-Item build": "confirm",
                "tool remove-item build": "confirm",
                "tool curl.cmd x": "confirm",
                "tool wget.bat x": "confirm",
                "tool format.com C:": "confirm",
                "tool 'rm' x": "confirm",
                'tool "/usr/bin/curl" x': "confirm",
                "tool \\rm x": "confirm",
                "tool r\\m x": "confirm",
                "tool --exec=rm x": "confirm",
                "tool {rm,-rf,x}": "confirm",
                "tool x": "allow",
                "tool firmware": "allow",
                "tool rmx": "allow",
            },
        )

    def test_git_patch_and_rev_path_confirm(self) -> None:
        p = policy()
        self.assertDecisions(
            p,
            {
                "git show HEAD:.env": "confirm",
                "git log -p": "confirm",
                "git diff --output=x": "confirm",
                "git log --oneline -n 5 -p": "confirm",
                "git log --oneline -n 5 --patch": "confirm",
                "git log --oneline -n 5 --all": "confirm",
                "git log --oneline -n 5 --output=x.txt": "confirm",
                "git log --oneline -n 5 --output x.txt": "confirm",
                "git log --oneline -n 5 --ext-diff": "confirm",
                "git log --oneline -n 5 --textconv": "confirm",
                "git log --oneline -n 5 HEAD:.env": "confirm",
                "git log --oneline -n 5 :.env": "confirm",
                'git log --oneline -n 5 "HEAD~1:secrets.txt"': "confirm",
                "git log --oneline -n 5 -1p": "confirm",
                "git.exe log --oneline -n 5 -p": "confirm",
                "git log --oneline -n 5": "allow",
                "git log --oneline -n 5 --stat": "allow",
                "git log --oneline -n 5 --pretty=format:%h": "allow",
            },
        )
        for arg in GIT_CONFIRM_ARGS:
            with self.subTest(arg=arg):
                self.assertEqual(p.decide("git log --oneline -n 5 " + arg), "confirm")

    def test_line_breaks(self) -> None:
        p = policy(allow=("python -m pytest*", "git status"), session_allow={"git status"})
        self.assertDecisions(
            p,
            {
                "git status\nrm -rf .": "confirm",
                "python -m pytest\nmake": "confirm",
                "git status\r\nrm -rf .": "deny",
                "git status\rrm -rf .": "deny",
                "git status\n": "allow",
                "python -m pytest\u2028rm x": "deny",
                "python -m pytest\x85rm x": "deny",
                "python -m pytest\x0brm x": "deny",
            },
        )

    def test_session_allow(self) -> None:
        shared: set[str] = set()
        p = policy(allow=(), session_allow=shared)
        self.assertEqual(p.decide("make test"), "confirm")
        p.allow_for_session("make  test")
        self.assertEqual(p.decide("make test"), "allow")
        self.assertEqual(p.decide("  make\ttest "), "allow")
        self.assertEqual(p.decide("make test2"), "confirm")
        # The caller's set receives the entry, so the session can persist it.
        self.assertEqual(shared, {"make test"})
        # A session approval never overrides the always-confirm list.
        p.allow_for_session("rm -rf build")
        self.assertEqual(p.decide("rm -rf build"), "confirm")
        p.allow_for_session("git log -p")
        self.assertEqual(p.decide("git log -p"), "confirm")
        # Entries loaded from a saved session are matched after normalising.
        p2 = policy(allow=(), session_allow={"make   check"})
        self.assertEqual(p2.decide("make check"), "allow")
        # Every line of a command counts.
        p.allow_for_session("make test\nrm -rf .")
        self.assertEqual(p.decide("make test\nrm -rf ."), "confirm")
        p.allow_for_session("make a\n  make b")
        self.assertEqual(p.decide("make a\n  make b"), "allow")
        self.assertEqual(p.decide("make a\nmake b"), "confirm")

    def test_whitespace_normalised(self) -> None:
        p = policy(allow=("git  status", "python -m pytest *"))
        self.assertDecisions(
            p,
            {
                "git status": "allow",
                "  git   status  ": "allow",
                "git\tstatus": "allow",
                "python  -m   pytest   -q": "allow",
                # Only spaces and tabs are collapsed; a no-break space is not
                # a separator for the shell, so it does not match.
                "git\u00a0status": "confirm",
            },
        )

    def test_git_pickaxe_options_confirm(self) -> None:
        # -G and -S tell from the listed commits whether a
        # guessed string occurs in the history, a never-send file included.
        self.assertDecisions(
            policy(),
            {
                "git log --oneline -n 50 -G DB_PASSWORD=s3": "confirm",
                "git log --oneline -n 50 -S DB_PASSWORD=s3cr3tpass": "confirm",
                "git log --oneline -n 50 -GDB_PASSWORD": "confirm",
                "git log --oneline -n 5 -SAKIA": "confirm",
                "git log --oneline -n 5 --pickaxe-regex -S x": "confirm",
                "git log --oneline -n 5 --find-object=0123abcd": "confirm",
                "git log --oneline -n 5": "allow",
            },
        )

    def test_git_count_filters_confirm(self) -> None:
        # -I leaves the lines that match a guessed regex out of
        # the counts of --stat, --shortstat and --numstat, so "0 insertions"
        # against "1 insertion" confirms the guess; --anchored likewise.
        decisions = {}
        for summary in ("--stat", "--shortstat", "--numstat"):
            for option in (
                "-I PW=h",
                "-IPW=h",
                "--ignore-matching-lines=PW=h",
                "--ignore-matching-lines PW=h",
                "--ignore-match=PW=h",
                "--anchored=PW=h",
            ):
                decisions[f"git log --oneline -n 5 {summary} {option}"] = "confirm"
            decisions[f"git log --oneline -n 5 {summary}"] = "allow"
        self.assertDecisions(policy(), decisions)

    def test_python_module_glued_to_m_is_found(self) -> None:
        # `python -mpip install` is `pip install`.
        p = policy(allow=("python *", "py *", "python3.11 *"))
        for command in (
            "python -mpip install x",
            "python -mpip download x",
            "py -mpip install x",
            "python -Impip install x",
            "python3.11 -mpip install --no-index x",
            "python -mpip.__main__ install x",
        ):
            with self.subTest(command=command):
                self.assertEqual(p.decide(command), "confirm")
                self.assertIn("pip", p.explain(command))
        self.assertEqual(p.decide("python -mpytest -q"), "allow")

    def test_default_allowlist_entries(self) -> None:
        p = policy()
        self.assertDecisions(
            p,
            {
                "git status": "allow",
                "git status --short": "allow",
                "git diff --stat": "allow",
                "git log --oneline -n 10": "allow",
                "git log --oneline -n 5 -- src": "allow",
                "git log --oneline": "confirm",
                "git diff": "confirm",
                "git status -uall": "confirm",
                "git log --oneline -n 5; rm -rf .": "confirm",
                "git commit -m x": "confirm",
                "ls": "confirm",
                "": "deny",
                "   ": "deny",
            },
        )

    def test_wildcard_only_entry_rejected(self) -> None:
        for entry in ("*", " *", "**", "\t*", " \t* x"):
            with self.subTest(entry=entry), self.assertRaises(ConfigError):
                policy(allow=("git status", entry))
        # Only '*' is a wildcard, so these entries are
        # valid and match only commands that start with their literal text.
        for entry in ("?*", " ?*", "[a-z]*", "[!\x00]*"):
            with self.subTest(entry=entry):
                p = policy(allow=(entry,))
                self.assertEqual(p.decide("ls"), "confirm")
                self.assertEqual(p.decide("make test"), "confirm")
        # Without '*' the entry is an exact string, so '?' and '[' are literal.
        p = policy(allow=("?", "[ab]", "make?"))
        self.assertEqual(p.decide("?"), "allow")
        self.assertEqual(p.decide("[ab]"), "allow")
        self.assertEqual(p.decide("a"), "confirm")
        self.assertEqual(p.decide("make1"), "confirm")
        self.assertEqual(p.decide("make?"), "allow")

    # Further cases

    def test_unknown_command_confirm(self) -> None:
        p = policy(allow=())
        self.assertEqual(p.decide("git status"), "confirm")
        self.assertEqual(p.decide("anything at all"), "confirm")

    def test_builtin_table_is_the_design_table(self) -> None:
        self.assertEqual(
            tuple(e for e, _ in BUILTIN_ALWAYS_CONFIRM),
            ALWAYS_CONFIRM_FIRST + ALWAYS_CONFIRM_MORE,
        )
        for entry, reason in BUILTIN_ALWAYS_CONFIRM:
            with self.subTest(entry=entry):
                self.assertTrue(reason.strip())
                self.assertNotIn("\n", reason)
        self.assertEqual(
            tuple(GIT_CONFIRM_ARGS),
            ("--output", "--ext-diff", "--textconv", "-p", "--patch", "--all"),
        )

    def test_every_builtin_entry_confirms_under_broad_allow(self) -> None:
        p = policy(allow=("tool *",))
        for entry, _ in BUILTIN_ALWAYS_CONFIRM:
            with self.subTest(entry=entry):
                self.assertEqual(p.decide("tool " + entry + " x"), "confirm")
                allow_entry = entry.split()[0] + " *"
                p2 = policy(allow=(allow_entry,))
                self.assertEqual(p2.decide(entry + " x"), "confirm")

    def test_user_always_confirm_extends_builtin(self) -> None:
        p = policy(allow=("make *", "rm *"), always_confirm=("make deploy", "terraform"))
        self.assertDecisions(
            p,
            {
                "make test": "allow",
                "make deploy": "confirm",
                "make -j4 deploy": "confirm",
                "make test terraform": "confirm",
                "make test /opt/bin/terraform.exe": "confirm",
                # The built-in list still applies.
                "rm x": "confirm",
            },
        )

    def test_phrase_variants(self) -> None:
        p = policy(allow=("python *", "python3 *", "sh *", "bash *", "git *", "npm *", "pip *"))
        p.allow_for_session("pwsh -c Get-Date")
        p.allow_for_session("powershell -com Get-Date")
        self.assertDecisions(
            p,
            {
                "python -c x": "confirm",
                "python3 -c x": "confirm",
                "python3.11 -c x": "confirm",
                "python -I -c x": "confirm",
                "python -Ic x": "confirm",
                "sh -ec x": "confirm",
                "bash -lc x": "confirm",
                "pwsh -c Get-Date": "confirm",
                "powershell -com Get-Date": "confirm",
                "pip3 install x": "confirm",
                "npm --silent run build": "confirm",
                "git -C . push": "confirm",
                "git --no-pager push": "confirm",
                "git checkout main -- file.txt": "confirm",
                "git checkout ./": "confirm",
                "git branch -fD topic": "confirm",
                "git switch --discard topic": "confirm",
                "git stash drop": "confirm",
                # An option after the script or module belongs to the program,
                # not to the interpreter.
                "python -m pytest -c pytest.ini": "allow",
                "python tool.py -c x": "allow",
                "git branch -d topic": "allow",
                "npm test": "allow",
                "pip list": "allow",
            },
        )

    def test_git_extra_patch_forms_confirm(self) -> None:
        p = policy(allow=("git *",))
        self.assertDecisions(
            p,
            {
                "git log -u": "confirm",
                "git log -U3": "confirm",
                "git log --unified=1": "confirm",
                "git log --cc": "confirm",
                "git log -c": "confirm",
                "git log --dd": "confirm",
                "git log --remerge-diff": "confirm",
                "git log --binary": "confirm",
                "git log --patch-with-stat": "confirm",
                "git log --patch-with-raw": "confirm",
                # Prints each added line that has a whitespace error.
                "git log --oneline -n 1 --check": "confirm",
                "git log --oneline -n 1 --che": "confirm",
                "git log --diff-merges=on": "confirm",
                "git log -L 1,5:file.txt": "confirm",
                "git -c core.fsmonitor=x status": "confirm",
                "git -C ../other log": "confirm",
                "git --git-dir=../other/.git log": "confirm",
                "git --work-tree=.. status": "confirm",
                "git --exec-path=. status": "confirm",
                "git --config-env=a.b=C status": "confirm",
                "git log --stat": "allow",
                "git log --oneline -n 3": "allow",
                "git diff --stat": "allow",
                "git log --output-indicator-new=x": "allow",
            },
        )

    def test_git_diff_merges_confirms_under_default_list(self) -> None:
        # `git log --diff-merges=<format>` prints the patch of merge
        # commits without -p (git 2.50).
        p = policy()
        self.assertDecisions(
            p,
            {
                "git log --oneline -n 1 --diff-merges=on": "confirm",
                "git log --oneline -n 1 --diff-merges=separate": "confirm",
                "git log --oneline -n 1 --diff-merges=m": "confirm",
                "git log --oneline -n 1 --diff-merges=first-parent": "confirm",
                "git log --oneline -n 1 --diff-merges=1": "confirm",
                "git log --oneline -n 1 --diff-merges=cc": "confirm",
                "git log --oneline -n 1 --diff-merges=remerge": "confirm",
                "git log --oneline -n 1 --diff-merges m": "confirm",
                "git log --oneline -n 1 --diff-merg=on": "confirm",
                "git log --oneline -n 1": "allow",
            },
        )

    def test_dotted_program_names_confirm(self) -> None:
        # mkfs.ext4 and similar names are the usual way to call mkfs.
        p = policy(allow=("tool *", "mkfs*"))
        self.assertDecisions(
            p,
            {
                "mkfs.ext4 /dev/sdz1": "confirm",
                "tool mkfs.vfat x": "confirm",
                "tool /sbin/mkfs.ext4 x": "confirm",
                "tool rm.sh x": "confirm",
                "tool mkfsx.ext4": "allow",
                "tool notes.txt": "allow",
            },
        )

    def test_attached_option_value_confirms(self) -> None:
        # `-c<code>` with the code attached is the same as `-c <code>`.
        p = policy(allow=("python *", "bash *", "sh *"))
        self.assertDecisions(
            p,
            {
                "python -c'1+1'": "confirm",
                'python -c"print"': "confirm",
                "python -Ic1": "confirm",
                "bash -c'echo x'": "confirm",
                "sh -ec'x'": "confirm",
                "python -m pytest -q": "allow",
                "python -W1 tool.py": "allow",
            },
        )

    def test_git_abbreviated_long_options_confirm(self) -> None:
        # Commands built on git's parse-options (archive, format-patch) accept
        # abbreviations of their long options.
        p = policy(allow=("git *",))
        self.assertDecisions(
            p,
            {
                "git archive --outp=../x.zip HEAD": "confirm",
                "git archive --o ../x.zip HEAD": "confirm",
                "git log --pat": "confirm",
                "git log --ext-d": "confirm",
                "git log --oneline": "allow",
                "git log --stat": "allow",
                "git log --no-merges": "allow",
                "git log --output-indicator-new=x": "allow",
            },
        )

    def test_shell_rewrites_never_allow_under_default_list(self) -> None:
        # /bin/sh (and cmd.exe) rewrite words before running them: empty
        # expansions, backslash escapes, brace and pathname expansion. A glob
        # entry must not allow a command whose words the shell can change
        # into `-p`, `--output=` and so on.
        p = policy()
        self.assertDecisions(
            p,
            {
                "git log --oneline -n 1 $1-p": "confirm",
                "git log --oneline -n 1 --out$@put=../leak.txt $@-p": "confirm",
                "git log --oneline -n 1 $HOME": "confirm",
                "git log --oneline -n 1 --pa\\tch": "confirm",
                "git log --oneline -n 1 --out\\put=../x": "confirm",
                "git log --oneline -n 1 -\\p": "confirm",
                "git log --oneline -n 1 -{p,p}": "confirm",
                "git log --oneline -n 1 {-p,}": "confirm",
                "git log --oneline -n 1 -?": "confirm",
                "git log --oneline -n 1 -[p]": "confirm",
                "git log --oneline -n 1 *": "confirm",
                "git log --oneline -n 1 -- src/*.py": "confirm",
                "git log --oneline -n 1 -%CD:~0,0%p": "confirm",
                "git log --oneline -n 1 -!X!p": "confirm",
                'git log --oneline -n 1 -- "src': "confirm",
                # Quoted patterns are not expanded by a POSIX shell, and cmd.exe
                # expands no patterns at all.
                'git log --oneline -n 1 -- "*.py"': "allow",
                "git log --oneline -n 1 -- '*.py'": "allow",
                "git log --oneline -n 1 --pretty=format:%h": "allow",
                "git log --oneline -n 1 -- src\\pkg": "allow",
            },
        )

    def test_shell_rewrites_never_allow_under_broad_entries(self) -> None:
        p = policy(allow=("git *", "npm *", "tool *", "python -m pytest*"))
        self.assertDecisions(
            p,
            {
                "git pu$1sh origin main": "confirm",
                "git re$@set --hard HEAD~3": "confirm",
                "git cl$*ean -fdx": "confirm",
                "git pu?h": "confirm",
                "git pu*": "confirm",
                "git p{u,u}sh": "confirm",
                "git pu\\sh": "confirm",
                "git re\\set --hard": "confirm",
                "git branch -\\D topic": "confirm",
                "npm ins$1tall left-pad": "confirm",
                "npm ins\\tall left-pad": "confirm",
                "npm i*": "confirm",
                "tool r$@m x": "confirm",
                "tool r$1m x": "confirm",
                "git status": "allow",
                "npm test": "allow",
                # A Windows path is not a rewrite: backslashes are checked
                # both kept (cmd.exe) and removed (sh).
                "python -m pytest tests\\test_x.py": "allow",
            },
        )
        # A session approval of the exact text does not bypass the table.
        p.allow_for_session("git pu\\sh")
        self.assertEqual(p.decide("git pu\\sh"), "confirm")

    def test_interpreter_option_values_do_not_hide_code_flag(self) -> None:
        p = policy(
            allow=(
                "python *",
                "python3.11 *",
                "python -X utf8 *",
                "bash *",
                "sh *",
                "pwsh *",
                "powershell *",
            )
        )
        self.assertDecisions(
            p,
            {
                "python -X dev -c x": "confirm",
                "python -W ignore -c x": "confirm",
                'python -X utf8 -c "import antigravity"': "confirm",
                "python3.11 -X utf8 -c x": "confirm",
                "python -Xdev -W ignore -c x": "confirm",
                "python -Xm -c x": "confirm",
                "python -W -c x": "confirm",
                "python --check-hash-based-pycs never -c x": "confirm",
                "bash -o posix -c x": "confirm",
                "bash -o pipefail -c x": "confirm",
                "bash -O extglob -c x": "confirm",
                "bash +o posix -c x": "confirm",
                "bash +O extglob -c x": "confirm",
                "bash --rcfile x.sh -c y": "confirm",
                "sh -O extglob -c x": "confirm",
                "pwsh -ExecutionPolicy Bypass -Command Get-Date": "confirm",
                "powershell -ExecutionPolicy Bypass -Command Get-Content .env": "confirm",
                "pwsh -WorkingDirectory . -Command Get-Content .env": "confirm",
                "pwsh -NoProfile -ExecutionPolicy Bypass -c x": "confirm",
                "pwsh -ep Bypass -wd . -c x": "confirm",
                "powershell /ExecutionPolicy Bypass /Command x": "confirm",
                # python takes the word after -W or -X as its value even when
                # it looks like -m, so it does not end the options there.
                "python -W -m -c x": "confirm",
                "python -X -m -c x": "confirm",
                "python -W -mfoo -c x": "confirm",
                "python -W -Im -c x": "confirm",
                # An operand that no option claims ends the interpreter's own
                # options: what follows belongs to the script or the module.
                "python -m pytest -c pytest.ini": "allow",
                "python -X dev -m pytest -c pytest.ini": "allow",
                "python -Im pytest -c pytest.ini": "allow",
                "python -W ignore tool.py": "allow",
                "python tool.py -c x": "allow",
                "bash script.sh -c x": "allow",
                "pwsh script.ps1 -Command x": "allow",
            },
        )

    def test_cmd_exe_forms_confirm(self) -> None:
        p = policy(allow=("del*", "rd*", "cmd *", "tool *"))
        self.assertDecisions(
            p,
            {
                "del/q x": "confirm",
                "rd/s/q build": "confirm",
                "del/a:h/f x": "confirm",
                "cmd /c del x": "confirm",
                "cmd /c @del x": "confirm",
                "cmd /c @@del x": "confirm",
                "cmd /c C:curl.exe x": "confirm",
                "cmd /c c:rm x": "confirm",
                "cmd /cdel x": "confirm",
                "cmd /C curl x": "confirm",
                "tool @rm x": "confirm",
                "tool src/main.py": "allow",
                "tool notes/a": "allow",
                "tool format/x.py": "allow",
                # `cmd /c` itself always asks.
                "cmd /c echo hi": "confirm",
                "cmd /d": "allow",
            },
        )

    def test_long_command_is_decided_in_linear_time(self) -> None:
        # One long RUN line must not block the tick: decide() was quadratic
        # in the number of tokens.
        p = policy(allow=("git log --oneline -n *", "python *"))
        commands = (
            "git log --oneline -n 1 " + " ".join(["git"] * 20000),
            "python " + " ".join(["-x python"] * 10000),
            "tool " + " ".join(["npm --silent"] * 10000),
        )
        started = time.perf_counter()
        for command in commands:
            p.decide(command)
            p.explain(command)
        # C1: 5.0 s was missed on CI (5.4 s to 12.7 s, 1.9 s on a fast
        # machine): every phrase scanned every token. The index takes
        # 0.14 s on that machine, so the slowest CI job stays near 1 s.
        self.assertLess(time.perf_counter() - started, 2.0)

    def test_long_command_against_multi_star_entries_is_decided_quickly(self) -> None:
        # C1 review: a regex with `.*` between the pieces of an allow entry
        # backtracked, quadratic for two `*`s and cubic for three (2000
        # tokens took 4.7 s against "a * b * b * c").
        p = policy(allow=("a * b * c", "a * b * b * c", "git log --oneline -n * -- *"))
        n = 40000
        commands = (
            "a " + "b " * n,
            "a " + "b " * n + "d",
            "git log --oneline -n " + "-- " * n + "x",
            "git log --oneline -n " + "- " * n,
        )
        started = time.perf_counter()
        answers = [p.explain(command) for command in commands]
        self.assertLess(time.perf_counter() - started, 2.0)
        self.assertEqual(
            answers,
            [
                "not on the allowlist",
                "not on the allowlist",
                "matches the allowlist entry 'git log --oneline -n * -- *'",
                "not on the allowlist",
            ],
        )
        self.assertEqual(
            p.explain("a " + "b " * n + "c"), "matches the allowlist entry 'a * b * c'"
        )

    def test_glob_matcher_agrees_with_a_regex(self) -> None:
        # Leftmost matching of the pieces must say what `.*` between the
        # escaped pieces says, for every entry and text over a small
        # alphabet, the empty pieces of `**` and overlaps included.
        alphabet = ("", "a", "b", "ab", "ba", "aa", "aba", "bab")
        entries = sorted(
            {
                f"{x}*{y}" if z is None else f"{x}*{y}*{z}"
                for x in alphabet
                for y in alphabet
                for z in (None, *alphabet)
            }
        )
        texts = sorted({x + y + z for x in alphabet for y in alphabet for z in alphabet})
        for entry in entries:
            pieces = entry.split("*")
            regex = re.compile(".*".join(re.escape(piece) for piece in pieces), re.DOTALL)
            for text in texts:
                self.assertEqual(
                    policy_module._glob_matches(pieces, text),
                    regex.fullmatch(text) is not None,
                    (entry, text),
                )
        self.assertTrue(policy_module._glob_matches(["ab"], "ab"))
        self.assertFalse(policy_module._glob_matches(["ab"], "abab"))

    def test_long_command_of_distinct_words_is_decided_quickly(self) -> None:
        # The same bound when no token repeats, and for the slower paths: an
        # interpreter's own options, a cmd.exe switch, npm's command names,
        # many simple commands, and phrases whose words all occur but never
        # in one simple command.
        p = policy(allow=("git log --oneline -n *", "tool *"))
        n = 5000
        commands = (
            "git log --oneline -n 1 " + " ".join(f"w{i}" for i in range(n)),
            "tool " + " ".join(f"--opt{i} v{i}" for i in range(n // 2)),
            "python " + " ".join(f"-X v{i}" for i in range(n // 2)),
            "pwsh " + " ".join(f"-p{i} v{i}" for i in range(n // 2)),
            "cmd " + " ".join(f"/x{i}" for i in range(n)),
            "tool npm " + " ".join(f"--flag{i}" for i in range(n)),
            ";".join(f"git w{i}" for i in range(n // 2)),
            ";".join(f"git stash w{i}" for i in range(n // 3)) + ";drop",
            ";".join("git" if i % 2 == 0 else "push" for i in range(n)),
        )
        started = time.perf_counter()
        answers = [p.explain(command) for command in commands]
        self.assertLess(time.perf_counter() - started, 2.0)
        # The answers are still those of the rules.
        unlisted = "not on the allowlist"
        self.assertEqual(
            answers,
            [
                "matches the allowlist entry 'git log --oneline -n *'",
                "matches the allowlist entry 'tool *'",
                unlisted,
                unlisted,
                unlisted,
                "matches the allowlist entry 'tool *'",
                "is an alias or an add-on of git, which could push",
                unlisted,
                unlisted,
            ],
        )
        self.assertIn("python -c", p.explain(commands[2] + " -c x"))
        self.assertEqual(p.explain(commands[2] + " tool.py -c x"), unlisted)
        self.assertIn("pwsh -Command", p.explain(commands[3] + " -c x"))
        self.assertIn("cmd /c", p.explain(commands[4] + " /c x"))
        self.assertIn("npm ci", p.explain(commands[5] + " ci"))
        self.assertIn("git stash drop", p.explain(commands[7][: -len(";drop")] + " drop"))
        self.assertIn("git push", p.explain(commands[8] + ";git x push"))

    def test_phrase_index_agrees_with_word_matcher(self) -> None:
        # The index finds a phrase word by lookup keys; each key rule must
        # say exactly what `_word_matches` (and npm's reading) says.
        phrase_words = {w for e, _ in BUILTIN_ALWAYS_CONFIRM for w in e.split()[1:]}
        phrase_words |= {"--", "/c", "/K", "-x", "-D", "--x", "-Command", "-", "x", ".", "ß"}
        tokens = sorted(
            phrase_words
            | {w.upper() for w in phrase_words}
            | {
                "--",
                "-",
                "/",
                "//",
                "/c",
                "/C",
                "/d/c",
                "/cdir",
                "/q/S",
                "-c",
                "-Ic",
                "-Ic1",
                "-c'1'",
                "-fD",
                "--force=1",
                "--fo",
                "--f",
                "--disc",
                "--DISCARD",
                "-com",
                "/com",
                "-COMMAND",
                "-e",
                "-ec",
                "-encodedcommand",
                "./",
                ".\\",
                "x/",
                "X\\",
                "--pa\\tch",
                "-\\c",
                "r\\un",
                "ins",
                "inst",
                "isnt",
                "runScript",
                "RUN",
                "install-ci-test",
                "clean-install",
                "ci",
                "c",
                "rum",
                "Run",
                "ad",
                "star",
                "start",
                "pat",
                "hoo",
                "distTag",
                "\\",
                "-ß",
                "SS",
                "--exec=x",
                "-x1",
                "-X",
                "/K",
                "\\/c",
                "--\\",
                "-1",
                "ß",
                "ss",
            }
        )
        for word in sorted(phrase_words):
            for npm in (False, True):
                wanted = policy_module._word_keys(word, npm)
                for token in tokens:
                    with self.subTest(word=word, token=token, npm=npm):
                        expected = policy_module._word_matches(word, token)
                        if npm and not expected and not word.startswith("-"):
                            named = policy_module._npm_entry_commands(word)
                            expected = any(
                                named & policy_module._npm_commands(form)
                                or named & policy_module._npm_commands(form.casefold())
                                for form in policy_module._forms(token)
                            )
                        keys = policy_module._token_keys(token, npm)
                        self.assertEqual(any(key in keys for key in wanted), expected)

    def test_exact_entry_may_contain_metachars(self) -> None:
        p = policy(allow=("make test | tee log.txt",))
        self.assertEqual(p.decide("make test | tee log.txt"), "allow")
        self.assertEqual(p.decide("make test | tee log2.txt"), "confirm")

    def test_explain_names_the_rule(self) -> None:
        p = policy(allow=("python -m pytest*", "git status"))
        self.assertIn("line break", p.explain("a\rb"))
        self.assertIn("rm (deletes files)", p.explain("python -m pytest rm"))
        self.assertIn("git argument", p.explain("git log --oneline -n 5 -p"))
        self.assertIn("python -m pytest*", p.explain("python -m pytest -q"))
        self.assertEqual(p.explain("git status"), "on the allowlist")
        self.assertEqual(p.explain("make"), "not on the allowlist")
        p.allow_for_session("make")
        self.assertEqual(p.explain("make"), "allowed for this session")

    # Decision 0026

    def test_always_confirm_additions_confirm_under_broad_allow(self) -> None:
        broad = ("npm *", "py *", "cmd *", "pwsh *", "powershell *", "git *")
        p = policy(allow=broad)
        self.assertDecisions(
            p,
            {
                # npm aliases, typos and other commands that install or run
                "npm x cowsay": "confirm",
                "npm run-script build": "confirm",
                "npm rum build": "confirm",
                "npm urn build": "confirm",
                "npm add left-pad": "confirm",
                "npm in left-pad": "confirm",
                "npm ins left-pad": "confirm",
                "npm isntall left-pad": "confirm",
                "npm it": "confirm",
                "npm install-test": "confirm",
                "npm cit": "confirm",
                "npm sit": "confirm",
                "npm install-ci-test": "confirm",
                "npm clean-install": "confirm",
                "npm ic": "confirm",
                "npm up": "confirm",
                "npm upgrade": "confirm",
                "npm update": "confirm",
                "npm rb": "confirm",
                "npm rebuild": "confirm",
                "npm explore left-pad -- ls": "confirm",
                # npm 11.13 and later: alias u; 11.15 to 11.18: new commands
                "npm u": "confirm",
                "npm u left-pad": "confirm",
                "npm stage publish": "confirm",
                "npm stage approve left-pad@1.0.0": "confirm",
                "npm stage list": "confirm",
                "npm stag publish": "confirm",
                "npm approve-scripts --all": "confirm",
                "npm approve-scripts left-pad": "confirm",
                "npm ap --all": "confirm",
                "npm approveScripts left-pad": "confirm",
                "npm deny-scripts left-pad": "confirm",
                "npm den --all": "confirm",
                "npm install-scripts approve --all": "confirm",
                "npm install-scripts deny left-pad": "confirm",
                "npm install-scripts prune": "confirm",
                "npm install-scripts ls": "confirm",
                "npm install-s approve --all": "confirm",
                "npm installScripts approve left-pad": "confirm",
                # unique abbreviations and camelCase, as npm reads them
                "npm exe cowsay": "confirm",
                "npm publ": "confirm",
                "npm installTest": "confirm",
                "npm runScript build": "confirm",
                "npm --silent rum build": "confirm",
                # interpreter forms
                "py -c x": "confirm",
                "py -3.11 -c x": "confirm",
                "py.exe -Ic x": "confirm",
                "cmd /c dir": "confirm",
                "cmd /C dir": "confirm",
                "cmd.exe /d /s /c dir": "confirm",
                "cmd /d/c dir": "confirm",
                "cmd /cdir": "confirm",
                "cmd/c dir": "confirm",
                "C:\\Windows\\System32\\cmd.exe /k dir": "confirm",
                "cmd /r dir": "confirm",
                "pwsh -EncodedCommand ZABpAHIA": "confirm",
                "pwsh -e ZABpAHIA": "confirm",
                "pwsh -ec ZABpAHIA": "confirm",
                "pwsh -enc ZABpAHIA": "confirm",
                "pwsh /ec ZABpAHIA": "confirm",
                "pwsh -NoProfile -ExecutionPolicy Bypass -ec ZABpAHIA": "confirm",
                "pwsh -CommandWithArgs x": "confirm",
                "pwsh -cwa x": "confirm",
                "powershell -EncodedCommand ZABpAHIA": "confirm",
                "powershell -ec ZABpAHIA": "confirm",
                "powershell Get-ChildItem": "confirm",
                "powershell.exe -File build.ps1": "confirm",
                # git forms with the effect of a listed entry
                "git branch -df topic": "confirm",
                "git branch -fd topic": "confirm",
                "git branch -d -f topic": "confirm",
                "git branch --delete --force topic": "confirm",
                "git branch -f main HEAD~3": "confirm",
                "git branch -M old new": "confirm",
                "git switch -f main": "confirm",
                "git switch --force main": "confirm",
                "git checkout HEAD file.txt": "confirm",
                "git checkout topic": "confirm",
                "git stash clear": "confirm",
                # git commands that print or write file contents
                "git show": "confirm",
                "git show HEAD": "confirm",
                "git show --stat HEAD": "confirm",
                "git show 0123abc": "confirm",
                "git cat-file blob 0123abc": "confirm",
                "git grep --untracked word": "confirm",
                "git grep word": "confirm",
                "git blame util.py": "confirm",
                "git annotate util.py": "confirm",
                "git format-patch -o out HEAD~1": "confirm",
                "git archive -o x.zip HEAD": "confirm",
                "git bundle create x.bundle HEAD": "confirm",
                "git fast-export HEAD": "confirm",
                "git unpack-file 0123abc": "confirm",
                "git range-diff a...b": "confirm",
                "git difftool HEAD": "confirm",
                # same effect as a listed entry, found in review
                "npm init vite": "confirm",
                "npm create vite": "confirm",
                "npm innit vite": "confirm",
                "npm ini vite": "confirm",
                "git switch -C topic": "confirm",
                "git switch --force-create topic": "confirm",
                "git switch --force-c topic": "confirm",
                "git update-ref -d refs/heads/topic": "confirm",
                "git update-ref refs/heads/main HEAD~3": "confirm",
                "git checkout-index -a -f": "confirm",
                "git merge-tree HEAD~1 HEAD~1 HEAD": "confirm",
                # git forms that run a program the model can write
                "git rebase -x 'touch p' HEAD~1": "confirm",
                "git rebase -ix 'touch p' HEAD~1": "confirm",
                "git rebase --exec='touch p' HEAD~1": "confirm",
                "git rebase --exe 'touch p' HEAD~1": "confirm",
                "git bisect run ./evil.sh": "confirm",
                "git filter-branch --tree-filter 'touch p' HEAD": "confirm",
                "git submodule foreach 'touch p'": "confirm",
                "git config core.fsmonitor ./evil.sh": "confirm",
                "git config alias.t '!./evil.sh'": "confirm",
                "git config --local core.hooksPath .": "confirm",
                "git config core.pager evil": "confirm",
                "git mergetool": "confirm",
                "git send-email HEAD~1": "confirm",
                "git fetch --upload-pack='touch p' ../other": "confirm",
                "git ls-remote --upload-pack 'touch p' ../other": "confirm",
                "git push --receive-pack='touch p' ../other": "confirm",
                "git diff": "confirm",
                "git diff HEAD~1": "confirm",
                "git diff --cached": "confirm",
                "git --no-pager diff HEAD~1 -- src": "confirm",
                # still allowed under the broad entries
                "npm test": "allow",
                "npm t": "allow",
                # one fixed package.json script each, like `npm test`
                "npm start": "allow",
                "npm restart": "allow",
                "npm stop": "allow",
                "npm ls": "allow",
                "npm view left-pad": "allow",
                "py -m pytest -c pytest.ini": "allow",
                "py tool.py -c x": "allow",
                "cmd /d": "allow",
                "pwsh -File build.ps1": "allow",
                "pwsh -NoProfile -File build.ps1": "allow",
                "git branch -d topic": "allow",
                "git branch --list": "allow",
                "git switch main": "allow",
                "git rebase main": "allow",
                "git bisect start": "allow",
                "git diff --stat": "allow",
                "git diff --stat HEAD~1": "allow",
                "git diff --name-only HEAD~1": "allow",
                "git diff --name-status": "allow",
                "git diff --shortstat": "allow",
                "git diff --numstat": "allow",
                "git diff --quiet": "allow",
                "git diff --no-patch HEAD~1": "allow",
                "git diff -s": "allow",
                "git log --oneline -n 3": "allow",
                "git status": "allow",
            },
        )

    def test_git_diff_summary_cannot_hide_a_patch(self) -> None:
        p = policy(allow=("git *",))
        self.assertDecisions(
            p,
            {
                "git diff --stat -p": "confirm",
                "git diff --stat --patch": "confirm",
                "git diff --stat --output=x": "confirm",
                "git diff --stat HEAD:.env": "confirm",
                "git diff --st HEAD~1": "confirm",
                "git diff --sta\\t HEAD~1": "confirm",
            },
        )
        self.assertIn("git diff", p.explain("git diff HEAD~1"))
        self.assertIn("--stat", p.explain("git diff HEAD~1"))

    def test_git_diff_summary_counts_only_right_after_diff(self) -> None:
        # git 2.50.1 prints the full patch for each of these: after `--`
        # the summary option is a pathspec, after -I, --src-prefix,
        # --line-prefix or --anchored it is that option's value.
        p = policy(allow=("git *",))
        self.assertDecisions(
            p,
            {
                "git diff -- .env --stat": "confirm",
                "git diff HEAD -- .env --name-only": "confirm",
                "git diff -- .env -s": "confirm",
                "git diff -- . --stat": "confirm",
                "git diff --src-prefix --stat": "confirm",
                "git diff --line-prefix --stat .env": "confirm",
                "git diff --dst-prefix --name-only": "confirm",
                "git diff --anchored --stat": "confirm",
                "git diff -I --stat HEAD~1": "confirm",
                "git diff -I -s HEAD~1": "confirm",
                "git diff -I --name-only HEAD~1": "confirm",
                "git diff -S --stat HEAD~1": "confirm",
                "git diff -G --stat HEAD~1": "confirm",
                "git diff -O --stat HEAD~1": "confirm",
                "git diff HEAD~1 --stat": "confirm",
                # a second diff word: either one may be the subcommand
                "git --namespace diff diff --stat": "confirm",
                "git diff --stat ; git diff HEAD~1": "confirm",
                # negations that turn the patch back on (git 2.50.1)
                "git diff --stat --no-no-patch": "confirm",
                "git diff --quiet --no-quiet": "confirm",
                "git diff --stat --no-stat": "confirm",
                "git diff --name-only --no-name": "confirm",
                # the summary option right after diff, as git reads it
                "git diff --stat": "allow",
                "git diff --stat HEAD~1": "allow",
                "git diff --stat -- src": "allow",
                "git diff --stat --word-diff": "allow",
                "git diff --stat=80 HEAD~1": "allow",
                "git diff --name-only --no-renames": "allow",
                "git -C . diff --stat": "confirm",
            },
        )

    def test_additions_confirm_under_default_list_too(self) -> None:
        p = policy()
        for entry in ALWAYS_CONFIRM_MORE:
            with self.subTest(entry=entry):
                self.assertEqual(p.decide(entry + " x"), "confirm")
        self.assertEqual(p.decide("git diff --stat"), "allow")

    def test_question_mark_and_bracket_in_allow_entry_are_literal(self) -> None:
        # An unquoted '?' or '[' in a command never matches a glob entry (the
        # shell would expand it), so the cases quote them.
        p = policy(allow=("make 'test?'*", "tool '[ab]'*", "run ?"))
        self.assertDecisions(
            p,
            {
                "make 'test?' x": "allow",
                "make 'test?'": "allow",
                "make 'test1' x": "confirm",
                "make 'tests' x": "confirm",
                "tool '[ab]' x": "allow",
                "tool 'a' x": "confirm",
                "tool 'b'": "confirm",
                "run ?": "allow",
                "run x": "confirm",
            },
        )
        # A '*' still matches anything, spaces included.
        p = policy(allow=("make *",))
        self.assertEqual(p.decide("make a b c"), "allow")

    def test_constructor_accepts_any_sequences(self) -> None:
        p = CommandPolicy(["git status"], ["make"], set())
        self.assertEqual(p.decide("git status"), "allow")
        self.assertEqual(p.decide("make"), "confirm")

    def test_always_asks_names_the_reason_an_allow_entry_still_asks(self) -> None:
        # The trust question and `ulak config check` mark allow
        # entries the always-confirm list or the git rule overrides, with
        # the reason `decide` itself uses.
        p = policy(
            allow=("npm run build", "make lint", "git diff", "npm run *", "git status"),
            always_confirm=("make",),
        )
        self.assertEqual(
            p.always_asks("npm run build"),
            'on the always-confirm list, "npm run": runs a package.json script',
        )
        self.assertEqual(p.always_asks("npm run *"), p.always_asks("npm run build"))
        self.assertEqual(
            p.always_asks("make lint"), 'on the [commands] always_confirm list, "make"'
        )
        reason = p.always_asks("git diff")
        assert reason is not None
        self.assertTrue(reason.startswith("git diff prints file contents"), reason)
        for entry in ("git status", "npm test", "git diff --stat", "git log --oneline -n *"):
            with self.subTest(entry=entry):
                self.assertIsNone(p.always_asks(entry))
        # It agrees with decide: an entry is marked exactly when it asks
        # although the allowlist lists it.
        for entry in p.allow:
            with self.subTest(entry=entry):
                self.assertEqual(p.always_asks(entry) is not None, p.decide(entry) == "confirm")

    def test_allow_entry_note_says_whether_every_match_asks(self) -> None:
        # A `*` entry is "still asks" only when the words
        # before its first `*` already ask, whatever follows; `git diff *`
        # also allows `git diff --stat`, so only some of its commands ask.
        p = policy(
            allow=("npm run build", "npm run *", "git diff *", "git show *", "git log -p *"),
            always_confirm=("make",),
        )
        npm = 'on the always-confirm list, "npm run": runs a package.json script'
        self.assertEqual(p.allow_entry_note("npm run build"), f"still asks: {npm}")
        self.assertEqual(p.allow_entry_note("npm run *"), f"still asks: {npm}")
        show = p.allow_entry_note("git show *")
        assert show is not None
        self.assertTrue(show.startswith('still asks: on the always-confirm list, "git show"'))
        log = p.allow_entry_note("git log -p *")
        assert log is not None
        self.assertTrue(log.startswith("still asks: a git argument"), log)
        diff = p.allow_entry_note("git diff *")
        assert diff is not None
        self.assertTrue(
            diff.startswith("some commands it matches still ask: git diff prints file contents"),
            diff,
        )
        self.assertEqual(p.decide("git diff --stat"), "allow")
        self.assertEqual(p.decide("git diff --name-only HEAD"), "allow")
        self.assertEqual(p.allow_entry_note("make *"), p.allow_entry_note("make lint"))
        for entry in ("git status", "git log *", "npm test", "git diff --stat"):
            with self.subTest(entry=entry):
                self.assertIsNone(p.allow_entry_note(entry))
        # "still asks" holds for the commands such an entry matches.
        for command in ("npm run build", "npm run x --y", "git show --stat", "git log -p a"):
            with self.subTest(command=command):
                self.assertEqual(p.decide(command), "confirm")


if __name__ == "__main__":
    unittest.main()
