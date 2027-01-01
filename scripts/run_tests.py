"""Run the Python tests, each module in a process of its own, several at once:
    python3 -X utf8 scripts/run_tests.py    every tests/test*.py under the current folder; the gate runs this
TEST_PROCESSES sets how many run at once; 4 do without it. Each module runs as `python -m unittest discover` runs it alone,
with a temporary folder of its own; a module of a package goes by its dotted name, and the tests a package has in its
__init__.py run as a module of their own. What a module that failed printed is
shown whole, as it ends. A module passes only if its unittest wrote its result, which one that ends early never does, and the
run only if as many tests ran as `unittest discover` finds."""

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path
from typing import NamedTuple

TESTS = "tests"
# The seconds of the longer modules, as measured with 4 at once: they say which starts first. Any other module stands at
# PER_TEST seconds a test, so a new one needs no entry here.
SECONDS = {"test_tasks": 241, "test_web": 48, "test_board": 27, "test_attempts": 25, "test_tools": 24, "test_copilot": 24,
           "test_cli": 18, "test_run_tests": 17, "test_turns": 13, "test_reviewers": 13, "test_lint": 12,
           "test_destinations": 12, "test_preflight": 11, "test_signin": 11, "test_personal_board": 10,
           "test_idle_sessions": 9, "test_keep": 8, "test_release": 8, "test_onboard": 8, "test_check_docs": 7,
           "test_agent_setup": 6, "test_parents": 5, "test_windows": 5}
PER_TEST = 0.1
SLOWEST = 10  # how many modules the run lists
STOPS = [getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, name)]


class Module(NamedTuple):
    name: str
    child: subprocess.Popen
    output: Path
    result: Path  # what its unittest writes once its tests have run
    began: float


class Ended(NamedTuple):
    name: str
    tests: int
    skipped: int
    seconds: float
    problem: str  # empty for a module that passed


def cases(suite):
    """Each test of a suite and of the suites within it."""
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


def module_of(test):
    """The module or package discovery found the test in. One that does not import, or skips itself as it does, stands
    for it as a test named after it."""
    return getattr(test, "loaded_from", None) or test._testMethodName


class Loader(unittest.TestLoader):
    """Discovery that notes where it found each test, which its class does not say: a class can be imported by others."""

    def loadTestsFromModule(self, module, *args, **kwargs):
        suite = super().loadTestsFromModule(module, *args, **kwargs)
        for test in cases(suite):
            test.loaded_from = module.__name__  # over what a load_tests hook loaded them from: its module runs it
        return suite


class OneModule(Loader):
    """Discovery of one module's tests, or of those a package has of its own. It imports no other module's file; the
    packages are imported, as for any module in them."""

    def __init__(self, name):
        super().__init__()
        self.name = name
        self.file = Path(TESTS, *name.split(".")).with_suffix(".py").resolve()
        self.loading = 0  # the modules being loaded: above 0, a load_tests hook is what asks

    def loadTestsFromModule(self, module, *args, **kwargs):
        self.loading += 1
        try:
            return super().loadTestsFromModule(module, *args, **kwargs)
        finally:
            self.loading -= 1

    def _match_path(self, path, full_path, pattern):
        if self.loading:  # the files a hook discovers are its to choose
            return super()._match_path(path, full_path, pattern)
        return Path(full_path).resolve() == self.file

    def discover(self, *args, **kwargs):
        found = super().discover(*args, **kwargs)
        if self.loading:
            return found
        # The suites stay as their module made them: one of a kind of its own can set up what its tests need.
        return self.suiteClass([suite for suite in found if any(module_of(test) == self.name for test in cases(suite))])


def run_module(name, result):
    """Run one module's tests as `python -m unittest discover` does, then write what they came to in the file `result`,
    which nothing they print can stand in for."""
    sys.argv = ["python -m unittest", "discover", "-s", TESTS]
    sys.path[0] = str(Path.cwd())
    ran = unittest.main(module=None, testLoader=OneModule(name), exit=False).result
    text = json.dumps({"tests": ran.testsRun, "skipped": len(ran.skipped), "passed": ran.wasSuccessful()})
    Path(result).write_text(text, encoding="utf-8")
    return 0 if ran.wasSuccessful() else 1


def start(name, folder, own, env):
    """Start the module in the group of this process, so that what ends the group, as Ctrl+C or the deck does, ends it too.
    Its output goes to a file: a pipe would stay open for as long as anything the module left running."""
    own.mkdir()
    output, result = folder / f"{name}.txt", folder / f"{name}.json"
    with output.open("wb") as file:
        child = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-u", str(Path(__file__).resolve()), "--module", name, str(result)],
            stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT,
            env=env | dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(own)))
    return Module(name, child, output, result, time.monotonic())


def ended(module, expected):
    """What became of a module whose process has ended, with its output shown if it failed."""
    seconds = time.monotonic() - module.began
    text = module.output.read_text(encoding="utf-8", errors="replace")
    try:
        ran = json.loads(module.result.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # it ended before it wrote one, or while it did
        ran = None
    tests, skipped = (ran["tests"], ran["skipped"]) if ran else (0, 0)
    problem = ""
    if ran is None:
        problem = f"ended with exit code {module.child.returncode} before its tests did"
    elif tests != expected:
        problem = f"ran {tests} of the {expected} tests discovery finds"
    elif not ran["passed"] or module.child.returncode:
        problem = f"exit code {module.child.returncode}"
    if problem:
        print(f"===== {module.name}: {problem}\n{text}\n===== end of {module.name}", flush=True)
    return Ended(module.name, tests, skipped, seconds, problem)


def end(children):
    """End what still runs. After a Ctrl+C each module has a moment to end by itself, as unittest alone does."""
    for act, seconds in ((subprocess.Popen.poll, 1), (subprocess.Popen.terminate, 2), (subprocess.Popen.kill, 5)):
        for child in children:
            act(child)
        deadline = time.monotonic() + seconds
        while any(child.poll() is None for child in children) and time.monotonic() < deadline:
            time.sleep(0.02)


def run(found, processes, env, stopped):
    """Run the modules in `found`, a dict of each one's number of tests, and return what became of each, or None when a
    signal stopped the run. The longest starts first (SECONDS), or it would still run alone once the others are done."""
    waiting = sorted(found, key=lambda name: -SECONDS.get(name, found[name] * PER_TEST))
    running, done = [], []
    # Short names: a test makes Unix sockets in folders beneath its module's, and their paths have little room.
    with tempfile.TemporaryDirectory(prefix="t", ignore_cleanup_errors=True) as made:
        started = 0
        while (waiting or running) and not stopped:
            while waiting and len(running) < processes and not stopped:
                running.append(start(waiting.pop(0), Path(made), Path(made) / str(started), env))
                started += 1
            time.sleep(0.02)
            over = [module for module in running if module.child.poll() is not None]
            if stopped:
                break  # the signal may have ended them, which is no failure of theirs
            running = [module for module in running if module not in over]
            done += [ended(module, found[module.name]) for module in over]
        if stopped:
            end([module.child for module in running])
            print(f"Stopped while these ran: {', '.join(sorted(module.name for module in running)) or 'none'}", flush=True)
            return None
    return done


def report(done, seconds):
    """Print the slowest modules and then the summary line, and return whether the run passed."""
    print(f"The {SLOWEST} slowest modules:")
    for module in sorted(done, key=lambda module: -module.seconds)[:SLOWEST]:
        print(f"{module.seconds:8.1f} s {module.tests:5} tests  {module.name}")
    tests, failed = sum(module.tests for module in done), sorted(module.name for module in done if module.problem)
    if not done:
        failed = ["no tests found"]
    print(f"Ran {tests} tests in {seconds:.1f} s, {sum(module.skipped for module in done)} skipped, "
          f"{'FAILED: ' + ', '.join(failed) if failed else 'OK'}", flush=True)
    return not failed


def main():
    if sys.argv[1:2] == ["--module"]:
        return run_module(*sys.argv[2:])
    wanted = os.environ.get("TEST_PROCESSES") or "4"
    if not re.fullmatch(r"[1-9]\d*", wanted, re.ASCII):
        print(f"TEST_PROCESSES is {wanted!r}: give the number of test modules to run at once, 1 or more", file=sys.stderr)
        return 2
    # A handler that only notes the signal: an exception could come between the start of a module and its place in the list.
    stopped = []
    for stop in STOPS:
        if signal.getsignal(stop) != signal.SIG_IGN:  # as under nohup
            signal.signal(stop, lambda number, _: stopped.append(number))
    began, env = time.monotonic(), dict(os.environ)  # the modules' environment, before importing them here can change it
    sys.path[0] = str(Path.cwd())  # where `python -m unittest` looks, in place of this script's folder
    found = Counter(sorted(map(module_of, cases(Loader().discover(TESTS)))))  # each module's number of tests
    done = run(found, int(wanted), env, stopped)
    if done is None:
        return 128 + stopped[0]
    return 0 if report(done, time.monotonic() - began) else 1


if __name__ == "__main__":
    sys.exit(main())
