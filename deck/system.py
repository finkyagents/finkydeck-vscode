"""The calls that tie the deck to one operating system. Every other module reaches them through here, so a
port to another platform has this one module to change.

Today: an exclusive lock on a file, opening a file without following a symbolic link at its path, running
a command inside a folder given as an open descriptor, whether a process runs, when it began and the
environment it was started with, starting a command in a process group of its own and ending that group,
starting one that outlives the deck, leaves its pid and exit status in files and holds a lock while it runs,
starting a command in a sandbox and what that sandbox blocks, waiting until a pipe has something to read,
how to install each command the deck runs, the deck as a login service (a launchd LaunchAgent):
defining and loading it, whether it runs as one, and unloading it, and a secret kept in the login Keychain."""
import contextlib
import ctypes
import fcntl
import os
import plistlib
import re
import select
import subprocess
import sys
import time
from pathlib import Path

# Ways out of the test sandbox through other processes, which its profile denies: launchd jobs, opening
# apps, AppleEvents, the Keychain.
BLOCKED_PROGRAMS = ["/bin/launchctl", "/usr/bin/open", "/usr/bin/osascript", "/usr/bin/security"]
BLOCKED_SERVICES = ["com.apple.coreservices.launchservicesd", "com.apple.coreservices.appleevents",
                    "com.apple.SecurityServer", "com.apple.securityd"]

# How to get each command the deck runs, for doctor's Setup list.
INSTALL = {"python": "brew install python@3.12", "claude": "brew install --cask claude-code",
           "codex": "brew install --cask codex", "copilot": "brew install copilot-cli", "gh": "brew install gh",
           "git": "xcode-select --install"}
SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")  # the folders a login service's PATH ends with


def open_no_follow(path, flags, mode=0o600, dir_fd=None):
    """os.open that refuses a symbolic link at `path`: a file the deck writes or trusts is never one that
    someone pointed elsewhere. A file it creates gets `mode`, 0600 unless asked otherwise. With `dir_fd`,
    `path` is a name inside the folder open as that descriptor."""
    return os.open(path, flags | os.O_NOFOLLOW, mode, dir_fd=dir_fd)


# Runs a command inside a folder given as an open descriptor. macOS has no chdir into /dev/fd/N, and a
# preexec_fn is not safe in the deck's threads, so a Python of its own does the fchdir, then becomes the
# command.
IN_FOLDER = "import os, sys; fd = int(sys.argv[1]); os.fchdir(fd); os.close(fd); os.execvp(sys.argv[2], sys.argv[2:])"


def in_folder(handle, args):
    """The command line that runs `args` inside the folder open as the descriptor `handle`, which the
    caller passes to the child (pass_fds) and closes itself."""
    return [sys.executable, "-I", "-S", "-c", IN_FOLDER, str(handle), *args]


@contextlib.contextmanager
def locked(path):
    """Hold an exclusive lock on `path` (created 0600 if it is not there) until the block ends. Another
    process, or another thread with its own open of the file, waits for it."""
    handle = open_no_follow(path, os.O_WRONLY | os.O_CREAT)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)  # and with it the lock


def lock_now(handle):
    """Take an exclusive lock on the file open as `handle`, which must be free. Every copy of the descriptor,
    in this process or a child's, holds it, until the last of them is closed."""
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def lock_held(path):
    """Whether something holds a lock on the file at `path`; False when there is no such file."""
    try:
        handle = open_no_follow(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(handle)  # and with it a lock it took


def alive(pid):
    """Whether a process with this pid runs, ours to signal or not."""
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, OverflowError):
        return False


def began_at(pid):
    """When a process started, from ps, to the second; None when there is no such process."""
    try:
        shown = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                               encoding="utf-8", timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout.strip()
        return time.mktime(time.strptime(shown, "%a %b %d %H:%M:%S %Y")) if shown else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def environment(pid):
    """The environment a process of ours was started with, read from the kernel (sysctl KERN_PROCARGS2).
    An OSError when it cannot be read: no such process, or one that is not ours."""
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


def start_group(args, **options):
    """subprocess.Popen(args, **options), with the command leading a new session and so a process group
    of its own, which end_group can end with whatever the command started."""
    return subprocess.Popen(args, start_new_session=True, **options)


# Runs a command and writes its exit status to a file when it ends: only a process's parent learns how it
# ended, and a deck that restarted is no longer the parent of what it started. It notes its own pid first, so
# the pid is there whenever the command runs. A command that cannot start gets 127, as in a shell; one a
# signal ended gets minus that signal, as in subprocess.
NOTE_EXIT = """import os, subprocess, sys
def note(path, text):
    with open(path + ".tmp", "w", encoding="utf-8") as file:
        file.write(text)
    os.replace(path + ".tmp", path)
status, pid, lock = sys.argv[1], sys.argv[2], int(sys.argv[3])
note(pid, str(os.getpid()))
try:
    code = subprocess.call(sys.argv[4:], pass_fds=(lock,))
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
    the command gets it too. Returns that Python's Popen: its pid leads the session's process group."""
    paths = (str(Path(status).absolute()), str(Path(pid).absolute()), str(lock))
    return start_group([sys.executable, "-I", "-S", "-c", NOTE_EXIT, *paths, *args], pass_fds=(lock,), **options)


def end_group(pid, sig):
    """Send `sig` to the process group `pid` leads: a command started in a session of its own and whatever
    it started. A group that is gone, or not ours, is left alone."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


def group_alive(pid):
    """Whether the process group `pid` leads still has a process in it that is ours to signal. Its id is not
    given to another process while any member runs, even once its leader has ended."""
    try:
        os.killpg(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def sandboxed(profile, args):
    """The command line that runs `args` under the sandbox profile in the file `profile`."""
    return ["sandbox-exec", "-f", str(profile), *args]


def readable(pipe, timeout):
    """Whether `pipe` has something to read, or has closed, within `timeout` seconds."""
    return bool(select.select([pipe], [], [], timeout)[0])


def runs_as_service(label):
    """Whether this process runs as the login service `label`: launchd names the job it started in
    XPC_SERVICE_NAME."""
    return os.environ.get("XPC_SERVICE_NAME") == label


def stop_service(label, timeout=30):
    """Unload the login service `label`, which stops its process. The unload runs in a session of its own, so
    it is not among the commands the deck ends as it stops. Returns whether launchctl did it in `timeout`
    seconds."""
    try:
        unload = start_group(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return unload.wait(timeout) == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install_service(label, args, cwd, environment, log):
    """Define the login service `label` and load it: `args` runs in the folder `cwd` with `environment`
    whenever you are logged in, and again whenever it ends, writing both streams to `log`. Returns the file
    that defines it; raises OSError when launchctl refuses it."""
    path = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
    path.parent.mkdir(parents=True, exist_ok=True)  # a new account has no LaunchAgents folder yet
    path.write_bytes(plistlib.dumps({
        "Label": label, "ProgramArguments": [str(arg) for arg in args], "WorkingDirectory": str(cwd),
        "RunAtLoad": True, "KeepAlive": True, "EnvironmentVariables": environment,
        "StandardOutPath": str(log), "StandardErrorPath": str(log)}))
    try:
        done = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)], capture_output=True, text=True,
                              encoding="utf-8", timeout=60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as error:
        raise OSError("`launchctl bootstrap` gave no answer in 60 seconds") from error
    if done.returncode:
        raise OSError(f"`launchctl bootstrap` failed: {(done.stderr or done.stdout).strip()[-400:]}")
    return path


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
    is never hex digits alone, such as a PEM key, that hex is read back to its text."""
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
    asked within `timeout` seconds. Without -w or -g `security` prints no secret, and what it prints is discarded."""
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
    done = security(["delete-generic-password", "-s", service, "-a", account])
    if done.returncode not in (0, KEYCHAIN_MISSING):
        raise failed(done, "delete-generic-password")
