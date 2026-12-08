"""The deck on Windows: here with Windows's own calls faked, and on Windows itself with its real links,
junctions and locks."""

import errno
import importlib
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from deck import system, tools

ROOT = Path(__file__).resolve().parent.parent

# Imports every deck module, then runs init, a lock and a safe open, as if on Windows: no fcntl, no
# O_NOFOLLOW, O_DIRECTORY, O_NONBLOCK or getuid, and an msvcrt whose locks keep one holder per byte of a file.
# The standard library is imported first, as it found itself on this system.
AS_IF_ON_WINDOWS = """import ast, errno, importlib, json, os, pathlib, sys, types
root, home = sys.argv[1], pathlib.Path(sys.argv[2])
sys.path.insert(0, root)
for file in pathlib.Path(root, "deck").glob("*.py"):
    for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \\
            [node.module] if isinstance(node, ast.ImportFrom) and not node.level else []
        for name in names:
            if name not in ("fcntl", "msvcrt"):
                importlib.import_module(name)
sys.platform = "win32"
sys.modules["fcntl"] = None
for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK", "getuid"):
    delattr(os, name)
held, places = {}, set()
def locking(fd, mode, size):
    key = (os.fstat(fd).st_ino, os.lseek(fd, 0, os.SEEK_CUR))
    places.add(key[1])
    if mode == msvcrt.LK_UNLCK:
        if held.get(key) != fd:
            raise PermissionError(errno.EACCES, "not locked")
        del held[key]
    elif held.setdefault(key, fd) != fd:
        raise PermissionError(errno.EACCES, "locked")
msvcrt = sys.modules["msvcrt"] = types.ModuleType("msvcrt")
msvcrt.LK_NBLCK, msvcrt.LK_UNLCK, msvcrt.locking = 2, 0, locking
for name in sorted(file.stem for file in pathlib.Path(root, "deck").glob("*.py")):
    if name != "__main__":
        importlib.import_module(f"deck.{name}")
from deck import config, system, tokens
done = {"init": config.init()[1]}
with config.locked():
    done["held"] = system.lock_held(home / "config.lock")
done["free"] = system.lock_held(home / "config.lock")
done["lock byte"] = sorted(places)
tokens.write([])
done["tokens"] = tokens.load()
(home / "link").symlink_to(home / "config.toml")
try:
    os.close(system.open_no_follow(home / "link", os.O_RDONLY))
    done["link"] = "opened"
except OSError:
    done["link"] = "refused"
print(json.dumps(done))
"""


@unittest.skipIf(sys.platform == "win32", "on Windows itself OnWindowsTest runs the same calls")
class AsIfOnWindowsTest(unittest.TestCase):
    def test_every_module_imports_and_init_locks_tokens_and_safe_opens_work_without_posix_calls(self):
        with tempfile.TemporaryDirectory() as temp:
            done = subprocess.run([sys.executable, "-I", "-c", AS_IF_ON_WINDOWS, str(ROOT), temp], capture_output=True,
                                  text=True, encoding="utf-8", timeout=60,
                                  env={**os.environ, "FINKYDECK_HOME": temp, "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"init": True, "held": True, "free": False,
                                                   "lock byte": [2**31 - 1], "tokens": [[], []], "link": "refused"})


class WindowsOpenTest(unittest.TestCase):
    """open_no_follow's Windows path, run here: os.lstat and os.open are Windows's, the checks around them the deck's."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file = self.root / "plain.txt"
        self.file.write_bytes(b"plain\n")
        windows = patch.object(system, "WINDOWS", True)
        windows.start()
        self.addCleanup(windows.stop)

    def test_a_plain_file_opens(self):
        with os.fdopen(system.open_no_follow(self.file, os.O_RDONLY), "rb") as file:
            self.assertEqual(file.read(), b"plain\n")

    def link(self, path, target):
        try:
            path.symlink_to(target)
        except OSError as error:  # on Windows creating one needs Developer Mode or an administrator
            self.skipTest(f"no symbolic link: {error}")

    def test_a_symbolic_link_is_refused_before_it_is_opened(self):
        self.link(self.root / "link", self.file)
        with patch("os.open", side_effect=AssertionError("opened")), self.assertRaises(OSError):
            system.open_no_follow(self.root / "link", os.O_WRONLY | os.O_TRUNC)
        self.assertEqual(self.file.read_bytes(), b"plain\n")

    def test_a_truncating_open_of_a_plain_file_truncates_it(self):
        os.close(system.open_no_follow(self.file, os.O_WRONLY | os.O_TRUNC))
        self.assertEqual(self.file.read_bytes(), b"")

    def test_a_link_put_in_place_just_before_the_open_leaves_the_file_it_leads_to_as_it_was(self):
        target = self.root / "target.txt"
        target.write_bytes(b"keep\n")
        real_open = os.open

        def swap_then_open(*args, **options):  # after the check before the open, as a racing process could
            self.file.unlink()
            self.link(self.file, target)
            return real_open(*args, **options)
        with patch("os.open", swap_then_open), self.assertRaises(OSError) as refused:
            system.open_no_follow(self.file, os.O_WRONLY | os.O_TRUNC)
        self.assertEqual(refused.exception.errno, errno.ELOOP)
        self.assertEqual(target.read_bytes(), b"keep\n")

    def test_a_junction_or_other_reparse_point_is_refused_before_it_is_opened(self):
        real_lstat = os.lstat

        def lstat(path, **options):
            found = real_lstat(path, **options)
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_dev=found.st_dev, st_ino=found.st_ino,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with patch("os.lstat", lstat), patch("os.open", side_effect=AssertionError("opened")), \
                self.assertRaises(OSError) as refused:
            system.open_no_follow(self.file, os.O_RDONLY)
        self.assertEqual(refused.exception.errno, errno.ELOOP)

    # Windows lets no file that is open be deleted or replaced, so what the path shows once the file is open
    # is faked: the descriptor stays a real one, for the close the test looks for.
    def test_a_link_put_in_place_while_the_file_opens_is_refused_and_the_descriptor_closed(self):
        self.refused_after_open(lambda found: SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_dev=found.st_dev,
                                                              st_ino=found.st_ino))

    def test_a_file_moved_in_place_while_the_file_opens_is_refused_and_the_descriptor_closed(self):
        self.refused_after_open(lambda found: SimpleNamespace(st_mode=found.st_mode, st_dev=found.st_dev,
                                                              st_ino=found.st_ino + 1))

    def refused_after_open(self, then):
        real_open, real_close, real_lstat, closed, opened = os.open, os.close, os.lstat, [], []

        def open_and_note(*args, **options):
            opened.append(real_open(*args, **options))
            return opened[-1]

        def lstat(path, **options):
            found = real_lstat(path, **options)
            return then(found) if opened else found

        def close(handle):
            closed.append(handle)
            real_close(handle)
        with patch("os.open", open_and_note), patch("os.lstat", lstat), patch("os.close", close), \
                self.assertRaises(OSError) as refused:
            system.open_no_follow(self.file, os.O_RDONLY)
        self.assertEqual(refused.exception.errno, errno.ELOOP)
        self.assertEqual(closed, opened)

    def test_a_folder_is_not_opened_as_a_descriptor(self):
        with self.assertRaises(OSError) as refused:
            system.open_folder(self.root)
        self.assertEqual(refused.exception.errno, errno.ENOSYS)

    def test_a_private_file_is_checked_without_a_user_id(self):
        found = SimpleNamespace(st_mode=stat.S_IFREG | 0o666, st_uid=0)
        with patch.object(os, "getuid", side_effect=AssertionError("getuid"), create=True):
            self.assertTrue(system.private_file(found))
        self.assertFalse(system.private_file(SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_uid=0)))


class MacOSFileTest(unittest.TestCase):
    def test_a_private_file_is_a_plain_file_of_this_user_that_no_one_else_can_write(self):
        mine = os.getuid() if hasattr(os, "getuid") else 0
        with patch.object(system, "WINDOWS", False), patch.object(os, "getuid", lambda: mine, create=True):
            self.assertTrue(system.private_file(SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=mine)))
            self.assertFalse(system.private_file(SimpleNamespace(st_mode=stat.S_IFREG | 0o620, st_uid=mine)))
            self.assertFalse(system.private_file(SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=mine + 1)))
            self.assertFalse(system.private_file(SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=mine)))

    @unittest.skipIf(sys.platform == "win32", "Windows opens no folder as a descriptor")
    def test_a_folder_opens_as_a_descriptor_and_a_link_to_one_only_when_followed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "inner").mkdir()
            (root / "link").symlink_to(root / "inner")
            handle = system.open_folder(root)
            self.addCleanup(os.close, handle)
            os.close(system.open_folder("inner", dir_fd=handle))
            with self.assertRaises(OSError):
                system.open_folder("link", dir_fd=handle)
            os.close(system.open_folder(root / "link", follow=True))


@unittest.skipUnless(sys.platform == "win32", "Windows's own links, junctions and locks")
class OnWindowsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "inner").mkdir()
        self.file = self.root / "inner" / "plain.txt"
        self.file.write_text("plain\n", encoding="utf-8")

    def test_a_planted_symbolic_link_is_refused(self):
        try:
            (self.root / "link.txt").symlink_to(self.file)
        except OSError as error:  # creating one needs Developer Mode or an administrator
            self.skipTest(f"no symbolic link: {error}")
        with self.assertRaises(OSError):
            system.open_no_follow(self.root / "link.txt", os.O_WRONLY | os.O_TRUNC)
        self.assertEqual(self.file.read_text(encoding="utf-8"), "plain\n")

    def test_a_planted_junction_is_refused(self):
        import _winapi
        _winapi.CreateJunction(str(self.root / "inner"), str(self.root / "junction"))
        with self.assertRaises(OSError) as refused:
            system.open_no_follow(self.root / "junction", os.O_RDONLY)
        self.assertEqual(refused.exception.errno, errno.ELOOP)

    def test_every_module_imports_and_init_and_tokens_work(self):
        for name in sorted(file.stem for file in (ROOT / "deck").glob("*.py")):
            if name != "__main__":
                importlib.import_module(f"deck.{name}")
        from deck import config, tokens
        with patch.object(config, "HOME", self.root / "home"):
            self.assertTrue(config.init()[1])
            tokens.write([])
            self.assertEqual(tokens.load(), ([], []))

    def test_a_file_written_through_a_safe_open_keeps_its_line_endings(self):
        with os.fdopen(system.open_no_follow(self.root / "bytes", os.O_WRONLY | os.O_CREAT), "wb") as file:
            file.write(b"a\nb\n")
        self.assertEqual((self.root / "bytes").read_bytes(), b"a\nb\n")

    def test_a_lock_is_seen_held_until_it_is_released(self):
        lock = self.root / "deck.lock"
        with system.locked(lock):
            self.assertTrue(system.lock_held(lock))
        self.assertFalse(system.lock_held(lock))


class FakeKernel:
    """kernel32 as system calls it: jobs by name with their pids, processes with when they began, open handles."""

    def __init__(self, jobs, running):
        self.jobs, self.running = jobs, running
        self.open, self.calls, self.error, self.next = {}, [], 0, 100

    def give(self, key):  # a handle to a job, by its name, or to a process, by its pid
        self.next += 1
        self.open[self.next] = key
        return self.next

    def OpenJobObjectW(self, access, inherit, name):
        return self.give(name) if name in self.jobs else None

    def CreateJobObjectW(self, attributes, name):
        self.calls.append(("create", name))
        self.error = 183 if name in self.jobs else 0  # ERROR_ALREADY_EXISTS: the open one is given
        self.jobs.setdefault(name, set())
        return self.give(name)

    def OpenProcess(self, access, inherit, pid):
        self.error = 87  # ERROR_INVALID_PARAMETER: no such process
        return self.give(pid) if pid in self.running else None

    def AssignProcessToJobObject(self, job, process):
        self.calls.append(("assign", self.open[job], self.open[process]))
        return self.jobs[self.open[job]].add(self.open[process]) or 1

    def NtResumeProcess(self, process):
        return self.calls.append(("resume", self.open[process])) or 0

    def TerminateJobObject(self, job, code):
        self.calls.append(("terminate", self.open[job]))
        return self.jobs[self.open[job]].clear() or 1

    def IsProcessInJob(self, process, job, found):
        found.contents.value = self.open[process] in self.jobs[self.open[job]]
        return 1

    def GenerateConsoleCtrlEvent(self, event, group):
        return self.calls.append(("ctrl-break" if event == 1 else event, group)) or 1

    def QueryInformationJobObject(self, job, kind, info, size, returned):
        info.contents.ActiveProcesses = len(self.jobs[self.open[job]])
        return 1

    def WaitForSingleObject(self, handle, milliseconds):
        return 0x102  # WAIT_TIMEOUT: it still runs

    def GetProcessTimes(self, process, created, *others):
        created.contents.value = self.running[self.open[process]]
        return 1

    def CloseHandle(self, handle):
        del self.open[handle]
        return 1


@unittest.skipIf(sys.platform == "win32", "Windows's own kernel32 is not faked there")
class WindowsGroupTest(unittest.TestCase):
    """The process groups on Windows, where a command runs in a Job Object named after its pid: kernel32 faked."""

    def setUp(self):
        began = (1_765_000_000 + system.EPOCH) * 10**7
        # 40 leads its job; 60's leader ended, and the pid is another process's now, outside the job.
        self.kernel = FakeKernel({system.job_name(40): {40, 41}, system.job_name(60): {61}},
                                 {pid: began for pid in (40, 41, 60, 61, 70)})
        for name, value in (("WINDOWS", True), ("kernel32", lambda: self.kernel),
                            ("last_error", lambda: self.kernel.error)):
            faked = patch.object(system, name, value)
            faked.start()
            self.addCleanup(faked.stop)

    def test_a_stop_breaks_into_the_group_only_while_its_leader_runs_in_the_job_named_after_it(self):
        for pid in (40, 60, 50, 0, -1):  # 50: no such job; 0 would reach every process on the console, the deck's own
            system.end_group(pid, signal.SIGTERM)
        self.assertEqual(self.kernel.calls, [("ctrl-break", 40)])
        self.assertEqual(self.kernel.open, {})

    def test_a_kill_ends_the_whole_job_even_once_its_leader_is_gone(self):
        self.assertTrue(system.group_alive(60))
        system.end_group(60, system.KILL)
        self.assertEqual(self.kernel.calls, [("terminate", system.job_name(60))])
        self.assertEqual([system.group_alive(pid) for pid in (60, 40, 50)], [False, True, False])
        self.assertEqual(self.kernel.open, {})

    def test_a_command_runs_only_once_it_is_in_a_job_of_its_own(self):
        started = []

        class Popen:
            pid = 70

            def __init__(self, args, **options):
                started.append(options)

            def kill(self):
                started.append("killed")

            def wait(self):
                pass
        with patch("subprocess.Popen", Popen):
            system.start_group(["agent"], cwd="here")
            self.assertEqual(started, [{"creationflags": 0x204, "cwd": "here"}])  # suspended, in a new group
            self.assertEqual(self.kernel.calls, [("create", system.job_name(70)), ("assign", system.job_name(70), 70),
                                                 ("resume", 70)])
            # A job by that name still runs what an earlier leader with the pid started: never joined.
            with self.assertRaises(OSError):
                system.start_group(["agent"])
        self.assertEqual(started[-1], "killed")
        self.assertEqual(len(self.kernel.calls), 4)
        self.assertEqual(self.kernel.open, {})

    def test_whether_a_process_runs_and_when_it_began_are_asked_of_windows_never_of_os_kill(self):
        with patch("os.kill", side_effect=AssertionError("os.kill ends the process on Windows, whatever the signal")):
            self.assertEqual([system.alive(40), system.alive(99), system.alive(0)], [True, False, False])
        self.assertEqual((system.began_at(40), system.began_at(99)), (1_765_000_000, None))
        self.assertEqual(self.kernel.open, {})


class RemoveTreeTest(unittest.TestCase):
    """system.remove_tree, with Windows's refusals faked where they are not the system's own: no read-only file is
    removed, nor one that a process still has open."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tree = Path(temp.name) / "tree"
        (self.tree / "objects").mkdir(parents=True)
        (self.tree / "objects" / "ab").write_bytes(b"blob")
        (self.tree / "objects" / "ab").chmod(0o444)  # as git leaves its objects

    def refusing(self, busy=0):
        real, left = os.unlink, [busy]

        def unlink(path, *, dir_fd=None):
            if not os.lstat(path, dir_fd=dir_fd).st_mode & stat.S_IWRITE:
                raise PermissionError(errno.EACCES, "Access is denied", path)
            if left[0]:
                left[0] -= 1
                raise PermissionError(errno.EACCES, "The file is being used by another process", path)
            return real(path, dir_fd=dir_fd)
        return patch("os.unlink", unlink)

    def test_a_read_only_file_is_made_writable_and_one_in_use_tried_again_until_it_is_let_go(self):
        with self.refusing(busy=3):
            system.remove_tree(self.tree)
        self.assertFalse(self.tree.exists())
        system.remove_tree(self.tree)  # one that is not there is nothing to remove

    def test_a_file_in_use_for_longer_than_it_waits_is_an_error(self):
        began = time.monotonic()
        with self.refusing(busy=10**6), self.assertRaises(PermissionError):
            system.remove_tree(self.tree, seconds=0.3)
        self.assertLess(time.monotonic() - began, 3)


# A command that starts a child, which notes its pid once it runs and then waits. A `stubborn` child ignores the
# deck's request to end, SIGTERM or on Windows a Ctrl+Break, as one on a console of its own never gets it.
WITH_CHILD = """import subprocess, sys, time
subprocess.Popen([sys.executable, "-I", "-c", sys.argv[1], *sys.argv[2:]])
time.sleep(60)"""
CHILD = """import os, signal, sys, time
if sys.argv[2] == "stubborn":
    signal.signal(getattr(signal, "SIGBREAK", signal.SIGTERM), signal.SIG_IGN)
with open(sys.argv[1] + ".tmp", "w", encoding="utf-8") as file:
    file.write(str(os.getpid()))
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(60)"""


class CommandEndTest(unittest.TestCase):
    """A command the deck runs is ended with what it started: on a timeout, when the deck stops, and when the app
    server is shut down. Real processes, on Windows as on macOS."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.marker = Path(temp.name) / "child"
        self.addCleanup(tools.STOPPING.clear)

    def command(self, how="plain"):
        return [sys.executable, "-I", "-c", WITH_CHILD, CHILD, str(self.marker), how]

    def child(self):
        deadline = time.monotonic() + 10
        while not self.marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        return int(self.marker.read_text(encoding="utf-8"))

    def assert_ended(self, pid):
        deadline = time.monotonic() + 5
        while system.alive(pid) and time.monotonic() < deadline:  # once ended, its new parent reaps it
            time.sleep(0.05)
        self.assertFalse(system.alive(pid))

    def test_a_timeout_ends_the_command_and_the_child_it_started(self):
        with self.assertRaises(tools.Hold):
            tools.run(self.command(), timeout=3)
        self.assert_ended(self.child())

    def test_stopping_the_deck_ends_the_command_and_the_child_it_started(self):
        ended = []

        def run():
            try:
                tools.run(self.command(), timeout=60)
            except tools.Stopping:
                ended.append(True)
        runner = threading.Thread(target=run)
        runner.start()
        child = self.child()
        tools.stop_children(grace=2)
        runner.join(10)
        self.assertEqual(ended, [True])
        self.assert_ended(child)

    def test_shutting_the_app_server_down_ends_a_child_that_outlives_it(self):
        server = system.start_group(self.command("stubborn"), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.addCleanup(system.end_group, server.pid, system.KILL)
        child = self.child()
        tools.end_app_server(server, [])
        self.assertIsNotNone(server.returncode)
        self.assert_ended(child)
