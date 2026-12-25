#!/usr/bin/env python3
"""Regression tests for the cheat sheet CLI (cheatsheet.py). Standard library only."""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from typing import Any, Optional
from unittest.mock import patch

import cheatsheet
from cheatsheet import CheatSheetManager, DisplayFormatter, main, parse_args


class CheatSheetTestCase(unittest.TestCase):
    """Shared fixtures: isolated temp storage file and a fixed terminal width."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.storage_path = os.path.join(self.tmp, "cs.json")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        # Every test gets a throwaway HOME and no XDG_DATA_HOME, so nothing touches the real ones.
        env = patch.dict(os.environ, {"COLUMNS": "120", "HOME": self.home})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("XDG_DATA_HOME", None)

    @staticmethod
    def make_sheet(**overrides: Any) -> dict[str, Any]:
        sheet: dict[str, Any] = {
            "name": "git_basics",
            "content": "git status\ngit log",
            "categories": ["git"],
            "description": "Git stuff",
            "created_at": "2024-01-01T00:00:00",
            "updated_at": "2024-01-01T00:00:00",
        }
        sheet.update(overrides)
        return sheet

    def seed(self, *sheets: dict[str, Any], **extra: Any) -> None:
        data: dict[str, Any] = {"cheatsheets": list(sheets)}
        data.update(extra)
        with open(self.storage_path, "w") as f:
            json.dump(data, f)

    def load_disk(self) -> Any:
        with open(self.storage_path) as f:
            return json.load(f)

    def write_file(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "w") as f:
            f.write(text)
        return path

    def run_main(self, *args: str, stdin: Optional[str] = None) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.ExitStack() as stack:
            if stdin is not None:
                stack.enter_context(patch("sys.stdin", io.StringIO(stdin)))
            code = main(list(args), storage_path=self.storage_path)
        return code, out.getvalue()

    def manager(self) -> CheatSheetManager:
        return CheatSheetManager(self.storage_path)


class TestLoadSave(CheatSheetTestCase):
    def test_missing_file_creates_default(self) -> None:
        self.assertFalse(os.path.exists(self.storage_path))
        m = self.manager()
        self.assertTrue(os.path.exists(self.storage_path))
        self.assertEqual(self.load_disk(), {"cheatsheets": []})
        self.assertEqual(m.cheatsheets, {"cheatsheets": []})

    def test_missing_parent_dirs_created(self) -> None:
        path = os.path.join(self.tmp, "a", "b", "cs.json")
        CheatSheetManager(path)
        with open(path) as f:
            self.assertEqual(json.load(f), {"cheatsheets": []})

    def test_loads_existing_data(self) -> None:
        self.seed(self.make_sheet())
        m = self.manager()
        self.assertEqual(m.cheatsheets["cheatsheets"][0]["name"], "git_basics")

    def test_invalid_json_falls_back_and_prints_error(self) -> None:
        self.write_file("cs.json", "{not json")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            m = self.manager()
        self.assertIn("Invalid JSON", out.getvalue())
        self.assertEqual(m.cheatsheets, {"cheatsheets": []})

    def test_wrong_schema_falls_back(self) -> None:
        for bad in ("[]", "{}", '{"cheatsheets": "nope"}', "42"):
            with self.subTest(bad=bad):
                self.write_file("cs.json", bad)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    m = self.manager()
                self.assertIn("Unexpected structure", out.getvalue())
                self.assertEqual(m.cheatsheets, {"cheatsheets": []})
                self.assertTrue(m.add_cheatsheet("ok", "x"))

    def test_load_error_on_directory_path(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            m = CheatSheetManager(self.tmp)
        self.assertIn("Error loading cheatsheets", out.getvalue())
        self.assertEqual(m.cheatsheets, {"cheatsheets": []})

    def test_save_failure_returns_false(self) -> None:
        m = self.manager()
        m.storage_path = os.path.join(self.tmp, "nope", "x.json")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(m._save_cheatsheets())
        self.assertIn("Error saving", out.getvalue())

    def test_round_trip_preserves_future_hierarchical_keys(self) -> None:
        # Forward-compat with the Next_lvl design: keyword_path / keyword_taxonomy must survive.
        taxonomy = {"Computers": {"Programming": {"Python": {}}}}
        self.seed(
            self.make_sheet(keyword_path=["Computers", "Programming", "Python"]),
            keyword_taxonomy=taxonomy,
        )
        m = self.manager()
        self.assertTrue(m.add_cheatsheet("second", "x"))
        disk = self.load_disk()
        self.assertEqual(disk["keyword_taxonomy"], taxonomy)
        self.assertEqual(disk["cheatsheets"][0]["keyword_path"], ["Computers", "Programming", "Python"])
        self.assertNotIn("keyword_path", disk["cheatsheets"][1])


class TestXdgStorage(CheatSheetTestCase):
    def xdg_file(self) -> str:
        return os.path.join(self.home, ".local", "share", "cheatsheets", "cheatsheets.json")

    def legacy_file(self) -> str:
        return os.path.join(self.home, ".cheatsheets.json")

    def write_json(self, path: str, *sheets: dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump({"cheatsheets": list(sheets)}, f)

    def new_manager(self) -> tuple[CheatSheetManager, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            m = CheatSheetManager()
        return m, out.getvalue(), err.getvalue()

    def test_default_is_local_share_when_xdg_unset(self) -> None:
        self.assertEqual(cheatsheet.default_storage_path(), self.xdg_file())

    def test_xdg_data_home_honored(self) -> None:
        custom = os.path.join(self.tmp, "data")
        with patch.dict(os.environ, {"XDG_DATA_HOME": custom}):
            self.assertEqual(
                cheatsheet.default_storage_path(), os.path.join(custom, "cheatsheets", "cheatsheets.json")
            )

    def test_empty_or_relative_xdg_data_home_ignored(self) -> None:
        for value in ("", "relative/data", "~/data"):
            with self.subTest(value=value), patch.dict(os.environ, {"XDG_DATA_HOME": value}):
                self.assertEqual(cheatsheet.default_storage_path(), self.xdg_file())

    def test_fresh_install_creates_private_xdg_dir(self) -> None:
        m, out, err = self.new_manager()
        self.assertEqual(m.storage_path, self.xdg_file())
        with open(self.xdg_file()) as f:
            self.assertEqual(json.load(f), {"cheatsheets": []})
        mode = stat.S_IMODE(os.stat(os.path.dirname(self.xdg_file())).st_mode)
        self.assertEqual(mode & 0o077, 0, oct(mode))
        self.assertFalse(os.path.lexists(self.legacy_file()))
        self.assertEqual((out, err), ("", ""))

    def test_legacy_file_moved_once(self) -> None:
        self.write_json(self.legacy_file(), self.make_sheet())
        m, out, err = self.new_manager()
        self.assertEqual(m.storage_path, self.xdg_file())
        self.assertIsNotNone(m.get_cheatsheet("git_basics"))
        self.assertFalse(os.path.lexists(self.legacy_file()))
        self.assertIn("Moved your cheat sheets", err)
        self.assertEqual(out, "")
        _, _, err_again = self.new_manager()
        self.assertEqual(err_again, "")

    def test_existing_xdg_file_wins_and_legacy_untouched(self) -> None:
        self.write_json(self.xdg_file(), self.make_sheet(name="new"))
        self.write_json(self.legacy_file(), self.make_sheet(name="old"))
        m, _, err = self.new_manager()
        self.assertEqual([cs["name"] for cs in m.list_cheatsheets()], ["new"])
        with open(self.legacy_file()) as f:
            self.assertEqual(json.load(f)["cheatsheets"][0]["name"], "old")
        self.assertEqual(err, "")

    def test_legacy_symlink_left_in_place(self) -> None:
        target = os.path.join(self.home, ".dotfiles", "cheatsheets.json")
        self.write_json(target, self.make_sheet())
        os.symlink(os.path.relpath(target, self.home), self.legacy_file())
        m, _, err = self.new_manager()
        self.assertEqual(m.storage_path, self.legacy_file())
        self.assertTrue(os.path.islink(self.legacy_file()))
        self.assertIsNotNone(m.get_cheatsheet("git_basics"))
        self.assertFalse(os.path.lexists(self.xdg_file()))
        self.assertIn("symlink", err)

    def test_move_failure_falls_back_to_legacy(self) -> None:
        self.write_json(self.legacy_file(), self.make_sheet())
        with patch("cheatsheet.shutil.move", side_effect=OSError("disk full")):
            m, _, err = self.new_manager()
        self.assertEqual(m.storage_path, self.legacy_file())
        self.assertIsNotNone(m.get_cheatsheet("git_basics"))
        self.assertIn("could not move", err)

    def test_explicit_path_never_migrates(self) -> None:
        self.write_json(self.legacy_file(), self.make_sheet())
        self.manager()
        self.assertTrue(os.path.exists(self.legacy_file()))
        self.assertFalse(os.path.lexists(self.xdg_file()))

    def test_cli_default_storage_is_xdg(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), patch("sys.stdin", io.StringIO("hi")):
            self.assertEqual(main(["add", "--stdin", "--name", "t"]), 0)
        with open(self.xdg_file()) as f:
            self.assertEqual(json.load(f)["cheatsheets"][0]["content"], "hi")

    def test_migration_notice_does_not_pollute_export(self) -> None:
        self.write_json(self.legacy_file(), self.make_sheet())
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main(["export", "git_basics"]), 0)
        self.assertEqual(out.getvalue(), "git status\ngit log\n")
        self.assertIn("Moved your cheat sheets", err.getvalue())


class TestAddCheatsheet(CheatSheetTestCase):
    def test_add_persists_to_disk(self) -> None:
        m = self.manager()
        self.assertTrue(m.add_cheatsheet("notes", "# Notes", ["a", "b"], "desc"))
        disk = self.load_disk()["cheatsheets"]
        self.assertEqual(len(disk), 1)
        self.assertEqual(
            set(disk[0]), {"name", "content", "categories", "description", "created_at", "updated_at"}
        )
        self.assertEqual(disk[0]["categories"], ["a", "b"])
        self.assertEqual(disk[0]["description"], "desc")

    def test_add_defaults_empty_categories_and_description(self) -> None:
        m = self.manager()
        m.add_cheatsheet("notes", "x")
        sheet = m.get_cheatsheet("notes")
        assert sheet is not None
        self.assertEqual(sheet["categories"], [])
        self.assertEqual(sheet["description"], "")

    def test_duplicate_name_rejected(self) -> None:
        m = self.manager()
        m.add_cheatsheet("notes", "x")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(m.add_cheatsheet("notes", "y"))
        self.assertIn("already exists", out.getvalue())
        self.assertEqual(len(self.load_disk()["cheatsheets"]), 1)

    def test_timestamps_from_datetime_now(self) -> None:
        m = self.manager()
        with patch("cheatsheet.datetime") as dt:
            dt.now.return_value.isoformat.return_value = "2030-01-01T00:00:00"
            m.add_cheatsheet("notes", "x")
        sheet = m.get_cheatsheet("notes")
        assert sheet is not None
        self.assertEqual(sheet["created_at"], "2030-01-01T00:00:00")
        self.assertEqual(sheet["updated_at"], "2030-01-01T00:00:00")

    def test_name_validation(self) -> None:
        m = self.manager()
        self.assertTrue(m.add_cheatsheet("a-b_C9", "x"))
        for bad in ("has space", "dot.name", "a/b", "", "foo\n", "ünïcode"):
            with self.subTest(name=bad):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertFalse(m.add_cheatsheet(bad, "x"))
                self.assertIn("must contain only", out.getvalue())
        self.assertEqual(len(self.load_disk()["cheatsheets"]), 1)


class TestListGetSearchRemove(CheatSheetTestCase):
    def test_list_all(self) -> None:
        self.seed(self.make_sheet(name="a"), self.make_sheet(name="b"))
        self.assertEqual([cs["name"] for cs in self.manager().list_cheatsheets()], ["a", "b"])

    def test_list_category_filter_exact_match(self) -> None:
        self.seed(self.make_sheet(name="a", categories=["git"]), self.make_sheet(name="b", categories=["github"]))
        m = self.manager()
        self.assertEqual([cs["name"] for cs in m.list_cheatsheets("git")], ["a"])
        self.assertEqual(m.list_cheatsheets("GIT"), [])
        self.assertEqual(m.list_cheatsheets("zzz"), [])

    def test_list_empty_returns_empty_list_without_printing(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.manager().list_cheatsheets(), [])
            self.assertEqual(self.manager().list_cheatsheets("x"), [])
        self.assertEqual(out.getvalue(), "")

    def test_get_found_and_missing(self) -> None:
        self.seed(self.make_sheet())
        m = self.manager()
        sheet = m.get_cheatsheet("git_basics")
        assert sheet is not None
        self.assertEqual(sheet["content"], "git status\ngit log")
        self.assertIsNone(m.get_cheatsheet("nope"))

    def test_search_case_insensitive_each_field(self) -> None:
        cases = {
            "name": self.make_sheet(name="git_tools", categories=["x"], description="tools", content="stuff"),
            "categories": self.make_sheet(name="alpha", categories=["GIT"], description="tools", content="stuff"),
            "description": self.make_sheet(name="beta", categories=["x"], description="About Git", content="stuff"),
            "content": self.make_sheet(name="gamma", categories=["x"], description="tools", content="run GIT status"),
        }
        for field, sheet in cases.items():
            with self.subTest(field=field):
                self.seed(sheet)
                results = self.manager().search_cheatsheets("gIt")
                self.assertEqual([cs["name"] for cs in results], [sheet["name"]])

    def test_search_no_duplicates_and_order(self) -> None:
        self.seed(
            self.make_sheet(name="git_a", categories=["git"], description="git", content="git"),
            self.make_sheet(name="other", categories=["x"], description="", content="uses git too"),
        )
        results = self.manager().search_cheatsheets("git")
        self.assertEqual([cs["name"] for cs in results], ["git_a", "other"])

    def test_search_miss_returns_empty(self) -> None:
        self.seed(self.make_sheet())
        self.assertEqual(self.manager().search_cheatsheets("kubernetes"), [])

    def test_remove_persists(self) -> None:
        self.seed(self.make_sheet(name="a"), self.make_sheet(name="b"))
        self.assertTrue(self.manager().remove_cheatsheet("a"))
        self.assertEqual([cs["name"] for cs in self.manager().list_cheatsheets()], ["b"])

    def test_remove_missing(self) -> None:
        self.seed(self.make_sheet())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(self.manager().remove_cheatsheet("nope"))
        self.assertIn("not found", out.getvalue())
        self.assertEqual(len(self.load_disk()["cheatsheets"]), 1)


class TestExport(CheatSheetTestCase):
    def test_export_to_file_writes_content(self) -> None:
        self.seed(self.make_sheet())
        target = os.path.join(self.tmp, "out.md")
        self.assertTrue(self.manager().export_cheatsheet("git_basics", target))
        with open(target) as f:
            self.assertEqual(f.read(), "git status\ngit log")

    def test_export_to_stdout_prints_content(self) -> None:
        self.seed(self.make_sheet())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertTrue(self.manager().export_cheatsheet("git_basics"))
        self.assertEqual(out.getvalue(), "git status\ngit log\n")

    def test_export_missing_sheet(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(self.manager().export_cheatsheet("nope"))
        self.assertIn("not found", out.getvalue())

    def test_export_bad_dir_returns_false(self) -> None:
        self.seed(self.make_sheet())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(self.manager().export_cheatsheet("git_basics", os.path.join(self.tmp, "no", "x.md")))
        self.assertIn("Error exporting", out.getvalue())


class TestDisplayFormatter(CheatSheetTestCase):
    def test_terminal_width_honors_columns(self) -> None:
        self.assertEqual(DisplayFormatter.get_terminal_width(), 120)
        with patch.dict(os.environ, {"COLUMNS": "55"}):
            self.assertEqual(DisplayFormatter.get_terminal_width(), 55)

    def test_terminal_width_fallback_on_error(self) -> None:
        with patch("cheatsheet.shutil.get_terminal_size", side_effect=OSError):
            self.assertEqual(DisplayFormatter.get_terminal_width(), 80)

    def test_list_empty_message(self) -> None:
        self.assertEqual(DisplayFormatter.format_cheatsheet_list([]), "No cheat sheets found.")

    def test_list_header_and_row_alignment(self) -> None:
        lines = DisplayFormatter.format_cheatsheet_list([self.make_sheet()]).splitlines()
        self.assertEqual(lines[0], f"{'Name':<12} {'Categories':<20} Description")
        self.assertEqual(lines[1], f"{'-' * 12} {'-' * 20} {'-' * 83}")
        self.assertEqual(lines[2], f"{'git_basics':<12} {'git':<20} Git stuff")

    def test_name_width_capped_at_30(self) -> None:
        name = "n" * 40
        lines = DisplayFormatter.format_cheatsheet_list([self.make_sheet(name=name)]).splitlines()
        self.assertTrue(lines[1].startswith("-" * 30 + " "))
        self.assertTrue(lines[2].startswith(name))

    def test_categories_truncated(self) -> None:
        cats = ["alpha", "beta", "gamma", "delta"]  # joined: 25 chars
        out = DisplayFormatter.format_cheatsheet_list([self.make_sheet(categories=cats)])
        self.assertIn("alpha, beta, gamm...", out)
        self.assertNotIn("delta", out)

    def test_description_truncated(self) -> None:
        desc = "d" * 200
        out = DisplayFormatter.format_cheatsheet_list([self.make_sheet(description=desc)])
        self.assertTrue(out.splitlines()[2].endswith("d" * 80 + "..."))

    def test_narrow_terminal_clamps_desc_width(self) -> None:
        with patch.dict(os.environ, {"COLUMNS": "40"}):
            out = DisplayFormatter.format_cheatsheet_list([self.make_sheet(description="")])
        lines = out.splitlines()
        self.assertTrue(lines[1].endswith(" " + "-" * 10))
        self.assertNotIn("...", lines[2])

    def test_content_full(self) -> None:
        out = DisplayFormatter.format_cheatsheet_content(self.make_sheet(categories=["git", "vcs"]))
        self.assertEqual(
            out,
            "# git_basics\n\nGit stuff\n\nCategories: git, vcs\n\n"
            "-------------------------------\ngit status\ngit log\n-------------------------------\n",
        )

    def test_content_omits_empty_description_and_categories(self) -> None:
        out = DisplayFormatter.format_cheatsheet_content(self.make_sheet(description="", categories=[]))
        self.assertNotIn("Categories:", out)
        self.assertEqual(out.split("\n")[2], "-------------------------------")

    def test_content_none(self) -> None:
        self.assertEqual(DisplayFormatter.format_cheatsheet_content(None), "Cheat sheet not found.")


class TestParseArgs(CheatSheetTestCase):
    def assert_usage_error(self, argv: list[str]) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            parse_args(argv)
        self.assertEqual(cm.exception.code, 2)

    def test_add_requires_name(self) -> None:
        self.assert_usage_error(["add", "--stdin"])

    def test_add_requires_source(self) -> None:
        self.assert_usage_error(["add", "--name", "x"])

    def test_add_file_and_stdin_exclusive(self) -> None:
        self.assert_usage_error(["add", "--name", "x", "--file", "f", "--stdin"])

    def test_unknown_command_rejected(self) -> None:
        self.assert_usage_error(["frobnicate"])

    def test_help_exits_zero(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
            parse_args(["--help"])
        self.assertEqual(cm.exception.code, 0)

    def test_no_command_gives_none(self) -> None:
        self.assertIsNone(parse_args([]).command)

    def test_add_namespace(self) -> None:
        ns = parse_args(["add", "--stdin", "--name", "n", "--categories", "a, b ,c", "--description", "d"])
        self.assertEqual((ns.command, ns.stdin, ns.file, ns.name, ns.categories, ns.description),
                         ("add", True, None, "n", "a, b ,c", "d"))


class TestMainCLI(CheatSheetTestCase):
    def test_no_command_returns_1(self) -> None:
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("No command specified", out)

    def test_add_from_file(self) -> None:
        path = self.write_file("c.md", "# hi\n")
        code, out = self.run_main("add", "--file", path, "--name", "t", "--categories", "a, b ,c", "--description", "d")
        self.assertEqual(code, 0)
        self.assertIn("added successfully", out)
        sheet = self.load_disk()["cheatsheets"][0]
        self.assertEqual((sheet["content"], sheet["categories"], sheet["description"]), ("# hi\n", ["a", "b", "c"], "d"))

    def test_add_from_stdin(self) -> None:
        code, _ = self.run_main("add", "--stdin", "--name", "t", stdin="hello")
        self.assertEqual(code, 0)
        self.assertEqual(self.load_disk()["cheatsheets"][0]["content"], "hello")

    def test_add_missing_file_returns_1(self) -> None:
        code, out = self.run_main("add", "--file", os.path.join(self.tmp, "missing.md"), "--name", "t")
        self.assertEqual(code, 1)
        self.assertIn("Error reading file", out)
        self.assertEqual(self.load_disk()["cheatsheets"], [])

    def test_add_duplicate_returns_1(self) -> None:
        self.seed(self.make_sheet())
        code, out = self.run_main("add", "--stdin", "--name", "git_basics", stdin="x")
        self.assertEqual(code, 1)
        self.assertIn("already exists", out)

    def test_add_invalid_name_returns_1(self) -> None:
        code, _ = self.run_main("add", "--stdin", "--name", "bad name", stdin="x")
        self.assertEqual(code, 1)

    def test_list_with_data(self) -> None:
        self.seed(self.make_sheet(name="a"), self.make_sheet(name="b", categories=["x"]))
        code, out = self.run_main("list")
        self.assertEqual(code, 0)
        self.assertIn("Name", out)
        self.assertIn("a ", out)
        self.assertIn("b ", out)
        code, out = self.run_main("list", "--category", "x")
        self.assertEqual(code, 0)
        self.assertIn("b ", out)
        self.assertNotIn("a ", out.splitlines()[-1])

    def test_list_empty_prints_once(self) -> None:
        code, out = self.run_main("list")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("No cheat sheets found."), 1)
        self.assertNotIn("(Category:", out)

    def test_list_empty_category_hint(self) -> None:
        self.seed(self.make_sheet())
        code, out = self.run_main("list", "--category", "zzz")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("No cheat sheets found. (Category: zzz)"), 1)

    def test_show(self) -> None:
        self.seed(self.make_sheet())
        code, out = self.run_main("show", "git_basics")
        self.assertEqual(code, 0)
        self.assertIn("# git_basics", out)
        self.assertIn("git status", out)
        code, out = self.run_main("show", "nope")
        self.assertEqual(code, 1)
        self.assertIn("not found", out)

    def test_search(self) -> None:
        self.seed(self.make_sheet())
        code, out = self.run_main("search", "STATUS")
        self.assertEqual(code, 0)
        self.assertIn("Found 1 cheat sheet(s) matching 'STATUS'", out)
        self.assertIn("git_basics", out)
        code, out = self.run_main("search", "kubernetes")
        self.assertEqual(code, 0)
        self.assertIn("No cheat sheets found matching 'kubernetes'", out)

    def test_remove(self) -> None:
        self.seed(self.make_sheet())
        code, out = self.run_main("remove", "git_basics")
        self.assertEqual(code, 0)
        self.assertIn("removed successfully", out)
        self.assertEqual(self.load_disk()["cheatsheets"], [])
        code, out = self.run_main("remove", "git_basics")
        self.assertEqual(code, 1)
        self.assertIn("not found", out)

    def test_export(self) -> None:
        self.seed(self.make_sheet())
        target = os.path.join(self.tmp, "out.md")
        code, out = self.run_main("export", "git_basics", "--file", target)
        self.assertEqual(code, 0)
        self.assertIn("exported to", out)
        with open(target) as f:
            self.assertEqual(f.read(), "git status\ngit log")
        code, out = self.run_main("export", "git_basics")
        self.assertEqual(code, 0)
        self.assertEqual(out, "git status\ngit log\n")
        code, out = self.run_main("export", "git_basics", "--file", os.path.join(self.tmp, "no", "x.md"))
        self.assertEqual(code, 1)
        self.assertIn("Error exporting", out)
        code, _ = self.run_main("export", "nope")
        self.assertEqual(code, 1)


class TestRegressions(CheatSheetTestCase):
    def test_default_structure_not_aliased_between_managers(self) -> None:
        p1 = os.path.join(self.tmp, "one.json")
        p2 = os.path.join(self.tmp, "two.json")
        m1 = CheatSheetManager(p1)
        self.assertTrue(m1.add_cheatsheet("a", "x"))
        m2 = CheatSheetManager(p2)
        self.assertEqual(m2.cheatsheets, {"cheatsheets": []})
        self.assertIsNot(m1.cheatsheets, cheatsheet.DEFAULT_STORAGE_STRUCTURE)
        self.assertIsNot(m2.cheatsheets, cheatsheet.DEFAULT_STORAGE_STRUCTURE)
        with open(p2) as f:
            self.assertEqual(json.load(f), {"cheatsheets": []})

    def test_global_default_untouched_on_every_fallback_path(self) -> None:
        self.write_file("bad.json", "{oops")
        for path in (os.path.join(self.tmp, "missing.json"), os.path.join(self.tmp, "bad.json"), self.tmp):
            with self.subTest(path=path), contextlib.redirect_stdout(io.StringIO()):
                m = CheatSheetManager(path)
                m.cheatsheets["cheatsheets"].append(self.make_sheet())
        self.assertEqual(cheatsheet.DEFAULT_STORAGE_STRUCTURE, {"cheatsheets": []})

    def test_main_never_returns_none(self) -> None:
        for argv in (["list"], ["search", "x"], ["show", "x"], ["remove", "x"], ["export", "x"]):
            with self.subTest(argv=argv):
                code, _ = self.run_main(*argv)
                self.assertIsInstance(code, int)


if __name__ == "__main__":
    unittest.main()
