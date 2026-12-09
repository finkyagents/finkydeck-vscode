"""The helpers in support.py that let the tests run on Windows as on macOS: work handed to a thread run at once
without touching the threads subprocess reads with, fake commands Windows can start, and the command line."""

import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import support
import windows_gaps
from support import command_line, fake_command, inline_threads, private

from deck import config, tools

THREAD = threading.Thread


class SupportTest(unittest.TestCase):
    def test_inline_threads_runs_the_decks_work_at_once_and_leaves_every_other_thread_alone(self):
        ran = []
        with inline_threads():
            tools.threading.Thread(target=lambda: ran.append(threading.current_thread()), daemon=True, name="x").start()
            # On Windows, communicate reads a command's output and errors on threads of its own.
            self.assertIs(threading.Thread, THREAD)
            done = subprocess.run([sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual((ran, done.stdout, done.stderr), ([threading.current_thread()], "out\n", "err\n"))
        self.assertIs(tools.threading, threading)

    def test_a_fake_command_is_found_on_path_by_its_name_and_runs(self):
        for first, said in ((f"#!{sys.executable} -I\nimport sys\nprint(' '.join(sys.argv[1:]))", "a b c\n"),
                            ('#!/bin/sh\necho "$# $*"', "2 a b c\n")):
            with self.subTest(first.split("\n", 1)[0]), tempfile.TemporaryDirectory() as folder:
                fake_command(Path(folder) / "fake-tool", first + "\nexit 3\n" if first.startswith("#!/bin/sh")
                             else first + "\nsys.exit(3)\n")
                found = shutil.which("fake-tool", path=folder)
                self.assertIsNotNone(found)
                done = subprocess.run([str(found), "a b", "c"], capture_output=True, text=True, encoding="utf-8",
                                      timeout=60)
                self.assertEqual((done.returncode, done.stdout), (3, said))

    def test_a_fake_commands_lines_end_as_sh_and_cmd_read_them_on_any_system(self):
        # sh reads a carriage return as part of the line, and cmd reads its own line ends: "\r\n" once.
        with tempfile.TemporaryDirectory() as folder, patch.object(support, "WINDOWS", True):
            script = fake_command(Path(folder) / "fake-tool", "#!/bin/sh\nset -eu\nexit 3\n")
            self.assertEqual(script.read_bytes(), b"#!/bin/sh\nset -eu\nexit 3\n")
            self.assertEqual(Path(folder, "fake-tool.cmd").read_bytes(), b'@sh "%~dp0fake-tool" %*\r\n')

    def test_the_command_line_imports_here_and_leaves_the_platform_as_it_was(self):
        platform = sys.platform
        self.assertTrue(callable(command_line().main))
        self.assertEqual(sys.platform, platform)

    def test_a_file_the_deck_writes_private_is_private_and_another_is_not(self):
        with tempfile.TemporaryDirectory() as folder:
            mine, shared = Path(folder) / "mine", Path(folder) / "shared"
            config.write_private(mine, "x")
            shared.write_text("x", encoding="utf-8")
            self.assertEqual((private(mine), private(shared)), (True, False))


class WindowsGapsTest(unittest.TestCase):
    def test_each_test_listed_is_there_once_and_its_module_skips_it_on_windows(self):
        names = [name for names in windows_gaps.GAPS.values() for name in names.split()]
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            module, kind, method = name.split(".")
            with self.subTest(name):
                loaded = __import__(module)
                self.assertIs(loaded.load_tests, windows_gaps.skip_gaps)
                self.assertTrue(callable(getattr(getattr(loaded, kind), method)))

    def test_a_listed_test_is_skipped_on_windows_alone_with_its_gap_as_the_reason(self):
        first = next(iter(windows_gaps.SKIPPED))
        module = __import__(first.split(".")[0])
        listed = {name for name in windows_gaps.SKIPPED if name.startswith(f"{module.__name__}.")}
        for platform, skipped in (("darwin", set()), ("win32", listed)):
            with self.subTest(platform), patch("sys.platform", platform):
                tests = {test.id(): getattr(test, test._testMethodName)
                         for test in windows_gaps.each(unittest.defaultTestLoader.loadTestsFromModule(module))}
                marked = {name for name, method in tests.items() if getattr(method, "__unittest_skip__", False)}
                self.assertEqual(marked & windows_gaps.SKIPPED.keys(), skipped)
        self.assertEqual(tests[first].__unittest_skip_why__, f"not yet on Windows: {windows_gaps.SKIPPED[first]}")


if __name__ == "__main__":
    unittest.main()
