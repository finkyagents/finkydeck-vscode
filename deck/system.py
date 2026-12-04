"""The calls that tie the deck to one operating system. Every other module reaches them through here, so a
port to another platform has this one module to change.

Today: an exclusive lock on a file, and opening a file without following a symbolic link at its path."""
import contextlib
import fcntl
import os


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
