"""Run the Python tests, each module in a process of its own, several at once:
    python3 -X utf8 scripts/run_tests.py    every tests/test*.py under the current folder; the gate runs this
TEST_PROCESSES sets how many run at once; 4 do without it. Each module runs as `python -m unittest discover` runs it alone,
with a temporary folder of its own. What a module that failed printed is shown whole, as it ends. The run passes only if every
module does and as many tests ran as `unittest discover` finds, so one that ends early cannot pass for one with fewer tests."""

import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import NamedTuple

TESTS = "tests"
SLOWEST = 10  # how many modules the run lists
STOPS = [getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, name)]


class Module(NamedTuple):
    name: str
    child: subprocess.Popen
    output: Path
    began: float


class Ended(NamedTuple):
    name: str
    tests: int
    skipped: int
    seconds: float
    problem: str  # empty for a module that passed


def count(pattern):
    """How many tests discovery finds in the files that match. A module that does not import counts as one, which fails."""
    return unittest.TestLoader().discover(TESTS, pattern=pattern).countTestCases()


def start(name, folder, env):
    """Start the module in the group of this process, so that what ends the group, as Ctrl+C or the deck does, ends it too.
    Its output goes to a file: a pipe would stay open for as long as anything the module left running."""
    own = folder / name
    own.mkdir()
    output = folder / f"{name}.txt"
    with output.open("wb") as file:
        child = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-u", "-m", "unittest", "discover", "-s", TESTS, "-p", f"{name}.py"],
            stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT,
            env=env | dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(own)))
    return Module(name, child, output, time.monotonic())


def ended(module, expected):
    """What became of a module whose process has ended, with its output shown if it failed."""
    seconds = time.monotonic() - module.began
    text = module.output.read_text(encoding="utf-8", errors="replace")
    # The last one is the module's own: a test can print that of another unittest it ran.
    ran = re.findall(r"^Ran (\d+) tests? in [\d.]+s$\s*(.*)", text, re.MULTILINE)
    tests, verdict = (int(ran[-1][0]), ran[-1][1]) if ran else (0, "")
    skipped = re.search(r"skipped=(\d+)", verdict)
    problem = ""
    if not ran:
        problem = f"ended with exit code {module.child.returncode} and no summary"
    elif tests != expected:
        problem = f"ran {tests} of the {expected} tests discovery finds"
    elif module.child.returncode:
        problem = f"exit code {module.child.returncode}"
    if problem:
        print(f"===== {module.name}: {problem}\n{text}\n===== end of {module.name}", flush=True)
    return Ended(module.name, tests, int(skipped[1]) if skipped else 0, seconds, problem)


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
    signal stopped the run. No time is known beforehand, so the most tests stand for the longest: that module starts
    first, or it would still run alone once the others are done."""
    waiting = sorted(found, key=lambda name: -found[name])
    running, done = [], []
    with tempfile.TemporaryDirectory(prefix="t", ignore_cleanup_errors=True) as made:
        while (waiting or running) and not stopped:
            while waiting and len(running) < processes and not stopped:
                running.append(start(waiting.pop(0), Path(made), env))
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


def report(done, total, seconds):
    """Print the slowest modules and then the summary line, and return whether the run passed."""
    print(f"The {SLOWEST} slowest modules:")
    for module in sorted(done, key=lambda module: -module.seconds)[:SLOWEST]:
        print(f"{module.seconds:8.1f} s {module.tests:5} tests  {module.name}")
    tests, failed = sum(module.tests for module in done), sorted(module.name for module in done if module.problem)
    if tests != total and not failed:
        failed = [f"ran {tests} of the {total} tests discovery finds"]
    elif not total:
        failed = ["no tests found"]
    print(f"Ran {tests} tests in {seconds:.1f} s, {sum(module.skipped for module in done)} skipped, "
          f"{'FAILED: ' + ', '.join(failed) if failed else 'OK'}", flush=True)
    return not failed


def main():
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
    found = {path.stem: tests for path in sorted(Path(TESTS).glob("test*.py")) if (tests := count(path.name))}
    total = count("test*.py")
    done = run(found, int(wanted), env, stopped)
    if done is None:
        return 128 + stopped[0]
    return 0 if report(done, total, time.monotonic() - began) else 1


if __name__ == "__main__":
    sys.exit(main())
