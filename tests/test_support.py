"""The helpers in support.py that let the tests run on Windows as on macOS: work handed to a thread run at once
without touching the threads subprocess reads with, fake commands Windows can start, and the command line."""

import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
