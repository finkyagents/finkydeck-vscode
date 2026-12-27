"""The deck on Windows: here with Windows's own calls faked, and on Windows itself with its real links,
junctions and locks."""

import ast
import contextlib
import ctypes
import errno
import importlib
import json
import os
import re
import shutil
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

from support import fake_command
from windows_gaps import skip_gaps

from deck import __main__ as cli
from deck import config, github, redact, system, tokens, tools, turns

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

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
kept = []  # advapi32 is not here: note which files would be made, then kept, the user's alone
def keep(path, *rest, dir_fd=None):
    kept.append(pathlib.Path(path).name.split(".")[0])
    return os.open(path, *rest) if rest else None
system.keep_to_user, system.create_private, system.private_folder = keep, keep, lambda path: None
system.user_alone = lambda handle: True
system.job_alive = lambda name: False  # nor are Windows's jobs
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
done["kept"] = kept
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
                                                   "lock byte": [2**31 - 1], "tokens": [[], []], "link": "refused",
                                                   "kept": ["config", "token"]})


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

    def test_a_private_file_is_checked_by_its_access_list_without_a_user_id(self):
        found = SimpleNamespace(st_mode=stat.S_IFREG | 0o666, st_uid=0)
        with patch.object(os, "getuid", side_effect=AssertionError("getuid"), create=True), \
                patch.object(system, "user_alone", side_effect=lambda handle: handle == 3):
            self.assertTrue(system.private_file(found, 3))
            self.assertFalse(system.private_file(found, 4))  # someone else may reach it
            self.assertFalse(system.private_file(found))
            self.assertFalse(system.private_file(SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_uid=0), 3))


HOSTILE = 'a "quoted" 100% ^caret & echo pwned | more'  # all that cmd.exe reads as syntax of its own
# The launcher npm writes for a package's command, as its cmd-shim writes it
NPM_LAUNCHER = """@ECHO off\r
GOTO start\r
:find_dp0\r
SET dp0=%~dp0\r
EXIT /b\r
:start\r
SETLOCAL\r
CALL :find_dp0\r
\r
IF EXIST "%dp0%\\node.exe" (\r
  SET "_prog=%dp0%\\node.exe"\r
) ELSE (\r
  SET "_prog=node"\r
  SET PATHEXT=%PATHEXT:;.JS;=;%\r
)\r
\r
endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\{script}" %*\r
"""


def package_script(folder, script):
    """Write the script the npm launcher in `folder` starts, `script` as the launcher names it."""
    path = folder / script  # one name with backslashes off Windows, as the deck reads it there
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


class LauncherTest(unittest.TestCase):
    """How the deck starts a program it found on PATH: on Windows a .cmd launcher runs through cmd.exe, which reads
    its line for syntax of its own, twice, since the launcher hands its arguments on with %*."""

    COMSPEC = r"C:\Windows\system32\cmd.exe"
    CODE = r"C:\Tools=Dev\VS Code\bin\code.cmd"
    START = f'"{COMSPEC}" /d /e:on /v:off /s /c'

    def test_a_program_that_is_no_launcher_starts_as_it_is(self):
        for windows, found in ((False, "/usr/local/bin/code"), (False, "/opt/x/code.cmd"), (True, r"C:\VS\Code.exe"),
                               (True, "deck-no-such-program")):  # a bare name PATH has no file for
            with patch.object(system, "WINDOWS", windows):
                self.assertEqual(system.startable([found, "--force", 'a "b" & c']), [found, "--force", 'a "b" & c'])

    def test_a_cmd_launcher_runs_through_cmd_exe_quoted_whole_and_with_every_argument_escaped_twice(self):
        """cmd.exe ends a command's name at a space or an =, outside quotes, and its own defaults may turn command
        extensions off, which the launcher's %~dp0 needs, or delayed expansion on, which reads ! and ^ once more."""
        with patch.object(system, "WINDOWS", True), patch.dict(os.environ, {"COMSPEC": self.COMSPEC}):
            line = system.startable([self.CODE, "--force", 'a "b" & 100%', "end\\"])
            self.assertEqual(system.startable([self.CODE.replace(".cmd", ".BAT")]),
                             f'{self.START} ""C:\\Tools=Dev\\VS Code\\bin\\code.BAT""')
        self.assertEqual(line, f'{self.START} ""C:\\Tools=Dev\\VS Code\\bin\\code.cmd" '
                               '^^^"--force^^^" '
                               '^^^"a^^^ \\^^^"b\\^^^"^^^ ^^^&^^^ 100^^^%^^^" '
                               '^^^"end\\\\^^^""')

    def test_on_windows_a_command_is_the_launcher_in_a_folder_path_lists_never_the_script_beside_it_or_the_working_folder(self):
        """VS Code keeps a shell script, code, beside its launcher code.cmd, and Windows would start a code.cmd from the
        working folder before one on PATH."""
        with tempfile.TemporaryDirectory() as root:
            listed, here, elsewhere = (Path(root) / name for name in ("VS Code", "here", "elsewhere"))
            for folder in (listed, here, elsewhere):
                folder.mkdir()
            for script in (listed / "code", listed / "code.cmd", here / "code.cmd"):
                script.write_text("@echo off\n", encoding="utf-8")
                script.chmod(0o755)
            with patch.object(system, "WINDOWS", True), contextlib.chdir(here):
                with patch.dict(os.environ, {"PATH": f"{elsewhere};;{listed}", "PATHEXT": ".com;.exe;.bat;.cmd;.ps1"}):
                    self.assertEqual(system.program("code"), str(listed / "code.cmd"))
                with patch.dict(os.environ, {"PATH": str(elsewhere), "PATHEXT": ".com;.exe;.bat;.cmd"}):
                    self.assertIsNone(system.program("code"))
                with patch.dict(os.environ, {"PATH": str(listed)}):
                    os.environ.pop("PATHEXT", None)
                    self.assertEqual(system.program("code"), str(listed / "code.cmd"))

    def test_a_percent_in_the_launcher_s_path_reaches_cmd_exe_as_one_that_names_no_variable(self):
        """cmd.exe puts a variable's value in place of %NAME%, inside quotes too: %cd:~,% names none of a folder's own,
        and cmd.exe gives it as nothing, so each % of the path comes through as it is."""
        with patch.object(system, "WINDOWS", True), patch.dict(os.environ, {"COMSPEC": self.COMSPEC}):
            line = system.startable([r"C:\Users\%USERNAME%\bin\code.cmd", "--force"])
        self.assertEqual(line, f'{self.START} ""C:\\Users\\%%cd:~,%USERNAME%%cd:~,%\\bin\\code.cmd" ^^^"--force^^^""')

    def test_on_windows_a_quoted_folder_on_path_is_one_folder_even_with_a_semicolon_in_it(self):
        """Windows reads a quoted entry of PATH as one folder, without its quotes, and one with a semicolon needs them."""
        with tempfile.TemporaryDirectory() as root:
            semicolon, spaced = Path(root) / "VS;Code", Path(root) / "VS Code"
            for folder in (semicolon, spaced):
                folder.mkdir()
                (folder / "code.cmd").write_text("@echo off\n", encoding="utf-8")
            with patch.object(system, "WINDOWS", True), patch.dict(os.environ, {"PATHEXT": ".exe;.cmd"}):
                with patch.dict(os.environ, {"PATH": f'{Path(root) / "elsewhere"};"{semicolon}";{spaced}'}):
                    self.assertEqual(system.program("code"), str(semicolon / "code.cmd"))
                with patch.dict(os.environ, {"PATH": f'"{spaced}"'}):
                    self.assertEqual(system.program("code"), str(spaced / "code.cmd"))

    def test_a_folder_on_path_that_cannot_be_looked_into_is_passed_over(self):
        with tempfile.TemporaryDirectory() as root:
            blocked, listed = Path(root) / "blocked", Path(root) / "VS Code"
            listed.mkdir()
            (listed / "code.cmd").write_text("@echo off\n", encoding="utf-8")
            real = os.stat

            def stat_(path, *args, **kwargs):
                if str(path).startswith(str(blocked)):
                    raise PermissionError(errno.EACCES, "Access is denied", str(path))
                return real(path, *args, **kwargs)

            with patch.object(system, "WINDOWS", True), patch("os.stat", stat_), \
                    patch.dict(os.environ, {"PATH": f"{blocked};{listed}", "PATHEXT": ".exe;.cmd"}):
                self.assertEqual(system.program("code"), str(listed / "code.cmd"))

    def test_an_agent_npm_installed_is_the_copy_the_deck_starts_and_npm_updates_it(self):
        """npm puts a shell script `codex` beside its codex.cmd, which Python 3.12.0's shutil.which takes."""
        with tempfile.TemporaryDirectory() as npm:
            folder = Path(npm)
            script = r"node_modules\@openai\codex\bin\codex.js"
            (folder / "codex").write_text("#!/bin/sh\n", encoding="utf-8")
            (folder / "codex").chmod(0o755)
            (folder / "codex.cmd").write_text(NPM_LAUNCHER.format(script=script), encoding="utf-8", newline="")
            (folder / "node.exe").write_text("", encoding="utf-8")
            package_script(folder, script)
            with patch.object(system, "WINDOWS", True), patch.dict(os.environ, {"PATH": npm, "PATHEXT": ".exe;.cmd"}), \
                    patch("shutil.which", lambda name: str(folder / name)), \
                    patch("deck.tools.exit_says", return_value=True), patch("deck.tools.version", return_value="0.100.0"):
                found = tools.agents(("codex",))["codex"]
                self.assertEqual(found["path"], str(folder / "codex.cmd"))
                row = cli.agent_check("codex", found, ["the deck's reviewer"])
            self.assertEqual((row["ok"], row["fix"]), (False, "npm install -g @openai/codex@latest"))

    def test_a_new_copy_of_an_npm_package_is_another_copy_behind_the_same_launcher(self):
        with tempfile.TemporaryDirectory() as npm:
            folder = Path(npm)
            (folder / "codex.cmd").write_text(NPM_LAUNCHER.format(script="codex.js"), encoding="utf-8", newline="")
            (folder / "node.exe").write_text("", encoding="utf-8")
            (folder / "codex.js").write_text("new", encoding="utf-8")
            with patch.object(system, "WINDOWS", True):
                first = system.copy_at(str(folder / "codex.cmd"))
                self.assertEqual(system.copy_at(str(folder / "codex.cmd")), first)
                (folder / "codex.js").write_text("older", encoding="utf-8")
                self.assertNotEqual(system.copy_at(str(folder / "codex.cmd")), first)

    def test_a_bare_name_starts_the_file_path_finds_and_an_npm_launcher_starts_its_script_with_node(self):
        """npm installs Codex and Copilot as .cmd launchers alone, which Windows does not start by a bare name. The
        launcher only hands its arguments to node and its package's script, so those start in its place and no
        cmd.exe reads the prompt."""
        with tempfile.TemporaryDirectory() as root:
            npm, tools_, node = (Path(root) / name for name in ("npm", "tools", "node"))
            for folder in (npm, tools_, node):
                folder.mkdir()
            script = r"node_modules\@openai\codex\bin\codex.js"
            (npm / "codex.cmd").write_text(NPM_LAUNCHER.format(script=script), encoding="utf-8", newline="")
            package_script(npm, script)
            (tools_ / "gh.exe").write_text("", encoding="utf-8")
            (tools_ / "other.cmd").write_text('@"%~dp0other.exe" %*\n', encoding="utf-8")
            (node / "node.exe").write_text("", encoding="utf-8")
            with patch.object(system, "WINDOWS", True), \
                    patch.dict(os.environ, {"PATH": f"{npm};{tools_};{node}", "PATHEXT": ".exe;.cmd", "COMSPEC": self.COMSPEC}):
                self.assertEqual(system.startable(["codex", "exec", HOSTILE]),
                                 [str(node / "node.exe"), str(npm / script), "exec", HOSTILE])
                (npm / "node.exe").write_text("", encoding="utf-8")  # npm's own node, which the launcher prefers
                self.assertEqual(system.startable(["codex"])[0], str(npm / "node.exe"))
                self.assertEqual(system.startable(["gh", "auth"]), [str(tools_ / "gh.exe"), "auth"])
                self.assertEqual(system.startable(["other", "%x%"]),
                                 f'{self.START} ""{tools_ / "other.cmd"}" ^^^"^^^%x^^^%^^^""')
                self.assertEqual(system.startable(["missing", "go"]), ["missing", "go"])

    def test_only_npm_s_plain_node_launcher_starts_its_script_with_node_and_any_other_stays_a_launcher(self):
        """npm's launcher may set variables, pass node flags or start another program for a package's script: starting
        the script with node alone would drop them, so such a launcher runs as it is. npm's newer launcher, which
        sets PATHEXT on its last line, is the plain one too."""
        script = r"node_modules\@openai\codex\bin\codex.js"
        plain = NPM_LAUNCHER.format(script=script)
        newer = plain.replace("  SET PATHEXT=%PATHEXT:;.JS;=;%\r\n", "").replace(
            '& "%_prog%"', '& set PATHEXT=%PATHEXT:;.JS;=;% & "%_prog%"')
        wrappers = {"node flags": plain.replace('"%_prog%"  "', '"%_prog%" --max-old-space-size=4096 "'),
                    "variables": plain.replace("CALL :find_dp0\r\n", "CALL :find_dp0\r\n@SET NODE_ENV=production\r\n"),
                    "another program": plain.replace("node.exe", "bun.exe").replace('"_prog=node"', '"_prog=bun"'),
                    "a step before": plain.replace("endLocal &", "CALL \"%dp0%\\setup.cmd\"\r\nendLocal &")}
        with tempfile.TemporaryDirectory() as root:
            npm = Path(root)
            (npm / "node.exe").write_text("", encoding="utf-8")
            package_script(npm, script)
            with patch.object(system, "WINDOWS", True), \
                    patch.dict(os.environ, {"PATH": root, "PATHEXT": ".exe;.cmd", "COMSPEC": self.COMSPEC}):
                for text in (plain, newer):
                    (npm / "codex.cmd").write_text(text, encoding="utf-8", newline="")
                    self.assertEqual(system.startable(["codex", "go"]), [str(npm / "node.exe"), str(npm / script), "go"])
                for kind, text in wrappers.items():
                    (npm / "codex.cmd").write_text(text, encoding="utf-8", newline="")
                    self.assertEqual(system.startable(["codex", "go"]), f'{self.START} ""{npm / "codex.cmd"}" ^^^"go^^^""', kind)

    def test_a_line_break_cmd_exe_would_end_the_line_at_is_refused_without_quoting_the_argument(self):
        with patch.object(system, "WINDOWS", True), self.assertRaisesRegex(ValueError, "line break") as refused:
            system.startable([self.CODE, "--profile", "secret\nplan"])
        self.assertNotRegex(str(refused.exception), "secret|plan")

    def test_vs_code_keeps_its_profiles_in_each_system_s_own_folder(self):
        with patch.object(system, "WINDOWS", True), patch.dict(os.environ, {"APPDATA": r"C:\Users\a\AppData\Roaming"}):
            self.assertEqual(system.vscode_storage(),
                             Path(r"C:\Users\a\AppData\Roaming") / "Code" / "User" / "globalStorage" / "storage.json")
        with patch.object(system, "WINDOWS", False), patch.object(sys, "platform", "darwin"):
            self.assertEqual(system.vscode_storage(),
                             Path.home() / "Library" / "Application Support" / "Code" / "User" / "globalStorage" / "storage.json")


class AgentCopyTest(unittest.TestCase):
    """Which copy of an agent the deck starts on Windows when PATH has more than one: a prompt has line breaks, which
    a launcher run through cmd.exe cannot be given. VS Code puts such a copilot.bat first on its terminals' PATH."""

    PROMPT = f"--prompt=The secret plan\n\n{HOSTILE}\nlast line\n"
    SCRIPT = r"node_modules\@github\copilot\npm-loader.js"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(system, "WINDOWS", True))
        self.enterContext(patch.dict(os.environ, {"PATHEXT": ".COM;.EXE;.BAT;.CMD", "COMSPEC": LauncherTest.COMSPEC}))
        self.bat = self.put("vscode", "copilot.BAT", '@powershell -File "%~dp0copilot.ps1" %*\r\n')
        self.put("vscode", "copilot", "#!/bin/sh\n")

    def put(self, folder, name, text=""):
        path = self.root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
        return str(path)

    def npm(self):
        package_script(self.root / "npm", self.SCRIPT)
        return self.put("npm", "copilot.CMD", NPM_LAUNCHER.format(script=self.SCRIPT))

    def path(self, *folders):
        return patch.dict(os.environ, {"PATH": ";".join(str(self.root / folder) for folder in folders)})

    def test_a_program_or_an_npm_launcher_later_on_path_starts_in_place_of_a_launcher_that_needs_cmd_exe(self):
        exe, npm, node = self.put("winget", "copilot.EXE"), self.npm(), self.put("node", "node.EXE")
        by_node = [node, str(self.root / "npm" / self.SCRIPT)]
        for folders, found, starts in ((("vscode", "winget", "npm", "node"), exe, [exe]),
                                       (("vscode", "npm", "winget", "node"), npm, by_node),
                                       (("npm", "vscode", "winget"), exe, [exe])):  # no node for the npm launcher
            with self.subTest(folders=folders), self.path(*folders):
                self.assertEqual(system.program("copilot"), found)
                self.assertEqual(system.startable(["copilot", self.PROMPT]), [*starts, self.PROMPT])
                self.assertEqual(tools.unfit("copilot"), "")

    def test_an_npm_launcher_whose_script_is_gone_is_passed_over_and_named_when_there_is_no_other(self):
        npm, node, exe = self.npm(), self.put("node", "node.EXE"), self.put("winget", "copilot.EXE")
        script = self.root / "npm" / self.SCRIPT
        script.unlink()
        with self.path("npm", "winget", "node"):
            self.assertEqual(system.startable(["copilot", self.PROMPT]), [exe, self.PROMPT])
        with self.path("npm", "node"):
            held = tools.unfit("copilot")
            for words in (npm, "script that is not there"):
                self.assertIn(words, held)
            self.assertNotIn("needs node", held)
            script.write_text("", encoding="utf-8")
            self.assertEqual(system.startable(["copilot", self.PROMPT])[0], node)

    def test_a_copy_found_through_a_relative_folder_of_path_is_named_from_the_deck_s_folder(self):
        """A turn's waiter runs in another folder than the deck, from where a relative name leads elsewhere."""
        exe, node = self.put("winget", "copilot.EXE"), self.put("node", "node.EXE")
        self.npm()
        with contextlib.chdir(self.root):
            here = Path.cwd()
            for folders, starts in ((("winget",), [exe]),
                                    (("npm", "node"), [node, str(self.root / "npm" / self.SCRIPT)])):
                with self.subTest(folders=folders), patch.dict(os.environ, {"PATH": ";".join(folders)}):
                    self.assertEqual(system.startable(["copilot", self.PROMPT]),
                                     [*(str(here / Path(file).relative_to(self.root)) for file in starts), self.PROMPT])

    def test_a_command_given_no_prompt_is_still_the_first_one_on_path(self):
        first = self.put("vscode", "code.CMD", "@echo off\r\n")
        self.put("winget", "code.EXE")
        with self.path("vscode", "winget"):
            self.assertEqual(system.program("code"), first)

    def test_a_node_that_is_itself_a_launcher_does_not_hide_the_node_after_it(self):
        self.npm()
        self.put("shims", "node.CMD", "@echo off\r\n")
        with self.path("npm", "shims"):
            self.assertIn("node", tools.unfit("copilot"))
        node = self.put("node", "node.EXE")
        with self.path("npm", "shims", "node"):
            self.assertEqual(system.startable(["copilot", self.PROMPT])[0], node)

    def test_the_version_and_the_sign_in_are_read_from_the_copy_a_turn_starts(self):
        exe, asked = self.put("winget", "codex.EXE"), []
        self.put("vscode", "codex.BAT", "@echo off\r\n")

        def ran(args, **_):
            asked.append(args)
            return subprocess.CompletedProcess(args, 0, "codex-cli 9.9.9", "")
        with self.path("vscode", "winget"), patch("deck.tools.spawn", ran), patch("deck.system.run", ran):
            found = tools.agents(("codex",))["codex"]
            tools.status_says("codex", {})
        self.assertEqual(found, {"path": exe, "signed_in": True, "version": "9.9.9"})
        self.assertEqual({args[0] for args in asked}, {exe})

    def only_a_launcher(self):
        """Each way PATH may hold no copy that takes a prompt: the copy found, and what its reason names."""
        npm = self.npm()
        for folders, found, reason in ((("vscode",), self.bat, "cmd.exe"), (("npm",), npm, "node")):
            with self.path(*folders):
                yield found, reason

    def test_setup_names_the_only_launcher_why_it_cannot_work_and_what_installs_one_that_can(self):
        for found, reason in self.only_a_launcher():
            with patch("deck.tools.spawn", side_effect=AssertionError("ran")):  # what it would say changes nothing
                agent = tools.agents(("copilot",))["copilot"]
            self.assertEqual(agent, {"path": found, "signed_in": None, "version": ""})
            row = cli.agent_check("copilot", agent, ["the deck's worker"])
            self.assertEqual((row["ok"], row["fix"], row["version"]), (False, system.INSTALL["copilot"], ""))
            self.assertEqual(row["label"], "Agent copilot: found, but it cannot work or review")
            for words in (found, reason, "the deck's worker"):
                self.assertIn(words, row["detail"])
            unused = cli.agent_check("copilot", agent, [])
            self.assertEqual((unused["ok"], unused.get("warn"), unused["fix"]), (True, True, system.INSTALL["copilot"]))

    def test_a_first_config_names_no_agent_that_cannot_be_given_a_prompt(self):
        with self.path("vscode"), patch.object(config, "HOME", self.root / "home"):
            self.assertEqual(cli.first_run_roles(), {})

    def test_a_task_is_held_before_it_starts_in_the_words_setup_has(self):
        for found, reason in self.only_a_launcher():
            held = tools.outdated("copilot")
            row = cli.agent_check("copilot", {"path": found, "signed_in": None, "version": ""}, ["the deck's worker"])
            self.assertTrue(held.startswith(row["detail"].partition("; ")[0]), held)
            for words in (found, reason, f"`{system.INSTALL['copilot']}`", "then Retry"):
                self.assertIn(words, held)
            self.assertIn("then answer again", tools.outdated("copilot", then="answer again"))

    def test_a_command_that_cannot_start_names_the_launcher_and_no_word_of_the_prompt(self):
        for found, reason in self.only_a_launcher():
            with patch("deck.tools.spawn", side_effect=AssertionError("ran")), self.assertRaises(tools.Hold) as held:
                tools.run(["copilot", "-p", self.PROMPT], shown="copilot -p")
            for words in (found, reason):
                self.assertIn(words, str(held.exception))
            self.assertNotRegex(str(held.exception), "secret|plan|pwned|last line")


class MacOSFileTest(unittest.TestCase):
    def test_a_private_file_is_a_plain_file_of_this_user_that_no_one_else_can_write(self):
        mine = os.getuid() if hasattr(os, "getuid") else 0
        with patch.object(system, "WINDOWS", False), patch.object(os, "getuid", lambda: mine, create=True):
            self.assertTrue(system.private_file(SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=mine)))
            self.assertFalse(system.private_file(SimpleNamespace(st_mode=stat.S_IFREG | 0o620, st_uid=mine)))
            self.assertFalse(system.private_file(SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=mine + 1)))
            self.assertFalse(system.private_file(SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=mine)))

    def test_a_folder_opens_as_a_descriptor_and_a_link_to_one_only_when_followed(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "inner").mkdir()
        (root / "link").symlink_to(root / "inner", target_is_directory=True)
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
        self.file.write_bytes(b"plain\n")  # write_text would end the line with CRLF on Windows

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

    def test_each_deck_item_is_written_read_replaced_and_deleted_in_credential_manager_apart_from_the_other(self):
        pair, key = '{"access": "a", "refresh": "r"}', "\n".join(["MIIEowIBAAKCAQEA" * 4] * 26) + "\n"  # a 2048-bit key's size
        items, account = {github.KEYCHAIN: (pair, pair.replace('"a"', '"b"')), github.APP_KEYCHAIN: (key, key[::-1])}, \
            f"finkydeck-test-{os.getpid()}"  # an account no deck home or App has
        for service in items:
            self.addCleanup(system.keychain_delete, service, account)
        kept = {service: None for service in items}
        with patch("os.open", side_effect=AssertionError("a file was opened")):
            oauth, app = items
            # each in turn, so the other is there unchanged; each deleted while the other is kept
            for step, service, at in [("write", name, 0) for name in items] + [("write", name, 1) for name in items] + \
                    [("delete", oauth, None), ("write", oauth, 0), ("delete", app, None), ("delete", oauth, None)]:
                if step == "write":
                    system.keychain_write(service, account, items[service][at])
                else:
                    system.keychain_delete(service, account)
                kept[service] = None if at is None else items[service][at]
                with self.subTest(step=step, service=service, at=at):
                    self.assertEqual({name: system.keychain_read(name, account, lines=True) for name in items}, kept)
            system.keychain_delete(github.KEYCHAIN, account)  # nothing kept: nothing to drop

    def test_deck_log_moves_aside_twice_while_the_deck_s_output_and_error_are_on_it(self):
        # The second move is the one a handle opened without sharing deletion would refuse: the deck's output and
        # error were put on the deck.log the first one opened.
        path, output = self.root / "deck.log", [os.open(os.devnull, os.O_WRONLY) for _ in range(2)]
        for handle in output:
            self.addCleanup(os.close, handle)
        log = redact.Log(path, max_bytes=20, fds=tuple(output))
        for number in range(4):
            log.write(f"line {number} of the log\n")
            os.write(output[number % 2], f"output {number}\n".encode())
        log.close()
        self.assertEqual([(self.root / name).read_text(encoding="utf-8") for name in ("deck.log", "deck.log.1", "deck.log.2")],
                         ["line 3 of the log\noutput 3\n", "line 2 of the log\noutput 2\n", "line 1 of the log\noutput 1\n"])
        self.assertTrue(system.user_alone(path), system.access_list(path))

    def test_a_file_open_to_be_moved_is_renamed_and_read_while_it_is_open_and_locked_and_is_never_written_through(self):
        with open(self.file, "rb", opener=system.open_to_move) as held:
            system.lock_now(held.fileno())
            self.file.replace(self.root / "placed")
            self.assertTrue(system.lock_held(self.root / "placed"))
            self.assertEqual((self.root / "placed").read_bytes(), b"plain\n")
            with self.assertRaises(OSError):
                os.write(held.fileno(), b"other")
            system.release_lock(held.fileno())
        self.assertFalse(system.lock_held(self.root / "placed"))

    def test_the_deck_home_and_token_hash_grant_no_one_else_access(self):
        home = self.root / "home"
        with patch.object(config, "HOME", home):
            tokens.write([])
        for path in (home, home / tokens.FILE):
            with self.subTest(path=path.name):
                self.assert_the_users_alone(path)

    def test_a_home_there_already_that_others_may_reach_is_made_the_users_alone_with_what_it_holds(self):
        home = self.root / "inner"  # made as a plain folder is, inheriting the temporary folder's list
        self.assertFalse(system.user_alone(home, folder=True), system.access_list(home))
        # a list of the file's own, that the folder's does not replace, letting everyone read it
        subprocess.run(["icacls", str(self.file), "/inheritance:r", "/grant:r", "*S-1-1-0:R"], check=True,
                       capture_output=True)
        with patch.object(config, "HOME", home):
            tokens.write([])
            self.assertEqual(tokens.load(), ([], []))
        self.assertTrue(system.user_alone(home, folder=True), system.access_list(home))
        self.assertTrue(system.user_alone(self.file), system.access_list(self.file))

    def test_a_token_hash_that_others_may_reach_is_refused(self):
        (self.root / tokens.FILE).write_text('{"pairs": []}\n', encoding="utf-8")
        with patch.object(config, "HOME", self.root), self.assertRaisesRegex(ValueError, "only you"):
            tokens.load()

    def test_a_private_file_made_where_others_may_reach_is_the_users_alone(self):
        config.write_private(self.root / "inner" / "secret", "text")
        self.assert_the_users_alone(self.root / "inner" / "secret")

    def assert_the_users_alone(self, path):
        """The user owns `path`, and its list, inheriting nothing from the folders above, has the user's entry alone;
        each account as its SID, as Windows writes some by an alias, such as LA for a CI runner's user."""
        owner, listed = system.owned_list(path)
        self.assertEqual(owner, system.user_sid(), listed)
        self.assertTrue(listed.startswith("D:P"), listed)
        self.assertEqual([(kind, system.full_sid(who)) for kind, who in system.ENTRY.findall(listed)],
                         [("A", system.user_sid())], listed)


@unittest.skipUnless(sys.platform == "win32", "Windows's own handles")
class HeldFolderTest(unittest.TestCase):
    """What Windows itself does with a folder the deck holds, which no fake can show."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.work = self.root / "above" / "steps" / "work"
        self.work.mkdir(parents=True)
        (self.work / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        self.moved = self.root / "moved"

    def hold(self):
        handle = system.open_folder(self.root / "above", follow=True)
        for name in ("steps", "work"):
            handle = system.inner_folder(handle, name)
        return handle

    def test_a_folder_held_and_each_one_above_it_cannot_be_renamed_or_deleted_until_it_is_closed(self):
        handle = self.hold()
        try:
            for folder in (self.work, self.work.parent, self.work.parent.parent):
                with self.subTest(folder.name):
                    for replace in (folder.rename, folder.replace):
                        self.assertRaises(PermissionError, replace, self.moved)
            (self.work / ".git").unlink()
            self.assertRaises(PermissionError, self.work.rmdir)  # empty, and still not removed
        finally:
            system.close_folder(handle)
        self.work.parent.parent.rename(self.moved)

    def test_one_open_handle_below_stops_a_rename_of_the_folders_above_it(self):
        handle = system.open_folder(self.work)  # only the last folder is held
        try:
            for folder in (self.work.parent, self.work.parent.parent):
                self.assertRaises(PermissionError, folder.rename, self.moved)
        finally:
            system.close_folder(handle)

    def test_files_in_the_folder_held_can_still_be_made_renamed_and_deleted(self):
        handle = self.hold()
        try:
            (self.work / "new.tmp").write_text("x", encoding="utf-8")
            (self.work / "new.tmp").replace(self.work / "new")
            (self.work / "inner").mkdir()
            (self.work / "inner").rename(self.work / "other")
            self.assertEqual(sorted(system.names_in(handle)), [".git", "new", "other"])
            system.unlink_in("new", handle)
            self.assertFalse((self.work / "new").exists())
            with self.assertRaises(PermissionError):
                system.unlink_in("other", handle)
        finally:
            system.close_folder(handle)

    def test_a_command_runs_in_the_folder_and_cannot_empty_it_meanwhile(self):
        handle = self.hold()
        try:
            with system.running_in(handle, self.root) as (cwd, passed):
                shown = subprocess.run(system.in_folder(handle, [sys.executable, "-c", "import os; print(os.getcwd())"]), cwd=cwd,
                                       pass_fds=passed, capture_output=True, text=True, encoding="utf-8", check=True).stdout
                self.assertTrue(Path(shown.strip()).samefile(self.work))
                self.assertFalse(cwd.startswith("\\\\"), cwd)
                self.assertRaises(PermissionError, (self.work / ".git").unlink)  # so it is never empty, and no junction
        finally:
            system.close_folder(handle)
        (self.work / ".git").unlink()

    def test_a_file_reached_through_a_junction_made_of_the_parent_is_refused(self):
        import _winapi
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "a.txt").write_text("not yours", encoding="utf-8")
        _winapi.CreateJunction(str(elsewhere), str(self.work / "junction"))
        handle, real = self.hold(), system.path_in
        try:
            with patch.object(system, "path_in", lambda folder, name: real(folder, "junction") + "\\" + name):
                for call in (lambda: system.open_no_follow("a.txt", os.O_RDONLY, dir_fd=handle),
                             lambda: system.unlink_in("a.txt", handle)):
                    with self.assertRaises(OSError) as refused:
                        call()
                    self.assertEqual(refused.exception.errno, errno.ELOOP)
        finally:
            system.close_folder(handle)
        self.assertEqual((elsewhere / "a.txt").read_text(encoding="utf-8"), "not yours")

    def test_a_file_being_deleted_cannot_be_moved_out_of_the_folder_first(self):
        (self.work / "a.txt").write_text("yours", encoding="utf-8")
        handle, real, moved = self.hold(), system.refuse_outside, []

        def checked(opened, folder):  # found in the folder, then moved away before it is deleted, if Windows lets it
            real(opened, folder)
            with contextlib.suppress(PermissionError):
                (self.work / "a.txt").rename(self.moved)
                moved.append(self.moved)

        try:
            with patch.object(system, "refuse_outside", checked):
                system.unlink_in("a.txt", handle)
        finally:
            system.close_folder(handle)
        self.assertEqual((moved, (self.work / "a.txt").exists(), self.moved.exists()), ([], False, False))

    def test_a_command_starts_in_no_path_windows_would_read_as_another_folder(self):
        # Without the prefix Windows drops a name's trailing dot: work. would be read as work, the folder beside it
        dotted = Path("\\\\?\\" + str(self.work) + ".")
        dotted.mkdir()
        (dotted / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        self.addCleanup(dotted.rmdir)
        self.addCleanup((dotted / ".git").unlink)
        handle = system.inner_folder(system.open_folder(self.work.parent, follow=True), "work.")
        try:
            with self.assertRaises(OSError) as refused, system.running_in(handle, self.root):
                self.fail("it ran")
            self.assertEqual(refused.exception.errno, errno.EINVAL)
        finally:
            system.close_folder(handle)


class FakeKernel:
    """kernel32 as system calls it: jobs by name with their pids, processes with when they began, open handles."""

    def __init__(self, jobs, running):
        self.jobs, self.running = jobs, running
        self.open, self.calls, self.error, self.next = {}, [], 0, 100
        self.named = set(jobs)  # the jobs a process holds a handle on, which are found by name once the deck holds none

    def give(self, key):  # a handle to a job, by its name, or to a process, by its pid
        self.next += 1
        self.open[self.next] = key
        return self.next

    def OpenJobObjectW(self, access, inherit, name):
        self.calls.append(("open", access, inherit))
        if name not in self.jobs or not (name in self.named or name in self.open.values()):
            return None
        if inherit:  # for a command to inherit
            self.named.add(name)
        return self.give(name)

    def GetCurrentProcess(self):
        return -1

    def DuplicateHandle(self, source, handle, process, given, access, inherit, options):
        self.calls.append(("hold", self.open[handle], self.open[process], access, inherit, options))
        return self.named.add(self.open[handle]) or 1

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
        self.asked = []
        for name, value in (("WINDOWS", True), ("kernel32", lambda: self.kernel), ("ask", self.asked.append),
                            ("last_error", lambda: self.kernel.error)):
            faked = patch.object(system, name, value)
            faked.start()
            self.addCleanup(faked.stop)

    def called(self):
        """What was asked of Windows, but for the jobs it was asked to open."""
        return [call for call in self.kernel.calls if call[0] != "open"]

    def test_a_stop_asks_the_group_on_its_own_console_only_while_its_leader_runs_in_the_job_named_after_it(self):
        for pid in (40, 60, 50, 0, -1):  # 50: no such job; 0 would reach every process on a console
            system.end_group(pid, signal.SIGTERM)
        self.assertEqual((self.asked, self.called()), ([40], []))
        self.assertEqual(self.kernel.open, {})

    def test_a_kill_ends_the_whole_job_even_once_its_leader_is_gone(self):
        self.assertTrue(system.group_alive(60))
        system.end_group(60, system.KILL)
        self.assertEqual(self.called(), [("terminate", system.job_name(60))])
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
            self.assertEqual(started, [{"creationflags": 0x8000204, "cwd": "here"}])  # suspended, in a new group, no window
            # The command holds the job too, only to look at it, before it runs: a deck that restarted finds it by name.
            job = system.job_name(70)
            self.assertEqual(self.called(), [("create", job), ("hold", job, 70, system.JOB_OBJECT_QUERY, 0, 0),
                                             ("assign", job, 70), ("resume", 70)])
            # A job by that name still runs what an earlier leader with the pid started: never joined.
            with self.assertRaises(OSError):
                system.start_group(["agent"])
        self.assertEqual(started[-1], "killed")
        self.assertEqual(self.called()[4:], [("create", system.job_name(70))])
        self.assertEqual(self.kernel.open, {})

    def test_a_command_s_job_is_found_for_as_long_as_the_deck_has_the_command_even_once_its_leader_ended(self):
        class Popen:
            pid = 70

            def __init__(self, args, **options):
                pass
        job = system.job_name(70)
        with patch("subprocess.Popen", Popen):
            child = system.start_group(["agent"])
        self.kernel.jobs[job] = {71}  # the leader ended, its handle with it, and left a child
        self.kernel.named.discard(job)
        self.assertTrue(system.group_alive(70))
        system.end_group(70, system.KILL)
        self.assertIn(("terminate", job), self.kernel.calls)
        del child
        self.assertEqual(self.kernel.open, {})

    def test_a_group_held_is_still_found_once_its_leader_has_ended(self):
        job = system.job_name(40)
        with system.held_group(40), system.held_group(50):  # 50: no such job
            self.kernel.named.discard(job)
            system.end_group(40, system.KILL)
        self.assertEqual((self.called(), self.kernel.open), ([("terminate", job)], {}))

    def test_whether_a_process_runs_and_when_it_began_are_asked_of_windows_never_of_os_kill(self):
        with patch("os.kill", side_effect=AssertionError("os.kill ends the process on Windows, whatever the signal")):
            self.assertEqual([system.alive(40), system.alive(99), system.alive(0)], [True, False, False])
        self.assertEqual((system.began_at(40), system.began_at(99)), (1_765_000_000, None))
        self.assertEqual(self.kernel.open, {})


# What starts a process from Python.
STARTS = re.compile(r"subprocess\.(run|Popen|call|check_call|check_output|getoutput|getstatusoutput)"
                    r"|os\.(system|popen|startfile|posix_spawn\w*|(exec|spawn)[lv]\w*)|webbrowser\.\w+")
# The places in the deck that start one without the flag that gives it no window, each with its reason. A name in
# capitals is a script the deck runs in a Python of its own.
MACOS_ONLY = "runs on macOS only"
NO_FLAG = {
    "system.ask": "has no console at all, so that it can take the one of the group it asks to end",
    "system.NOTE_EXIT": "the agent shares its waiter's console, which has no window, so a Ctrl+Break reaches both",
    "system.IN_FOLDER": MACOS_ONLY, "system.began_at": MACOS_ONLY, "system.install_service": MACOS_ONLY,
    "system.security": MACOS_ONLY, "system.keychain_has": MACOS_ONLY,
    "__main__.app_command": "opens the user's browser, which has no console",
}


def started_in(module, tree):
    """(place, call) for each call under `tree` that starts a process: the place is the top-level function or class it
    is in, or the constant whose text is a script with the call."""
    for node in tree.body:
        place = f"{module}.{getattr(node, 'name', '')}"
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            place = f"{module}.{ast.unparse(node.targets[0])}"
            try:
                node = ast.parse(node.value.value)
            except SyntaxError:
                continue
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and STARTS.fullmatch(ast.unparse(call.func)):
                yield place, call


class NoWindowFlagTest(unittest.TestCase):
    """The deck has no console on Windows, where a console program started by one without gets a window of its own."""

    def test_each_place_the_deck_starts_a_process_gives_it_no_window_or_is_listed_with_its_reason(self):
        without = set()
        for file in sorted((ROOT / "deck").glob("*.py")):
            tree = ast.parse(file.read_text(encoding="utf-8"))
            imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
            self.assertFalse(imported & {"subprocess", "os", "webbrowser"}, f"{file.name}: a start this test cannot see")
            for place, call in started_in(file.stem, tree):
                given = {option.arg: ast.unparse(option.value) for option in call.keywords}
                # start_new_session: Python refuses it on Windows, so that call is made elsewhere only
                if "CREATE_NO_WINDOW" not in given.get("creationflags", "") and "start_new_session" not in given:
                    without.add(place)
        self.assertEqual(without, set(NO_FLAG))

    def test_a_command_run_to_its_end_gets_the_flag_on_windows_and_none_elsewhere(self):
        for windows, flags in ((True, 0x8000000), (False, 0)):
            with patch.object(system, "WINDOWS", windows), patch("subprocess.run", return_value="ended") as run:
                self.assertEqual(system.run(["git", "status"], timeout=5), "ended")
            run.assert_called_once_with(["git", "status"], creationflags=flags, timeout=5)

    def test_the_extension_starts_the_deck_on_the_python_under_a_virtual_environment_on_windows_alone(self):
        # A virtual environment's python.exe starts that Python without passing on that its window is to be hidden.
        model = (ROOT / "vscode" / "model.js").read_text(encoding="utf-8")
        probe = json.loads(re.search(r'^const PYTHON_PROBE = (".*");$', model, re.MULTILINE)[1])
        for platform, base, found in (("win32", "/base/python", "/base/python"), ("win32", None, "/venv/python"),
                                      ("darwin", "/base/python", "/venv/python")):
            faked = f"import sys; sys.platform = {platform!r}; sys._base_executable = {base!r}; sys.executable = '/venv/python'\n"
            shown = subprocess.run([sys.executable, "-I", "-c", faked + probe], capture_output=True, text=True,
                                   encoding="utf-8", check=True).stdout
            self.assertEqual(shown.splitlines()[1], found)


# Prints what a command sees of its console: whether that has a window, and how many processes share it. Whether the
# window is visible would not tell: Windows Terminal shows a console in a window of its own, and the command is given
# the handle of another, which is never shown. A console started with no window gives no handle at all.
SEEN = """import ctypes, json
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetConsoleWindow.restype = ctypes.c_void_p
print(json.dumps({"window": bool(kernel32.GetConsoleWindow()),
                  "sharing": kernel32.GetConsoleProcessList((ctypes.c_uint32 * 8)(), 8)}), flush=True)"""
# A deck with no console, as the extension starts it, running SEEN each way it starts a command, and once with no flag,
# which opens a window: SEEN must tell the two apart, whichever program shows consoles on this Windows.
NO_CONSOLE = """import json, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from deck import system, tools
folder, command = Path(sys.argv[2]), [sys.executable, "-I", "-c", sys.argv[3]]
seen = {"run": tools.run(command), "direct": system.run(command, capture_output=True, text=True, timeout=30).stdout,
        "no flag": subprocess.run(command, capture_output=True, text=True, timeout=30).stdout}
with (folder / "1.lock").open("xb") as record, (folder / "1.out").open("wb") as out:
    system.lock_now(record.fileno())
    system.start_detached(command, folder / "1.exit", folder / "1.pid", record.fileno(), cwd=folder,
                          stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT).wait(30)
seen["turn"] = (folder / "1.out").read_text(encoding="utf-8")
print(json.dumps({name: json.loads(text) for name, text in seen.items()}))"""


@unittest.skipUnless(sys.platform == "win32", "Windows's own consoles")
class NoWindowOnWindowsTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_a_deck_with_no_console_starts_commands_and_a_turn_with_no_window(self):
        done = subprocess.run([system.own_python(), "-c", NO_CONSOLE, str(ROOT), str(self.folder), SEEN], capture_output=True, text=True,
                              encoding="utf-8", timeout=120, check=False, creationflags=system.DETACHED_PROCESS)
        self.assertEqual(done.returncode, 0, done.stderr)
        seen = json.loads(done.stdout)
        self.assertEqual({name: found["window"] for name, found in seen.items()},
                         {"run": False, "direct": False, "no flag": True, "turn": False})
        self.assertGreaterEqual(seen["turn"]["sharing"], 2)  # the waiter is on the agent's console: one Ctrl+Break reaches both

    def test_a_command_with_no_window_still_ends_when_asked(self):
        ready = self.folder / "ready"
        script = f"import pathlib, time; pathlib.Path({str(ready)!r}).touch(); time.sleep(60)"
        child = system.start_group([system.own_python(), "-I", "-c", script], stdin=subprocess.DEVNULL)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        system.ask(child.pid)
        self.assertEqual(child.wait(10) & 0xFFFFFFFF, 0xC000013A)  # STATUS_CONTROL_C_EXIT


ASK = system.ask  # as it is, before a test fakes it


class Plain(turns.Turns):
    name = "plain"


@unittest.skipIf(sys.platform == "win32", "test_turns runs real turns there")
class WindowsDetachedTest(unittest.TestCase):
    """A command that outlives the deck on Windows, held in a job named after the file its lock is on: kernel32 faked."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.record = Path(temp.name) / "tasks/7/turns/deck-7-1700000000/1.json"
        self.record.parent.mkdir(parents=True)
        self.record.write_text('{"agent": "plain"}', encoding="utf-8")
        with self.record.open("rb") as file:
            self.job = system.lock_job(file.fileno())
        self.kernel, self.locked, self.asked, self.moving = FakeKernel({}, {70: 0, 71: 0, 80: 0}), False, [], []
        for name, value in (("WINDOWS", True), ("kernel32", lambda: self.kernel), ("last_error", lambda: self.kernel.error),
                            ("take_lock", self.take_lock), ("release_lock", lambda handle: None), ("ask", self.asked.append),
                            ("inheriting", lambda handle: {"startupinfo": handle}), ("open_movable", self.open_movable)):
            faked = patch.object(system, name, value)
            faked.start()
            self.addCleanup(faked.stop)
        home = patch.object(config, "HOME", Path(temp.name))
        home.start()
        self.addCleanup(home.stop)

    def open_movable(self, path, flags, mode, dir_fd=None):
        """Windows's open that shares a file's deletion, which a file removed while the deck reads it needs."""
        self.moving.append(Path(path).name)
        return os.open(path, flags, mode)

    def take_lock(self, handle, wait):
        if self.locked:
            raise BlockingIOError

    def start(self, pid=70, cwd=None):
        """What start_detached gave subprocess.Popen, with the job each open handle was on as it did."""
        started = []

        def popen(args, **options):
            started.append((args, options, dict(self.kernel.open)))
            return SimpleNamespace(pid=pid, kill=lambda: started.append("killed"), wait=lambda: None)
        with self.record.open("rb") as held, patch("subprocess.Popen", popen):
            try:
                system.start_detached(["agent", "go"], "1.exit", "1.pid", held.fileno(), cwd=cwd or self.record.parent)
            except OSError as error:
                started.append(error)
        return started

    def test_it_runs_in_the_lock_file_s_job_on_a_console_of_its_own_with_a_handle_that_keeps_the_job_s_name(self):
        (args, options, open_then), = self.start()
        kept = int(args[-3])  # the handle the waiter passes on to the agent
        self.assertEqual(open_then[kept], self.job)
        self.assertIn(("open", system.JOB_OBJECT_QUERY, 1), self.kernel.calls)  # inherited, and good only to look
        # suspended, in a new group, on a console with no window; and nothing Windows does not take, as pass_fds
        # The waiter runs outside the command's folder, which it is told: Windows looks for a command in the folder of
        # the process that starts it before it looks in PATH.
        self.assertEqual(options, {"creationflags": 0x8000204, "startupinfo": kept, "cwd": Path(sys.executable).parent})
        # The command comes as the one line Windows starts it with, a launcher's through cmd.exe as startable writes it.
        self.assertEqual(args[-2:], [str(self.record.parent), "agent go"])
        self.assertEqual([call for call in self.kernel.calls if call[0] != "open"],
                         [("create", self.job), ("assign", self.job, 70), ("resume", 70)])
        self.assertEqual(self.kernel.open, {})

    def test_a_job_there_already_is_never_joined_and_one_windows_refuses_leaves_no_command_behind(self):
        self.kernel.jobs[self.job] = {80}
        refused, = self.start()
        self.assertIsInstance(refused, OSError)
        del self.kernel.jobs[self.job]
        self.kernel.running = {}  # the process cannot be opened, so it cannot be put in the job
        _, killed, refused = self.start()
        self.assertEqual(killed, "killed")
        self.assertIsInstance(refused, OSError)
        self.assertEqual(self.kernel.open, {})

    def test_a_folder_that_is_not_there_is_refused_before_anything_starts(self):
        refused, = self.start(cwd=self.record.parent / "gone")
        self.assertIsInstance(refused, NotADirectoryError)
        self.assertEqual(self.kernel.calls, [])

    def test_it_reads_as_held_while_the_deck_locks_the_file_and_then_while_the_job_runs_a_process(self):
        self.assertFalse(system.lock_held(self.record))
        self.locked = True  # the deck, as it starts the command
        self.assertTrue(system.lock_held(self.record))
        self.locked = False
        self.start()
        self.assertTrue(system.lock_held(self.record))
        self.kernel.jobs[self.job].clear()
        self.assertFalse(system.lock_held(self.record))
        self.kernel.jobs[system.job_name(70)] = {70}  # another command of the deck's, with the pid the waiter had
        self.assertFalse(system.lock_held(self.record))
        self.assertEqual(self.kernel.open, {})

    def test_a_stop_asks_only_a_waiter_in_the_job_and_a_kill_ends_the_job_even_before_the_waiter_noted_its_pid(self):
        self.start()
        self.kernel.jobs[system.job_name(80)] = {80}
        with system.held_job(self.record) as job:
            for pid in (None, 80, 70):  # 80: a pid that is another process's by now
                system.end_detached(job, pid, signal.SIGTERM)
            self.assertEqual(self.asked, [70])
            self.assertTrue(system.detached_alive(job, 70))
            self.kernel.jobs[self.job] = {71}  # the waiter and the agent ended, and left a child
            system.end_detached(job, None, system.KILL)
            self.assertFalse(system.detached_alive(job, 80))
        self.assertEqual(self.kernel.jobs[system.job_name(80)], {80})
        self.assertEqual(self.kernel.open, {})

    def test_the_waiter_and_the_helper_that_asks_it_to_end_run_on_the_python_under_a_virtual_environment(self):
        # A virtual environment's python.exe on Windows starts the interpreter as its child: the pid the waiter notes
        # would then lead no process group, and a Ctrl+Break to it would reach no group.
        base = str(Path(sys.executable).parent / "base" / "python.exe")
        ran = []
        with patch.object(sys, "_base_executable", base, create=True):
            (args, options, _), = self.start()
            with patch("subprocess.run", lambda args, **options: ran.append(args)):
                ASK(70)
        self.assertEqual((args[0], options["cwd"]), (base, Path(base).parent))
        self.assertEqual([given[0] for given in ran], [base])

    def test_stop_holds_the_job_before_it_reads_the_turn_so_it_ends_what_is_left_once_the_waiter_and_the_agent_end(self):
        self.start()

        def read(session_id):  # they end as the turn is read, and leave a child: a job's name lasts while a handle holds it
            if self.job in self.kernel.open.values():
                self.kernel.jobs[self.job] = {71}
            else:
                del self.kernel.jobs[self.job]
            return "running", ""
        worker = Plain()
        with patch.object(worker, "reading", read), patch.object(turns, "STOP_SECONDS", 0.1):
            worker.stop(self.record.parent.name)
        self.assertIn(("terminate", self.job), self.kernel.calls)
        self.assertEqual((self.kernel.jobs[self.job], self.kernel.open), (set(), {}))

    def test_stop_looks_again_once_its_wait_is_over_so_a_turn_that_ended_as_it_waited_reads_stopped(self):
        self.start()
        self.kernel.jobs[self.job] = {71}  # a child that ignores being asked: only the kill ends it
        sleep = time.sleep

        def late(seconds):  # a busy machine wakes a sleeper only after the time a stop gives the turn is over
            sleep(seconds + 0.1)
        worker = Plain()
        with (patch.object(worker, "reading", lambda session_id: ("running", "")), patch.object(turns, "STOP_SECONDS", 0.05),
              patch.object(turns.time, "sleep", late)):
            worker.stop(self.record.parent.name)
        self.assertEqual(self.kernel.jobs[self.job], set())

    def test_a_turn_s_files_are_read_sharing_their_deletion_so_a_turn_that_cannot_start_removes_its_record(self):
        Plain().reading(self.record.parent.name)
        self.assertEqual(turns.read_record(self.record.parent, 1), {"agent": "plain"})
        with system.held_job(self.record):
            pass
        self.assertEqual(sorted(set(self.moving)), ["1.exit", "1.json"])
        self.assertEqual(self.moving.count("1.json"), 3)  # read as running, read as a record, and its job looked for

    def test_a_turn_that_is_over_or_has_no_record_has_no_job_to_end(self):
        for path in (self.record, self.record.with_name("2.json")):
            with system.held_job(path) as job:
                self.assertIsNone(job)
                system.end_detached(job, 70, system.KILL)
                self.assertFalse(system.detached_alive(job, 70))
        self.assertEqual([call[0] for call in self.kernel.calls], ["open"])


class FakeCredentials:
    """Credential Manager as system calls it: generic credentials by target name, and the error of a failed call."""

    def __init__(self):
        self.kept, self.lent, self.freed, self.error, self.refuse, self.read = {}, [], 0, 0, 0, 0

    def CredWriteW(self, credential, flags):
        if self.refuse:
            self.error = self.refuse
            return 0
        given = credential.contents
        self.kept[given.TargetName] = {"type": given.Type, "persist": given.Persist, "user": given.UserName,
                                       "blob": ctypes.string_at(given.CredentialBlob, given.CredentialBlobSize)}
        return 1

    def CredReadW(self, target, kind, flags, out):
        self.read += 1
        self.error = self.refuse or 1168  # ERROR_NOT_FOUND
        if self.refuse or target not in self.kept or kind != self.kept[target]["type"]:
            return 0
        blob = self.kept[target]["blob"]
        buffer = ctypes.create_string_buffer(blob, len(blob) or 1)
        found = system.Credential(Type=kind, TargetName=target, CredentialBlobSize=len(blob),
                                  CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        self.lent.append((buffer, found))  # kept alive until the test ends, as Windows keeps it until CredFree
        out[0] = ctypes.pointer(found)
        return 1

    def CredDeleteW(self, target, kind, flags):
        self.error = self.refuse or 1168
        if self.refuse or target not in self.kept:
            return 0
        del self.kept[target]
        return 1

    def CredFree(self, found):
        self.freed += 1


@unittest.skipIf(sys.platform == "win32", "Windows's own Credential Manager is not faked there")
class WindowsCredentialTest(unittest.TestCase):
    """The deck's secrets on Windows, kept in Credential Manager where macOS keeps them in the login Keychain."""

    def setUp(self):
        self.store = FakeCredentials()
        for name, value in (("WINDOWS", True), ("advapi32", lambda: self.store), ("last_error", lambda: self.store.error)):
            self.enterContext(patch.object(system, name, value))
        for name in ("os.open", "subprocess.run", "subprocess.Popen"):  # never a file, never `security`
            self.enterContext(patch(name, side_effect=AssertionError(name)))

    def test_each_item_is_a_generic_credential_of_its_own_written_read_replaced_and_deleted(self):
        pem = "a key's first line\nMIIE\nits last line\n"  # lines, as a PEM key has
        for service, account, first, then in (("finkydeck.github", "github.com-0123456789abcdef", '{"access": "a"}',
                                               '{"access": "b"}'), ("finkydeck.github-app", "123456", pem, pem + "\n")):
            with self.subTest(service=service):
                target = f"{service}/{account}"
                self.assertIsNone(system.keychain_read(service, account))
                system.keychain_write(service, account, first)
                self.assertEqual(self.store.kept[target], {"type": 1, "persist": 2, "user": account,
                                                           "blob": first.encode()})
                self.assertEqual(system.keychain_read(service, account, lines=True), first)
                system.keychain_write(service, account, then)
                self.assertEqual(system.keychain_read(service, account), then)
                system.keychain_delete(service, account)
                system.keychain_delete(service, account)  # nothing kept: nothing to drop
                self.assertIsNone(system.keychain_read(service, account))
        self.assertEqual(self.store.kept, {})
        self.assertEqual(self.store.freed, len(self.store.lent))

    def test_a_secret_larger_than_one_credential_holds_is_refused_before_anything_is_written(self):
        system.keychain_write("finkydeck.github-app", "1", "k" * 2560)
        with self.assertRaisesRegex(OSError, "2560 bytes at most") as refused:
            system.keychain_write("finkydeck.github-app", "2", "é" * 1281)
        self.assertNotIn("é", str(refused.exception))
        self.assertEqual(list(self.store.kept), ["finkydeck.github-app/1"])

    def test_a_refusal_is_an_error_that_says_no_secret_and_a_lookup_that_fails_tells_nothing(self):
        system.keychain_write("finkydeck.github", "github.com", "the-secret")
        self.store.refuse = 5  # ERROR_ACCESS_DENIED
        for call, args in ((system.keychain_read, ()), (system.keychain_write, ("the-secret",)), (system.keychain_delete, ())):
            with self.subTest(call=call.__name__), self.assertRaisesRegex(OSError, "Windows error 5") as refused:
                call("finkydeck.github", "github.com", *args)
            self.assertNotIn("the-secret", str(refused.exception))

    def test_whether_another_programs_item_is_kept_is_not_asked_as_windows_tells_it_only_with_the_secret(self):
        self.store.kept["copilot-cli/https://github.com:someone"] = {"type": 1, "blob": b"their-token"}
        self.assertIsNone(system.keychain_has("copilot-cli", "https://github.com:someone"))
        self.assertEqual(self.store.read, 0)


SID, OTHER = "S-1-5-21-1004336348-1177238915-682003330-1001", "S-1-5-21-1004336348-1177238915-682003330-1002"


BROAD = f"O:{SID}D:AI(A;ID;FA;;;SY)(A;ID;FA;;;BA)(A;ID;FA;;;{SID})"  # as a folder in the user's profile inherits
FOLDER, FILE = f"O:{SID}D:P(A;OICI;FA;;;{SID})", f"O:{SID}D:P(A;;FA;;;{SID})"


# SDDL writes a well-known account by its alias: LA is the computer's built-in Administrator, which a cloud computer
# such as a CI runner renames to the account it signs in as, here the user.
ALIASES = {"SY": "S-1-5-18", "BA": "S-1-5-32-544", "WD": "S-1-1-0", "CO": "S-1-3-0", "OW": "S-1-3-4", "LA": SID}


def kept(name, text, size=None, owner=False):
    """What FakeAccess notes as system makes a file or folder there already the user's alone: its list, then, if the
    user is not its `owner` yet, its owner."""
    return [(name, "set", text, size)] + ([(name, "owner", SID, size)] if owner else [])


def where(handle):
    """The path of the file open as `handle`, wherever it was moved since it was opened: F_GETPATH on macOS."""
    import fcntl
    getpath = getattr(fcntl, "F_GETPATH", None)
    if getpath is None:
        return str(Path(f"/proc/self/fd/{handle}").readlink())
    return fcntl.fcntl(handle, getpath, bytes(1024)).rstrip(b"\0").decode()


class FakeAccess:
    """advapi32's access-list calls and kernel32's that make a file or folder with one, as system makes them: SDDL
    made a descriptor, given to a file or folder as it is made or set on it, by inode, and read back as SDDL."""

    def __init__(self):
        self.made, self.lists, self.done, self.given, self.freed, self.texts, self.code, self.error = \
            {}, {}, [], [], [], [], 0, 0
        self.refused = set()  # names whose list or owner Windows will not set
        self.names, self.checked = {}, {}  # each open handle's name; what to do once a file's list is read, by inode
        self.opens = []  # the name, access and sharing of each file or folder there already, as it was opened

    def give(self, out, value):
        out[0] = value
        self.given.append(value)
        return 1

    def ConvertStringSecurityDescriptorToSecurityDescriptorW(self, text, revision, out, size):
        key = 1000 + len(self.made)
        self.made[key] = text
        return self.give(out, key)

    def GetSecurityDescriptorDacl(self, described, present, dacl, defaulted):
        present[0], dacl[0], defaulted[0] = 1, described.value + 5000, 0
        return 1

    def GetSecurityDescriptorOwner(self, described, owner, defaulted):
        owner[0], defaulted[0] = described.value + 6000, 0
        return 1

    def keep(self, path, verb, text):
        self.note(path.name, path.stat(), verb, text)

    def note(self, name, found, verb, text):
        self.done.append((name, verb, text, found.st_size if stat.S_ISREG(found.st_mode) else None))
        self.lists[found.st_ino] = text

    def SetSecurityInfo(self, handle, kind, info, owner, group, dacl, sacl):
        name, found = self.names[handle], os.fstat(handle)
        owned, _, listed = self.lists.get(found.st_ino, BROAD).partition("D:")
        if self.code or kind != 1 or name in self.refused:
            return self.code or (5 if name in self.refused else 87)
        if info == 0x80000004:  # a file's list, protected: nothing inherited; its owner kept
            self.note(name, found, "set", self.made[dacl.value - 5000])
            self.lists[found.st_ino] = owned + "D:" + self.done[-1][2].partition("D:")[2]
        elif info == 0x1:  # a file's owner; its list kept
            self.note(name, found, "owner", self.made[owner.value - 6000].partition("D:")[0].removeprefix("O:"))
            self.lists[found.st_ino] = f"O:{self.done[-1][2]}D:{listed}"
        else:
            return 87  # ERROR_INVALID_PARAMETER
        return 0

    def CreateDirectoryW(self, name, given):
        self.error = 183 if Path(name).exists() else self.code  # ERROR_ALREADY_EXISTS
        if self.error:
            return 0
        Path(name).mkdir()
        self.keep(Path(name), "made", self.made[given.contents.lpSecurityDescriptor])
        return 1

    def CreateFileW(self, name, access, share, given, disposition, flags, template):
        if disposition == 3:  # OPEN_EXISTING
            as_itself = flags & 0x200000  # FILE_FLAG_OPEN_REPARSE_POINT: a link itself and never what it leads to
            folder = Path(name).is_dir() and not (as_itself and Path(name).is_symlink())
            self.error = self.code or (2 if not os.path.lexists(name) else
                                       5 if folder and not flags & 0x2000000 else 0)  # FILE_FLAG_BACKUP_SEMANTICS
            if self.error:
                return None
            handle = os.open(name, os.O_RDONLY | (getattr(os, "O_SYMLINK", getattr(os, "O_PATH", 0) | os.O_NOFOLLOW)
                                                  if as_itself else 0))
            self.names[handle] = Path(name).name
            self.opens.append((Path(name).name, access, share))
            return handle
        there = Path(name).exists()
        self.error = 80 if there and disposition == 1 else self.code  # ERROR_FILE_EXISTS for CREATE_NEW
        if self.error:
            return None
        handle = os.open(name, os.O_RDWR | os.O_CREAT, 0o600)
        if not there:
            self.keep(Path(name), "made", self.made[given.contents.lpSecurityDescriptor])
        return handle

    def GetNamedSecurityInfoW(self, name, kind, info, owner, group, dacl, sacl, out):
        return self.read(Path(name).stat().st_ino, out)

    def GetSecurityInfo(self, handle, kind, info, owner, group, dacl, sacl, out):
        return self.read(os.fstat(handle).st_ino, out)

    def read(self, inode, out):
        self.texts.append(ctypes.create_unicode_buffer(self.lists.get(inode, BROAD)))
        self.give(out, 2000 + len(self.texts) - 1)
        self.checked.pop(inode, lambda: None)()
        return 0

    def GetFileInformationByHandle(self, handle, out):
        found = os.fstat(handle)
        out[0] = (0x400 if stat.S_ISLNK(found.st_mode) else 0) | (0x10 if stat.S_ISDIR(found.st_mode) else 0) | \
            (0 if found.st_mode & stat.S_IWRITE else 0x1)  # FILE_ATTRIBUTE_READONLY
        out[10] = found.st_nlink
        return 1

    def GetFinalPathNameByHandleW(self, handle, out, size, flags):
        out.value = where(handle)
        return len(out.value)

    def SetFileInformationByHandle(self, handle, kind, info, size):
        path, found = Path(where(handle)), os.fstat(handle)
        if kind == 0 and info.contents.attributes == 0x80:  # FileBasicInfo: FILE_ATTRIBUTE_NORMAL, no longer read-only
            path.chmod(stat.S_IMODE(found.st_mode) | stat.S_IWRITE)
            return 1
        if kind != 4 or not info.contents.value:  # FileDispositionInfo: delete it
            self.error = 87
        elif not found.st_mode & stat.S_IWRITE:
            self.error = 5  # ERROR_ACCESS_DENIED: what is read-only is not deleted
        elif stat.S_ISDIR(found.st_mode) and any(path.iterdir()):
            self.error = 145  # ERROR_DIR_NOT_EMPTY
        else:
            path.rmdir() if stat.S_ISDIR(found.st_mode) else path.unlink()
            return 1
        return 0

    def CloseHandle(self, handle):
        self.names.pop(handle)
        os.close(handle)
        return 1

    def ConvertStringSidToSidW(self, text, out):
        if text not in ALIASES and not text.startswith("S-"):
            return 0
        self.texts.append(ctypes.create_unicode_buffer(ALIASES.get(text, text)))
        return self.give(out, 2000 + len(self.texts) - 1)

    def ConvertSidToStringSidW(self, sid, out):
        return self.give(out, ctypes.addressof(self.texts[sid.value - 2000]))

    def ConvertSecurityDescriptorToStringSecurityDescriptorW(self, described, revision, info, out, size):
        return self.give(out, ctypes.addressof(self.texts[described.value - 2000]))

    def LocalFree(self, handle):
        self.freed.append(handle.value)


@unittest.skipIf(sys.platform == "win32", "Windows's own advapi32 is not faked there")
class WindowsPrivateTest(unittest.TestCase):
    """The deck's home and private files on Windows, where an access list of the user's alone does what 0700 and 0600 do."""

    def setUp(self):
        self.home, self.access = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "home", FakeAccess()
        for name, value in (("WINDOWS", True), ("advapi32", lambda: self.access), ("user_sid", lambda: SID),
                            ("last_error", lambda: self.access.error)):
            self.enterContext(patch.object(system, name, value))
        opens = SimpleNamespace(open_osfhandle=lambda handle, flags: handle, get_osfhandle=lambda handle: handle,
                                LK_NBLCK=2, LK_UNLCK=0, locking=lambda handle, mode, size: None)  # init holds config.lock
        self.enterContext(patch.object(system, "msvcrt", opens, create=True))
        self.enterContext(patch.object(config, "HOME", self.home))

    def test_the_home_made_now_and_each_private_file_are_the_users_alone_from_the_moment_they_are_made(self):
        config.init()
        tokens.write([])
        config.init()  # there already: neither is made or set again
        temp = f"{tokens.FILE}.{os.getpid()}.tmp"
        (self.home / temp).write_text("left behind", encoding="utf-8")  # never reused: made anew
        tokens.write([])
        self.assertEqual(self.access.done, [("home", "made", FOLDER, None), ("config.toml", "made", FILE, 0),
                                            (temp, "made", FILE, 0), (temp, "made", FILE, 0)])
        self.assertEqual(tokens.load(), ([], []))
        self.assertEqual(sorted(self.access.freed), sorted(self.access.given))

    def test_a_private_file_made_where_others_may_reach_is_given_the_users_alone_as_it_is_made(self):
        config.write_private(self.home.parent / "secret", "text")
        self.assertEqual(self.access.done, [("secret", "made", FILE, 0)])

    def test_a_home_there_already_that_others_may_reach_is_made_the_users_alone_before_anything_is_written(self):
        self.home.mkdir()
        (self.home / tokens.FILE).write_text('{"pairs": []}\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "only you"):
            tokens.load()
        config.init()  # what it holds first, the home last
        self.assertEqual(self.access.done, kept(tokens.FILE, FILE, 14) + kept("home", FOLDER) +
                         [("config.toml", "made", FILE, 0)])

    def test_a_home_there_already_is_not_taken_as_the_users_when_another_account_may_have_written_what_it_holds(self):
        token, others = self.home / tokens.FILE, f"(A;;FA;;;{OTHER})"
        for path, text in ((self.home, FOLDER.replace(SID, OTHER, 1)),  # another account owns it
                           (token, FILE.replace(SID, OTHER, 1)),
                           (token, BROAD + others),  # another account may change it
                           (token, BROAD + "(A;;FW;;;WD)"),  # anyone may write it
                           (token, BROAD + f"(A;CIOI;FA;;;{OTHER})")):  # inherited by what it would hold, and its own
            with self.subTest(path=path.name, text=text):
                (self.home / "boards").mkdir(parents=True, exist_ok=True)
                token.write_text('{"pairs": [{"label": "theirs"}]}\n', encoding="utf-8")
                self.access.lists = {path.stat().st_ino: text}
                with self.assertRaisesRegex(OSError, f"{path.name} cannot be made yours alone"):
                    config.make_home()
                self.assertEqual(self.access.done, [])  # nothing changed: it is never trusted
                with self.assertRaisesRegex(ValueError, "only you"):
                    tokens.load()
        # one only the user, SYSTEM and the Administrators may change, that anyone may only read, is taken
        self.access.lists = {token.stat().st_ino: BROAD + "(A;;FR;;;WD)(A;OICIIO;FA;;;CO)(D;;FA;;;" + OTHER + ")",
                             self.home.stat().st_ino: f"O:BAD:(A;;0x1200a9;;;{OTHER})(A;;FA;;;{SID})"}
        config.make_home()
        self.assertEqual(sorted(self.access.done), sorted(kept(tokens.FILE, FILE, 33) + kept("boards", FOLDER) +
                                                          kept("home", FOLDER, owner=True)))

    # Windows lets no one replace a file or folder the deck holds open, which the fake cannot stop: had one been
    # replaced after its check, what changes is still what was checked
    def test_a_file_put_in_place_of_one_checked_is_never_made_the_users_alone(self):
        (self.home / "boards").mkdir(parents=True)
        token, theirs, planted = self.home / tokens.FILE, self.home.parent / "theirs", f"O:{OTHER}D:(A;;FA;;;{OTHER})"
        token.write_text('{"pairs": []}\n', encoding="utf-8")
        theirs.write_text('{"pairs": [{"label": "theirs", "scrypt": "x", "paired": 1}]}\n', encoding="utf-8")
        self.access.lists[theirs.stat().st_ino] = planted
        self.access.checked[token.stat().st_ino] = lambda: (token.rename(self.home.parent / "checked"),
                                                            theirs.rename(token))
        config.make_home()
        self.assertEqual(self.access.lists[token.stat().st_ino], planted)
        self.assertTrue(system.user_alone(self.home.parent / "checked"))
        with self.assertRaisesRegex(ValueError, "only you"):
            tokens.load()

    def test_a_folder_put_in_place_of_the_home_checked_is_never_made_the_users_alone(self):
        theirs, planted = self.home.parent / "theirs", f"O:{OTHER}D:(A;OICI;FA;;;{OTHER})"
        self.home.mkdir()
        (theirs / "boards").mkdir(parents=True)
        self.access.lists[theirs.stat().st_ino] = planted
        self.access.checked[self.home.stat().st_ino] = lambda: (self.home.rename(self.home.parent / "checked"),
                                                                theirs.rename(self.home))
        config.make_home()
        self.assertEqual(self.access.done, kept("home", FOLDER))
        self.assertEqual(self.access.lists[self.home.stat().st_ino], planted)
        self.assertTrue(system.user_alone(self.home.parent / "checked", folder=True))

    def test_deck_log_is_opened_to_append_so_that_it_can_move_aside_while_the_deck_s_output_still_holds_it(self):
        # Windows renames no file that some handle holds without sharing its deletion, and once deck.log moves aside
        # the deck's standard output and error hold the new one, which moves aside next.
        opened, modes = [], []

        def create(name, access, share, given, disposition, flags, template):
            opened.append((Path(name).name, access, share, disposition))
            return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self.enterContext(patch.object(self.access, "CreateFileW", create, create=True))
        self.enterContext(patch.object(system.msvcrt, "open_osfhandle", lambda handle, flags: modes.append(flags) or handle))
        self.enterContext(patch.object(system, "user_alone", lambda handle: True))
        self.home.mkdir()
        log = redact.Log(self.home / "deck.log", max_bytes=20, fds=())
        for number in range(3):
            log.write(f"line {number} of the log\n")  # each past max_bytes: deck.log moves aside before the next
        log.close()
        # write, and read its attributes; read, write and delete shared; opened always, made if not there
        self.assertEqual(opened, [("deck.log", 0x40000080, 7, 4)] * 3)
        self.assertEqual(modes, [os.O_APPEND] * 3)
        self.assertEqual([(self.home / name).read_text(encoding="utf-8") for name in ("deck.log", "deck.log.1", "deck.log.2")],
                         [f"line {number} of the log\n" for number in (2, 1, 0)])

    def test_a_file_to_be_moved_while_it_is_open_is_opened_only_to_read_with_its_deletion_shared(self):
        opened, modes = [], []

        def create(name, access, share, given, disposition, flags, template):
            opened.append((access, share, disposition))
            return os.open(name, os.O_RDONLY)
        self.enterContext(patch.object(self.access, "CreateFileW", create, create=True))
        self.enterContext(patch.object(system.msvcrt, "open_osfhandle", lambda handle, flags: modes.append(flags) or handle))
        self.home.mkdir()
        (self.home / "1.json.tmp").write_bytes(b"{}")
        with open(self.home / "1.json.tmp", "rb", opener=system.open_to_move) as held:
            self.assertEqual(held.read(), b"{}")
        # read alone; read, write and delete shared; only one that is there
        self.assertEqual((opened, modes), ([(0x80000000, 7, 3)], [os.O_RDONLY]))

    def test_a_home_that_is_a_link_is_refused_even_where_what_it_leads_to_is_the_users_alone(self):
        elsewhere = self.home.parent / "elsewhere"
        elsewhere.mkdir()
        self.access.lists[elsewhere.stat().st_ino] = FOLDER
        self.home.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(OSError, "is a link or junction"):
            config.make_home()
        self.assertEqual(self.access.done, [])

    def test_a_home_made_the_users_alone_part_way_is_made_so_again_with_all_it_holds(self):
        (self.home / "boards").mkdir(parents=True)
        for name in ("config.toml", tokens.FILE):
            (self.home / name).write_text("x", encoding="utf-8")
        self.access.refused = {tokens.FILE}
        with self.assertRaisesRegex(OSError, "Windows error 5"):
            config.make_home()
        self.assertFalse(system.user_alone(self.home, folder=True))  # so the next start goes through it all again
        self.access.refused = set()
        config.make_home()
        for path in (self.home / "config.toml", self.home / tokens.FILE, self.home / "boards"):
            with self.subTest(path=path.name):
                self.assertTrue(system.user_alone(path, folder=path.is_dir()), system.access_list(path))
        self.assertTrue(system.user_alone(self.home, folder=True))

    def test_a_home_that_is_a_link_or_holds_a_file_linked_elsewhere_is_refused_and_nothing_changed(self):
        elsewhere = self.home.parent / "elsewhere"
        (elsewhere / "theirs").mkdir(parents=True)
        self.home.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(OSError, "is a link or junction"):
            config.make_home()
        self.home.unlink()
        self.home.mkdir()
        (self.home / "config.toml").write_text("x", encoding="utf-8")
        os.link(self.home / "config.toml", elsewhere / "shared")  # one file, reached from outside the home too
        with self.assertRaisesRegex(OSError, "config.toml cannot be made yours alone, as it has another link"):
            config.make_home()
        self.assertEqual(self.access.done, [])

    def test_what_a_home_there_already_holds_is_made_the_users_alone_with_it_never_through_a_link(self):
        (self.home / "boards").mkdir(parents=True)
        (self.home / "boards" / "cache.json").write_text("{}", encoding="utf-8")
        (self.home / "config.toml").write_text("x = 1\n", encoding="utf-8")
        # a list of its own, inheriting nothing, that the home's does not replace
        self.access.lists[(self.home / "config.toml").stat().st_ino] = f"O:{SID}D:P(A;;FA;;;{SID})(A;;FR;;;WD)"
        (self.home.parent / "elsewhere").write_text("theirs", encoding="utf-8")
        (self.home / "link").symlink_to(self.home.parent / "elsewhere")
        config.make_home()
        self.assertEqual(sorted(self.access.done), sorted(kept("home", FOLDER) + kept("boards", FOLDER) +
                                                          kept("cache.json", FILE, 2) + kept("config.toml", FILE, 6)))
        self.assertTrue(system.user_alone(self.home / "config.toml"))

    def test_a_home_windows_will_not_make_the_users_alone_is_not_used(self):
        self.access.code = 5
        with self.assertRaisesRegex(OSError, "Windows error 5"):
            tokens.write([])
        self.assertFalse(self.home.exists())
        self.home.mkdir()  # there already, and others may reach it
        with self.assertRaisesRegex(OSError, "Windows error 5"):
            tokens.write([])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_the_user_is_known_by_the_alias_windows_writes_for_the_account_as_by_its_sid(self):
        (self.home / "boards").mkdir(parents=True)
        (self.home / tokens.FILE).write_text('{"pairs": []}\n', encoding="utf-8")
        own = BROAD.replace(SID, "LA")  # what a user who is the built-in Administrator reads, made by plain calls
        self.access.lists = {path.stat().st_ino: own for path in (self.home, self.home / "boards", self.home / tokens.FILE)}
        config.make_home()
        self.assertEqual(sorted(self.access.done), sorted(kept(tokens.FILE, FILE, 14) + kept("boards", FOLDER) +
                                                          kept("home", FOLDER)))
        self.access.lists = {path.stat().st_ino: text.replace(SID, "LA")
                             for path, text in ((self.home, FOLDER), (self.home / tokens.FILE, FILE))}
        self.assertTrue(system.user_alone(self.home, folder=True))
        self.assertEqual(tokens.load(), ([], []))
        self.access.lists[self.home.stat().st_ino] = FOLDER.replace(SID, "LG")  # an alias Windows names another by
        self.assertFalse(system.user_alone(self.home, folder=True))

    def test_a_home_python_made_for_its_owner_system_and_the_administrators_is_made_the_users_alone(self):
        # os.mkdir's mode 0o700 on Windows, since Python 3.13: entries for SYSTEM, the Administrators and OW, the
        # owner rights account, which stands for whoever owns it, so for no one but its owner
        made = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)"
        (self.home / "boards").mkdir(parents=True)
        (self.home / tokens.FILE).write_text('{"pairs": []}\n', encoding="utf-8")
        self.access.lists = {self.home.stat().st_ino: f"O:{SID}{made}",
                             **{path.stat().st_ino: f"O:LA{made.replace('D:P', 'D:AI').replace(';OICI;', ';OICIID;')}"
                                for path in (self.home / "boards", self.home / tokens.FILE)}}
        config.make_home()
        self.assertEqual(sorted(self.access.done), sorted(kept(tokens.FILE, FILE, 14) + kept("boards", FOLDER) +
                                                          kept("home", FOLDER)))

    def test_a_private_file_windows_will_not_make_the_users_alone_is_never_written(self):
        tokens.write([])
        self.access.code = 5
        with self.assertRaisesRegex(OSError, "Windows error 5"):
            tokens.write([{"label": "two", "scrypt": "x", "paired": 1}])
        with self.assertRaisesRegex(OSError, "Windows error 5"):
            config.init()
        self.assertEqual(sorted(path.name for path in self.home.iterdir()), [tokens.FILE])
        self.assertEqual(tokens.load(), ([], []))


@unittest.skipIf(sys.platform == "win32", "Windows's own calls are not faked there: HeldFolderTest makes them")
class WindowsFolderTest(unittest.TestCase):
    """A folder held open on Windows, and what the deck opens, lists, deletes and runs in it: each thing is reached by
    its path, and kept only when the handle opened is in the folder held."""

    def setUp(self):
        self.root, self.access = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(), FakeAccess()
        handles = SimpleNamespace(open_osfhandle=lambda handle, flags: handle, get_osfhandle=lambda handle: handle)
        for name, value in (("WINDOWS", True), ("advapi32", lambda: self.access), ("kernel32", lambda: self.access),
                            ("last_error", lambda: self.access.error)):
            self.enterContext(patch.object(system, name, value))
        self.enterContext(patch.object(system, "msvcrt", handles, create=True))
        self.work = self.root / "steps" / "work"
        self.work.mkdir(parents=True)
        self.elsewhere = self.root / "elsewhere"
        (self.elsewhere / "work").mkdir(parents=True)
        (self.elsewhere / "a.txt").write_text("not yours", encoding="utf-8")
        self.before = self.open_now()
        self.addCleanup(lambda: self.assertEqual(self.open_now(), self.before))  # nothing is left open

    def open_now(self):
        """The descriptors this process has open."""
        found = set()
        for handle in range(256):
            with contextlib.suppress(OSError):
                os.fstat(handle)
                found.add(handle)
        return found

    def hold(self, *names):
        """The folder `names` lead to from the root, held with each folder on the way."""
        handle = system.open_folder(self.root, follow=True)
        for name in names:
            handle = system.inner_folder(handle, name)
        self.addCleanup(system.close_folder, handle)
        return handle

    def misled(self, name, to):
        """CreateFileW that opens `to` for `name`, as it does once a folder on the way was made a junction."""
        real = self.access.CreateFileW
        return patch.object(self.access, "CreateFileW",
                            lambda path, *rest: real(str(to) if Path(path).name == name else path, *rest))

    def test_every_folder_on_the_way_is_held_against_renaming_until_the_last_is_closed(self):
        handle = system.open_folder(self.root, follow=True)
        for name in ("steps", "work"):
            handle = system.inner_folder(handle, name)
        # each to list it, which Windows counts as an access, sharing reading and writing but not deletion
        self.assertEqual(self.access.opens, [(self.root.name, 1, 3), ("steps", 1, 3), ("work", 1, 3)])
        self.assertEqual(len(self.open_now() - self.before), 3)
        self.assertTrue(os.path.samestat(os.fstat(handle), self.work.stat()))
        system.close_folder(handle)
        self.assertEqual(self.open_now(), self.before)

    def test_a_link_a_file_or_nothing_in_a_folders_place_is_refused(self):
        (self.root / "link").symlink_to(self.elsewhere, target_is_directory=True)
        (self.root / "file").write_text("x", encoding="utf-8")
        held = self.hold()
        for name, code in (("link", errno.ELOOP), ("file", errno.ENOTDIR), ("missing", errno.ENOENT)):
            for path, options in ((self.root / name, {}), (name, {"dir_fd": held})):
                with self.subTest(path=path), self.assertRaises(OSError) as refused:
                    system.open_folder(path, **options)
                self.assertEqual(refused.exception.errno, code)
        system.close_folder(system.open_folder(self.root / "link", follow=True))

    def test_what_opens_outside_the_folder_held_is_refused(self):
        (self.work / "a.txt").write_text("yours", encoding="utf-8")
        steps, work = self.hold("steps"), self.hold("steps", "work")
        with self.misled("work", self.elsewhere / "work"), self.assertRaises(OSError) as refused:
            system.open_folder("work", dir_fd=steps)
        self.assertEqual(refused.exception.errno, errno.ELOOP)
        with self.misled("a.txt", self.elsewhere / "a.txt"), self.assertRaises(OSError) as refused:
            system.unlink_in("a.txt", work)
        self.assertEqual(refused.exception.errno, errno.ELOOP)
        self.assertTrue((self.elsewhere / "a.txt").exists())
        # The folder held, emptied, is a junction now: the same file is at the path and open, and it is elsewhere.
        with patch.object(system, "path_in", lambda folder, name: self.elsewhere / name), \
                self.assertRaises(OSError) as refused:
            system.open_no_follow("a.txt", os.O_RDONLY, dir_fd=work)
        self.assertEqual(refused.exception.errno, errno.ELOOP)

    def test_a_removal_that_reaches_outside_the_folder_held_deletes_nothing_by_its_path(self):
        (self.work / "skill").mkdir()
        files = [self.work / "a.txt", self.work / "skill" / "a.txt", self.elsewhere / "a.txt"]
        for file in files[:2]:
            file.write_text("yours", encoding="utf-8")
        work = self.hold("steps", "work")
        for name in ("a.txt", "skill"):
            with self.subTest(name), self.misled("a.txt", self.elsewhere / "a.txt"), self.assertRaises(OSError) as refused:
                system.remove_in(name, work)
            self.assertEqual(refused.exception.errno, errno.ELOOP)
        self.assertEqual([file.exists() for file in files], [True, True, True])

    def test_a_folder_and_the_read_only_files_in_it_are_removed_through_handles(self):
        (self.work / "skill" / "deep").mkdir(parents=True)
        (self.work / "skill" / "deep" / "a.txt").write_text("yours", encoding="utf-8")
        (self.work / "skill" / "deep" / "a.txt").chmod(0o444)
        work = self.hold("steps", "work")
        with patch.object(system, "remove_tree", side_effect=AssertionError("removed by its path")):
            system.remove_in("skill", work)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_a_folder_put_in_place_of_the_emptied_one_is_neither_deleted_nor_made_writable(self):
        made = self.work / "made"
        made.mkdir()
        work = self.hold("steps", "work")
        with system.held_folder("made", dir_fd=work) as inner:
            numbers = system.identity(inner)
        create, mine = self.access.CreateFileW, made / "mine.txt"

        def swap(path, access, *rest):  # as the folder is opened to be deleted, once it was looked at
            if Path(path).name == "made" and access & system.DELETE:
                made.rename(self.work / "moved")
                made.mkdir()
                mine.write_text("mine", encoding="utf-8")
                made.chmod(0o555)
                self.addCleanup(made.chmod, 0o755)
            return create(path, access, *rest)

        with patch.object(self.access, "CreateFileW", swap), self.assertRaises(OSError) as refused:
            system.remove_made("made", work, numbers, "mark")
        self.assertEqual(refused.exception.errno, errno.ELOOP)
        self.assertEqual((mine.read_text(encoding="utf-8"), stat.S_IMODE(made.stat().st_mode)), ("mine", 0o555))

    def test_only_the_name_of_one_thing_in_the_folder_is_taken(self):
        work = self.hold("steps", "work")
        for name in ("", ".", "..", "..\\a.txt", "../a.txt", "a.txt:stream", "C:a.txt"):
            for call in (lambda name: system.open_folder(name, dir_fd=work), lambda name: system.unlink_in(name, work),
                         lambda name: system.open_no_follow(name, os.O_RDONLY, dir_fd=work)):
                with self.subTest(name), self.assertRaises(OSError) as refused:
                    call(name)
                self.assertEqual(refused.exception.errno, errno.EINVAL)

    def test_a_file_in_the_folder_is_read_and_deleted_and_a_folder_there_is_not_deleted(self):
        (self.work / "a.txt").write_text("yours", encoding="utf-8")
        (self.work / "b.txt").symlink_to(self.elsewhere / "a.txt")
        (self.work / "folder").mkdir()
        work = self.hold("steps", "work")
        with os.fdopen(system.open_no_follow("a.txt", os.O_RDONLY, dir_fd=work), "rb") as file:
            self.assertEqual(file.read(), b"yours")
        with self.assertRaises(OSError):
            system.open_no_follow("b.txt", os.O_RDONLY, dir_fd=work)
        self.assertEqual(sorted(system.names_in(work)), ["a.txt", "b.txt", "folder"])
        for name in ("a.txt", "b.txt"):  # the link goes, not what it leads to
            system.unlink_in(name, work)
        with self.assertRaises(PermissionError):
            system.unlink_in("folder", work)
        with self.assertRaises(FileNotFoundError):
            system.unlink_in("a.txt", work)
        self.assertEqual(system.names_in(work), ["folder"])
        self.assertTrue((self.elsewhere / "a.txt").exists())

    def test_a_link_put_in_place_of_a_file_as_it_opens_is_refused_as_a_link_and_never_followed(self):
        (self.work / "a.txt").write_text("yours", encoding="utf-8")
        work, lstat, create, swapped = self.hold("steps", "work"), os.lstat, self.access.CreateFileW, []

        def swap(path):  # once, at the last step before the open, whatever the deck looked at first
            if Path(path).name == "a.txt" and not swapped:
                swapped.append(path)
                (self.work / "a.txt").unlink()
                (self.work / "a.txt").symlink_to(self.elsewhere / "missing")

        def looked(path, *rest, **options):
            found = lstat(path, *rest, **options)
            swap(path)
            return found

        def opened(name, *rest):
            swap(name)
            return create(name, *rest)

        with patch.object(os, "lstat", looked), patch.object(self.access, "CreateFileW", opened), \
                self.assertRaises(OSError) as refused:
            system.open_no_follow("a.txt", os.O_RDONLY, dir_fd=work)
        self.assertEqual(refused.exception.errno, errno.ELOOP)  # followed, it would be a missing file
        self.assertTrue(swapped)

    def test_a_command_runs_at_the_folders_path_with_what_git_keeps_there_held_too(self):
        # Windows lets an empty folder be made a junction while it is held, so one thing in it is held as well.
        (self.work / "a.txt").write_text("yours", encoding="utf-8")
        (self.work / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        work = self.hold("steps", "work")
        self.access.opens.clear()
        with system.running_in(work, self.root) as (cwd, passed):
            self.assertEqual((Path(cwd), passed, self.access.opens), (self.work, (), [(".git", 1, 3)]))
            self.assertEqual(len(self.open_now() - self.before), 4)
            self.assertEqual(system.in_folder(work, ["git", "status"]), ["git", "status"])
        self.assertEqual(len(self.open_now() - self.before), 3)

    def test_a_command_runs_in_no_folder_that_is_empty_or_leads_elsewhere(self):
        work = self.hold("steps", "work")
        self.assertEqual(system.names_in(work), [])
        with self.assertRaises(FileNotFoundError), system.running_in(work, self.root):
            self.fail("it ran")
        (self.work / "a.txt").write_text("yours", encoding="utf-8")
        with self.misled("a.txt", self.elsewhere / "a.txt"):
            for call in (lambda: system.running_in(work, self.root).__enter__(), lambda: system.names_in(work)):
                with self.assertRaises(OSError) as refused:
                    call()
                self.assertEqual(refused.exception.errno, errno.ELOOP)

    def test_a_file_is_deleted_through_a_handle_that_lets_no_one_move_it_meanwhile(self):
        (self.work / "a.txt").write_text("yours", encoding="utf-8")
        work = self.hold("steps", "work")
        self.access.opens.clear()
        system.unlink_in("a.txt", work)
        self.assertEqual(self.access.opens, [("a.txt", system.DELETE, 3)])  # sharing reading and writing, not deletion
        self.assertFalse((self.work / "a.txt").exists())

    def test_a_command_starts_in_no_path_windows_would_read_as_another_folder(self):
        dotted = self.work.parent / "work."
        dotted.mkdir()
        (dotted / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        work = self.hold("steps", "work.")

        def trimmed(path):  # as Windows reads a path without the prefix, dropping a name's trailing dots and spaces
            return re.sub(r"[. ]+(?=[\\/]|$)", "", path)

        with patch.object(os.path, "abspath", trimmed), self.assertRaises(OSError) as refused, \
                system.running_in(work, self.root):
            self.fail("it ran")
        self.assertEqual(refused.exception.errno, errno.EINVAL)
        with system.running_in(self.hold("steps", "work."), self.root) as (cwd, _):  # read as it is written
            self.assertEqual(Path(cwd), dotted)

    def test_a_path_git_starts_in_has_no_prefix(self):
        for long, plain in ((r"\\?\C:\work\tree", r"C:\work\tree"), (r"\\?\UNC\server\share\tree", r"\\server\share\tree")):
            self.assertEqual(system.without_prefix(long), plain)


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


class FolderInTest(unittest.TestCase):
    """system.make_folder_in and system.remove_in, on the system the tests run on."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root, self.outside = Path(temp.name).resolve() / "root", Path(temp.name).resolve() / "outside"
        self.root.mkdir()
        self.outside.mkdir()
        (self.outside / "kept.txt").write_text("kept", encoding="utf-8")
        self.held = system.open_folder(self.root)
        self.addCleanup(system.close_folder, self.held)

    def test_a_folder_is_made_only_where_nothing_is_not_even_a_link(self):
        system.make_folder_in("new", self.held)
        self.assertTrue((self.root / "new").is_dir())
        if system.WINDOWS:  # the user's alone, whatever the folder above lets others do
            self.assertTrue(system.user_alone(self.root / "new", folder=True), system.access_list(self.root / "new"))
        (self.root / "link").symlink_to(self.outside, target_is_directory=True)
        for name in ("new", "link"):
            with self.subTest(name), self.assertRaises(FileExistsError):
                system.make_folder_in(name, self.held)

    def test_a_folder_a_file_or_a_link_is_removed_and_nothing_a_link_leads_to(self):
        (self.root / "full" / "deep").mkdir(parents=True)
        (self.root / "full" / "deep" / "link").symlink_to(self.outside, target_is_directory=True)
        (self.root / "link").symlink_to(self.outside, target_is_directory=True)
        (self.root / "file").write_text("x", encoding="utf-8")
        for name in ("full", "link", "file", "missing"):
            with self.subTest(name):
                system.remove_in(name, self.held)
                self.assertFalse(os.path.lexists(self.root / name))
        self.assertEqual([path.name for path in self.outside.iterdir()], ["kept.txt"])

    def test_a_read_only_file_is_removed(self):
        (self.root / "file").write_text("x", encoding="utf-8")
        (self.root / "file").chmod(0o444)
        system.remove_in("file", self.held)
        self.assertFalse((self.root / "file").exists())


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
        began = time.monotonic()
        with self.assertRaises(tools.Hold):
            tools.run(self.command(), timeout=3)
        self.assert_ended(self.child())
        self.assertLess(time.monotonic() - began, 30)  # not the 60 s the command itself takes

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
        child, began = self.child(), time.monotonic()
        tools.end_app_server(server, [])
        self.assertIsNotNone(server.returncode)
        self.assert_ended(child)
        self.assertLess(time.monotonic() - began, 30)  # not the 60 s the command itself takes

    @unittest.skipUnless(sys.platform == "win32", "test_tools checks reap on a POSIX process group")
    def test_reap_ends_what_a_deck_that_was_killed_left_running_a_child_that_ignores_being_asked_too(self):
        listed = Path(self.marker).with_name("children.json")
        deck = ("import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from deck import tools; "
                "tools.CHILDREN_FILE = Path(sys.argv[2]); tools.run(json.loads(sys.argv[3]))")
        killed = subprocess.Popen([system.own_python(), "-c", deck, str(ROOT), str(listed), json.dumps(self.command("stubborn"))])
        self.addCleanup(killed.wait)
        self.addCleanup(killed.kill)
        child = self.child()
        killed.kill()
        killed.wait(10)
        self.assertEqual(len(tools.reap(listed, grace=2)), 1)
        self.assert_ended(child)


@unittest.skipUnless(sys.platform == "win32", "Windows's own cmd.exe and its .cmd launchers")
class LauncherOnWindowsTest(unittest.TestCase):
    """A prompt with all that cmd.exe reads as syntax reaches an agent started by its bare name unchanged: a fake one
    that is a .cmd launcher, as a test's fake is, and one npm installed, through a command and through a turn."""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.seen = self.folder / "argv.json"
        self.enterContext(patch.dict(os.environ, {"PATH": f"{self.folder};{os.environ['PATH']}"}))

    def heard(self):
        return json.loads(self.seen.read_text(encoding="utf-8"))

    def started(self, name):
        tools.run([name, HOSTILE], cwd=self.folder, timeout=30)
        self.assertEqual(self.heard(), [HOSTILE])
        self.seen.unlink()
        with (self.folder / "1.lock").open("xb") as record:
            system.lock_now(record.fileno())
            child = system.start_detached([name, HOSTILE], self.folder / "1.exit", self.folder / "1.pid", record.fileno(),
                                          cwd=self.folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL)
        self.assertEqual(child.wait(30), 0)
        self.assertEqual(((self.folder / "1.exit").read_text(encoding="utf-8"), self.heard()), ("0", [HOSTILE]))

    def test_a_fake_cmd_agent_gets_the_prompt_as_it_was_given(self):
        fake_command(self.folder / "probe", f"#!{sys.executable}\nimport json, sys\nfrom pathlib import Path\n"
                                            f"Path({str(self.seen)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n")
        self.started("probe")

    @unittest.skipUnless(shutil.which("node"), "no node to run an npm package with")
    def test_an_npm_installed_agent_gets_the_prompt_as_it_was_given(self):
        script = self.folder / "node_modules" / "probe" / "probe.js"
        script.parent.mkdir(parents=True)
        script.write_text(f"require('fs').writeFileSync({json.dumps(str(self.seen))}, JSON.stringify(process.argv.slice(2)));\n",
                          encoding="utf-8")
        (self.folder / "npmprobe.cmd").write_text(NPM_LAUNCHER.format(script=r"node_modules\probe\probe.js"),
                                                     encoding="utf-8", newline="")
        self.started("npmprobe")

    def turn(self, folders, args):
        """Start `args` as an agent's turn with only `folders` on PATH before Windows's own; what it was given."""
        path = ";".join([*(str(folder) for folder in folders), str(Path(os.environ["SYSTEMROOT"], "System32"))])
        turn = self.folder / "turns" / str(len(list(self.folder.glob("turns/*"))))
        with patch.dict(os.environ, {"PATH": path}):
            turns.start_turn(turn, args, self.folder, tools.agent_env("copilot"), "copilot")
        deadline = time.monotonic() + 30
        while system.lock_held(turn / "1.json", system.open_to_move) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(turns.exit_status(turn, 1), 0, turns.read_text(turn / "1.log"))
        return self.heard()

    @unittest.skipUnless(shutil.which("node"), "no node to stand in for an agent's program")
    def test_a_turn_starts_the_copy_that_takes_a_prompt_of_several_lines_and_refuses_when_there_is_none(self):
        # A turn's waiter runs in the folder, and Windows may keep it a moment after the turn has ended.
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))).resolve()
        self.seen = self.folder / "argv.json"
        prompt, node = f"--prompt=first line\n\n{HOSTILE}\r\nlast line\n", shutil.which("node") or ""
        bat, exe, npm = (self.folder / name for name in ("bat", "exe", "npm"))
        script = npm / "node_modules" / "copilot" / "copilot.js"
        for folder in (bat, exe, script.parent):
            folder.mkdir(parents=True)
        (bat / "copilot.bat").write_text("@exit /b 9\n", encoding="utf-8", newline="\r\n")
        script.write_text(f"require('fs').writeFileSync({json.dumps(str(self.seen))}, JSON.stringify(process.argv.slice(2)));\n",
                          encoding="utf-8")
        shutil.copy(node, exe / "copilot.exe")  # node itself, which runs the script its first argument names
        (npm / "copilot.cmd").write_text(NPM_LAUNCHER.format(script=r"node_modules\copilot\copilot.js"), encoding="utf-8", newline="")
        self.assertEqual(self.turn((bat, exe), ["copilot", str(script), prompt]), [prompt])
        self.seen.unlink()
        (self.folder / "deck").mkdir()  # not the folder the turn runs in
        with contextlib.chdir(self.folder / "deck"):
            self.assertEqual(self.turn((bat, Path("..", "exe")), ["copilot", str(script), prompt]), [prompt])
        self.seen.unlink()
        self.assertEqual(self.turn((bat, npm, Path(node).parent), ["copilot", prompt]), [prompt])
        with self.assertRaises(tools.Hold) as held:
            self.turn((bat,), ["copilot", prompt])
        self.assertIn(str(bat / "copilot.bat").lower(), str(held.exception).lower())
        self.assertNotRegex(str(held.exception), "first line|quoted|pwned|last line")
