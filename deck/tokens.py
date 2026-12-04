"""The API's sign-in, with no secret on disk.

The VS Code extension makes the token (32 random bytes, base64url) and keeps it in VS Code's SecretStorage,
which the OS keychain protects. The deck keeps only sha256(token), in <home>/token.hash (0600), one entry per
client, by label: one per VS Code profile, at most MOST. A random 256-bit token needs no slow hash, and a
copy of token.hash lets no one in. `deck pair --label <name>` adds a client, reading its token on standard
input, never from the command line or the environment. A running deck reads token.hash again whenever it
changes, so pairing needs no restart and no API route.

`deck pair --revoke <label>` also notes the label as revoked. The extension pairs by itself at Start and after
the deck refuses its token, with --unless-revoked: a revoked profile is refused then, and pairs again only when
its owner asks, with Reset sign-in (a plain --label), which clears the mark."""
import getpass
import hashlib
import hmac
import json
import os
import re
import stat
import sys
import threading
import time

from . import config, system

FILE = "token.hash"
MOST = 4
REVOKED_MOST = 32  # revoked labels kept; the oldest are forgotten first
TOKEN = re.compile(r"[A-Za-z0-9_-]{43,128}")  # what the extension makes: 32 bytes are 43 characters
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
DIGEST = re.compile(r"[0-9a-f]{64}")
BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{43,128})")


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def path():
    return config.HOME / FILE


def read():
    """The paired clients, [{label, sha256, paired}], from token.hash; [] when there is none."""
    return load()[0]


def load():
    """token.hash as (paired clients, revoked labels); ([], []) when there is none. A file that is a link,
    someone else's or writable by others is refused: anyone who could write it could sign in."""
    try:
        handle = system.open_no_follow(path(), os.O_RDONLY)
    except FileNotFoundError:
        return [], []
    except OSError as error:
        raise ValueError(f"{path()} could not be read: {error}") from None
    with os.fdopen(handle, "rb") as file:
        found = os.fstat(handle)
        if not stat.S_ISREG(found.st_mode) or found.st_uid != os.getuid() or found.st_mode & 0o022:
            raise ValueError(f"{path()} must be a file of your own that only you can write")
        try:
            saved = json.loads(file.read(64_000))
            entries, revoked = saved.get("pairs"), saved.get("revoked", [])
        except (ValueError, AttributeError):
            raise ValueError(f"{path()} is not the deck's list of paired clients") from None
    if not isinstance(entries, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get("label"), str) and LABEL.fullmatch(entry["label"])
            and isinstance(entry.get("sha256"), str) and DIGEST.fullmatch(entry["sha256"]) for entry in entries):
        raise ValueError(f"{path()} is not the deck's list of paired clients")
    if not isinstance(revoked, list) or not all(isinstance(label, str) and LABEL.fullmatch(label) for label in revoked):
        raise ValueError(f"{path()} is not the deck's list of paired clients")
    return entries[:MOST], revoked[-REVOKED_MOST:]


def write(entries, revoked=()):
    config.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    kept = {"pairs": entries} | ({"revoked": list(revoked)[-REVOKED_MOST:]} if revoked else {})
    config.write_private(path(), json.dumps(kept, indent=1) + "\n", replace=True)


def pair(token, label, unless_revoked=False):
    """Let a client sign in with `token`: keep its hash under `label`, replacing what that label held.
    Returns {label, pairs}.

    With unless_revoked (the extension pairing by itself), a label `revoke` dropped is refused. Without it
    (the owner asked: Reset sign-in, or `deck pair` in a terminal), the label is no longer revoked."""
    if not isinstance(label, str) or not LABEL.fullmatch(label):
        raise ValueError("A label is letters, digits, ., _ and -, up to 64, starting with a letter or digit")
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError("A token is 43 to 128 characters of A-Z, a-z, 0-9, - and _ (32 random bytes, base64url)")
    with config.locked():
        pairs, revoked = load()
        if unless_revoked and label in revoked:
            raise ValueError(f"The sign-in of {label} was revoked (`deck pair --revoke`), so it is not paired again by "
                             "itself. To let it sign in again, run FinkyDeck: Reset sign-in in that VS Code profile")
        entries = [entry for entry in pairs if entry["label"] != label]
        if len(entries) >= MOST:
            raise ValueError(f"{MOST} clients are paired already ({', '.join(entry['label'] for entry in entries)}); "
                             "remove one with `python3 -m deck pair --revoke <label>`")
        write([*entries, {"label": label, "sha256": digest(token), "paired": int(time.time())}],
              [name for name in revoked if name != label])
    return {"label": label, "pairs": len(entries) + 1}


def revoke(label):
    """Stop a client signing in: drop its label, and note it as revoked, so the extension does not pair it
    again by itself. Refuses a label that is not paired."""
    with config.locked():
        entries, revoked = load()
        if label not in {entry["label"] for entry in entries}:
            raise ValueError(f"No client is paired as {label}")
        write([entry for entry in entries if entry["label"] != label], [name for name in revoked if name != label] + [label])


def listing():
    """The paired clients, without their hashes."""
    return [{"label": entry["label"], "paired": entry.get("paired")} for entry in read()]


class Checker:
    """The API's bearer check: sha256 of the bearer against each paired hash, in constant time. token.hash
    is read again whenever it changes (its inode, size or mtime), so a pairing applies at once."""

    def __init__(self):
        self.lock = threading.Lock()
        self.seen = None
        self.hashes = ()

    def current(self):
        try:
            found = path().lstat()
            key = (str(path()), found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns, found.st_mode)
        except OSError:
            key = None
        with self.lock:
            if key != self.seen:
                try:
                    self.hashes = tuple(entry["sha256"] for entry in read()) if key else ()
                except ValueError as error:
                    print(f"Nobody can sign in: {error}", file=sys.stderr, flush=True)
                    self.hashes = ()
                self.seen = key
            return self.hashes

    def allowed(self, header):
        sent = BEARER.fullmatch(header or "")
        hashes = self.current()
        if not sent:
            return False
        mine = digest(sent[1])
        ok = False
        for saved in hashes:  # every one, so the time taken says nothing about which matched
            ok |= hmac.compare_digest(mine, saved)
        return ok

    def known(self, text):
        """Whether text is a paired token: for redact, which hides the deck's own token if it is ever seen."""
        return TOKEN.fullmatch(text) is not None and any(hmac.compare_digest(digest(text), saved) for saved in self.current())


def command(args):
    """`deck pair`: --label <name> pairs the token read from standard input, --revoke <label> drops one,
    --list names them. With --json the answer, or {"ok": false, "error"}, is JSON."""
    try:
        answer = act(args)
    except ValueError as problem:
        if not args.json:
            raise
        print(json.dumps({"ok": False, "error": str(problem)}))
        sys.exit(1)
    if args.json:
        print(json.dumps(answer))
    else:
        say(args, answer)


def act(args):
    """Do what `deck pair` was asked, and return its answer; a ValueError when it cannot."""
    if args.list:
        return {"ok": True, "pairs": listing(), "revoked": load()[1]}
    if args.revoke:
        revoke(args.revoke)
        return {"ok": True, "revoked": args.revoke}
    if args.label:
        token = getpass.getpass("Token (not shown): ") if sys.stdin.isatty() else sys.stdin.read(4096)
        return {"ok": True} | pair(token.strip(), args.label, unless_revoked=args.unless_revoked)
    raise ValueError("Give --label <name> with the token on standard input, --revoke <label> or --list")


def say(args, answer):
    """The answer of `deck pair` in words, for a terminal."""
    if args.list:
        for entry in answer["pairs"]:
            print(f"{entry['label']}  paired {time.strftime('%Y-%m-%d %H:%M', time.localtime(entry['paired'] or 0))}")
        for label in answer["revoked"]:
            print(f"{label}  revoked: Reset sign-in in that profile pairs it again")
    elif args.revoke:
        print(f"{args.revoke} can no longer sign in")
    else:
        print(f"Paired {answer['label']}; {answer['pairs']} of {MOST} clients can sign in")
