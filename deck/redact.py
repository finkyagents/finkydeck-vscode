"""Secrets out of everything the deck writes down or shows: redact(text) replaces each known secret shape
with «redacted:<kind>», and Log is deck.log as serve writes it, every line redacted, mode 0600, rotated.

The extension's model.redact has the same patterns. Both are checked against the same fake cases in
vscode/test/redact-cases.json, so a pattern added here is added there too, with a case of its own."""
import os
import re
import sys
import threading
from collections.abc import Callable
from typing import Any

from . import system

# (kind, pattern). Specific shapes first; the generic ones (bearer, assignment) after, so a GitHub token in
# an Authorization header is named for what it is. A pattern with a group redacts only that group: the name
# before it (GITHUB_TOKEN=, Bearer) stays, so the line still says what was there.
PATTERNS = (
    ("private-key", r"-----BEGIN[A-Z0-9 ]{0,40} PRIVATE KEY-----[\s\S]*?(?:-----END[A-Z0-9 ]{0,40} PRIVATE KEY-----|$)"),
    ("github", r"\b(?:gh[pousr]_[A-Za-z0-9]{20,255}|github_pat_[A-Za-z0-9_]{20,255})"),
    ("anthropic", r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    ("openai", r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    ("aws", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("slack", r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    ("google", r"\bAIza[0-9A-Za-z_-]{35}"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ("bearer", r"(?i)\bbearer\s+([A-Za-z0-9._~+/-]{16,}=*)"),
    ("authorization", r"(?i)\bauthorization\s*[:=]\s*(?:basic|token|digest)\s+([A-Za-z0-9._~+/=-]{8,})"),
    ("url-credentials", r"(?i)\b[a-z][a-z0-9+.-]*://[A-Za-z0-9._~%+-]+:([A-Za-z0-9._~%!$&'*+,;=-]+)@"),
    # password=, secret=, token= and api_key= values, as env lines and query strings write them: no space
    # around the =, which keeps `token = read()` in code from matching.
    ("assignment", r"(?i)\b[A-Za-z0-9_]*(?:password|passwd|secret|token|api_?key)[A-Za-z0-9_]*=" r'''["']?'''
                   r"([A-Za-z0-9_\-+/.~%]{6,})"),
)
COMPILED = tuple((kind, re.compile(pattern, re.ASCII)) for kind, pattern in PATTERNS)  # \b as JavaScript reads it
KINDS = tuple(kind for kind, _ in PATTERNS)
# The deck's own token, if it is ever seen: a string of its shape that the sign-in check has let in.
# serve points this at that check (tokens.Checker.known); until then nothing is known.
TOKEN_SHAPE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{43,128}(?![A-Za-z0-9_-])")
KNOWN: Callable[[str], Any] | None = None


def mark(kind):
    return f"«redacted:{kind}»"


def redact(text):
    """The text with every secret it holds replaced. Anything but text is returned as it is."""
    if not isinstance(text, str) or not text:
        return text
    for kind, pattern in COMPILED:
        if pattern.groups:
            text = pattern.sub(lambda found, kind=kind: found[0][:found.start(1) - found.start()] + mark(kind)
                               + found[0][found.end(1) - found.start():], text)
        else:
            text = pattern.sub(mark(kind), text)
    known = KNOWN
    if known is not None:
        text = TOKEN_SHAPE.sub(lambda found: mark("deck-token") if known(found[0]) else found[0], text)
    return text


def spans(text):
    """Where redact(text) finds each secret, in `text` as it is: (start, end, kind), for a caller that has to hide
    other text as well, which a mark already put in could stop it from matching."""
    for kind, pattern in COMPILED:
        for match in pattern.finditer(text):
            yield *match.span(1 if pattern.groups else 0), kind
    known = KNOWN
    if known is not None:
        for match in TOKEN_SHAPE.finditer(text):
            if known(match[0]):
                yield *match.span(), "deck-token"


def found(text):
    """The kinds of secret in text, in pattern order; empty when there are none."""
    if not isinstance(text, str):
        return []
    return [kind for kind, pattern in COMPILED if pattern.search(text)]


BEGIN_KEY = re.compile(r"-----BEGIN[A-Z0-9 ]{0,40} PRIVATE KEY-----", re.ASCII)
END_KEY = re.compile(r"-----END[A-Z0-9 ]{0,40} PRIVATE KEY-----", re.ASCII)
END_TAIL = 80  # longer than an END line: what is kept of a key's body, in case its END is split across writes
LINE_MOST = 64_000  # a line that never ends is let out redacted once it is this long
KEY_MOST = 32_000  # over twice the longest real private key (RSA 16384 in PEM is about 13 KB): hidden whatever it holds
# A line a private key's body can hold: base64 (with \n escapes, as JSON or repr() print one), blank, or one of
# PEM's and SSH2's headers. Past KEY_MOST, the first line that is none of these ends a key whose END never came,
# so a BEGIN with no END hides at most KEY_MOST of the log, not the rest of it.
KEY_LINE = re.compile(r"\s*(?:[A-Za-z0-9+/=\\]*|(?:Proc-Type|DEK-Info|Comment|Subject): .*)\s*", re.ASCII)


def not_key(held, start):
    """Where the first line of held that begins at or after `start` and can't be a key's body begins, or None.
    A line still open is judged when it ends, or once it is LINE_MOST long."""
    at = 0
    if start > 0:
        at = held.find("\n", start - 1) + 1
        if at == 0:
            return None
    while at < len(held):
        end = held.find("\n", at)
        line = held[at:] if end < 0 else held[at:end + 1]
        if end < 0 and len(line) < LINE_MOST:
            return None
        if not (KEY_LINE.fullmatch(line) or END_KEY.search(line)):
            return at
        at += len(line)
    return None


class Records:
    """Whole records out of a stream of writes, redacted. A write can end in the middle of a secret: print()
    writes its text and its newline apart, and a private key can come a line at a time. So text is held
    until its line ends, and a private key from its BEGIN line until its END line: the key comes out as
    one «redacted:private-key», and nothing of its body, however many writes it took. So that a BEGIN with
    no END can't hide the rest of the log, past KEY_MOST a line that can't be part of a key (see KEY_LINE)
    ends it too. That line is dropped as well (it may hold the tail of a body cut at LINE_MOST); what follows
    is written."""

    def __init__(self):
        self.held, self.in_key, self.seen = "", False, 0  # seen: how much of the key's body was dropped

    def feed(self, text):
        """What can be written now, redacted."""
        held, out = self.held + text, []
        while True:
            if self.in_key:
                end, stop = END_KEY.search(held), not_key(held, KEY_MOST - self.seen)
                if end is not None and (stop is None or end.start() < stop):
                    held, self.in_key = held[end.end():], False
                elif stop is not None:  # past KEY_MOST: not a key. Drop the line that showed it, write what follows
                    after = held.find("\n", stop)
                    held, self.in_key = ("" if after < 0 else held[after + 1:]), False
                else:  # all of it can be the key's body: drop it, but for the line still open (an END may be on its way)
                    kept = held[held.rfind("\n") + 1:]
                    if len(kept) >= LINE_MOST:
                        kept = kept[-END_TAIL:]
                    self.seen += len(held) - len(kept)
                    held = kept
                    break
                continue
            begin = BEGIN_KEY.search(held)
            if begin:
                out.append(held[:begin.start()] + mark("private-key"))
                held, self.in_key, self.seen = held[begin.end():], True, 0
                continue
            last = held.rfind("\n")
            if last >= 0:
                out.append(held[:last + 1])
                held = held[last + 1:]
            if len(held) >= LINE_MOST:
                out.append(held)
                held = ""
            break
        self.held = held
        return redact("".join(out))

    def rest(self):
        """At close: a last line that never ended. Nothing of a key that never ended."""
        held, self.held = ("" if self.in_key else self.held), ""
        return redact(held)


class Redacting:
    """A text stream whose writes are redacted first, as whole records (see Records): sys.stdout and
    sys.stderr when they are not deck.log (a deck started from a terminal)."""

    def __init__(self, stream):
        self.stream = stream
        self.records = Records()

    def write(self, text):
        ready = self.records.feed(text)
        if ready:
            self.stream.write(ready)
        return len(text)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


MAX_BYTES = 5_000_000
KEEP = 2  # deck.log.1 and deck.log.2


class Log:
    """deck.log as serve writes it, through sys.stdout and sys.stderr: redacted as whole records, the file
    0600, and once it would pass max_bytes it moves to deck.log.1 (that one to .2, and so on, `keep`
    in all) and a new deck.log starts. The new file is put on `fds` too (the standard output and error
    the deck was started with), so whatever writes to them directly follows it."""

    def __init__(self, path, max_bytes=MAX_BYTES, keep=KEEP, fds=(1, 2)):
        self.path, self.max_bytes, self.keep, self.fds = path, max_bytes, keep, fds
        self.lock = threading.Lock()
        self.records = Records()
        self.fd = None
        self.open()

    def open(self):
        fd = system.open_log(self.path)
        try:
            system.keep_private(fd, self.path)  # launchd, or an older Start, created it with the umask's mode
        except BaseException:
            os.close(fd)
            raise
        self.size = os.fstat(fd).st_size
        self.fd = fd
        return fd

    def rotate(self, fd):
        """Close `fd` (the open deck.log), move the older files up one and open a new deck.log."""
        os.close(fd)
        for number in range(self.keep, 0, -1):
            older = self.path.with_name(f"{self.path.name}.{number - 1}") if number > 1 else self.path
            if older.exists():
                older.replace(self.path.with_name(f"{self.path.name}.{number}"))
        fd = self.open()
        for target in self.fds:
            os.dup2(fd, target)
        return fd

    def write(self, text):
        with self.lock:
            self.put(self.records.feed(text))
        return len(text)

    def put(self, ready):
        data, fd = ready.encode(errors="replace"), self.fd
        if not data or fd is None:  # nothing to write, or the log is closed
            return
        if self.size and self.size + len(data) > self.max_bytes:
            fd = self.rotate(fd)
        os.write(fd, data)
        self.size += len(data)

    def flush(self):
        pass

    def isatty(self):
        return False

    @property
    def encoding(self):
        return "utf-8"

    def close(self):
        with self.lock:
            if self.fd is not None:
                self.put(self.records.rest())
                os.close(self.fd)
                self.fd = None


def install(home, stdout=None, stderr=None):
    """Redact what serve prints from now on. When its standard error is <home>/deck.log (Start in VS Code
    and launchd both send it there), serve writes deck.log itself, as a Log; otherwise (a terminal) each
    stream is wrapped as it is. Returns what sys.stdout and sys.stderr should be."""
    stdout, stderr = stdout or sys.stdout, stderr or sys.stderr
    log = home / "deck.log"
    try:
        ours = os.path.samestat(os.fstat(stderr.fileno()), log.lstat())
    except (OSError, ValueError, AttributeError):
        ours = False
    if ours:
        stdout.flush()
        stderr.flush()
        writer = Log(log)
        return writer, writer
    return Redacting(stdout), Redacting(stderr)
