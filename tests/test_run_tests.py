"""scripts/run_tests.py, run as the gate runs it, on a folder of small test modules made for each test."""

import os
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from deck import system

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "scripts" / "run_tests.py"
WINDOWS = sys.platform == "win32"


def module(*bodies, top=""):
    """A test module with one test for each of `bodies`, and the lines `top` above them."""
    tests = "".join(f"    def test_{number}(self):\n{textwrap.indent(body, ' ' * 8)}\n" for number, body in enumerate(bodies))
    return f"import os, pathlib, signal, sys, tempfile, time, unittest\n{top}\nclass T(unittest.TestCase):\n{tests}"


# Runs the runner, and ends its group once its input closes, as it does when the test process ends, however that ends. A
# stop of the run above reaches that process, and not the group the runner has of its own.
LIFELINE = """import os, runpy, sys, threading
sys.path.insert(0, sys.argv[1])
from deck import system
def watch():
    os.read(0, 1)
    system.end_group(os.getpid(), system.KILL)
threading.Thread(target=watch, daemon=True).start()
sys.argv = sys.argv[2:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def command():
    return [sys.executable, "-X", "utf8", str(RUNNER)]


def start_runner(folder, env, **options):
    """The runner in a group of its own, as the deck starts a project's tests."""
    watched = [sys.executable, "-X", "utf8", "-c", LIFELINE, str(ROOT), str(RUNNER)]
    return system.start_group(watched, cwd=folder, env=env, stdin=subprocess.PIPE, **options)


class RunTests(unittest.TestCase):
    def setUp(self):
        made = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(made.cleanup)
        self.folder = Path(made.name)
        (self.folder / "tests").mkdir()
        self.tmp = self.folder / "tmp"  # a run that is killed leaves its temporary folder there
        self.tmp.mkdir()
        self.env = {name: value for name, value in os.environ.items() if name != "TEST_PROCESSES"}
        self.env |= dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(self.tmp))

    def write(self, **modules):
        for name, text in modules.items():
            (self.folder / "tests" / f"{name}.py").write_text(text, encoding="utf-8")

    def run_all(self, processes=None):
        env = self.env if processes is None else self.env | {"TEST_PROCESSES": processes}
        return subprocess.run(command(), cwd=self.folder, env=env, capture_output=True, encoding="utf-8", timeout=60)

    def summary(self, done):
        """The one summary line: its tests, skips and verdict."""
        found = re.findall(r"^Ran (\d+) tests in [\d.]+ s, (\d+) skipped, (.*)$", done.stdout, re.MULTILINE)
        self.assertEqual(len(found), 1, done.stdout + done.stderr)
        return int(found[0][0]), int(found[0][1]), found[0][2]

    def assert_failed(self, done, *said):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        for text in said:
            self.assertIn(text, done.stdout)

    def test_modules_that_pass_give_one_line_with_the_tests_and_skips_of_discovery(self):
        self.write(test_a=module("pass", "self.skipTest('not here')"),
                   test_b=module("self.assertTrue(sys.flags.utf8_mode)"),
                   test_c="import unittest\nraise unittest.SkipTest('no such thing here')\n", test_none="")
        for processes in (None, "1"):
            with self.subTest(processes=processes):
                done = self.run_all(processes)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(self.summary(done), (4, 2, "OK"))
                self.assertNotIn("Ran 1 test in", done.stdout)  # a module that passed keeps its own output to itself

    def test_a_failing_test_fails_the_run_which_shows_all_its_module_printed_and_still_runs_the_others(self):
        self.write(test_a=module("print('first words \N{GRINNING FACE}' + ' .' * 50_000)\nself.fail('no good')"),
                   test_b=module("pass", "pass"))
        for processes in (None, "1"):
            with self.subTest(processes=processes):
                done = self.run_all(processes)
                self.assert_failed(done, "first words \N{GRINNING FACE}" + " ." * 50_000, "AssertionError: no good")
                self.assertEqual(self.summary(done), (3, 0, "FAILED: test_a"))

    def test_a_module_that_does_not_import_fails_the_run(self):
        self.write(test_a="import no_such_module_anywhere\n", test_b=module("pass"))
        done = self.run_all()
        self.assert_failed(done, "No module named 'no_such_module_anywhere'")
        self.assertEqual(self.summary(done)[2], "FAILED: test_a")

    def test_a_module_process_that_is_killed_or_ends_early_fails_the_run(self):
        # The second prints a summary of its own first, and ends with the exit code of a pass.
        for name, body in (("killed", "print('so far')\nos.kill(os.getpid(), getattr(signal, 'SIGKILL', signal.SIGTERM))"),
                           ("ended", "print('so far\\nRan 1 test in 0.1s\\n\\nOK (skipped=7)')\nos._exit(0)"),
                           # As a unittest that a test runs itself would print: the count the module should have.
                           ("ended after its count", "print('so far\\nRan 2 tests in 0.1s\\n\\nOK')\nos._exit(0)")):
            with self.subTest(name):
                self.write(test_a=module(body, "pass"), test_b=module("pass"))
                done = self.run_all()
                self.assert_failed(done, "so far", "before its tests did")
                self.assertEqual(self.summary(done)[2], "FAILED: test_a")

    def test_a_run_count_that_differs_from_discovery_fails_the_run(self):
        # The module has a test less in its own process than when the runner looked for it.
        once = "first = not os.path.exists('seen')\nopen('seen', 'a').close()"
        self.write(test_a=module("pass", top=once) + "    if first:\n        def test_gone(self):\n            pass\n")
        self.assert_failed(self.run_all(), "ran 1 of the 2 tests", "FAILED: test_a")

    def package(self):
        inner = self.folder / "tests" / "inner"
        inner.mkdir()
        (inner / "__init__.py").touch()
        return inner

    def test_the_modules_of_packages_run_too_each_in_a_process_of_its_own(self):
        self.package()
        note = "pathlib.Path(type(self).__module__ + '.pid').write_text(str(os.getpid()))"
        # One with a name of its own, and one named as a module above it is.
        self.write(test_a=module(note), **{"inner/test_deep": module("pass"), "inner/test_a": module(note, "pass")})
        done = self.run_all()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.summary(done), (4, 0, "OK"))
        pids = [(self.folder / f"{name}.pid").read_text(encoding="utf-8") for name in ("test_a", "inner.test_a")]
        self.assertNotEqual(*pids)

    def test_the_tests_a_package_has_of_its_own_run_once(self):
        inner = self.package()
        note = "pathlib.Path('ran').open('a').write(type(self).__module__ + '\\n')"
        (inner / "__init__.py").write_text(module(note), encoding="utf-8")
        self.write(**{"inner/test_a": module(note), "inner/test_b": module(note)})
        done = self.run_all()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.summary(done), (3, 0, "OK"))
        ran = (self.folder / "ran").read_text(encoding="utf-8").split()
        self.assertEqual(sorted(ran), ["inner", "inner.test_a", "inner.test_b"])

    def test_a_module_of_a_package_that_does_not_import_or_skips_itself_is_named_as_such(self):
        self.package()
        self.write(**{"inner/test_broken": "import no_such_module_anywhere\n",
                      "inner/test_skipped": "import unittest\nraise unittest.SkipTest('no such thing here')\n"})
        done = self.run_all()
        self.assert_failed(done, "No module named 'no_such_module_anywhere'")
        self.assertEqual(self.summary(done), (2, 1, "FAILED: inner.test_broken"))

    def test_the_tests_a_load_tests_hook_takes_from_elsewhere_run_as_the_hook_left_them(self):
        shared = module("if not getattr(self, 'off', False):\n    self.fail('ran without the change of the hook')")
        hook = ("import cases_shared\n"
                "def load_tests(loader, tests, pattern):\n"
                "    found = loader.loadTestsFromModule(cases_shared)\n"
                "    for group in found:\n"
                "        for test in group:\n"
                "            test.off = True\n"
                "    return found\n")
        self.write(cases_shared=shared, test_a=hook, test_b=module("pass"))
        done = self.run_all()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.summary(done), (2, 0, "OK"))

    def test_a_suite_of_a_kind_of_its_own_runs_its_tests_itself(self):
        suite = ("class Prepared(unittest.TestSuite):\n"
                 "    def run(self, result, debug=False):\n"
                 "        os.environ['PREPARED'] = 'yes'\n"
                 "        return super().run(result, debug)\n"
                 "def load_tests(loader, tests, pattern):\n"
                 "    return Prepared(tests)\n")
        self.write(test_a=module("self.assertEqual(os.environ.get('PREPARED'), 'yes')") + suite, test_b=module("pass"))
        done = self.run_all()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.summary(done), (2, 0, "OK"))

    def test_the_modules_a_package_discovers_in_its_hook_run_once_as_the_hook_left_them(self):
        inner = self.package()
        (inner / "__init__.py").write_text(
            "import os\n"
            "def load_tests(loader, tests, pattern):\n"
            "    found = loader.discover(os.path.dirname(__file__), pattern or 'test*.py')\n"
            "    waiting = [found]\n"
            "    while waiting:\n"
            "        for test in waiting.pop():\n"
            "            if hasattr(test, '__iter__'):\n"
            "                waiting.append(test)\n"
            "            else:\n"
            "                test.off = True\n"
            "    return found\n", encoding="utf-8")
        body = "if not getattr(self, 'off', False):\n    self.fail('ran without the change of the hook')"
        self.write(**{"inner/test_a": module(body), "inner/test_b": module(body)}, test_a=module("pass"))
        done = self.run_all()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.summary(done), (3, 0, "OK"))

    def test_no_tests_at_all_fails_the_run(self):
        self.assert_failed(self.run_all(), "FAILED")

    def test_the_variable_sets_how_many_run_at_once_and_four_do_without_it(self):
        # Each module waits until as many as it is told run, or another saw that many, then notes the most it saw.
        body = ("here = pathlib.Path('at-once')\nhere.mkdir(exist_ok=True)\nmine = here / str(os.getpid())\nmine.touch()\n"
                "most, until = 0, time.monotonic() + {seconds}\n"
                "while most < {wanted} and not os.path.exists('most') and time.monotonic() < until:\n    most = max(most, len(list(here.iterdir())))\n"
                "    time.sleep(0.01)\ntime.sleep(0.5)\nmost = max(most, len(list(here.iterdir())))\n"
                "pathlib.Path('most').open('a').write(f'{{most}}\\n')\nmine.unlink()")
        for processes, wanted in ((None, 4), ("2", 2), ("1", 1)):
            with self.subTest(processes=processes):
                self.write(**{f"test_{n}": module(body.format(wanted=wanted, seconds=15)) for n in range(wanted + 1)})
                done = self.run_all(processes)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                most = self.folder / "most"
                self.assertEqual(max(map(int, most.read_text(encoding="utf-8").split())), wanted)
                most.unlink()

    def test_a_number_of_processes_that_is_none_is_refused(self):
        self.write(test_a=module("pass"))
        for processes in ("0", "-1", "four"):
            with self.subTest(processes):
                done = self.run_all(processes)
                self.assertEqual(done.returncode, 2)
                self.assertIn("TEST_PROCESSES", done.stderr)
        self.assertEqual(self.run_all("").returncode, 0)  # as when it is not set

    def test_each_module_has_a_temporary_folder_of_its_own_which_is_gone_after_the_run(self):
        note = "where = tempfile.mkdtemp()\npathlib.Path(type(self).__module__ + '.txt').write_text(tempfile.gettempdir())"
        self.write(test_a=module(note), test_b=module(note))
        self.assertEqual(self.run_all().returncode, 0)
        folders = {(self.folder / f"{name}.txt").read_text(encoding="utf-8") for name in ("test_a", "test_b")}
        self.assertEqual(len(folders), 2)
        for folder in folders:
            self.assertIn(self.tmp, Path(folder).parents)
            # A Unix socket's path has 103 bytes on macOS, where TMPDIR alone can take 56 and a test's folders 31.
            self.assertLessEqual(len(folder) - len(str(self.tmp)), 14)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_the_module_with_most_tests_starts_first_and_the_ten_slowest_are_listed_slowest_first(self):
        note = "pathlib.Path('order').open('a').write(type(self).__module__ + '\\n')"
        self.write(**{f"test_{n:02}": module(note, *["pass"] * n) for n in range(11)}, test_slow=module("time.sleep(1.5)"))
        done = self.run_all("1")
        order = (self.folder / "order").read_text(encoding="utf-8").split()
        self.assertEqual(order, [f"test_{n:02}" for n in range(10, -1, -1)])
        listed = re.findall(r"^ +([\d.]+) s +(\d+) tests +(\w+)$", done.stdout, re.MULTILINE)
        self.assertEqual(len(listed), 10, done.stdout)
        self.assertIn(("1", "test_slow"), [row[1:] for row in listed])
        self.assertEqual([float(row[0]) for row in listed], sorted((float(row[0]) for row in listed), reverse=True))

    def test_a_module_with_a_measured_time_starts_by_it_and_a_new_one_by_its_tests(self):
        note = "pathlib.Path('order').open('a').write(type(self).__module__ + '\\n')"
        self.write(test_tasks=module(note), test_web=module(note, "pass"), test_new=module(note, *["pass"] * 599),
                   test_newer=module(note, "pass", "pass"))
        done = self.run_all("1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        order = (self.folder / "order").read_text(encoding="utf-8").split()
        self.assertEqual(order, ["test_tasks", "test_new", "test_web", "test_newer"])

    def started(self, **options):
        """The runner, once two of its modules sleep."""
        sleeping = "pathlib.Path(type(self).__module__ + '.pid').write_text(str(os.getpid()))\ntime.sleep(60)"
        # A shell's background job ignores Ctrl+C, and so does all it starts, unless this process handles it first.
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))
        self.write(test_a=module(sleeping), test_b=module(sleeping), test_c=module("pathlib.Path('third').touch()"))
        pids = [self.folder / f"{name}.pid" for name in ("test_a", "test_b")]
        for path in pids:
            path.unlink(missing_ok=True)
        child = start_runner(self.folder, self.env | {"TEST_PROCESSES": "2"},
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", **options)
        self.addCleanup(child.stdin.close)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(system.end_group, child.pid, system.KILL)
        self.until(lambda: all(path.exists() and path.read_text(encoding="utf-8") for path in pids))
        return child

    def until(self, true):
        deadline = time.monotonic() + 20
        while not true():
            self.assertLess(time.monotonic(), deadline, "waited too long")
            time.sleep(0.02)

    def test_ctrl_c_and_the_decks_stop_leave_no_test_process_and_start_no_other_module(self):
        # Ctrl+C in a terminal, and both signals of the deck's stop, reach the whole group. On Windows the first two
        # are a Ctrl+Break, and the last ends the job.
        for sig in (signal.SIGINT, signal.SIGTERM, system.KILL):
            with self.subTest(sig):
                child = self.started()
                system.end_group(child.pid, sig)
                self.assertNotEqual(child.wait(20), 0)
                self.until(lambda child=child: not system.group_alive(child.pid))
                self.assertFalse((self.folder / "third").exists())

    def test_a_stop_of_the_run_above_ends_a_runner_that_a_test_started_and_its_modules(self):
        # As the tests above do, while the whole run is stopped: their runner has a group of its own.
        inner, outer = self.folder / "inner", self.folder / "outer"
        (inner / "tests").mkdir(parents=True)
        (outer / "tests").mkdir(parents=True)
        sleeping = "pathlib.Path(type(self).__module__ + '.pid').touch()\ntime.sleep(60)"
        for name in ("test_a", "test_b"):
            (inner / "tests" / f"{name}.py").write_text(module(sleeping), encoding="utf-8")
        starting = (f"child = test_run_tests.start_runner({str(inner)!r}, os.environ | {{'TEST_PROCESSES': '2'}})\n"
                    "pathlib.Path('runner').write_text(str(child.pid))\ntime.sleep(60)")
        imports = f"import sys\nsys.path[:0] = {[str(ROOT), str(ROOT / 'tests')]!r}\nimport test_run_tests"
        (outer / "tests" / "test_outer.py").write_text(module(starting, top=imports), encoding="utf-8")
        noted = [outer / "runner", inner / "test_a.pid", inner / "test_b.pid"]
        for sig in (signal.SIGTERM, system.KILL):
            with self.subTest(sig):
                for path in noted:
                    path.unlink(missing_ok=True)
                child = start_runner(outer, self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.addCleanup(child.stdin.close)
                self.addCleanup(child.wait)
                self.addCleanup(system.end_group, child.pid, system.KILL)
                self.until(lambda: all(path.exists() for path in noted) and noted[0].read_text(encoding="utf-8"))
                runner = int(noted[0].read_text(encoding="utf-8"))
                self.addCleanup(system.end_group, runner, system.KILL)
                system.end_group(child.pid, sig)
                child.wait(20)
                self.until(lambda runner=runner: not system.group_alive(runner))

    @unittest.skipIf(WINDOWS, "Windows sends a console's signal to every process on it, and ends one without a signal")
    def test_a_signal_to_the_runner_alone_ends_its_modules_and_names_them(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig):
                child = self.started()
                child.send_signal(sig)
                child.wait(20)  # communicate would close the input, which ends the group
                output = child.stdout.read()
                self.assertEqual(child.returncode, 128 + sig)
                self.assertIn("Stopped while these ran: test_a, test_b", output)
                self.until(lambda child=child: not system.group_alive(child.pid))
                self.assertFalse((self.folder / "third").exists())


if __name__ == "__main__":
    unittest.main()
