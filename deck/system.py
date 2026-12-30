"""The calls that tie the deck to one operating system. Every other module reaches them through here, so a
port to another platform has this one module to change.

Today: an exclusive lock on a file, opening a file or a folder without following a link at its path, listing a folder
held open and opening or deleting what is in it, reading the plain files of a folder that code the deck does not
trust wrote to, whether a file is the user's own and only theirs to write, running a command inside a folder given as
an open descriptor, whether a process runs, when it began and the environment it was started with, starting a command in a process group of its own and ending that group,
starting one that outlives the deck, leaves its pid and exit status in files and holds a lock while it runs,
starting a command in a sandbox and what that sandbox blocks, waiting until a pipe has something to read,
how to install each command the deck runs, where Claude Code's managed settings live, the deck as a login service (a launchd LaunchAgent):
defining and loading it, whether it runs as one, and unloading it, which Windows refuses, and a secret kept in the login Keychain,
or on Windows in Credential Manager, and a file or folder only the user may reach.

The locks, the opens, the folder held open, the private file, the process groups and the command that outlives the deck (a Job Object each) have a Windows path too, so the deck imports and its tests run there, and remove_tree removes a folder Windows holds on to."""
import contextlib
import ctypes
import errno
import functools
import os
import plistlib
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
import weakref
from pathlib import Path
from types import SimpleNamespace

WINDOWS = sys.platform == "win32"
# Whether the deck has a sandbox to run a project's commands in. Every project command it runs reads this one
# flag and is refused, never run unsandboxed, where it is false: Windows today.
SANDBOX = not WINDOWS
if WINDOWS:
    import msvcrt
else:
    import fcntl

# os.O_NONBLOCK keeps an open from waiting on a FIFO someone put at the path. Windows has neither.
NO_WAIT = 0 if WINDOWS else os.O_NONBLOCK

# Ways out of the test sandbox through other processes, which its profile denies: launchd jobs, opening
# apps, AppleEvents, the Keychain.
BLOCKED_PROGRAMS = ["/bin/launchctl", "/usr/bin/open", "/usr/bin/osascript", "/usr/bin/security"]
BLOCKED_SERVICES = ["com.apple.coreservices.launchservicesd", "com.apple.coreservices.appleevents",
                    "com.apple.SecurityServer", "com.apple.securityd"]

# How to get each command the deck runs, for doctor's Setup list: Homebrew's and Apple's on macOS, and on Windows
# winget's, or for Codex, which winget does not carry, Codex's own installer. npm's would put a codex.cmd on PATH,
# which Windows does not start by the bare name the deck runs.
MACOS_INSTALL = {"python": "brew install python@3.12", "claude": "brew install --cask claude-code",
                 "codex": "brew install --cask codex", "copilot": "brew install copilot-cli", "git": "xcode-select --install"}
WINDOWS_INSTALL = {"python": "winget install Python.Python.3.12", "claude": "winget install Anthropic.ClaudeCode",
                   "codex": 'powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 | iex"',
                   "copilot": "winget install GitHub.Copilot",
                   "git": "winget install Git.Git"}
INSTALL = WINDOWS_INSTALL if WINDOWS else MACOS_INSTALL
AGENTS = ("claude", "codex", "copilot")  # the commands the deck gives a prompt, which has line breaks
# What updates an agent that neither Homebrew nor winget installed. Codex has no entry: an old one takes `update` for a prompt.
OWN_UPDATE = {"claude": "claude update", "copilot": "copilot update"}
# Codex's own installer keeps each release in <CODEX_HOME>/packages/standalone, and links the command to it.
CODEX_STANDALONE = re.compile(r"(.+)[\\/]packages[\\/]standalone[\\/]")
# What a command pasted into PowerShell or cmd.exe cannot hold inside its double quotes as it is: what starts a variable
# or an escape there, "!" in a cmd.exe started with /v:on among them, and every character PowerShell takes for a quote.
PASTED_SYNTAX = re.compile("[$`%!'\u2018-\u201b\u201c-\u201e]")
SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")  # the folders a login service's PATH ends with


def update_command(name, path):
    """What updates the agent `name` found at `path`: the package manager that keeps it there, by the folder the path
    leads to, else its own command, npm or Codex's own installer; for any other Codex, or one not found, what installs it."""
    leads = os.path.realpath(path) if path else ""
    if brewed := re.search(r"/(?:Caskroom|Cellar)/([^/]+)/", leads):
        return f"brew upgrade {brewed[1]}"
    if "winget" in f"{path} {leads}".lower() and name in OWN_UPDATE:
        return WINDOWS_INSTALL[name].replace("winget install", "winget upgrade")
    if name in OWN_UPDATE:
        return OWN_UPDATE[name]
    npm = "node_modules" in leads or (leads.lower().endswith(LAUNCHERS) and npm_script(leads))
    if npm:
        return "npm install -g @openai/codex@latest"
    own = CODEX_STANDALONE.match(leads)
    return codex_installer(own[1], path) if own else INSTALL[name]


def codex_installer(home, path):
    """Codex's own installer, which updates the copy it keeps in `home` and starts from `path`. It is told that home,
    and the folder of the command, where a terminal that sets neither would have it install another copy instead."""
    # A relative PATH entry is one from the deck's folder, not from the terminal's. Windows itself is asked for its own:
    # Path.absolute() leaves D:tools, from the folder last used on that drive, as it is on Python 3.11. Elsewhere abspath
    # would drop a ".." after a link, and so name another folder.
    path = Path(os.path.abspath(path)) if WINDOWS else Path(path).absolute()  # noqa: PTH100 -- resolve follows links
    bin_ = (Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local", "Programs/OpenAI/Codex/bin") if WINDOWS
            else Path.home() / ".local/bin")
    named = [("CODEX_HOME", home, Path.home() / ".codex")]
    if not CODEX_STANDALONE.match(str(path)):  # started from the installer's own folder, the command's is not known
        named.append(("CODEX_INSTALL_DIR", str(path.parent), bin_))
    given = [(name, value) for name, value, default in named
             if os.environ.get(name) or os.path.normcase(os.path.realpath(value)) != os.path.normcase(os.path.realpath(default))]
    if not WINDOWS:
        return " ".join(["curl -fsSL https://chatgpt.com/codex/install.sh |", *(f"{name}={shlex.quote(value)}" for name, value in given), "sh"])
    # Set-Item, not $env:, which PowerShell would fill in inside the double quotes before it starts the inner one.
    sets = "".join(f"Set-Item Env:{name} {powershell_text(value)}; " for name, value in given)
    return WINDOWS_INSTALL["codex"].replace('-c "', f'-c "{sets}')


def powershell_text(value):
    """`value` as PowerShell code to put inside the double quotes of a command a person pastes into a terminal: a
    character the terminal's own shell would read is named by its number, so only the inner PowerShell sees it."""
    text = PASTED_SYNTAX.sub(lambda found: f"'+[char]{ord(found[0])}+'", value)
    return f"'{text}'" if text == value else f"('{text}')"


def native_programs(script, name):
    """The native programs called `name` that the npm package of `script` may start: in the package for each system,
    which npm puts inside the package or beside it, as node looks for it, or in the package itself, as older ones had it."""
    package = re.match(r"(.*[\\/]node_modules[\\/](?:@[^\\/]+[\\/])?[^\\/]+)[\\/]", script)
    if not package:
        return []
    root = Path(package[1])
    scoped = root.relative_to(next(folder for folder in root.parents if folder.name == "node_modules")).as_posix()
    homes = [root, *(home for folder in (root, *root.parents) for home in folder.glob(f"node_modules/{scoped}-*"))]
    return sorted({str(file) for home in homes for file in (*home.glob(f"{name}*"), *home.glob(f"vendor/*/*/{name}*"))
                   if file.name.lower() in (name, f"{name}.exe")})


def copy_at(path):
    """What tells the program at `path` from another put in its place: the file it leads to, and for an npm launcher
    its package's script too, and the native programs an npm package's script may start, each with its id, size and
    times. None for no path."""
    if not path:
        return None
    script = npm_script(path) if path.lower().endswith(LAUNCHERS) else None
    files = [path, *(script or [])[1:]]
    seen = []
    for file in (*files, *native_programs(os.path.realpath(files[-1]), Path(path).stem)):
        leads = os.path.realpath(file)
        try:
            found = Path(leads).stat()
        except OSError:
            seen.append((leads,))
        else:
            # npm gives every file one old modification time, so the id and the change time tell its copies apart.
            seen.append((leads, found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns))
    return tuple(seen)


def deck_line(args):
    """How a person runs the deck's command `args` from a terminal: Windows's Python installs the py launcher, and
    no python3."""
    return f"{'py' if WINDOWS else 'python3'} -m deck {args}"


def claude_managed():
    """The folder Claude Code reads managed settings from, whose .claude/skills it runs over every other skill."""
    if WINDOWS:
        return Path("C:/Program Files/ClaudeCode")
    return Path("/Library/Application Support/ClaudeCode" if sys.platform == "darwin" else "/etc/claude-code")


def vscode_storage():
    """The file in which VS Code lists your profiles."""
    if WINDOWS:
        folder = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        folder = Path.home() / "Library" / "Application Support"
    else:
        folder = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return folder / "Code" / "User" / "globalStorage" / "storage.json"


# What cmd.exe reads as syntax of its own, and the space, which ends an argument
CMD_SYNTAX = re.compile(r'([()\][%!^"`<>&|;, *?])')
LAUNCHERS = (".cmd", ".bat")


def cmd_argument(arg):
    """`arg` quoted as the program a .cmd launcher starts reads it, then escaped twice for cmd.exe: once for the line
    that starts the launcher, and once for the launcher's own line, into which %* puts it as it was given."""
    if "\n" in arg or "\r" in arg:  # not quoted: it may be a prompt, and the words go on a card
        raise ValueError("cmd.exe cannot pass on an argument with a line break")
    # Backslashes count only before a quote: double those, and escape the quote, as the program's parser reads them
    quoted = '"' + re.sub(r'(\\*)\Z', r"\1\1", re.sub(r'(\\*)"', r'\1\1\\"', arg)) + '"'
    return CMD_SYNTAX.sub(r"^\1", CMD_SYNTAX.sub(r"^\1", quoted))


def startable(args):
    """What subprocess starts to run `args`, whose first is a program found on PATH or its bare name. On Windows a bare
    name is first the file PATH finds for it (resolved). Windows runs a .cmd or .bat launcher, such as VS Code's
    code.cmd, only through cmd.exe, which reads the line for syntax of its own and would let an argument end the
    command and start another: so the deck writes that line itself."""
    args = resolved(args) if WINDOWS else list(args)
    if not (WINDOWS and args[0].lower().endswith(LAUNCHERS)):
        return args
    # A Windows path holds no quote, and inside quotes a space or an = does not end the launcher's name. A % there
    # would still start a variable's name: %cd:~,% names none a folder holds and comes out as nothing, so each % of
    # the path stays. The launcher and the escapes rely on command extensions on and delayed expansion off, which
    # cmd.exe's own settings may change.
    launcher = args[0].replace("%", "%%cd:~,%")
    line = " ".join([f'"{launcher}"', *map(cmd_argument, args[1:])])
    return f'"{os.environ.get("COMSPEC") or "cmd.exe"}" /d /e:on /v:off /s /c "{line}"'


# The whole of npm's launcher for a package's script run by node alone, as npm writes it, older and newer: one that
# also sets a variable, gives node a flag, starts another program or runs a step of its own does not match.
NPM_LAUNCHER = re.compile(
    r'@ECHO off\nGOTO start\n:find_dp0\nSET dp0=%~dp0\nEXIT /b\n:start\nSETLOCAL\nCALL :find_dp0\n\n'
    r'IF EXIST "%dp0%\\node\.exe" \(\n  SET "_prog=%dp0%\\node\.exe"\n\) ELSE \(\n  SET "_prog=node"\n'
    r'(?:  SET PATHEXT=%PATHEXT:;\.JS;=;%\n)?\)\n\n'
    r'endLocal & goto #_undefined_# 2>NUL \|\| title %COMSPEC% & (?:set PATHEXT=%PATHEXT:;\.JS;=;% & )?'
    r'"%_prog%" +"%dp0%\\([^"%\n]+\.[cm]?js)" %\*\n?', re.IGNORECASE)


def resolved(args):
    """`args` with a bare command name first made the file `program` finds for it: Windows starts only an .exe by its
    bare name, and npm installs Codex and Copilot as .cmd launchers alone. An npm launcher hands its arguments to node
    and its package's script and does nothing else, so those start in its place, and no cmd.exe reads a prompt."""
    name, *rest = args
    found = None if re.search(r"[\\/:]", name) else program(name)
    if not found:
        return [name, *rest]
    script = npm_script(found) if found.lower().endswith(LAUNCHERS) else None
    return [*(script or [found]), *rest]


def npm_script(launcher):
    """The node and the script the npm launcher `launcher` starts, the node beside it first as the launcher takes it;
    None for a launcher of another kind, which runs as it is, or with no script or node to start. A node that is a launcher
    itself does not count: cmd.exe would read the prompt after all."""
    script = npm_target(launcher)
    beside = Path(launcher).parent / "node.exe"
    node = str(beside) if beside.is_file() else next((file for file in programs("node") if not file.lower().endswith(LAUNCHERS)), None)
    return [node, script] if script and node and os.path.isfile(script) else None  # noqa: PTH113 -- as in programs


def npm_target(launcher):
    """The script the npm launcher `launcher` hands to node; None for a launcher of another kind."""
    try:
        text = Path(launcher).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    found = NPM_LAUNCHER.fullmatch(text.replace("\r\n", "\n"))
    return str(Path(launcher).parent / found[1]) if found else None


def refuses_prompt(path):
    """Why the agent at `path` cannot be given a prompt, which has line breaks; "" when it can, as a program or an npm
    launcher whose script the deck starts with node can."""
    if not (WINDOWS and path.lower().endswith(LAUNCHERS)) or npm_script(path):
        return ""
    if script := npm_target(path):
        if not os.path.isfile(script):  # noqa: PTH113 -- as in programs
            return f"npm's launcher starts a script that is not there, {script}"
        return "npm's launcher needs node, and there is no node.exe beside it or on the deck's PATH"
    return "Windows runs this launcher through cmd.exe, which cannot pass on a prompt with a line break"


def path_folders():
    """The folders PATH lists, as `program` searches them: with no PATH set, the system's own; with an empty one, none."""
    if not WINDOWS:  # as shutil.which reads it; os.get_exec_path differs in both of those cases
        path = os.environ.get("PATH")
        path = os.confstr("CS_PATH") if path is None else path
        return path.split(os.pathsep) if path else []
    # Windows reads a quoted entry of PATH as one folder, a semicolon in it too, and drops the quotes
    entries = re.findall(r'(?:[^;"]|"[^"]*"?)+', os.environ.get("PATH", ""))
    return [folder for folder in (entry.replace('"', "") for entry in entries) if folder]


def path_said(folders):
    """The folders of path_folders written as one PATH, so two lists that differ are never written alike: on Windows
    a folder with a semicolon in its name is quoted, as PATH itself has it."""
    if not WINDOWS:  # no folder of PATH holds the colon there
        return os.pathsep.join(folders)
    return ";".join(f'"{folder}"' if ";" in folder else folder for folder in folders)


def program(name):
    """The file that starts the command `name` from a folder PATH lists, or None: the first, but for an agent on Windows
    the first that can be given a prompt, if any can. VS Code puts a copilot.bat of its own before the real copilot on
    its terminals' PATH, which a deck started from one gets too."""
    if not WINDOWS:
        return shutil.which(name)
    found = list(programs(name))
    fit = (file for file in found if name not in AGENTS or not refuses_prompt(file))
    return next(fit, found[0] if found else None)


def programs(name):
    """Every file on Windows that starts the command `name` from a folder PATH lists, in its order. Only an ending of
    PATHEXT the deck can start counts, so VS Code's shell script `code` beside its code.cmd does not, which Python
    3.12.0's shutil.which takes; nor does a file in the working folder, which shutil.which looks in first. Each file is
    named in full: a turn's waiter runs in another folder, from where a relative entry of PATH leads elsewhere."""
    endings = [ending for ending in (os.environ.get("PATHEXT") or ".com;.exe;.bat;.cmd").split(";")
               if ending.lower() in (".com", ".exe", *LAUNCHERS)]
    for folder in path_folders():
        for ending in endings:
            found = os.path.abspath(Path(folder) / f"{name}{ending}")  # noqa: PTH100 -- resolve follows links
            if os.path.isfile(found):  # noqa: PTH113 -- Path.is_file before 3.14 raises on a folder it may not look into
                yield found


def open_no_follow(path, flags, mode=0o600, dir_fd=None):
    """os.open that refuses a symbolic link at `path`: a file the deck writes or trusts is never one that
    someone pointed elsewhere. A file it creates gets `mode`, 0600 unless asked otherwise. With `dir_fd`,
    `path` is a name inside the folder open as that descriptor. Only the last name is checked: a folder
    above it may be a link."""
    if WINDOWS and dir_fd is not None and not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
        return read_in(path, dir_fd)
    if WINDOWS:
        return open_no_reparse(path, flags, mode, folder=dir_fd)
    return os.open(path, flags | os.O_NOFOLLOW, mode, dir_fd=dir_fd)


def is_link(found):
    """Whether os.lstat found a link: a symbolic link, or on Windows any reparse point, a junction too."""
    reparse = getattr(found, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    return stat.S_ISLNK(found.st_mode) or bool(reparse)


def refuse_link(path):
    """os.lstat of `path`, or an OSError when it is a link."""
    found = os.lstat(path)
    if is_link(found):
        raise OSError(errno.ELOOP, "A link, not the file itself", str(path))
    return found


def open_no_reparse(path, flags, mode, opener=None, folder=None):
    """open_no_follow on Windows, which has no O_NOFOLLOW: its open follows a symbolic link or a junction.
    The path is checked before the open, and again after it, for no link and for the very file the
    descriptor has open; a file opened to be truncated is truncated only once both checks pass. What that
    leaves open beside O_NOFOLLOW: a link put there between the first check and the open is followed, so an
    open that creates a file has created it where the link leads before it is refused. O_BINARY: the deck
    writes its own line endings. `opener`, os.open unless given, opens as os.open does. With `folder`, `path` is
    a name in the folder open as that descriptor (path_in), and a file opened anywhere else is refused."""
    if folder is not None:
        path = path_in(folder, path)
    with contextlib.suppress(FileNotFoundError):  # one the open will create
        refuse_link(path)
    handle = (opener or os.open)(path, flags & ~os.O_TRUNC | getattr(os, "O_BINARY", 0), mode)
    try:
        found, opened = refuse_link(path), os.fstat(handle)
        if (found.st_dev, found.st_ino) != (opened.st_dev, opened.st_ino):
            raise OSError(errno.ELOOP, "Another file was put in its place while it opened", str(path))
        if folder is not None:
            refuse_outside(msvcrt.get_osfhandle(handle), folder)
        if flags & os.O_TRUNC:
            os.ftruncate(handle, 0)
    except BaseException:
        os.close(handle)
        raise
    return handle


def open_folder(path, dir_fd=None, follow=False):
    """The folder at `path` open as a descriptor, for names inside it (dir_fd) and for in_folder. A link at
    `path` is refused unless `follow`. On Windows no one can rename, replace or delete the folder while it is
    open (see HELD), and `dir_fd`, as everywhere here, is a folder this opened."""
    if WINDOWS:
        return hold_folder(path, dir_fd, follow)
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | (0 if follow else os.O_NOFOLLOW), dir_fd=dir_fd)


def inner_folder(folder, name):
    """open_folder of `name` in the folder open as `folder`, to go on from in its place: `folder` is closed, or on
    Windows kept open until close_folder closes both, so that no folder on the way is replaced meanwhile."""
    inner = open_folder(name, dir_fd=folder)
    if WINDOWS:
        return Below.made(inner, folder)
    os.close(folder)
    return inner


def close_folder(folder):
    """Close a folder that open_folder or inner_folder opened, with every folder held for it."""
    while folder is not None:
        above = getattr(folder, "above", None)
        os.close(folder)
        folder = above


@contextlib.contextmanager
def held_folder(path, dir_fd=None):
    """The folder at `path` held open as a descriptor while the block runs, so it is still that one whatever is put at
    `path` meanwhile, or on Windows so that nothing can be."""
    held = open_folder(path, dir_fd=dir_fd)
    try:
        yield held
    finally:
        close_folder(held)


def names_in(folder):
    """The names of everything in the folder open as `folder`."""
    if not WINDOWS:
        with os.scandir(folder) as entries:
            return [entry.name for entry in entries]
    try:
        with in_place(folder) as path, os.scandir(path) as entries:
            return [entry.name for entry in entries]
    except FileNotFoundError:  # in_place holds no empty folder
        return []


def unlink_in(name, folder):
    """Delete the file `name`, or a link there and not what it leads to, in the folder open as `folder`; a folder
    there is an OSError."""
    if not WINDOWS:
        os.unlink(name, dir_fd=folder)
        return
    # Without FILE_FLAG_BACKUP_SEMANTICS Windows opens no folder. What is deleted is what was opened, then found here,
    # and shared with no one for deletion, so no one can move it elsewhere between the two.
    with opened(open_entry(name, folder, DELETE, FILE_SHARE_READ_WRITE, FILE_FLAG_OPEN_REPARSE_POINT)) as handle:
        set_information(handle, FILE_DISPOSITION_INFO, ctypes.c_ubyte(1), name)


def delete_in(name, folder, made=None):
    """Delete the file, link or empty folder `name` in the folder open as `folder` on Windows, through one handle that
    is found to be in the folder. With `made`, only the folder it identifies (identity), and no link, as that handle
    shows it: one put in its place is an OSError and is not changed. A read-only one, which Windows does not delete,
    is first made writable through that handle."""
    handle = open_entry(name, folder, DELETE | FILE_WRITE_ATTRIBUTES, FILE_SHARE_READ_WRITE, OPEN_AS_IS)
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY)  # for identity; closing it closes the handle
    except BaseException:
        advapi32().CloseHandle(handle)
        raise
    try:
        attributes = file_kind(handle)[0]
        if made is not None:
            refuse_other(descriptor, attributes, made, name)
        if attributes & stat.FILE_ATTRIBUTE_READONLY:
            writable = BasicInfo(attributes=stat.FILE_ATTRIBUTE_NORMAL)  # its times, left 0, stay as they are
            set_information(handle, FILE_BASIC_INFO, writable, name)
        set_information(handle, FILE_DISPOSITION_INFO, ctypes.c_ubyte(1), name)
    finally:
        os.close(descriptor)


def refuse_other(descriptor, attributes, made, name):
    """An OSError unless `descriptor`, whose file has `attributes`, is the folder `made` identifies and no link."""
    link = attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if link or not attributes & stat.FILE_ATTRIBUTE_DIRECTORY or identity(descriptor) != made:
        raise OSError(errno.ELOOP, "Another was put in the folder's place", name)


def set_information(handle, kind, value, name):
    """SetFileInformationByHandle of the ctypes `value`, on the way to deleting `name`."""
    if not advapi32().SetFileInformationByHandle(handle, kind, ctypes.pointer(value), ctypes.sizeof(value)):
        raise OSError(errno.EACCES, f"Windows did not delete it (Windows error {last_error()})", name)


def make_folder_in(name, folder, private=True):
    """Make the folder `name` in the folder open as `folder`: this user's alone, mode 0700 or on Windows user_only's
    access list, unless not `private`. A FileExistsError when anything is there already, a link too."""
    if not WINDOWS:
        os.mkdir(name, 0o700 if private else 0o777, dir_fd=folder)
    elif not private:
        Path(path_in(folder, name)).mkdir()
    elif code := make_private_folder(path_in(folder, name)):
        if code == ERROR_ALREADY_EXISTS:
            raise FileExistsError(errno.EEXIST, "It is there already", name)
        raise OSError(errno.EACCES, f"Windows did not make it (Windows error {code})", name)


def rename_new(name, new, folder, source=None):
    """Rename `name`, in the folder open as `source` or else `folder`, to `new` in the folder open as `folder`, in one
    step that never takes the place of anything: a FileExistsError when anything is at `new`, an empty folder too,
    which a plain rename replaces except on Windows. Across volumes it is an OSError with errno EXDEV."""
    source = folder if source is None else source
    if WINDOWS:
        Path(path_in(source, name)).rename(path_in(folder, new))
        return
    # RENAME_EXCL of macOS's renameatx_np, and RENAME_NOREPLACE of Linux's renameat2.
    call, flag = ("renameatx_np", 0x4) if sys.platform == "darwin" else ("renameat2", 0x1)
    rename = getattr(ctypes.CDLL(None, use_errno=True), call, None)
    if rename is None:
        raise OSError(errno.ENOSYS, "This system renames nothing without replacing what is there")
    if rename(source, os.fsencode(name), folder, os.fsencode(new), flag):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), new)


def remove_in(name, folder):
    """Remove `name`, a file or a folder with all it holds, from the folder open as `folder`; nothing when it is not
    there. A link there goes, and nothing it leads to."""
    if WINDOWS:
        retried(functools.partial(remove_held, name, folder))
        return
    try:
        unlink_in(name, folder)
        return
    except FileNotFoundError:
        return
    except OSError:  # a folder
        pass
    if not shutil.rmtree.avoids_symlink_attacks:
        raise OSError(errno.ENOSYS, "This Python removes no folder without following links")
    shutil.rmtree(name, dir_fd=folder)


def remove_held(name, folder):
    """remove_in on Windows: a folder is emptied while held open, and everything is deleted through a handle found to
    be in the folder held (delete_in). What is reached anywhere else is an OSError, and stays."""
    with contextlib.suppress(FileNotFoundError):
        try:
            inner = open_folder(name, dir_fd=folder)
        except OSError as error:
            if error.errno not in (errno.ENOTDIR, errno.ELOOP):  # a file or a link, which delete_in looks at again
                raise
        else:
            try:
                for entry in names_in(inner):
                    remove_held(entry, inner)
            finally:
                close_folder(inner)
        delete_in(name, folder)


def identity(folder):
    """What tells the folder open as `folder` from any other that is later given its name."""
    found = os.fstat(folder)
    return [found.st_dev, found.st_ino]


def remove_made(name, folder, made, mark):
    """Remove the folder `name`, with all it holds, from the folder open as `folder`, if it is the one `made`
    identifies (identity) and it holds the empty file `mark`: a folder made once that one was deleted can be given
    its identity. Its name alone marks, so it is there whole or not at all. Anything else by that name, or nothing,
    is left alone. What goes is removed from inside the folder held open, so one put at `name` meanwhile loses
    nothing. An empty folder with that identity goes without the file, which is removed last: a removal that failed
    is finished by the next."""

    def marked(inner):
        return identity(inner) == made and plain_file(mark, 0, inner) is not None

    def empty(inner):
        for entry in sorted(names_in(inner), key=lambda entry: entry == mark):
            remove_in(entry, inner)

    in_folder_named(name, folder, marked, empty)
    # The folder itself goes by its name, so it is looked at again once empty: another may have taken the name. It goes
    # only by an operation that removes nothing but an empty folder, so whatever gains a file meanwhile stays. What
    # takes the name after that look goes only if it is an empty folder: rmdir removes nothing by what identifies it.
    if in_folder_named(name, folder, lambda inner: identity(inner) == made and not names_in(inner)):
        if WINDOWS:
            delete_in(name, folder, made)
        else:
            os.rmdir(name, dir_fd=folder)


def in_folder_named(name, folder, wanted, act=None):
    """Whether the folder `name` in the folder open as `folder` is there and `wanted`, asked of it held open; then
    `act` gets it too. A file or a link by that name is not one."""
    try:
        inner = open_folder(name, dir_fd=folder)
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):  # gone, a file, or a link
            return False
        raise
    try:
        if not wanted(inner):
            return False
        if act:
            act(inner)
        return True
    finally:
        close_folder(inner)


def plain_files(folder, held, most, size):
    """The plain files directly in `folder`, a folder that code the deck does not trust wrote to and may still be
    writing to: the contents of at most `most` of them, `size` bytes in all, by name, and the names of everything
    else there. They are taken in the order of their names, and one that does not fit is left out whole.

    `held` is the folder above it, which that code could have moved, as held_folder gave it before the code ran:
    `folder` is the one of its name in there. No link is followed, one at `folder` included (an OSError), and each
    file is read through the descriptor it was checked by, inside the folder opened here, so one swapped for a
    link meanwhile leads nowhere."""
    handle = open_folder(Path(folder).name, dir_fd=held)
    try:
        taken, left = {}, []
        for name in sorted(names_in(handle)):
            held = plain_file(name, size, handle) if len(taken) < most else None
            if held is None:
                left.append(name)
            else:
                taken[name] = held
                size -= len(held)
        return taken, left
    finally:
        close_folder(handle)


def plain_file(path, size, dir_fd):
    """What the file at `path` holds, or None when it is no plain file, has a second name (a hard link, whose other
    name may be anywhere), holds more than `size` bytes or cannot be read."""
    try:
        handle = open_no_follow(path, os.O_RDONLY | NO_WAIT, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        found = os.fstat(handle)
        if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1 or found.st_size > size:
            return None
        with os.fdopen(handle, "rb", closefd=False) as file:
            held = file.read(size + 1)  # it may have grown since
        return held if len(held) <= size else None
    except OSError:
        return None
    finally:
        os.close(handle)


def private_file(found, handle=None):
    """Whether the file os.fstat found, open as the descriptor `handle`, is a plain file of this user's that no
    one else can write. On Windows who may reach a file is in its access list, which os.stat does not read:
    there that list, read through `handle`, must let no one else reach it at all."""
    if WINDOWS:
        return stat.S_ISREG(found.st_mode) and handle is not None and user_alone(handle)
    return stat.S_ISREG(found.st_mode) and found.st_uid == os.getuid() and not found.st_mode & 0o022


# Runs a command inside a folder given as an open descriptor. macOS has no chdir into /dev/fd/N, and a
# preexec_fn is not safe in the deck's threads, so a Python of its own does the fchdir, then becomes the
# command.
IN_FOLDER = "import os, sys; fd = int(sys.argv[1]); os.fchdir(fd); os.close(fd); os.execvp(sys.argv[2], sys.argv[2:])"


def in_folder(handle, args):
    """The command line that runs `args` inside the folder open as the descriptor `handle`, which the
    caller passes to the child (pass_fds) and closes itself. On Windows that is `args` as they are, as the
    command starts in the folder: running_in gives what to start either with."""
    if WINDOWS:
        return args
    return [sys.executable, "-I", "-S", "-c", IN_FOLDER, str(handle), *args]


@contextlib.contextmanager
def running_in(handle, cwd):
    """What to start in_folder's command with, for a command that ends with the block: the working folder, `cwd` or on
    Windows the path of the folder open as `handle`, held where it is (in_place); and the descriptors to pass it."""
    if not WINDOWS:
        yield cwd, (handle,)
        return
    with in_place(handle) as path:
        plain = without_prefix(path)
        # Without the prefix Windows reads a path its own way, dropping a name's trailing dots and spaces, say
        if os.path.abspath(plain) != plain:  # noqa: PTH100 -- how Windows itself reads it; resolve follows links
            raise OSError(errno.EINVAL, "Without its prefix, Windows would read the folder's path as another", plain)
        yield plain, ()


# Windows has no dir_fd and gives a command no open folder to run in, so there the deck reaches what is in a folder by
# its path, and keeps that path from leading anywhere else. A folder is opened to be listed, which Windows counts as
# an access, without sharing its deletion: no one can then rename, replace or delete it. Each folder on the way to it
# is held the same. What is opened by such a path is kept only when the handle itself is found to be in the folder.
# What is left is an empty folder, which Windows lets anyone turn into a junction, held or not: in_place.
HELD = 0x1  # FILE_LIST_DIRECTORY, or of a file FILE_READ_DATA
GENERIC_READ = 0x80000000
DELETE, FILE_WRITE_ATTRIBUTES = 0x10000, 0x100
FILE_BASIC_INFO, FILE_DISPOSITION_INFO = 0, 4
FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT = 0x02000000, 0x00200000
OPEN_AS_IS = FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT  # a folder, and a link rather than where it leads
FILE_SHARE_READ_WRITE, FILE_SHARE_ALL, OPEN_EXISTING = 0x3, 0x7, 3  # 0x7: read, write, delete
ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND, INVALID_HANDLE = 2, 3, ctypes.c_void_p(-1).value


class BasicInfo(ctypes.Structure):
    """FILE_BASIC_INFO: a file's four times, then its attributes."""

    _fields_ = [("times", ctypes.c_int64 * 4), ("attributes", ctypes.c_uint32)]


class Below(int):
    """The descriptor of a folder inner_folder opened on Windows, with that of the folder `above` it, held as long."""

    above: int

    @classmethod
    def made(cls, handle, above):
        found = cls(handle)
        found.above = above
        return found


def open_handle(path, access, share, flags):
    """A handle to what is at `path` on Windows; a FileNotFoundError when nothing is."""
    handle = advapi32().CreateFileW(str(path), access, share, None, OPEN_EXISTING, flags, None)
    code = last_error()
    if handle in (None, INVALID_HANDLE):
        missing = code in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND)
        raise OSError(errno.ENOENT if missing else errno.EACCES, f"Windows could not open it (Windows error {code})", str(path))
    return handle


def open_entry(name, folder, access, share, flags):
    """open_handle of `name` in the folder open as `folder`; what opened anywhere else is refused."""
    handle = open_handle(path_in(folder, name), access, share, flags)
    try:
        refuse_outside(handle, folder)
    except BaseException:
        advapi32().CloseHandle(handle)
        raise
    return handle


def read_in(name, folder):
    """open_no_follow of a file to read in the folder open as `folder`, on Windows. The name is opened as itself, a link
    and never where it leads, then refused if it is one: a link put there at any moment leads nowhere."""
    handle = open_entry(name, folder, GENERIC_READ, FILE_SHARE_READ_WRITE, FILE_FLAG_OPEN_REPARSE_POINT)
    try:
        if file_kind(handle)[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(errno.ELOOP, "A link, not the file itself", name)
        return msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except BaseException:
        advapi32().CloseHandle(handle)
        raise


def hold_folder(path, folder, follow):
    """open_folder on Windows."""
    flags = FILE_FLAG_BACKUP_SEMANTICS if follow else OPEN_AS_IS
    handle = open_handle(path, HELD, FILE_SHARE_READ_WRITE, flags) if folder is None else \
        open_entry(path, folder, HELD, FILE_SHARE_READ_WRITE, flags)
    try:
        attributes = file_kind(handle)[0]
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and not follow:
            raise OSError(errno.ELOOP, "A link, not the folder itself", str(path))
        if not attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
            raise OSError(errno.ENOTDIR, "Not a folder", str(path))
        return msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except BaseException:
        advapi32().CloseHandle(handle)
        raise


def path_in(folder, name):
    """The path of `name` in the folder open as `folder` on Windows, which must name one thing there: not a path, nor
    with a colon a drive or another stream of a file."""
    if name in ("", ".", "..") or set(name) & set("\\/:"):
        raise OSError(errno.EINVAL, "Not the name of one file or folder", name)
    return str(Path(final_path(msvcrt.get_osfhandle(folder))) / name)


def refuse_outside(handle, folder):
    """An OSError unless what is open as the Windows `handle` is directly in the folder open as `folder`."""
    path, above = final_path(handle), final_path(msvcrt.get_osfhandle(folder))
    # As text: Path on Windows ignores case, and a folder whose case allows it may hold two names that differ in it alone
    if str(Path(path).parent) != str(Path(above)):
        raise OSError(errno.ELOOP, "Reached through a link, not in the folder itself", path)


@contextlib.contextmanager
def in_place(folder):
    """The path of the folder open as `folder` on Windows, which leads there and nowhere else while the block runs: one
    thing in it is held open too, so no one can empty it and make it a junction. That is .git if it is there, which
    nothing git does in a worktree removes. A FileNotFoundError when the folder is empty."""
    path = final_path(msvcrt.get_osfhandle(folder))
    with os.scandir(path) as entries:
        names = sorted((entry.name for entry in entries), key=lambda name: name.lower() != ".git")
    if not names:
        raise OSError(errno.ENOENT, "The folder is empty", path)
    for name in names:
        with contextlib.suppress(FileNotFoundError, PermissionError):  # gone since, or held by another: try the next
            handle = open_entry(name, folder, HELD, FILE_SHARE_READ_WRITE, OPEN_AS_IS)
            break
    else:
        raise OSError(errno.EACCES, "Windows let the deck open nothing in the folder", path)
    with opened(handle):
        yield path


def without_prefix(path):
    """A path final_path gave, as a command takes its working folder: without the prefix that asks Windows to read it
    as it is written."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path.removeprefix("\\\\?\\UNC\\")
    return path.removeprefix("\\\\?\\")


# Windows locks bytes, not a file, and no one else may read or write a locked byte: the deck locks one byte
# past the end of any file it locks, the last that msvcrt.locking, which takes a 32-bit place, reaches.
LOCK_AT = 2**31 - 1


def lock_byte(handle, mode):
    """msvcrt.locking on the byte at LOCK_AT of the file open as `handle`, which is left where it was."""
    was = os.lseek(handle, 0, os.SEEK_CUR)
    os.lseek(handle, LOCK_AT, os.SEEK_SET)
    try:
        msvcrt.locking(handle, mode, 1)
    finally:
        os.lseek(handle, was, os.SEEK_SET)


def take_lock(handle, wait):
    """Lock the file open as `handle`: when it is free, waiting for that with `wait`, else BlockingIOError."""
    if not WINDOWS:
        fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    while True:
        try:
            return lock_byte(handle, msvcrt.LK_NBLCK)
        except PermissionError:  # another open holds it
            if not wait:
                raise BlockingIOError(errno.EAGAIN, "The file is locked") from None
            time.sleep(0.05)


def release_lock(handle):
    """Windows asks that a lock be released before its file is closed; closing the file releases a flock."""
    if WINDOWS:
        with contextlib.suppress(OSError):  # one that was never taken
            lock_byte(handle, msvcrt.LK_UNLCK)


@contextlib.contextmanager
def locked(path):
    """Hold an exclusive lock on `path` (created 0600 if it is not there) until the block ends. Another
    process, or another thread with its own open of the file, waits for it."""
    handle = open_no_follow(path, os.O_WRONLY | os.O_CREAT)
    try:
        take_lock(handle, wait=True)
        yield
    finally:
        release_lock(handle)
        os.close(handle)  # and with it the lock


def lock_now(handle):
    """Take an exclusive lock on the file open as `handle`, which must be free. Every copy of the descriptor,
    in this process or a child's, holds it, until the last of them is closed. On Windows the lock is this
    process's alone, and ends with it."""
    take_lock(handle, wait=False)


def lock_held(path, opener=open_no_follow):
    """Whether something holds a lock on the file at `path`, opened by `opener` as open_no_follow does; False when
    there is no such file. On Windows a child does not hold its parent's lock, so there a command start_detached
    started counts as holding it while its job runs. The lock is looked at first: the deck lets go of it only once
    the job holds the command."""
    try:
        handle = opener(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        take_lock(handle, wait=False)
        release_lock(handle)
        return WINDOWS and job_alive(lock_job(handle))
    except BlockingIOError:
        return True
    finally:
        os.close(handle)  # and with it a lock it took


def alive(pid):
    """Whether a process with this pid runs, ours to signal or not."""
    if WINDOWS:
        return windows_alive(pid)  # not os.kill, which there ends the process, whatever the signal
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, OverflowError):
        return False


def began_at(pid):
    """When a process started, from ps, to the second; None when there is no such process."""
    if WINDOWS:
        return windows_began_at(pid)
    try:
        shown = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                               encoding="utf-8", timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout.strip()
        return time.mktime(time.strptime(shown, "%a %b %d %H:%M:%S %Y")) if shown else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def environment(pid):
    """The environment a process of ours was started with, read from the kernel (sysctl KERN_PROCARGS2), on Windows
    from the process itself (windows_environment). An OSError when it cannot be read: no such process, or one that
    is not ours."""
    if WINDOWS:
        return windows_environment(pid)
    libc = ctypes.CDLL(None, use_errno=True)
    size = ctypes.c_size_t(1 << 20)  # ARG_MAX on macOS
    buffer = ctypes.create_string_buffer(size.value)
    names = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    if libc.sysctl(names, 3, buffer, ctypes.byref(size), None, 0):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    raw = buffer.raw[:size.value]
    # The argument count, the executable's path, NUL padding, the arguments, then the environment.
    argc, start = int.from_bytes(raw[:4], sys.byteorder), raw.index(b"\0", 4)
    while start < len(raw) and raw[start] == 0:
        start += 1
    found = {}
    for entry in raw[start:].split(b"\0")[argc:]:
        if not entry:
            break
        name, sep, value = entry.decode("utf-8", "surrogateescape").partition("=")
        if sep:
            found[name] = value
    return found


def run(args, **options):
    """subprocess.run(args, **options), with no window on Windows. A deck the extension started has no console there, and
    Windows opens a window for a console program that such a process starts. So the deck starts each command here, in
    start_group or in start_in_lock_job, on a console with no window, which what the command starts shares."""
    return subprocess.run(args, creationflags=CREATE_NO_WINDOW if WINDOWS else 0, **options)


def start_group(args, **options):
    """subprocess.Popen(args, **options), with the command leading a new session and so a process group
    of its own, which end_group can end with whatever the command started. On Windows the command leads a
    new process group on a console of its own with no window, where `ask` reaches it, and runs only once it is in a
    Job Object of its own (run_in_job), which holds whatever it starts and is found for as long as the Popen lives."""
    if not WINDOWS:
        return subprocess.Popen(args, start_new_session=True, **options)
    child = subprocess.Popen(args, creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED | CREATE_NO_WINDOW, **options)
    try:
        job = run_in_job(child.pid)
    except OSError:
        child.kill()
        child.wait()
        raise
    # Closed with the Popen, which keeps Windows from giving its pid, and so the job's name, to another process
    weakref.finalize(child, kernel32().CloseHandle, job)
    return child


# Leaves a process in the command's group, then becomes the command. It waits, with no output of its own, for the end of
# the pipe the deck holds: until then the group is not empty, so no other process is given its id. It is started by a
# process that ends at once, so the command has no child that it did not start itself.
KEEP_GROUP = """exec 3<&0 </dev/null
( (trap '' HUP INT TERM; read -r line <&3) >/dev/null 2>&1 & )
exec 3<&-
exec "$@"
"""


def start_reserved(args, **options):
    """start_group, with the group's id reserved after the command ends, so a later end_group of it reaches nothing but
    what the command started. Returns the Popen and what to call, once, to let the id go. On Windows the job the Popen
    holds does this."""
    if WINDOWS:
        return start_group(args, **options), lambda: None
    read, write = os.pipe()
    try:
        child = start_group(["/bin/sh", "-c", KEEP_GROUP, "sh", *args], **options | {"stdin": read})
    except BaseException:
        os.close(write)
        raise
    finally:
        os.close(read)
    return child, functools.partial(os.close, write)


# Runs a command and writes its exit status to a file when it ends: only a process's parent learns how it
# ended, and a deck that restarted is no longer the parent of what it started. It notes its own pid first, so
# the pid is there whenever the command runs. A command that cannot start gets 127, as in a shell; one a
# signal ended gets minus that signal, as in subprocess. The command gets what says it runs from this Python: the
# descriptor that holds the lock, or on Windows the handle that keeps the job's name, where a command given a list
# of handles gets no others, so its output is named too. No one has the files it renames open: the deck looks for a
# pid or a status by the name it ends up with, and no turn writes either twice.
NOTE_EXIT = """import os, subprocess, sys
def note(path, text):
    with open(path + ".tmp", "w", encoding="utf-8") as file:
        file.write(text)
    os.replace(path + ".tmp", path)
status, pid, held, args = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4:]
note(pid, str(os.getpid()))
if sys.platform == "win32":
    folder, args = args
    given = {"cwd": folder, "stdin": 0, "stdout": 1, "stderr": 2,
             "startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [held]})}
else:
    given = {"pass_fds": (held,)}
try:
    code = subprocess.call(args, **given)
except OSError as error:
    print(error, file=sys.stderr, flush=True)
    code = 127
note(status, str(code))"""


def start_detached(args, status, pid, lock, **options):
    """Start `args` in a session of its own, which a deck that stops or restarts leaves running, under a Python
    that writes its pid to the file `pid` before it runs them and their exit status to the file `status` once
    they end. Both paths are taken from the deck's folder, not the command's (`cwd`). `lock`, a descriptor that
    holds a lock (lock_now), stays open in that Python and in the command, so lock_held on its file says
    whether either still runs, with no pid that another process may have taken since: open it read-only, as
    the command gets it too. Returns that Python's Popen: its pid leads the session's process group. On Windows
    they run in a job named after that file instead (start_in_lock_job), which lock_held looks for, and the waiter
    is given the one line Windows starts them with (startable)."""
    command = startable(args)
    if WINDOWS:
        command = [command if isinstance(command, str) else subprocess.list2cmdline(command)]

    def waiter(held, *folder):
        paths = (str(Path(status).absolute()), str(Path(pid).absolute()), str(held))
        return [own_python(), "-I", "-S", "-c", NOTE_EXIT, *paths, *folder, *command]
    if WINDOWS:
        return start_in_lock_job(waiter, lock, **options)
    return start_group(waiter(lock), pass_fds=(lock,), **options)


def own_python():
    """The Python the deck runs on, to start a waiter or a helper with. On Windows a virtual environment's python.exe
    starts that Python as a child of its own, so there it is the one beneath it: a waiter's own pid must lead its
    process group, which a Ctrl+Break reaches."""
    return (getattr(sys, "_base_executable", None) or sys.executable) if WINDOWS else sys.executable


def end_detached(job, pid, sig):
    """end_group of a command start_detached started, whose waiter is `pid`, None until it has noted it. `job` is
    held_job's: on Windows KILL ends all it holds, with the waiter's pid or without, and any other signal asks the
    waiter and the command, only while the waiter still runs in it."""
    if WINDOWS:
        if job is not None:
            end_in_job(job, pid, sig)
    elif pid is not None:
        end_group(pid, sig)


def detached_alive(job, pid):
    """Whether anything a command start_detached started still runs, in the group its waiter `pid` leads or on
    Windows in `job`, held_job's: what it started too, which holds no lock."""
    return job is not None and job_running(job) if WINDOWS else pid is not None and group_alive(pid)


def end_group(pid, sig):
    """Send `sig` to the process group `pid` leads: a command started in a session of its own and whatever
    it started. A group that is gone, or not ours, is left alone. On Windows KILL ends the command's job, and
    any other signal is a Ctrl+Break to its group, sent only while the command still runs in that job."""
    if WINDOWS:
        return end_job(pid, sig)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


@contextlib.contextmanager
def held_group(pid):
    """Keep the job of the group `pid` leads found by its name while the block runs, on Windows, for a command another
    deck started: once its leader has ended nothing else does, and what it started may still run."""
    with opened(kernel32().OpenJobObjectW(JOB_OBJECT_QUERY, 0, job_name(pid)) if WINDOWS else None):
        yield


def group_alive(pid):
    """Whether the process group `pid` leads still has a process in it that is ours to signal. Its id is not
    given to another process while any member runs, even once its leader has ended. On Windows: whether its
    job still holds a process, for as long as the job is found by its name."""
    if WINDOWS:
        return job_alive(job_name(pid))
    try:
        os.killpg(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


# Windows has no process groups to signal. A command the deck starts runs in a Job Object named after its pid,
# which whatever it starts joins too. A job is found by its name only while a process has a handle on it, whatever
# still runs in it, so the deck that started the command holds one, and the command another, by which a deck that
# restarted finds it. No job is ever ended on close.
KILL = getattr(signal, "SIGKILL", 9)  # Windows has no SIGKILL: end_group ends the job for it
CREATE_SUSPENDED, CREATE_NEW_PROCESS_GROUP = 0x4, 0x200
DETACHED_PROCESS, CREATE_NO_WINDOW = 0x8, 0x8000000
PROCESS_DUP_HANDLE = 0x40
PROCESS_TERMINATE, PROCESS_SET_QUOTA, PROCESS_SUSPEND_RESUME, PROCESS_QUERY_LIMITED_INFORMATION, SYNCHRONIZE = \
    0x1, 0x100, 0x800, 0x1000, 0x100000
JOB_OBJECT_QUERY, JOB_OBJECT_TERMINATE, JOB_ACCOUNTING = 0x4, 0x8, 1
ERROR_ACCESS_DENIED, ERROR_ALREADY_EXISTS, WAIT_TIMEOUT = 5, 183, 0x102
EPOCH = 11_644_473_600  # 1970 in Windows's time: seconds since 1601


class Accounting(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
    _fields_ = (("times", ctypes.c_int64 * 4), ("TotalPageFaultCount", ctypes.c_uint32),
                ("TotalProcesses", ctypes.c_uint32), ("ActiveProcesses", ctypes.c_uint32),
                ("TotalTerminatedProcesses", ctypes.c_uint32))


@functools.cache
def kernel32():
    """The kernel32 and ntdll calls the deck makes on Windows, typed: a handle is as wide as a pointer."""
    if sys.platform != "win32":
        raise OSError(errno.ENOSYS, "Not Windows")
    handle, number, flag, out = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p
    calls = {"CreateJobObjectW": (handle, (out, ctypes.c_wchar_p)), "OpenJobObjectW": (handle, (number, flag, ctypes.c_wchar_p)),
             "AssignProcessToJobObject": (flag, (handle, handle)), "TerminateJobObject": (flag, (handle, number)),
             "QueryInformationJobObject": (flag, (handle, flag, out, number, out)),
             "IsProcessInJob": (flag, (handle, handle, ctypes.POINTER(flag))), "OpenProcess": (handle, (number, flag, number)),
             "WaitForSingleObject": (number, (handle, number)),
             "DuplicateHandle": (flag, (handle, handle, handle, out, number, flag, number)),
             "GetProcessTimes": (flag, (handle, *[ctypes.POINTER(ctypes.c_uint64)] * 4)), "CloseHandle": (flag, (handle,)),
             "ReadProcessMemory": (flag, (handle, out, out, ctypes.c_size_t, out)),
             "GetCurrentProcess": (handle, ()), "IsWow64Process": (flag, (handle, ctypes.POINTER(flag))),
             "NtQueryInformationProcess": (ctypes.c_int32, (handle, flag, out, number, out)),
             "NtResumeProcess": (ctypes.c_int32, (handle,))}
    # Only a 32-bit process on 64-bit Windows has these: ntdll's calls that reach a 64-bit process from it
    wow64 = {"NtWow64QueryInformationProcess64": (ctypes.c_int32, (handle, flag, out, number, out)),
             "NtWow64ReadVirtualMemory64": (ctypes.c_int32, (handle, ctypes.c_uint64, out, ctypes.c_uint64, out))}
    found = {}
    for name, (result, arguments) in [*calls.items(), *wow64.items()]:
        library = ctypes.WinDLL("ntdll" if name.startswith("Nt") else "kernel32", use_last_error=True)
        if name in wow64 and not hasattr(library, name):
            continue
        call = getattr(library, name)
        call.restype, call.argtypes = result, arguments
        found[name] = call
    return SimpleNamespace(**found)


def last_error():  # of the last Windows call that failed in this thread
    return ctypes.get_last_error() if sys.platform == "win32" else 0


@contextlib.contextmanager
def opened(handle):
    """A Windows handle, None when the call that should give it failed, closed once the block ends."""
    try:
        yield handle or None
    finally:
        if handle:
            kernel32().CloseHandle(handle)


def job_name(pid):
    return f"Local\\finkydeck-group-{pid}"


def run_in_job(pid):
    """Put the suspended process `pid` in a new Job Object named after it, then let it run, so that nothing it
    starts is outside the job. The process holds a handle on the job until it ends, good only to look at it. A job by
    that name that still runs what an earlier process with the pid started is never joined. Returns a handle on the
    job, the caller's to close."""
    windows = kernel32()
    with new_job(job_name(pid)) as job:
        with opened(windows.OpenProcess(PROCESS_DUP_HANDLE, 0, pid)) as process:
            if process is None or not windows.DuplicateHandle(windows.GetCurrentProcess(), job, process, None,
                                                              JOB_OBJECT_QUERY, 0, 0):
                raise no_job()
        resume_in(job, pid)
        if not (kept := windows.OpenJobObjectW(JOB_OBJECT_QUERY, 0, job_name(pid))):
            raise no_job()
        return kept


@contextlib.contextmanager
def new_job(name):
    """A new Job Object, held open while the block runs; an OSError when there is one by that name already."""
    job = kernel32().CreateJobObjectW(None, name)
    taken = last_error() == ERROR_ALREADY_EXISTS
    with opened(job):
        if not job or taken:
            raise no_job()
        yield job


def no_job():
    return OSError(errno.EPERM, f"The command could not run in a job of its own (Windows error {last_error()})")


def resume_in(job, pid):
    """Put the suspended process `pid` in `job`, then let it run."""
    windows = kernel32()
    with opened(windows.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_SUSPEND_RESUME, 0, pid)) as process:
        if process is None or not windows.AssignProcessToJobObject(job, process) or windows.NtResumeProcess(process):
            raise no_job()


def end_job(pid, sig):
    """end_group on Windows. Never a Ctrl+Break to group 0, which is every process on a console."""
    if pid <= 0:
        return
    windows = kernel32()
    with opened(windows.OpenJobObjectW(JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE, 0, job_name(pid))) as job:
        if job is not None:
            end_in_job(job, pid, sig)


def end_in_job(job, pid, sig):
    """End `job` on KILL; on any other signal `ask` the group `pid` leads, and never a pid that is no
    longer the one in the job: a console may send a Ctrl+Break to every process on it. The process is held open
    meanwhile, so that Windows gives its pid to no other."""
    windows = kernel32()
    if sig == KILL:
        windows.TerminateJobObject(job, 1)
        return
    inside = ctypes.c_int(0)
    with opened(windows.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid or 0)) as process:
        if process and windows.IsProcessInJob(process, job, ctypes.pointer(inside)) and inside.value:
            ask(pid)


def job_alive(name):
    with opened(kernel32().OpenJobObjectW(JOB_OBJECT_QUERY, 0, name)) as job:
        return job is not None and job_running(job)


def job_running(job):
    """Whether `job` still holds a process."""
    info = Accounting()
    return bool(kernel32().QueryInformationJobObject(job, JOB_ACCOUNTING, ctypes.pointer(info), ctypes.sizeof(info), None)
                and info.ActiveProcesses)


# A command that outlives the deck runs in a job named after the file its lock is on, not after a pid, which
# Windows may give to another process once the command has ended. A job's name lasts only while some process has the
# job open, whatever still runs in it, so the waiter and the command each get a handle on it: the name says they
# run, as the lock does on macOS, and a child that outlives them both does not keep it.
def lock_job(handle):
    """The name of the job of the detached command whose lock is on the file open as `handle`: the file's own identity,
    which stays the same when it is renamed. Python before 3.12 gives only the lower half of a volume's number."""
    found = os.fstat(handle)
    return f"Local\\finkydeck-lock-{found.st_dev & 0xFFFFFFFF:x}-{found.st_ino:x}"


def start_in_lock_job(waiter, lock, cwd=None, **options):
    """start_detached on Windows: start `waiter(handle, folder)`, the command line for a waiter that gets `handle` and
    runs its command in `folder`, in the job of the lock file open as `lock`. It gets a console of its own, with no window, so closing the deck's does
    not end it, and leads a process group there, which `ask` reaches. The waiter runs in its Python's folder and is
    told `cwd`, the command's: Windows looks for a command started by its bare name in the folder of the process that
    starts it, before PATH, and a program in a worktree must never pass for the agent."""
    folder = Path(cwd or ".").absolute()
    if not folder.is_dir():
        raise NotADirectoryError(errno.ENOTDIR, "Not a folder to run a command in", str(folder))
    name = lock_job(lock)
    with new_job(name) as job, opened(kernel32().OpenJobObjectW(JOB_OBJECT_QUERY, 1, name)) as kept:
        if kept is None:
            raise no_job()
        child = subprocess.Popen(waiter(kept, str(folder)), cwd=Path(own_python()).parent,
                                 creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED | CREATE_NO_WINDOW,
                                 **inheriting(kept), **options)
        try:
            resume_in(job, child.pid)
        except OSError:
            child.kill()
            child.wait()
            raise
        return child


def inheriting(handle):
    """The options that have subprocess.Popen give the command `handle`, which must be inheritable."""
    if sys.platform != "win32":
        raise OSError(errno.ENOSYS, "Not Windows")
    return {"startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})}


@contextlib.contextmanager
def held_job(path):
    """The job of the detached command whose lock is on the file at `path`, for end_detached and detached_alive: held
    open while the block runs, as its name is gone once the waiter and the command are, and what they started may
    not be. None when neither runs, and off Windows."""
    job = None
    if WINDOWS:
        with contextlib.suppress(OSError):
            handle = open_to_move(path, os.O_RDONLY)
            try:
                job = kernel32().OpenJobObjectW(JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE, 0, lock_job(handle))
            finally:
                os.close(handle)
    with opened(job) as found:
        yield found


# A Ctrl+Break reaches only a group on the console of the process that sends it, so a Python of its own, started with
# no console, takes the group's and sends it there.
ASK = """import ctypes, sys
kernel32, group = ctypes.WinDLL("kernel32"), int(sys.argv[1])
sys.exit(not (kernel32.AttachConsole(group) and kernel32.GenerateConsoleCtrlEvent(1, group)))"""


def ask(pid):
    """Send a Ctrl+Break to the process group `pid` leads on a console of its own. One that cannot be sent is left:
    what does not end when asked is made to."""
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run([own_python(), "-I", "-S", "-c", ASK, str(pid)], creationflags=DETACHED_PROCESS, timeout=5,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def windows_alive(pid):
    if not 0 < pid < 2**32:
        return False
    windows = kernel32()
    with opened(windows.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)) as process:
        if process is None:
            return last_error() == ERROR_ACCESS_DENIED  # one that runs, not ours to look at
        return windows.WaitForSingleObject(process, 0) == WAIT_TIMEOUT


def windows_began_at(pid):
    times, windows = [ctypes.c_uint64() for _ in range(4)], kernel32()
    with opened(windows.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) if 0 < pid < 2**32 else None) as process:
        if process is None or not windows.GetProcessTimes(process, *map(ctypes.pointer, times)):
            return None
    return times[0].value // 10**7 - EPOCH


PROCESS_VM_READ = 0x10
# Where a process keeps its environment, by the width of a pointer: its parameters' address in its PEB, then the
# environment block's address and its size in bytes in those parameters (RTL_USER_PROCESS_PARAMETERS)
PROCESS_PARAMETERS = {8: (0x20, 0x80, 0x3F0), 4: (0x10, 0x48, 0x290)}


def windows_environment(pid):
    """The environment process `pid` was started with, read from its memory: its PEB points at its parameters, and
    those at its environment block, NAME=value strings each ended by a NUL. Windows reads a name without regard to
    case, so each comes in upper case, as os.environ gives the deck's own; one that starts with = is a drive's
    working folder, not a variable."""
    windows = kernel32()
    access = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ
    with opened(windows.OpenProcess(access, 0, pid) if 0 < pid < 2**32 else None) as process:
        if process is None:
            raise OSError(errno.ESRCH, f"Windows did not open process {pid} (error {last_error()})")
        query, read_at, width = process_calls(windows, process)

        def read(address, size):
            buffer = ctypes.create_string_buffer(size)
            if not read_at(process, address, ctypes.cast(buffer, ctypes.c_void_p), size, None):
                raise OSError(errno.EIO, f"Windows did not read the memory of process {pid} (error {last_error()})")
            return buffer.raw

        def pointer(address):
            return int.from_bytes(read(address, width), sys.byteorder)
        # PROCESS_BASIC_INFORMATION, six fields as wide as the process's pointers: the PEB's address is the second
        basic = ((ctypes.c_uint64 if width == 8 else ctypes.c_uint32) * 6)()
        if query(process, 0, ctypes.cast(basic, ctypes.c_void_p), ctypes.sizeof(basic), None) or not basic[1]:
            raise OSError(errno.EIO, f"Windows did not say where process {pid} keeps its parameters")
        in_peb, block_at, size_at = PROCESS_PARAMETERS[width]
        parameters = pointer(basic[1] + in_peb)
        block, size = pointer(parameters + block_at), pointer(parameters + size_at)
        raw = read(block, size) if block and size else b""
    found = {}
    for entry in raw[:len(raw) // 2 * 2].decode("utf-16-le", "surrogatepass").split("\0"):
        if not entry:
            break
        name, sep, value = entry.partition("=")
        if sep and name:
            found[name.upper()] = value
    return found


def process_calls(windows, process):
    """The calls that read `process`: (query its basic information, read its memory, the width of its pointers),
    the read giving whether it succeeded. A deck that runs under WOW64, a 32-bit Python on 64-bit Windows, reaches
    neither a 64-bit process's PEB nor memory past 4 GB with the calls for its own width, only with ntdll's 64-bit
    ones, which report success as 0."""
    if not (wow64(windows, windows.GetCurrentProcess()) and not wow64(windows, process)):
        return windows.NtQueryInformationProcess, lambda *args: bool(windows.ReadProcessMemory(*args)), ctypes.sizeof(ctypes.c_void_p)
    query, read = (getattr(windows, name, None) for name in ("NtWow64QueryInformationProcess64", "NtWow64ReadVirtualMemory64"))
    if query is None or read is None:
        raise OSError(errno.ENOSYS, "Windows has no call for a 32-bit deck to read a 64-bit process")
    return query, lambda *args: read(*args) == 0, 8


def wow64(windows, process):
    """Whether `process` runs under WOW64, a 32-bit process on 64-bit Windows; False when Windows does not say."""
    found = ctypes.c_int()
    return bool(windows.IsWow64Process(process, ctypes.pointer(found))) and bool(found.value)


def remove_job_tmp(folder):
    """Remove only tmp under the open job folder. Keep the parent fixed even if the job is renamed. An OSError when
    there is no tmp, when it is a link, or when something in it cannot be removed."""
    if WINDOWS:
        # A nonempty job held open cannot become a junction. Hold state.json while removing its sibling.
        with os.fdopen(read_in("state.json", folder), "rb"):
            path = Path(path_in(folder, "tmp"))
            refuse_link(path)
            # A checkout or a package cache leaves read-only files. No wait for a file still in use: the job is idle.
            remove_tree(path, seconds=0)
    elif shutil.rmtree.avoids_symlink_attacks:
        shutil.rmtree("tmp", dir_fd=folder)
    else:
        raise OSError(errno.ENOSYS, "This Python removes no folder without following links")


def remove_tree(path, seconds=10):
    """Remove the folder at `path` and all it holds; nothing when it is not there. Windows removes no read-only
    file, and git leaves its objects read-only, so one is made writable first. Nor does it remove a file that
    a process still has open, or a folder one runs in: that removal is tried again for `seconds`, while what
    held it ends, and then raises PermissionError."""
    handler = {"onexc" if sys.version_info >= (3, 12) else "onerror": writable_again}
    retried(functools.partial(shutil.rmtree, path, **handler), seconds)


def retried(remove, seconds=10):
    """Call `remove` until it raises no PermissionError, for `seconds` at most; one that finds nothing is done."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            remove()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def writable_again(function, name, error):
    """rmtree's handler for an error: a read-only file or folder, never a link, is made writable, and its removal
    tried once more. Any other error is raised, as is one from a call that is no removal (an open, a listing)."""
    error = error[1] if isinstance(error, tuple) else error  # onerror, before Python 3.12, gives sys.exc_info()
    if isinstance(error, FileNotFoundError):
        return
    found = os.lstat(name)
    if (function not in (os.unlink, os.remove, os.rmdir) or not isinstance(error, PermissionError) or is_link(found)
            or found.st_mode & stat.S_IWRITE):
        raise error
    # Never through a link put there since the lstat, where chmod can tell (not Windows before Python 3.13).
    Path(name).chmod(stat.S_IMODE(found.st_mode) | stat.S_IWRITE, follow_symlinks=os.chmod not in os.supports_follow_symlinks)
    function(name)


def has_sandbox():
    """Whether this platform has the sandbox that `sandboxed` wraps a command in."""
    return SANDBOX


def sandboxed(profile, args):
    """The command line that runs `args` under the sandbox profile `profile`, its text: a file of it would have to
    be kept from the commands it is for. Windows has no such sandbox, and the deck runs no project command
    without one: there it is refused."""
    if not has_sandbox():
        raise OSError(errno.ENOSYS, "Windows has no test sandbox")
    return ["sandbox-exec", "-p", profile, *args]


def readable(pipe, timeout):
    """Whether `pipe` has something to read, or has closed, within `timeout` seconds."""
    return bool(select.select([pipe], [], [], timeout)[0])


def runs_as_service(label):
    """Whether this process runs as the login service `label`: launchd names the job it started in
    XPC_SERVICE_NAME."""
    return os.environ.get("XPC_SERVICE_NAME") == label


def unload_command(label):
    """What the user runs in a shell to unload the login service `label`, for a message."""
    return f"launchctl bootout gui/$(id -u)/{label}"


def stop_service(label, timeout=30):
    """Unload the login service `label`, which stops its process. The unload runs in a session of its own, so
    it is not among the commands the deck ends as it stops. Returns whether launchctl did it in `timeout`
    seconds."""
    try:
        unload = start_group(["launchctl", "bootout", f"{login_domain()}/{label}"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return unload.wait(timeout) == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


NO_SERVICE = ("There is no login service for the deck on Windows: Start it in VS Code, which starts it again if it "
              "ends without a Stop while VS Code is open")


def check_service():
    """Raise OSError where the deck has no login service to define: Windows, which has no launchd. There the
    extension starts the deck, and starts it again if it ends without a Stop while VS Code is open."""
    if WINDOWS:
        raise OSError(NO_SERVICE)


def login_domain():
    """launchd's domain of the user's login session, as launchctl names it; OSError on Windows. It tests
    sys.platform itself, not WINDOWS, so the type checker reads os.getuid as unreached there."""
    if sys.platform == "win32":
        raise OSError(NO_SERVICE)
    return f"gui/{os.getuid()}"


def install_service(label, args, cwd, environment, log):
    """Define the login service `label` and load it: `args` runs in the folder `cwd` with `environment`
    whenever you are logged in, and again whenever it ends, writing both streams to `log`. Returns the file
    that defines it; raises OSError when launchctl refuses it, or on Windows (check_service)."""
    check_service()
    path = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
    path.parent.mkdir(parents=True, exist_ok=True)  # a new account has no LaunchAgents folder yet
    path.write_bytes(plistlib.dumps({
        "Label": label, "ProgramArguments": [str(arg) for arg in args], "WorkingDirectory": str(cwd),
        "RunAtLoad": True, "KeepAlive": True, "EnvironmentVariables": environment,
        "StandardOutPath": str(log), "StandardErrorPath": str(log)}))
    try:
        done = subprocess.run(["launchctl", "bootstrap", login_domain(), str(path)], capture_output=True, text=True,
                              encoding="utf-8", timeout=60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as error:
        raise OSError("`launchctl bootstrap` gave no answer in 60 seconds") from error
    if done.returncode:
        raise OSError(f"`launchctl bootstrap` failed: {(done.stderr or done.stdout).strip()[-400:]}")
    return path


def secret_store():
    """Where the user's secrets are kept on this system, as every text the deck shows names it."""
    return "Credential Manager" if WINDOWS else "the Keychain"


KEYCHAIN_MISSING = 44  # what `security` exits with when the Keychain has no such item
KEYCHAIN_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")  # `security -i` splits its line on spaces
# `security -i` reads each line into 4096 bytes. A longer one is cut: the cut secret is stored, and the rest runs as a
# command of its own, whose error repeats it. A line, its newline and the string's end must fit.
SECURITY_LINE = 4096


def security(args, line=None):
    """`security` with `args`, `line` on its standard input; an OSError when it cannot run."""
    try:
        return subprocess.run(["security", *args], input=line, capture_output=True, text=True, encoding="utf-8",
                              timeout=30, stdin=None if line is not None else subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OSError(f"The Keychain could not be reached: {error}") from None


def failed(done, verb, hexed=False):
    # A write's error may repeat any part of the secret's hex, so every run of hex digits goes.
    said = re.sub(r"[0-9A-Fa-f]{8,}", "<secret>", done.stderr) if hexed else done.stderr
    return OSError(f"`security {verb}` failed: {said.strip()[-200:]}")


def keychain_read(service, account, lines=False):
    """The secret the login Keychain keeps as `service` and `account`, or None when it keeps none. `security` prints
    a secret with a character it does not print, such as a newline, as hex instead: with `lines`, for a secret that
    is never hex digits alone, such as a PEM key, that hex is read back to its text. Windows: Credential Manager."""
    if WINDOWS:
        return credential_read(service, account)
    done = security(["find-generic-password", "-s", service, "-a", account, "-w"])
    if done.returncode == KEYCHAIN_MISSING:
        return None
    if done.returncode:
        raise failed(done, "find-generic-password")
    secret = done.stdout.removesuffix("\n")
    if lines and re.fullmatch(r"(?:[0-9a-fA-F]{2})+", secret):
        return bytes.fromhex(secret).decode("utf-8", errors="replace")
    return secret


def keychain_has(service, account, timeout=10):
    """Whether the login Keychain keeps an item as `service` and `account`: True, False, or None when it cannot be
    asked within `timeout` seconds. Without -w or -g `security` prints no secret, and what it prints is discarded.
    Windows: None, as Credential Manager tells whether it keeps an item only by handing over its secret."""
    if WINDOWS:
        return None
    try:
        done = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account], timeout=timeout,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {0: True, KEYCHAIN_MISSING: False}.get(done.returncode)


def keychain_write(service, account, secret):
    """Keep `secret` in the login Keychain as `service` and `account`, in place of what it kept. The secret goes
    to `security` on its standard input, as hex, never on a command line that ps shows; one too long for the line
    `security` reads is refused before anything is written."""
    if not (KEYCHAIN_NAME.fullmatch(service) and KEYCHAIN_NAME.fullmatch(account)):
        raise ValueError(f"Not a Keychain name the deck uses: {service} {account}")
    if WINDOWS:
        return credential_write(service, account, secret)
    command = f"add-generic-password -U -s {service} -a {account} -X "
    encoded = secret.encode()
    if len(command) + 2 * len(encoded) + 2 > SECURITY_LINE:
        most = (SECURITY_LINE - 2 - len(command)) // 2
        raise OSError(f"The Keychain takes a secret of {most} bytes at most through `security`; this one has {len(encoded)}")
    done = security(["-i"], f"{command}{encoded.hex()}\n")
    if done.returncode:
        raise failed(done, "add-generic-password", hexed=True)


def keychain_delete(service, account):
    """Drop what the login Keychain keeps as `service` and `account`, if it keeps anything."""
    if WINDOWS:
        return credential_delete(service, account)
    done = security(["delete-generic-password", "-s", service, "-a", account])
    if done.returncode not in (0, KEYCHAIN_MISSING):
        raise failed(done, "delete-generic-password")


# On Windows each secret is a generic credential of the user's in Credential Manager, named service/account as keytar
# names one, kept on this computer and not roamed to others, its blob the secret's UTF-8. Windows refuses a blob
# over 5 * 512 bytes; a longer secret is refused, not split.
CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE, CRED_MAX_BLOB, ERROR_NOT_FOUND = 1, 2, 5 * 512, 1168
# The user as owner, as an owner may always change who reaches a file, and a protected access list (none inherited
# from above) with one entry: full control for the user, and with OICI inherited by everything a folder holds.
SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION, DACL_SECURITY_INFORMATION = 1, 0x1, 0x4
PROTECTED_DACL_SECURITY_INFORMATION, TOKEN_QUERY, TOKEN_USER, SDDL_REVISION_1 = 0x80000000, 0x8, 1, 1
GENERIC_READ_WRITE, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, ERROR_FILE_EXISTS = 0xC0000000, 1, 0x80, 80
GENERIC_WRITE, FILE_READ_ATTRIBUTES, OPEN_ALWAYS = 0x40000000, 0x80, 4
ENTRY = re.compile(r"\((\w+);[^;]*;[^;]*;[^;]*;[^;]*;([^;)]*)")  # an entry of an access list in SDDL: its kind and SID
ACE = re.compile(r"\((\w+);(\w*);([^;]*);[^;]*;[^;]*;([^;)]*)")  # the same with its flags and rights
# SYSTEM and the Administrators, who may make any file on this computer theirs anyway, and the rights that only read
# a file or list a folder and pass through it: as a hex mask, and as SDDL's two-letter codes.
TRUSTED, READ_MASK, READ_CODES = ("S-1-5-18", "S-1-5-32-544"), 0x1200A9, {"FR", "FX", "GR", "GX", "RC", "CC", "SW", "WP", "LO"}
# The owner rights account (OW), which stands for whoever owns a file, its owner, which is checked on its own. Python's
# os.mkdir gives a folder of mode 0o700 an entry for it on Windows.
OWNER_RIGHTS = "S-1-3-4"
# A file or folder there already is opened to check, then change, who may reach it, never through a link: READ_CONTROL
# reads its owner and list, WRITE_DAC and WRITE_OWNER change them, and FILE_READ_DATA (a folder's listing), shared
# with no one for deletion, keeps anyone from removing, renaming or replacing it while it is open. Windows renames no
# folder that holds an open file, so the folders above it stay where they are too.
READ_CONTROL, WRITE_DAC, WRITE_OWNER, FILE_READ_DATA = 0x20000, 0x40000, 0x80000, 0x1


class Security(ctypes.Structure):  # SECURITY_ATTRIBUTES
    _fields_ = (("nLength", ctypes.c_uint32), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", ctypes.c_int))


class Credential(ctypes.Structure):  # CREDENTIALW
    _fields_ = (("Flags", ctypes.c_uint32), ("Type", ctypes.c_uint32), ("TargetName", ctypes.c_wchar_p),
                ("Comment", ctypes.c_wchar_p), ("LastWritten", ctypes.c_uint32 * 2),
                ("CredentialBlobSize", ctypes.c_uint32), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", ctypes.c_uint32), ("AttributeCount", ctypes.c_uint32), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", ctypes.c_wchar_p), ("UserName", ctypes.c_wchar_p))


@functools.cache
def advapi32():
    """The advapi32 calls for credentials and access lists, with kernel32's that make a file or folder with one, and
    its LocalFree and GetCurrentProcess, typed."""
    if sys.platform != "win32":
        raise OSError(errno.ENOSYS, "Not Windows")
    out, flag, number, text = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_wchar_p
    held, written = ctypes.POINTER(ctypes.POINTER(Credential)), ctypes.POINTER(Credential)
    calls = {"CredWriteW": (flag, (written, number)), "CredReadW": (flag, (text, number, number, held)),
             "CredDeleteW": (flag, (text, number, number)), "CredFree": (None, (out,)),
             "OpenProcessToken": (flag, (out, number, ctypes.POINTER(out))),
             "GetTokenInformation": (flag, (out, flag, out, number, ctypes.POINTER(number))),
             "ConvertSidToStringSidW": (flag, (out, ctypes.POINTER(out))),
             "ConvertStringSidToSidW": (flag, (text, ctypes.POINTER(out))),
             "ConvertStringSecurityDescriptorToSecurityDescriptorW": (flag, (text, number, ctypes.POINTER(out), out)),
             "GetSecurityDescriptorDacl": (flag, (out, ctypes.POINTER(flag), ctypes.POINTER(out), ctypes.POINTER(flag))),
             "GetSecurityDescriptorOwner": (flag, (out, ctypes.POINTER(out), ctypes.POINTER(flag))),
             "SetSecurityInfo": (number, (out, flag, number, out, out, out, out)),
             "GetNamedSecurityInfoW": (number, (text, flag, number, out, out, out, out, ctypes.POINTER(out))),
             "GetSecurityInfo": (number, (out, flag, number, out, out, out, out, ctypes.POINTER(out))),
             "ConvertSecurityDescriptorToStringSecurityDescriptorW": (flag, (out, number, number, ctypes.POINTER(out), out)),
             "LocalFree": (out, (out,)), "GetCurrentProcess": (out, ()), "CreateDirectoryW": (flag, (text, out)),
             "CreateFileW": (out, (text, number, number, out, number, number, out)), "CloseHandle": (flag, (out,)),
             "GetFileInformationByHandle": (flag, (out, out)), "GetFinalPathNameByHandleW": (number, (out, out, number, number)),
             "SetFileInformationByHandle": (flag, (out, flag, out, number))}
    kernel = ("LocalFree", "GetCurrentProcess", "CreateDirectoryW", "CreateFileW", "CloseHandle", "GetFileInformationByHandle",
              "GetFinalPathNameByHandleW", "SetFileInformationByHandle")
    found = {}
    for name, (result, arguments) in calls.items():
        library = "kernel32" if name in kernel else "advapi32"
        call = getattr(ctypes.WinDLL(library, use_last_error=True), name)
        call.restype, call.argtypes = result, arguments
        found[name] = call
    return SimpleNamespace(**found)


def credential_failed(verb, service):
    return OSError(f"Windows Credential Manager could not {verb} the {service} credential (Windows error {last_error()})")


def credential_read(service, account):
    found, windows = ctypes.POINTER(Credential)(), advapi32()
    if not windows.CredReadW(f"{service}/{account}", CRED_TYPE_GENERIC, 0, ctypes.pointer(found)):
        if last_error() == ERROR_NOT_FOUND:
            return None
        raise credential_failed("read", service)
    try:
        kept = found.contents
        return ctypes.string_at(kept.CredentialBlob, kept.CredentialBlobSize).decode("utf-8", errors="replace")
    finally:
        windows.CredFree(found)


def credential_write(service, account, secret):
    """Keep `secret` as `service` and `account`, in place of what was kept; one too long is refused unwritten."""
    encoded = secret.encode()
    if len(encoded) > CRED_MAX_BLOB:
        raise OSError(f"Windows Credential Manager keeps a secret of {CRED_MAX_BLOB} bytes at most; this one has "
                      f"{len(encoded)}")
    blob = (ctypes.c_ubyte * max(len(encoded), 1)).from_buffer_copy(encoded.ljust(1, b"\0"))
    given = Credential(Type=CRED_TYPE_GENERIC, TargetName=f"{service}/{account}", UserName=account,
                       Persist=CRED_PERSIST_LOCAL_MACHINE, CredentialBlobSize=len(encoded),
                       CredentialBlob=ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte)))
    if not advapi32().CredWriteW(ctypes.pointer(given), 0):
        raise credential_failed("keep", service)


def credential_delete(service, account):
    if not advapi32().CredDeleteW(f"{service}/{account}", CRED_TYPE_GENERIC, 0) and last_error() != ERROR_NOT_FOUND:
        raise credential_failed("drop", service)


@functools.cache
def user_sid():
    """The security identifier of the user the deck runs as, such as S-1-5-21-...-1001, from its process's token."""
    windows, token, text = advapi32(), ctypes.c_void_p(), ctypes.c_void_p()
    user, size = ctypes.create_string_buffer(256), ctypes.c_uint32(0)  # TOKEN_USER and a SID of 68 bytes at most
    if not windows.OpenProcessToken(windows.GetCurrentProcess(), TOKEN_QUERY, ctypes.pointer(token)):
        raise OSError(f"Windows gave no token of this process (Windows error {last_error()})")
    with opened(token.value):
        if not (windows.GetTokenInformation(token, TOKEN_USER, user, len(user), ctypes.pointer(size))
                # TOKEN_USER opens with a pointer to the SID, which lies in the same buffer
                and windows.ConvertSidToStringSidW(ctypes.c_void_p.from_buffer(user).value, ctypes.pointer(text))):
            raise OSError(f"Windows did not name the user who runs the deck (Windows error {last_error()})")
    try:
        return ctypes.wstring_at(text)
    finally:
        windows.LocalFree(text)


@contextlib.contextmanager
def user_only(folder=False):
    """A security descriptor whose owner is the user the deck runs as and whose access list gives that user full
    control and no one else anything, none of it inherited from the folders above, and for a `folder` inherited by
    all it holds; freed once the block ends."""
    windows, described, sid = advapi32(), ctypes.c_void_p(), user_sid()
    try:  # LocalFree of a descriptor never made frees nothing
        if not windows.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                f"O:{sid}D:P(A;{'OICI' if folder else ''};FA;;;{sid})", SDDL_REVISION_1, ctypes.pointer(described), None):
            raise OSError(f"Windows made no access list (Windows error {last_error()})")
        yield described
    finally:
        windows.LocalFree(described)


def keep_to_user(handle, folder=False):
    """Let only the user the deck runs as reach the file or folder held open as `handle` on Windows: its access
    list becomes user_only's, passed on to what a folder holds, and then, unless the user owns it already, its owner
    too. Elsewhere the modes 0600 and 0700 the deck creates its files and folders with do this."""
    windows, dacl, owner, present, defaulted = advapi32(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_int(), \
        ctypes.c_int()
    owned = owned_list(handle)[0] == user_sid()
    with user_only(folder) as described:
        if not (windows.GetSecurityDescriptorDacl(described, ctypes.pointer(present), ctypes.pointer(dacl),
                                                  ctypes.pointer(defaulted))
                and windows.GetSecurityDescriptorOwner(described, ctypes.pointer(owner), ctypes.pointer(defaulted))):
            raise OSError(f"Windows refused the access list for {final_path(handle)} (Windows error {last_error()})")
        code = windows.SetSecurityInfo(handle, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION |
                                       PROTECTED_DACL_SECURITY_INFORMATION, None, None, dacl, None) \
            or (not owned and windows.SetSecurityInfo(handle, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION, owner, None,
                                                      None, None))
    if code:
        raise OSError(f"Windows could not make {final_path(handle)} yours alone (Windows error {code})")


class Handle(int):
    """A Windows handle, as access_list reads one, apart from a C runtime file descriptor."""


@contextlib.contextmanager
def held(path):
    """The file or folder at `path`, a link itself and never what it leads to, open as a Handle to check, then
    change, who may reach it, and closed once the block ends; while it is open no one may replace it (see
    OPEN_AS_IS). Changing its owner is asked for only when its list allows it: an owner without it may still make
    their own file theirs alone."""
    windows = advapi32()
    for access in (READ_CONTROL | WRITE_DAC | WRITE_OWNER | FILE_READ_DATA, READ_CONTROL | WRITE_DAC | FILE_READ_DATA):
        handle = windows.CreateFileW(str(path), access, FILE_SHARE_READ_WRITE, None, OPEN_EXISTING, OPEN_AS_IS, None)
        code = last_error()
        if handle not in (None, INVALID_HANDLE) or code != ERROR_ACCESS_DENIED:
            break
    if handle in (None, INVALID_HANDLE):
        raise OSError(f"Windows could not open {path} (Windows error {code})")
    try:
        yield Handle(handle)
    finally:
        windows.CloseHandle(handle)


def file_kind(handle):
    """The attributes of the file or folder held open as `handle` and how many links it has."""
    found = (ctypes.c_uint32 * 13)()  # BY_HANDLE_FILE_INFORMATION: its attributes first, its links the eleventh
    if not advapi32().GetFileInformationByHandle(handle, found):
        raise OSError(f"Windows did not describe an open file (Windows error {last_error()})")
    return found[0], found[10]


def final_path(handle):
    """Where the file or folder held open as `handle` is, every link and junction above it resolved."""
    found = ctypes.create_unicode_buffer(32_768)
    size = advapi32().GetFinalPathNameByHandleW(handle, found, len(found), 0)
    if not size or size >= len(found):
        raise OSError(f"Windows did not say where an open file is (Windows error {last_error()})")
    return found.value


def access_list(target):
    """The owner and access list of a file or folder, by its path, as an open descriptor or a Handle, in SDDL as Windows
    writes them."""
    windows, described, text, info = advapi32(), ctypes.c_void_p(), ctypes.c_void_p(), \
        OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    try:
        if isinstance(target, int):
            handle = target if isinstance(target, Handle) else msvcrt.get_osfhandle(target)
            code = windows.GetSecurityInfo(handle, SE_FILE_OBJECT, info,
                                           None, None, None, None, ctypes.pointer(described))
        else:
            code = windows.GetNamedSecurityInfoW(str(target), SE_FILE_OBJECT, info,
                                                 None, None, None, None, ctypes.pointer(described))
        if code or not windows.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                described, SDDL_REVISION_1, info, ctypes.pointer(text), None):
            raise OSError(f"Windows did not read who may reach {target} (Windows error {code or last_error()})")
        return ctypes.wstring_at(text)
    finally:
        windows.LocalFree(described)
        windows.LocalFree(text)


def user_alone(target, folder=False):
    """Whether only the user the deck runs as may reach a file or folder, by its path or as an open descriptor: that
    user owns it, as its owner may change who reaches it, each entry of its access list allows that user or denies,
    and a `folder`'s inherits nothing from the folders above."""
    owner, listed = owned_list(target)
    return owner == user_sid() and listed.startswith("D:P" if folder else "D:") and "NO_ACCESS_CONTROL" not in listed \
        and all(kind == "D" or (kind == "A" and full_sid(who) == user_sid()) for kind, who in ENTRY.findall(listed))


def owned_list(target):
    """The owner of a file or folder, by its path or as an open descriptor, as its SID, and its access list in SDDL
    from its "D:"."""
    owner, marked, listed = access_list(target).removeprefix("O:").partition("D:")
    return full_sid(owner), marked + listed


@functools.cache
def full_sid(text):
    """A SID as SDDL writes it, in its S-1-... form. SDDL writes a well-known account by an alias: BA for the
    Administrators, and LA for the computer's built-in Administrator, which a cloud computer such as a CI runner
    renames to the account it signs in as. One Windows does not know stays as written, so it is no account's."""
    if text.startswith("S-"):
        return text
    windows, sid, full = advapi32(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if windows.ConvertStringSidToSidW(text, ctypes.pointer(sid)) and windows.ConvertSidToStringSidW(
                sid, ctypes.pointer(full)):
            return ctypes.wstring_at(full)
        return text
    finally:
        windows.LocalFree(full)
        windows.LocalFree(sid)


def make_private_folder(path):
    """Make the folder `path` on Windows with user_only's access list from the moment it is made: 0, or why not, as
    Windows's error code."""
    with user_only(folder=True) as described:
        made = advapi32().CreateDirectoryW(str(path), ctypes.pointer(Security(ctypes.sizeof(Security), described, 0)))
        return 0 if made else last_error()


def private_folder(path):
    """Make the folder `path` the user's alone: mode 0700, or on Windows user_only's access list from the moment
    it is made. On Windows a folder there already is refused when it is a link or junction, and if someone else
    may reach it is given that list, with all it holds, or refused; elsewhere it is left as it is."""
    if not WINDOWS:
        with contextlib.suppress(FileExistsError):
            path.mkdir(mode=0o700)
        return
    code = make_private_folder(path)
    if code and code != ERROR_ALREADY_EXISTS:
        raise OSError(f"Windows could not make {path} (Windows error {code})")
    if not code:
        return
    with held(path) as home:
        if file_kind(home)[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(f"{path} is a link or junction: the deck takes no folder it leads to as its home")
        if not user_alone(home, folder=True):
            adopt(home)


def adopt(home):
    """keep_to_user for the home held open as `home` and all it holds, as a list a file has of its own outlives a
    change to its folder's, or, changing nothing, an OSError that says why one cannot be the user's: the user would
    trust what another account may have written in it. Each is checked and changed as the same open file, held
    open from its check to its change, so none can be put in another's place; a link or junction in it is left as
    it is, never followed. The home goes last, so a start that stops part way finds it still not the user's alone
    and goes through it all again."""
    folder = final_path(home)
    with contextlib.ExitStack() as stack:
        found = [*holding(folder, stack), (home, folder, True)]
        for handle, path, is_folder in found:
            why = untrusted(handle, is_folder)
            if why:
                raise OSError(f"{path} cannot be made yours alone, as {why}. Check it and remove it, then start the "
                              "deck again; pair VS Code again if it was token.hash")
        for handle, _, is_folder in found:
            keep_to_user(handle, folder=is_folder)


def holding(folder, stack):
    """What `folder` holds, at any depth, each folder after what it holds, as a Handle held open until `stack` ends,
    its path and whether it is a folder; links and junctions left out, by what is held open, not what was listed."""
    with os.scandir(folder) as entries:
        listed = [entry.path for entry in entries if not is_link(entry.stat(follow_symlinks=False))]
    for path in listed:
        handle = stack.enter_context(held(path))
        attributes = file_kind(handle)[0]
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            continue
        is_folder = bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
        if is_folder:
            yield from holding(path, stack)
        yield handle, path, is_folder


def untrusted(handle, is_folder):
    """Why what is held open as `handle` may not be the user's own: another account than the user, SYSTEM or the
    Administrators owns it or may change it, or as a file it has a link elsewhere, whose list would change with it;
    "" when none. An entry only passed on to what a folder holds (IO) gives nothing on the folder itself."""
    owner, listed = owned_list(handle)
    trusted = (user_sid(), *TRUSTED)
    if owner not in trusted:
        return "another account owns it"
    if "NO_ACCESS_CONTROL" in listed or any(
            kind != "D" and full_sid(who) not in (*trusted, OWNER_RIGHTS) and "IO" not in codes(flags) and not read_only(rights)
            for kind, flags, rights, who in ACE.findall(listed)):
        return "another account may change it"
    return "it has another link elsewhere" if not is_folder and file_kind(handle)[1] > 1 else ""


def codes(text):
    """SDDL's two-letter codes, as a flags or rights field runs them together."""
    return [text[at:at + 2] for at in range(0, len(text), 2)]


def read_only(rights):
    """Whether an entry's rights, SDDL's codes or a hex mask, only read, list or pass through."""
    if rights.lower().startswith("0x"):
        return not int(rights, 16) & ~READ_MASK
    return all(code in READ_CODES for code in codes(rights))


def keep_private(handle, path):
    """Let only the user reach the file at `path`, open as the descriptor `handle`, which another program may have
    made before the deck opened it: mode 0600, or on Windows, which has no fchmod, user_only's access list. A
    descriptor opened to write has no right to change that list there, so the file is held again by its path for
    the change, and then checked through `handle`: a file put in its place meanwhile leaves this one refused."""
    if not WINDOWS:
        os.fchmod(handle, 0o600)
        return
    if user_alone(handle):
        return
    with held(path) as again:
        keep_to_user(again)
    if not user_alone(handle):
        raise OSError(f"{path} was replaced while the deck made it yours alone")


def open_log(path):
    """open_to_move of a log to append to, made if it is not there: a log moves aside while the deck's standard
    output and error, put on it, still hold it."""
    return open_to_move(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)


def open_to_move(path, flags):
    """open_no_follow of a file that is renamed or removed while it is open, either to read it, there already, or as
    open_log does. On Windows its handle shares the file's deletion: Windows renames or removes no file that some
    handle holds without that."""
    if not WINDOWS:
        return open_no_follow(path, flags)
    return open_no_reparse(path, flags, 0o600, opener=open_movable)


def open_movable(path, flags, mode):
    """os.open, for open_to_move on Windows, of a file that others may read, write, rename or delete while it is
    open: to append to, or to read alone."""
    appends = flags & os.O_APPEND
    access, there = (GENERIC_WRITE | FILE_READ_ATTRIBUTES, OPEN_ALWAYS) if appends else (GENERIC_READ, OPEN_EXISTING)
    handle = advapi32().CreateFileW(str(path), access, FILE_SHARE_ALL, None, there, FILE_ATTRIBUTE_NORMAL, None)
    code = last_error()
    if handle in (None, INVALID_HANDLE):
        raise OSError(f"Windows could not open {path} (Windows error {code})")
    try:
        return msvcrt.open_osfhandle(handle, flags & (os.O_APPEND | getattr(os, "O_BINARY", 0)))
    except BaseException:
        kernel32().CloseHandle(handle)
        raise


def open_private(path, flags):
    """open_no_follow of a file to make, with O_EXCL, for the user alone: mode 0600, or on Windows user_only's owner
    and access list from the moment it is made, so no one else has it open first."""
    if not WINDOWS:
        return open_no_follow(path, flags)
    return open_no_reparse(path, flags, 0o600, opener=create_private)


def create_private(path, flags, mode):
    """os.open, for open_private on Windows, of a file to write that Windows makes with user_only's owner and
    access list as it makes it. One there already is refused, as Windows would keep its list."""
    with user_only() as described:
        handle = advapi32().CreateFileW(str(path), GENERIC_READ_WRITE, FILE_SHARE_READ_WRITE,
                                        ctypes.pointer(Security(ctypes.sizeof(Security), described, 0)),
                                        CREATE_NEW, FILE_ATTRIBUTE_NORMAL, None)
        code = last_error()
    if handle in (None, INVALID_HANDLE):
        if code == ERROR_FILE_EXISTS:
            raise FileExistsError(errno.EEXIST, "There already", str(path))
        raise OSError(f"Windows could not make {path} (Windows error {code})")
    try:
        return msvcrt.open_osfhandle(handle, 0)
    except BaseException:
        kernel32().CloseHandle(handle)
        raise
