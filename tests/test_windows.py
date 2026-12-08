"""The deck on Windows: here with Windows's own calls faked, and on Windows itself with its real links,
junctions and locks."""

import errno
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from deck import system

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
        self.file.write_text("plain\n", encoding="utf-8")
        windows = patch.object(system, "WINDOWS", True)
        windows.start()
        self.addCleanup(windows.stop)

    def test_a_plain_file_opens(self):
        with os.fdopen(system.open_no_follow(self.file, os.O_RDONLY), "rb") as file:
            self.assertEqual(file.read(), b"plain\n")

    def test_a_symbolic_link_is_refused_before_it_is_opened(self):
        (self.root / "link").symlink_to(self.file)
        with patch("os.open", side_effect=AssertionError("opened")), self.assertRaises(OSError):
            system.open_no_follow(self.root / "link", os.O_WRONLY | os.O_TRUNC)
        self.assertEqual(self.file.read_text(encoding="utf-8"), "plain\n")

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

    def test_a_link_put_in_place_while_the_file_opens_is_refused_and_the_descriptor_closed(self):
        self.refused_after_open(lambda: (self.file.unlink(), self.file.symlink_to(self.root / "elsewhere")))

    def test_a_file_moved_in_place_while_the_file_opens_is_refused_and_the_descriptor_closed(self):
        other = self.root / "other.txt"
        other.write_text("other\n", encoding="utf-8")
        self.refused_after_open(lambda: other.replace(self.file))

    def refused_after_open(self, swap):
        real_open, real_close, closed = os.open, os.close, []

        def open_then_swap(*args, **options):
            handle = real_open(*args, **options)
            swap()
            return handle

        def close(handle):
            closed.append(handle)
            real_close(handle)
        with patch("os.open", open_then_swap), patch("os.close", close), self.assertRaises(OSError):
            system.open_no_follow(self.file, os.O_RDONLY)
        self.assertEqual(len(closed), 1)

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
        with self.assertRaises(OSError):
            system.open_no_follow(self.root / "junction", os.O_RDONLY)
        with self.assertRaises(OSError):
            system.open_folder(self.root / "junction")

    def test_a_file_written_through_a_safe_open_keeps_its_line_endings(self):
        with os.fdopen(system.open_no_follow(self.root / "bytes", os.O_WRONLY | os.O_CREAT), "wb") as file:
            file.write(b"a\nb\n")
        self.assertEqual((self.root / "bytes").read_bytes(), b"a\nb\n")

    def test_a_lock_is_seen_held_until_it_is_released(self):
        lock = self.root / "deck.lock"
        with system.locked(lock):
            self.assertTrue(system.lock_held(lock))
        self.assertFalse(system.lock_held(lock))
