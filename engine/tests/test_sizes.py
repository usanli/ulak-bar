"""Message sizes: the size checks, and saving a size."""

from __future__ import annotations

import tomllib
import unittest
from pathlib import Path

from tests.support.machine import default_config
from tests.support.tempdir import TemporaryDirectory
from ulak.app import sizes as limits
from ulak.core import config as config_module
from ulak.core.types import UlakError


class NumberTest(unittest.TestCase):
    def test_numbers(self) -> None:
        self.assertEqual(limits.resolve_value("20000"), 20000)
        self.assertEqual(limits.resolve_value("20,000"), 20000)
        for bad in ("", "lots", "999", "-5", "2000000"):
            with self.subTest(bad=bad), self.assertRaises(UlakError):
                limits.resolve_value(bad)

    def test_checks_are_longer_than_the_defaults(self) -> None:
        # A chat that takes more than the defaults shows it in a check.
        reply = "\n".join(limits.reply_line(n) for n in range(1, limits.REPLY_CHECK_LINES + 1))
        for size in (len(limits.build_check("request")), len(reply)):
            self.assertGreater(size, 2 * 57600)

    def test_reading_a_check(self) -> None:
        last = limits.request_lines(limits.build_check("request"))
        answer = f"ULAK-LAST L{last:05d} {limits.check_word(last)}"
        whole = len(limits.build_check("request"))
        self.assertEqual(limits.read_check("request", answer), whole)
        reply = "\n".join(limits.reply_line(n) for n in range(1, 11)) + "\n"
        self.assertEqual(limits.read_check("reply", reply), len(reply))
        for what in ("request", "reply"):
            for text in (limits.build_check(what), "Sorry, no."):
                with self.subTest(what=what, text=text[:9]), self.assertRaises(UlakError):
                    limits.read_check(what, text)
        with self.assertRaises(UlakError):
            limits.build_check("output")

    def test_suggestion_is_ninety_percent_rounded_down(self) -> None:
        self.assertEqual(limits.suggestion(32000), 28800)
        self.assertEqual(limits.suggestion(31999), 28700)
        self.assertEqual(limits.suggestion(500), 1000)


class RequestCheckTest(unittest.TestCase):
    def test_size_and_lines(self) -> None:
        text = limits.build_request_check(20000)
        self.assertLessEqual(abs(len(text) - 20000), 200)
        self.assertIn("ULAK-LAST", text)
        self.assertIn("L00001 ", text)

    def test_the_reply_names_the_last_line_seen(self) -> None:
        text = limits.build_request_check(20000)
        total = limits.request_lines(text)
        self.assertGreater(total, 100)
        line = f"L{50:05d} {limits.check_word(50)}"
        found = limits.read_request_check(text, f"Sure.\n\nULAK-LAST {line}\n")
        assert found is not None
        self.assertEqual(found.line, 50)
        self.assertFalse(found.complete)
        end = text.index(line) + len(text[text.index(line) :].split("\n", 1)[0]) + 1
        self.assertEqual(found.received, end)

    def test_the_last_line_means_the_whole_check_arrived(self) -> None:
        text = limits.build_request_check(12000)
        total = limits.request_lines(text)
        reply = f"ULAK-LAST L{total:05d} {limits.check_word(total)}"
        found = limits.read_request_check(text, reply)
        assert found is not None
        self.assertTrue(found.complete)
        self.assertEqual(found.received, len(text))

    def test_a_wrong_word_or_no_marker_is_not_a_measurement(self) -> None:
        text = limits.build_request_check(12000)
        wrong = "pearl" if limits.check_word(7) != "pearl" else "cedar"
        self.assertIsNone(limits.read_request_check(text, f"ULAK-LAST L00007 {wrong}"))
        self.assertIsNone(limits.read_request_check(text, "I cannot see any lines."))
        self.assertIsNone(limits.read_request_check(text, "ULAK-LAST L99999 apple"))


class ReplyCheckTest(unittest.TestCase):
    def test_counts_the_lines_in_order(self) -> None:
        text = limits.build_reply_check(100)
        self.assertIn(limits.reply_line(1), text)
        self.assertIn(limits.reply_line(100), text)
        reply = "\n".join(limits.reply_line(n) for n in range(1, 41)) + "\n"
        found = limits.read_reply_check(reply, 100)
        self.assertEqual(found.lines, 40)
        self.assertEqual(found.chars, sum(len(limits.reply_line(n)) + 1 for n in range(1, 41)))
        self.assertFalse(found.complete)

    def test_end_marker_after_the_last_line_is_complete(self) -> None:
        reply = (
            "````\n" + "\n".join(limits.reply_line(n) for n in range(1, 11)) + "\nULAK-END\n````"
        )
        found = limits.read_reply_check(reply, 10)
        self.assertEqual(found.lines, 10)
        self.assertTrue(found.complete)

    def test_a_damaged_line_ends_the_count(self) -> None:
        lines = [limits.reply_line(n) for n in range(1, 21)]
        lines[5] = lines[5][:-4]
        found = limits.read_reply_check("\n".join(lines), 20)
        self.assertEqual(found.lines, 5)

    def test_flattened_records_are_measured_without_invented_newlines(self) -> None:
        records = " \t".join(limits.reply_line(n) for n in range(1, 11))
        reply = records + " ULAK-END"
        found = limits.read_reply_check(reply, 10)
        self.assertEqual(found, limits.ReplyMeasure(10, len(records) + 1, True))

    def test_flattened_records_stop_at_damage_without_resuming(self) -> None:
        first = limits.reply_line(1) + " "
        for damaged in (
            limits.reply_line(3),
            limits.reply_line(1),
            limits.reply_line(2)[:-4],
            limits.reply_line(2) + "extra",
            "not a record",
        ):
            with self.subTest(damaged=damaged):
                reply = first + damaged + " " + limits.reply_line(2) + " ULAK-END"
                self.assertEqual(
                    limits.read_reply_check(reply, 2),
                    limits.ReplyMeasure(1, len(first), False),
                )

    def test_received_characters_do_not_add_a_final_newline(self) -> None:
        for separator in (" ", "\n", "\t  "):
            with self.subTest(separator=separator):
                reply = limits.reply_line(1) + separator + limits.reply_line(2)
                self.assertEqual(
                    limits.read_reply_check(reply, 2),
                    limits.ReplyMeasure(2, len(reply), False),
                )

    def test_crlf_from_the_clipboard_counts_as_one_character(self) -> None:
        lf = "\n".join(limits.reply_line(n) for n in range(1, 6)) + "\nULAK-END\n"
        self.assertEqual(
            limits.read_reply_check(lf.replace("\n", "\r\n"), 5),
            limits.read_reply_check(lf, 5),
        )

    def test_reported_flattened_reply_is_complete(self) -> None:
        # The form a chat produced when copied: every line end became a space.
        records = " ".join(limits.reply_line(n) for n in range(1, 1801))
        found = limits.read_reply_check(records + " ULAK-END", 1800)
        self.assertEqual(found, limits.ReplyMeasure(1800, len(records) + 1, True))
        lines = "\n".join(limits.reply_line(n) for n in range(1, 1801)) + "\nULAK-END\n"
        self.assertEqual(limits.read_reply_check(lines, 1800), found)

    def test_flattened_reply_inside_fences_and_after_a_preamble(self) -> None:
        records = " ".join(limits.reply_line(n) for n in range(1, 4))
        for reply in (
            "``` " + records + " ULAK-END ```",
            "```text\n" + records + " ULAK-END\n```",
            "Here they are: " + records + " ULAK-END",
        ):
            with self.subTest(reply=reply):
                self.assertEqual(
                    limits.read_reply_check(reply, 3),
                    limits.ReplyMeasure(3, len(records) + 1, True),
                )

    def test_a_record_with_changed_spacing_ends_the_count(self) -> None:
        second = limits.reply_line(2).replace(" relay ", "  relay ")
        reply = limits.reply_line(1) + " " + second + " " + limits.reply_line(3) + " ULAK-END"
        self.assertEqual(
            limits.read_reply_check(reply, 3),
            limits.ReplyMeasure(1, len(limits.reply_line(1)) + 1, False),
        )

    def test_too_few_or_too_many_records_are_not_complete(self) -> None:
        records = " ".join(limits.reply_line(n) for n in range(1, 4))
        self.assertFalse(limits.read_reply_check(records + " ULAK-END", 4).complete)
        self.assertFalse(limits.read_reply_check(records + " ULAK-END", 2).complete)
        self.assertFalse(limits.read_reply_check(records, 3).complete)

    def test_end_marker_must_not_have_trailing_words(self) -> None:
        reply = limits.reply_line(1) + " ULAK-END extra"
        self.assertFalse(limits.read_reply_check(reply, 1).complete)

    def test_no_lines_is_zero(self) -> None:
        found = limits.read_reply_check("Sorry, I cannot do that.", 20)
        self.assertEqual((found.lines, found.chars, found.complete), (0, 0, False))


class WriteSettingTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.global_dir = self.base / "config"
        self.root = self.base / "repo"
        self.root.mkdir()

    def test_new_global_file(self) -> None:
        path = limits.write_setting(
            default_config(),
            self.global_dir,
            self.root,
            "backends.clipboard.max_message_chars",
            20000,
        )
        self.assertEqual(path, self.global_dir / config_module.GLOBAL_FILE)
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["backends"]["clipboard"]["max_message_chars"], 20000)

    def test_existing_key_is_replaced_and_the_rest_kept(self) -> None:
        self.global_dir.mkdir()
        path = self.global_dir / config_module.GLOBAL_FILE
        path.write_text(
            '# mine\n[core]\nbackend = "clipboard"\n\n[backends.clipboard]\n'
            "max_message_chars = 8000   # old\npoll_ms = 900\n\n[auto]\nmax_turns = 9\n",
            encoding="utf-8",
        )
        limits.write_setting(
            default_config(),
            self.global_dir,
            self.root,
            "backends.clipboard.max_message_chars",
            28800,
        )
        text = path.read_text(encoding="utf-8")
        self.assertIn("# mine\n", text)
        data = tomllib.loads(text)
        self.assertEqual(
            data["backends"]["clipboard"], {"max_message_chars": 28800, "poll_ms": 900}
        )
        self.assertEqual(data["auto"]["max_turns"], 9)

    def test_missing_key_goes_into_the_existing_table(self) -> None:
        self.global_dir.mkdir()
        path = self.global_dir / config_module.GLOBAL_FILE
        path.write_text(
            "[backends.clipboard]\npoll_ms = 900\n\n[auto]\nmax_turns = 9\n", encoding="utf-8"
        )
        limits.write_setting(
            default_config(),
            self.global_dir,
            self.root,
            "backends.clipboard.max_reply_chars",
            16000,
        )
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["backends"]["clipboard"], {"poll_ms": 900, "max_reply_chars": 16000})
        self.assertEqual(data["auto"], {"max_turns": 9})

    def test_nothing_is_written_into_the_project_folder(self) -> None:
        project = self.root / config_module.PROJECT_FILE
        project.write_text("[backends.clipboard]\nmax_message_chars = 8000\n", encoding="utf-8")
        loaded = config_module.load_config(
            self.root, global_dir=self.global_dir, env={}, cli={}, confirm=None
        )
        path = limits.write_setting(
            loaded, self.global_dir, self.root, "backends.clipboard.max_message_chars", 30000
        )
        self.assertEqual(path, self.global_dir / config_module.GLOBAL_FILE)
        self.assertIn("8000", project.read_text(encoding="utf-8"))
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["backends"]["clipboard"]["max_message_chars"], 30000)
        _, warning = limits.save(loaded, self.global_dir, self.root, "request", 31000)
        self.assertIn("ulak.toml still wins", warning or "")

    def test_without_a_global_directory_it_is_refused(self) -> None:
        with self.assertRaises(UlakError):
            limits.write_setting(
                default_config(), None, self.root, "backends.clipboard.max_message_chars", 30000
            )

    def test_save_changes_the_configuration_in_memory_too(self) -> None:
        config = default_config()
        for what, value in (("request", 12000), ("reply", 13000), ("output", 5000), ("file", 7000)):
            config, warning = limits.save(config, self.global_dir, self.root, what, value)
            self.assertIsNone(warning)
        found = limits.current(config)
        self.assertEqual((found["request"]["value"], found["reply"]["value"]), (12000, 13000))
        self.assertEqual(limits.other(config), {"output": 5000, "file": 7000})
        loaded = config_module.load_config(
            None, global_dir=self.global_dir, env={}, cli={}, confirm=None
        )
        self.assertEqual(limits.current(loaded), found)
        self.assertEqual(limits.other(loaded), limits.other(config))
        with self.assertRaises(UlakError):
            limits.save(config, self.global_dir, self.root, "turns", 5000)

    def test_a_value_from_the_environment_wins(self) -> None:
        env = {"ULAK_COMMANDS_OUTPUT_MAX_CHARS": "9000"}
        config = config_module.load_config(None, global_dir=None, env=env, cli={}, confirm=None)
        after, warning = limits.save(config, self.global_dir, self.root, "output", 5000)
        self.assertEqual(after.commands.output_max_chars, 9000)
        self.assertIn("ULAK_COMMANDS_OUTPUT_MAX_CHARS", warning or "")


if __name__ == "__main__":
    unittest.main()
