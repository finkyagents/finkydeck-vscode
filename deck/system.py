"""The calls that tie the deck to one operating system. Every other module reaches them through here, so a
port to another platform has this one module to change.

Today: an exclusive lock on a file, opening a file without following a symbolic link at its path, whether
a process runs and when it began, starting a command in a process group of its own and ending that group,
starting a command in a sandbox and what that sandbox blocks, and waiting until a pipe has something to
read."""
import contextlib
import fcntl
import os
import select
import subprocess
import time

# Ways out of the test sandbox through other processes, which its profile denies: launchd jobs, opening
# apps, AppleEvents, the Keychain.
BLOCKED_PROGRAMS = ["/bin/launchctl", "/usr/bin/open", "/usr/bin/osascript", "/usr/bin/security"]
BLOCKED_SERVICES = ["com.apple.coreservices.launchservicesd", "com.apple.coreservices.appleevents",
                    "com.apple.SecurityServer", "com.apple.securityd"]


def open_no_follow(path, flags, mode=0o600):
    """os.open that refuses a symbolic link at `path`: a file the deck writes or trusts is never one that
    someone pointed elsewhere. A file it creates gets `mode`, 0600 unless asked otherwise."""
    return os.open(path, flags | os.O_NOFOLLOW, mode)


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


def start_group(args, **options):
    """subprocess.Popen(args, **options), with the command leading a new session and so a process group
    of its own, which end_group can end with whatever the command started."""
    return subprocess.Popen(args, start_new_session=True, **options)


def end_group(pid, sig):
    """Send `sig` to the process group `pid` leads: a command started in a session of its own and whatever
    it started. A group that is gone, or not ours, is left alone."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


def sandboxed(profile, args):
    """The command line that runs `args` under the sandbox profile in the file `profile`."""
    return ["sandbox-exec", "-f", str(profile), *args]


def readable(pipe, timeout):
    """Whether `pipe` has something to read, or has closed, within `timeout` seconds."""
    return bool(select.select([pipe], [], [], timeout)[0])
