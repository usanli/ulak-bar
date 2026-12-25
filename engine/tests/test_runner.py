"""Tests for the command runner, output cleaning and truncation."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from unittest import mock

from tests.support import child_scripts as cs
from tests.support.tempdir import TemporaryDirectory
from ulak.core.exec import CommandOutput, CommandRunner, strip_ansi, truncate_output
from ulak.core.exec import runner as runner_module
from ulak.core.redact import Redactor
from ulak.platform import procs

# Short enough to keep the suite fast, long enough for a slow CI machine to
# start an interpreter.
SHORT_TIMEOUT = 1.5
# The tree test starts two interpreters before it prints the pids it needs.
TREE_TIMEOUT = 3.0
NORMAL_TIMEOUT = 60.0


def make_redactor() -> Redactor:
    return Redactor(
        enabled=True,
        mode="placeholder",
        disabled=(),
        allow_paths=(),
        entropy=False,
        map_path=None,
    )


def _blocked_error(code: int) -> OSError:
    """An OSError as CreateProcess gives it with Windows error `code`, on every platform.

    A CreateProcess failure carries no file name (_winapi raises it without one).
    """
    message = "This program is blocked by group policy."
    if sys.platform == "win32":
        return OSError(22, message, None, code)
    error = OSError(22, message)
    error.winerror = code  # type: ignore[attr-defined]
    return error


class RunnerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "repo"
        self.root.mkdir()
        self.output_dir = self.base / "session" / "turns" / "t7"

    def runner(
        self,
        *,
        shell: str | None = "auto",
        timeout_s: float = NORMAL_TIMEOUT,
        env_overrides: Mapping[str, str] | None = None,
        env_passthrough: Sequence[str] = (),
        output_dir: Path | None = None,
        redactor: Redactor | None = None,
    ) -> CommandRunner:
        return CommandRunner(
            root=self.root,
            shell=shell,
            timeout_s=timeout_s,
            env_overrides=env_overrides or {},
            env_passthrough=env_passthrough,
            output_dir=output_dir or self.output_dir,
            redactor=redactor or make_redactor(),
        )

    def run_py(self, source: str, **kwargs: object) -> CommandOutput:
        return self.runner(**kwargs).run(cs.python_command(source))  # type: ignore[arg-type]


class RunTests(RunnerTestCase):
    def test_exit_code_and_output(self) -> None:
        out = self.run_py(cs.exit_with(3, "bye"))
        self.assertIsInstance(out, CommandOutput)
        self.assertEqual(out.exit_code, 3)
        self.assertFalse(out.timed_out)
        self.assertEqual(out.output, "bye\n")
        self.assertGreaterEqual(out.duration_s, 0.0)
        ok = self.run_py(cs.print_lines("hello", "world"))
        self.assertEqual(ok.exit_code, 0)
        self.assertEqual(ok.output, "hello\nworld\n")
        self.assertEqual(ok.truncated_for_model, ok.output)

    def test_command_text_kept_as_given(self) -> None:
        command = cs.python_command(cs.print_lines("x"))
        out = self.runner().run(command)
        self.assertEqual(out.command, command)

    def test_merged_output_order(self) -> None:
        out = self.run_py(cs.MERGED_ORDER)
        self.assertEqual(out.output, "one\ntwo\nthree\nfour\n")

    def test_timeout_kills_tree_and_reports(self) -> None:
        start = time.monotonic()
        out = self.run_py(cs.spawn_grandchild_and_sleep(60), timeout_s=TREE_TIMEOUT)
        elapsed = time.monotonic() - start
        match = re.search(r"pids (\d+) (\d+)", out.output)
        self.assertIsNotNone(match, out.output)
        assert match is not None
        child, grandchild = int(match.group(1)), int(match.group(2))
        self.addCleanup(cs.force_kill, grandchild)
        self.addCleanup(cs.force_kill, child)
        self.assertTrue(out.timed_out)
        self.assertIsNone(out.exit_code)
        self.assertLess(elapsed, 30)
        self.assertTrue(cs.wait_until_dead(child), "child still alive")
        self.assertTrue(cs.wait_until_dead(grandchild), "grandchild still alive")

    def test_leftover_process_holding_the_pipe_is_ended(self) -> None:
        # The command exits at once, the process it started keeps
        # the output pipe open. On Windows the command's own process is gone
        # by then, so ending its tree needs the job object.
        source = (
            "import subprocess, sys\n"
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "print('grandchild', g.pid, flush=True)\n"
        )
        start = time.monotonic()
        out = self.run_py(source, timeout_s=TREE_TIMEOUT)
        elapsed = time.monotonic() - start
        match = re.search(r"grandchild (\d+)", out.output)
        self.assertIsNotNone(match, out.output)
        assert match is not None
        grandchild = int(match.group(1))
        self.addCleanup(cs.force_kill, grandchild)
        self.assertEqual(out.exit_code, 0)
        self.assertLess(elapsed, 30)
        self.assertTrue(cs.wait_until_dead(grandchild), "the leftover process is still alive")

    def test_run_timeout_argument_overrides_default(self) -> None:
        runner = self.runner(timeout_s=NORMAL_TIMEOUT)
        out = runner.run(
            cs.python_command("import time\ntime.sleep(60)\n"), timeout_s=SHORT_TIMEOUT
        )
        self.assertTrue(out.timed_out)
        self.assertLess(out.duration_s, 30)

    @unittest.skipIf(sys.platform == "win32", "SIGTERM handling is POSIX only")
    def test_timeout_sigkill_after_grace_when_sigterm_ignored(self) -> None:
        with mock.patch.object(runner_module, "KILL_GRACE_S", 0.5):
            out = self.run_py(cs.ignore_sigterm_and_sleep(60), timeout_s=SHORT_TIMEOUT)
        match = re.search(r"pid (\d+)", out.output)
        self.assertIsNotNone(match, out.output)
        assert match is not None
        pid = int(match.group(1))
        self.addCleanup(cs.force_kill, pid)
        self.assertTrue(out.timed_out)
        self.assertTrue(cs.wait_until_dead(pid), "process ignoring SIGTERM still alive")

    def test_timeout_keeps_output_collected_so_far(self) -> None:
        source = "print('before', flush=True)\nimport time\ntime.sleep(60)\n"
        out = self.run_py(source, timeout_s=SHORT_TIMEOUT)
        self.assertTrue(out.timed_out)
        self.assertIn("before\n", out.output)

    def test_stdin_is_closed(self) -> None:
        out = self.run_py(cs.READ_STDIN, timeout_s=30.0)
        self.assertFalse(out.timed_out)
        self.assertEqual(out.output, "stdin 0\n")

    def test_ansi_stripped(self) -> None:
        out = self.run_py(cs.EMIT_ANSI)
        self.assertEqual(out.output, "red plainbold\nafter-osc\nlink\nkeypaddone\n")

    def test_crlf_normalised(self) -> None:
        out = self.run_py(cs.CRLF_OUTPUT)
        self.assertEqual(out.output, "first\nsecond\n")

    def test_invalid_utf8_replaced(self) -> None:
        out = self.run_py(cs.INVALID_UTF8)
        if sys.platform != "win32":
            self.assertEqual(out.output, "ok �� end\n")
        else:
            self.assertTrue(out.output.startswith("ok "))
            self.assertTrue(out.output.endswith(" end\n"))

    def test_cwd_is_root(self) -> None:
        out = self.run_py(cs.PRINT_CWD)
        self.assertTrue(os.path.samefile(out.output.strip(), self.root), out.output)

    def test_shell_auto_runs_builtin(self) -> None:
        out = self.runner().run("echo hi")
        self.assertEqual(out.exit_code, 0)
        self.assertEqual(out.output.strip(), "hi")

    def test_shell_none_is_auto(self) -> None:
        out = self.runner(shell=None).run("echo hi")
        self.assertEqual(out.output.strip(), "hi")

    def test_shell_auto_preserves_embedded_quotes(self) -> None:
        command = f"{cs.quote_executable(sys.executable)} -c \"print('q')\""
        out = self.runner().run(command)
        self.assertEqual(out.exit_code, 0, out.output)
        self.assertEqual(out.output, "q\n")

    def test_custom_shell_prefix(self) -> None:
        shell = shlex.quote(sys.executable) + " -c"
        out = self.runner(shell=shell).run("print('custom ' + \"prefix\")")
        self.assertEqual(out.exit_code, 0, out.output)
        self.assertEqual(out.output, "custom prefix\n")

    def test_shell_argv_auto_and_custom(self) -> None:
        argv = runner_module.shell_argv("auto", 'echo "a b"')
        if sys.platform == "win32":
            comspec = os.environ.get("COMSPEC", "cmd.exe")
            self.assertEqual(argv, f'{comspec} /d /s /c "echo "a b""')
        else:
            self.assertEqual(argv, ["/bin/sh", "-c", 'echo "a b"'])
        self.assertEqual(
            runner_module.shell_argv("pwsh -NoProfile -Command", "Get-Date"),
            ["pwsh", "-NoProfile", "-Command", "Get-Date"],
        )
        self.assertEqual(runner_module.shell_argv("bash -lc", "a; b"), ["bash", "-lc", "a; b"])

    def test_unstartable_shell_raises_ulak_error(self) -> None:
        from ulak.core.types import UlakError

        missing = str(self.base / "no-such-shell")
        with self.assertRaises(UlakError):
            self.runner(shell=shlex.quote(missing)).run("x")

    def _start_failure(self, error: OSError, shell: str | None = "auto") -> Exception:
        runner = self.runner(shell=shell)
        with (
            mock.patch.object(runner_module.subprocess, "Popen", side_effect=error),
            self.assertRaises(runner_module.CommandStartError) as ctx,
        ):
            runner.run("make test")
        return ctx.exception

    def test_start_failure_keeps_winerror(self) -> None:
        # A program that application control
        # blocks is named as such, with the Windows error code kept on the
        # error.
        from ulak.core.types import UlakError

        error = self._start_failure(_blocked_error(1260), shell="pwsh -NoProfile -Command")
        self.assertIsInstance(error, UlakError)
        assert isinstance(error, runner_module.CommandStartError)
        self.assertEqual(error.winerror, 1260)
        self.assertEqual(error.filename, "pwsh")
        self.assertIn("cannot start 'pwsh'", str(error))
        self.assertIn("Windows error 1260: application control blocks this program", str(error))
        self.assertIn("your IT department can allow it", str(error))

    def test_start_failure_of_the_default_shell_names_its_program(self) -> None:
        error = self._start_failure(_blocked_error(4551))
        assert isinstance(error, runner_module.CommandStartError)
        self.assertEqual(error.winerror, 4551)
        expected = runner_module._comspec(os.environ) if sys.platform == "win32" else "/bin/sh"
        self.assertEqual(error.filename, expected)
        self.assertIn("Windows error 4551", str(error))

    def test_start_failure_without_app_control_has_no_hint(self) -> None:
        for oserror in (FileNotFoundError(2, "No such file or directory"), _blocked_error(2)):
            with self.subTest(error=oserror):
                error = self._start_failure(oserror)
                assert isinstance(error, runner_module.CommandStartError)
                self.assertNotIn("application control", str(error))
                self.assertNotIn("Windows error", str(error))
        error = self._start_failure(FileNotFoundError(2, "No such file or directory"))
        assert isinstance(error, runner_module.CommandStartError)
        self.assertIsNone(error.winerror)

    def test_nul_in_command_raises_ulak_error(self) -> None:
        from ulak.core.types import UlakError

        with self.assertRaises(UlakError):
            self.runner().run("echo a\x00b")

    @unittest.skipUnless(sys.platform == "win32", "console code pages exist only on Windows")
    def test_console_codepage_fallback_windows(self) -> None:
        cp = procs.console_codepage()
        self.assertIsInstance(cp, int)
        assert cp is not None
        self.assertGreater(cp, 0)
        with mock.patch.object(procs, "console_codepage", return_value=1254):
            out = self.run_py(cs.CP1254_OUTPUT)
        self.assertEqual(out.output, cs.CP1254_TEXT)


class DecodeTests(unittest.TestCase):
    def test_decode_utf8(self) -> None:
        text = "şiş ığır\n"
        self.assertEqual(runner_module.decode_output(text.encode("utf-8"), None), text)

    def test_decode_fallback_codepage_when_replacement_in_head(self) -> None:
        text = "şiş ığır\n"
        data = text.encode("cp1254")
        self.assertEqual(runner_module.decode_output(data, lambda: 1254), text)

    def test_decode_fallback_not_called_for_clean_utf8(self) -> None:
        def fail() -> int | None:
            raise AssertionError("code page looked up for valid UTF-8")

        self.assertEqual(runner_module.decode_output(b"plain\n", fail), "plain\n")

    def test_decode_fallback_ignored_when_unknown_or_utf8(self) -> None:
        data = b"ok \xff end"
        self.assertEqual(runner_module.decode_output(data, lambda: None), "ok � end")
        self.assertEqual(runner_module.decode_output(data, lambda: 65001), "ok � end")
        self.assertEqual(runner_module.decode_output(data, lambda: 99999), "ok � end")

    def test_decode_fallback_only_checks_first_4_kib(self) -> None:
        data = b"a" * 5000 + b"\xff"
        self.assertEqual(runner_module.decode_output(data, lambda: 1254), "a" * 5000 + "�")

    @unittest.skipIf(sys.platform == "win32", "checks the non-Windows answer")
    def test_console_codepage_none_off_windows(self) -> None:
        self.assertIsNone(procs.console_codepage())


class EnvironmentTests(RunnerTestCase):
    def child_env(self, **kwargs: object) -> dict[str, str]:
        out = self.run_py(cs.PRINT_ENV, **kwargs)
        self.assertEqual(out.exit_code, 0, out.output)
        env = json.loads(out.output)
        assert isinstance(env, dict)
        return env

    def test_env_overrides_present(self) -> None:
        env = self.child_env(env_overrides={"ULAK_TEST_EXTRA": "x1", "PAGER": "less"})
        for name, value in runner_module.ENV_OVERRIDES.items():
            if name != "PAGER":
                self.assertEqual(env.get(name), value, name)
        self.assertEqual(env["NO_COLOR"], "1")
        self.assertEqual(env["PYTHONUTF8"], "1")
        self.assertEqual(env["ULAK"], "1")
        self.assertEqual(env["TERM"], "dumb")
        self.assertEqual(env["GIT_PAGER"], "cat")
        self.assertEqual(env["ULAK_TEST_EXTRA"], "x1")
        self.assertEqual(env["PAGER"], "less")

    def test_ci_not_added(self) -> None:
        self.assertNotIn("CI", runner_module.ENV_OVERRIDES)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CI", None)
            env = self.child_env()
        self.assertNotIn("CI", env)

    def test_env_secret_like_variables_dropped(self) -> None:
        names = {
            "MY_API_KEY": "v1",
            "ULAK_TEST_SECRET_THING": "v2",
            "SOME_TOKEN": "v3",
            "DB_PASSWORD": "v4",
            "OLD_PASSWD": "v5",
            "CLOUD_CREDENTIALS_FILE": "v6",
            "lower_api_key": "v7",
            "ULAK_TEST_PLAIN": "kept",
        }
        with mock.patch.dict(os.environ, names):
            env = self.child_env()
            self.assertEqual(env.get("ULAK_TEST_PLAIN"), "kept")
            for name in names:
                if name != "ULAK_TEST_PLAIN":
                    self.assertNotIn(name, {k.upper() for k in env} | set(env), name)
            env = self.child_env(env_passthrough=["MY_API_KEY"])
            self.assertEqual(env.get("MY_API_KEY"), "v1")
            self.assertNotIn("SOME_TOKEN", env)

    def test_child_environment_function(self) -> None:
        base = {"PATH": "/bin", "GH_TOKEN": "t", "KEEP_TOKEN": "k", "X": "1"}
        env = runner_module.child_environment(
            base,
            overrides={"X": "2"},
            passthrough=("KEEP_TOKEN",),
        )
        self.assertEqual(env["PATH"], "/bin")
        self.assertEqual(env["KEEP_TOKEN"], "k")
        self.assertEqual(env["X"], "2")
        self.assertNotIn("GH_TOKEN", env)
        self.assertEqual(env["NO_COLOR"], "1")


class OutputFileTests(RunnerTestCase):
    def test_full_output_written_to_file_redacted(self) -> None:
        out = self.run_py(cs.PRINT_FAKE_AWS_KEY)
        self.assertNotIn(cs.FAKE_AWS_KEY, out.output)
        self.assertIn("__REDACTED_aws_access_key_1__", out.output)
        self.assertNotIn(cs.FAKE_AWS_KEY, out.truncated_for_model)
        self.assertEqual(out.full_output_ref, "turns/t7/run-1.txt")
        path = self.output_dir / "run-1.txt"
        data = path.read_bytes().decode("utf-8")
        self.assertNotIn(cs.FAKE_AWS_KEY, data)
        self.assertIn("__REDACTED_aws_access_key_1__", data)
        self.assertEqual(data, out.output)

    def test_output_redacted_despite_wildcard_allow_paths(self) -> None:
        # `[redact] allow_paths` exempts repository files (fixtures), never
        # command output, even when an entry matches every relative path.
        for allow in ("**", "*", "**/*", "*output*", "<*"):
            with self.subTest(allow_paths=allow):
                redactor = Redactor(
                    enabled=True,
                    mode="placeholder",
                    disabled=(),
                    allow_paths=(allow,),
                    entropy=False,
                    map_path=None,
                )
                out = self.run_py(cs.PRINT_FAKE_AWS_KEY, redactor=redactor)
                self.assertNotIn(cs.FAKE_AWS_KEY, out.output)
                self.assertIn("__REDACTED_aws_access_key_1__", out.output)

    def test_run_files_numbered(self) -> None:
        runner = self.runner()
        first = runner.run(cs.python_command(cs.print_lines("a")))
        second = runner.run(cs.python_command(cs.print_lines("b")))
        self.assertEqual(first.full_output_ref, "turns/t7/run-1.txt")
        self.assertEqual(second.full_output_ref, "turns/t7/run-2.txt")
        # A new runner on the same directory continues the numbering.
        third = self.runner().run(cs.python_command(cs.print_lines("c")))
        self.assertEqual(third.full_output_ref, "turns/t7/run-3.txt")
        with open(self.output_dir / "run-2.txt", encoding="utf-8", newline="") as handle:
            self.assertEqual(handle.read(), "b\n")

    def test_long_output_truncated_for_model_with_marker(self) -> None:
        runner = CommandRunner(
            root=self.root,
            shell="auto",
            timeout_s=NORMAL_TIMEOUT,
            env_overrides={},
            env_passthrough=(),
            output_dir=self.output_dir,
            redactor=make_redactor(),
            output_max_chars=2000,
        )
        out = runner.run(cs.python_command(cs.print_numbered_lines(1000)))
        self.assertEqual(out.output.count("\n"), 1000)
        self.assertLessEqual(len(out.truncated_for_model), 2000)
        self.assertTrue(out.truncated_for_model.startswith("line 0\nline 1\n"))
        self.assertTrue(out.truncated_for_model.endswith("line 999\n"))
        self.assertRegex(
            out.truncated_for_model,
            r"\n\[\.\.\. \d+ lines omitted; full output in session turn t7 run 1 \.\.\.\]\n",
        )

    def test_output_filter_applies_to_model_text_only(self) -> None:
        source = "for i in range(30):\n    print('ERROR here' if i == 15 else 'line', i)\n"
        runner = CommandRunner(
            root=self.root,
            shell="auto",
            timeout_s=NORMAL_TIMEOUT,
            env_overrides={},
            env_passthrough=(),
            output_dir=self.output_dir,
            redactor=make_redactor(),
            output_filter="ERROR",
        )
        out = runner.run(cs.python_command(source))
        self.assertEqual(out.output.count("\n"), 30)
        self.assertEqual(
            out.truncated_for_model,
            "[... 13 lines not matching the filter ...]\n"
            "line 13\nline 14\nERROR here 15\nline 16\nline 17\n"
            "[... 12 lines not matching the filter ...]\n",
        )
        # A per-call filter (a check's `filter`) replaces the runner's.
        out = runner.run(cs.python_command(source), output_filter="line 29")
        self.assertTrue(out.truncated_for_model.endswith("line 27\nline 28\nline 29\n"))
        # An empty per-call filter turns filtering off.
        out = runner.run(cs.python_command(source), output_filter="")
        self.assertEqual(out.truncated_for_model, out.output)


class FilterTests(unittest.TestCase):
    def test_filter_keeps_matching_lines_with_context(self) -> None:
        text = "".join(f"l{i}\n" for i in range(10))
        self.assertEqual(
            runner_module.filter_output(text, "l1$|l8"),
            "l0\nl1\nl2\nl3\n[... 2 lines not matching the filter ...]\nl6\nl7\nl8\nl9\n",
        )

    def test_filter_without_match_keeps_text(self) -> None:
        text = "a\nb\n"
        self.assertEqual(runner_module.filter_output(text, "zzz"), text)
        self.assertEqual(runner_module.filter_output(text, ""), text)

    def test_filter_invalid_pattern_is_config_error(self) -> None:
        from ulak.core.types import ConfigError

        with self.assertRaises(ConfigError):
            runner_module.filter_output("a\n", "(")


class StripAnsiTests(unittest.TestCase):
    def test_sequences_removed(self) -> None:
        esc = "\x1b"
        cases = {
            f"{esc}[31mred{esc}[0m": "red",
            f"{esc}[38;5;196mx{esc}[39m": "x",
            f"{esc}]0;title\x07after": "after",
            f"{esc}]8;;http://example.invalid{esc}\\link{esc}]8;;{esc}\\": "link",
            f"{esc}(Bx": "x",
            f"{esc}=x{esc}>": "x",
            f"a{esc}[?25lb{esc}[?25h": "ab",
            f"{esc}P1$r0m{esc}\\done": "done",
            "\x9b31mx": "x",
            f"trailing{esc}": "trailing",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(strip_ansi(raw), expected)

    def test_plain_text_unchanged(self) -> None:
        text = "plain [31m text\twith tabs\nş\n"
        self.assertEqual(strip_ansi(text), text)

    def test_unterminated_osc_removes_only_introducer(self) -> None:
        self.assertEqual(
            strip_ansi("\x1b]no terminator\nnext line\n"), "no terminator\nnext line\n"
        )


class TruncateTests(unittest.TestCase):
    def test_truncate_short_output_unchanged(self) -> None:
        text = "".join(f"line {i}\n" for i in range(50))
        self.assertEqual(truncate_output(text, len(text)), text)
        self.assertEqual(truncate_output(text, 12000), text)
        self.assertEqual(truncate_output("", 10), "")

    def test_truncate_keeps_head_and_tail_with_marker(self) -> None:
        lines = [f"line {i:04d}\n" for i in range(1000)]
        text = "".join(lines)
        result = truncate_output(text, 1000, head_lines=20, marker_ref="session turn t7 run 1")
        self.assertLessEqual(len(result), 1000)
        self.assertTrue(result.startswith("".join(lines[:20])))
        match = re.search(
            r"\[\.\.\. (\d+) lines omitted; full output in session turn t7 run 1 \.\.\.\]\n",
            result,
        )
        assert match is not None, result
        omitted = int(match.group(1))
        head = result[: match.start()]
        tail = result[match.end() :]
        self.assertEqual(head, "".join(lines[:20]))
        self.assertTrue(tail)
        self.assertTrue(text.endswith(tail))
        self.assertEqual(20 + omitted + tail.count("\n"), 1000)
        # The tail is as long as fits: one more line would exceed the limit.
        kept_tail = tail.count("\n")
        self.assertGreater(len(result) + len(lines[-kept_tail - 1]), 1000)

    def test_marker_without_ref(self) -> None:
        text = "".join(f"line {i}\n" for i in range(500))
        result = truncate_output(text, 400, head_lines=2)
        self.assertIn("\n[... ", result)
        self.assertRegex(result, r"\[\.\.\. \d+ lines omitted \.\.\.\]\n")

    def test_long_head_lines_leave_room_for_tail(self) -> None:
        text = "".join("h" * 300 + "\n" for _ in range(20)) + "summary: 3 failed\n"
        result = truncate_output(text, 1000, head_lines=20)
        self.assertLessEqual(len(result), 1000)
        self.assertTrue(result.endswith("summary: 3 failed\n"))
        self.assertTrue(result.startswith("h" * 300 + "\n"))

    def test_single_long_line_keeps_its_end(self) -> None:
        text = "x" * 5000 + "END"
        result = truncate_output(text, 500, head_lines=20)
        self.assertLessEqual(len(result), 500)
        self.assertTrue(result.endswith("END"))
        self.assertIn("[... 1 line omitted", result)

    def test_text_without_final_newline(self) -> None:
        text = "".join(f"line {i}\n" for i in range(300)) + "last"
        result = truncate_output(text, 300, head_lines=3)
        self.assertTrue(result.startswith("line 0\nline 1\nline 2\n[... "))
        self.assertTrue(result.endswith("\nlast"))
        self.assertLessEqual(len(result), 300)


class KillTreeTests(unittest.TestCase):
    def test_kill_tree_on_missing_process_is_quiet(self) -> None:
        import subprocess

        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        procs.kill_tree(proc.pid)


class WindowsShellTests(unittest.TestCase):
    """How commands start under cmd.exe, tested off Windows as well."""

    def test_child_environment_stops_the_current_directory_search(self) -> None:
        env = runner_module.child_environment(
            {"PATH": "x"}, overrides={}, passthrough=(), windows=True
        )
        self.assertIn("NoDefaultCurrentDirectoryInExePath", env)
        # A [commands] env entry cannot remove it: cmd.exe tests only that it exists.
        env = runner_module.child_environment(
            {},
            overrides={"NoDefaultCurrentDirectoryInExePath": ""},
            passthrough=(),
            windows=True,
        )
        self.assertEqual(env["NoDefaultCurrentDirectoryInExePath"], "1")
        env = runner_module.child_environment(
            {"PATH": "x"}, overrides={}, passthrough=(), windows=False
        )
        self.assertNotIn("NoDefaultCurrentDirectoryInExePath", env)

    def test_cmd_exe_by_absolute_path_without_comspec(self) -> None:
        argv, cwd = runner_module.windows_invocation(
            "git status", "C:\\repo", environ={"SystemRoot": "C:\\Windows"}, start="C:\\repo"
        )
        self.assertEqual(argv, 'C:\\Windows\\System32\\cmd.exe /d /s /c "git status"')
        self.assertEqual(cwd, "C:\\repo")
        argv, _ = runner_module.windows_invocation(
            "x", "C:\\repo", environ={"COMSPEC": "D:\\tools\\cmd.exe"}, start=None
        )
        self.assertTrue(argv.startswith("D:\\tools\\cmd.exe /d /s /c "))

    def test_unc_root_uses_the_mapped_drive_of_the_start_directory(self) -> None:
        real = {
            "H:\\repo": "\\\\fs\\home$\\u\\repo",
            "H:\\repo\\src": "\\\\fs\\home$\\u\\repo\\src",
        }
        argv, cwd = runner_module.windows_invocation(
            "python -m pytest -q",
            "\\\\fs\\home$\\u\\repo",
            environ={"COMSPEC": "C:\\Windows\\System32\\cmd.exe", "SystemRoot": "C:\\Windows"},
            start="H:\\repo\\src",
            realpath=lambda p: real.get(p, p),
        )
        self.assertEqual(cwd, "H:\\repo")
        self.assertTrue(argv.endswith('/c "python -m pytest -q"'), argv)

    def test_unc_root_without_a_drive_uses_pushd(self) -> None:
        argv, cwd = runner_module.windows_invocation(
            "git status",
            "\\\\wsl.localhost\\Ubuntu\\home\\u\\repo",
            environ={"COMSPEC": "C:\\Windows\\System32\\cmd.exe", "SystemRoot": "C:\\Windows"},
            start="\\\\wsl.localhost\\Ubuntu\\home\\u\\repo",
            realpath=lambda p: p,
        )
        self.assertEqual(cwd, "C:\\Windows")
        # Popd removes the drive letter pushd mapped, and the
        # command's exit code is kept across it.
        self.assertEqual(
            argv,
            "C:\\Windows\\System32\\cmd.exe /d /s /c "
            '"pushd "\\\\wsl.localhost\\Ubuntu\\home\\u\\repo" || exit 1 & git status & '
            "call set ULAK_EXIT=%^errorlevel% & popd & "
            'call "C:\\Windows\\System32\\cmd.exe" /d /c exit %^ULAK_EXIT%"',
        )

    @unittest.skipUnless(sys.platform == "win32", "cmd.exe and UNC paths are Windows only")
    def test_unc_root_runs_there_keeps_the_exit_code_and_frees_the_drive(self) -> None:
        with TemporaryDirectory() as tmp:
            real = os.path.realpath(tmp)
            drive, rest = os.path.splitdrive(real)
            if len(drive) != 2:
                self.skipTest("the temporary directory has no drive letter")
            unc = f"\\\\localhost\\{drive[0]}${rest}"
            if not os.path.isdir(unc):
                self.skipTest(f"{unc} cannot be reached (no administrative share)")
            script = os.path.join(real, "where.py")
            with open(script, "w", encoding="utf-8") as handle:
                handle.write("import os, sys\nprint(os.getcwd())\nsys.exit(3)\n")
            command = f'"{sys.executable}" "{script}"'
            argv, cwd = runner_module.windows_invocation(
                command, unc, environ=os.environ, start=None, realpath=lambda p: p
            )
            completed = subprocess.run(
                argv, cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=False
            )
            self.assertEqual(completed.returncode, 3, completed.stderr)
            where = completed.stdout.strip().splitlines()[-1]
            mapped, below = os.path.splitdrive(where)
            # pushd maps a letter to \\localhost\C$ and changes to the same path below it.
            self.assertEqual(os.path.normcase(below), os.path.normcase(rest))
            self.assertFalse(os.path.exists(mapped + "\\"), f"{mapped} is still mapped")


if __name__ == "__main__":
    unittest.main()
