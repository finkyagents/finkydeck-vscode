"""The API's sign-in, with no secret on disk.

The VS Code extension makes the token (32 random bytes, base64url) and keeps it in VS Code's SecretStorage,
which the OS keychain protects. The deck keeps only a salted scrypt of it, in <home>/token.hash (0600), one
entry per client, by label: one per VS Code profile, at most MOST. Each entry keeps its salt and scrypt
settings beside the hash, so the cost can be raised later, and a copy of token.hash lets no one in.
`deck pair --label <name>` adds a client, reading its token on standard input, never from the command line
or the environment. A running deck reads token.hash again whenever it changes, so pairing needs no restart
and no API route.

`deck pair --revoke <label>` also notes the label as revoked. The extension pairs by itself at Start and after
the deck refuses its token, with --unless-revoked: a revoked profile is refused then, and pairs again only when
its owner asks, with Reset sign-in (a plain --label), which clears the mark.

An older deck kept sha256(token) instead. Such an entry still lets its token in, and is rewritten as scrypt
the first time it does; `deck pair` writes scrypt only."""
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
SALT = re.compile(r"(?:[0-9a-f]{2}){16,64}")
BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{43,128})")
COST = {"n": 2 ** 14, "r": 8, "p": 1}  # what a new entry is hashed with: about 25 ms on a recent Mac
SALT_BYTES = 16
MEMORY_MOST = 256 * 2 ** 20  # the most an entry's settings may make scrypt use: a hand-edited file can't ask for more
NOT_REMEMBERED = bytes(32)  # stands in for an entry no token has passed yet, so every entry is still compared


def memory(kept):
    """What scrypt needs for these settings, as OpenSSL counts it."""
    return 128 * kept["r"] * (kept["n"] + kept["p"] + 2)


def scrypt(token, kept):
    """The hash of token under an entry's salt and settings."""
    return hashlib.scrypt(token.encode(), salt=bytes.fromhex(kept["salt"]), n=kept["n"], r=kept["r"], p=kept["p"],
                          maxmem=memory(kept) + 2 ** 20, dklen=32).hex()


def hashed(token):
    """A new entry's scrypt of token: a fresh random salt, and the settings that made the hash."""
    kept = COST | {"salt": os.urandom(SALT_BYTES).hex()}
    return kept | {"hash": scrypt(token, kept)}


def matches(entry, token):
    """Whether token is the one entry was paired with, compared in constant time."""
    if "scrypt" in entry:
        return hmac.compare_digest(scrypt(token, entry["scrypt"]), entry["scrypt"]["hash"])
    return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), entry["sha256"])


def stored(entry):
    """An entry's hash: what tells it apart, as each pairing hashes under a new salt."""
    return entry["scrypt"]["hash"] if "scrypt" in entry else entry["sha256"]


def settings_valid(kept):
    """Whether an entry's scrypt is one the deck would make: within bounds, so running it can't exhaust memory."""
    if not isinstance(kept, dict) or set(kept) != {"n", "r", "p", "salt", "hash"}:
        return False
    if not all(type(kept[name]) is int for name in ("n", "r", "p")):
        return False
    n, r, p = kept["n"], kept["r"], kept["p"]
    return (2 <= n and n & (n - 1) == 0 and 1 <= r <= 32 and 1 <= p <= 16 and memory(kept) <= MEMORY_MOST
            and isinstance(kept["salt"], str) and SALT.fullmatch(kept["salt"]) is not None
            and isinstance(kept["hash"], str) and DIGEST.fullmatch(kept["hash"]) is not None)


def valid(entry):
    """Whether entry is one paired client: a label, and its token's scrypt or, from an older deck, its sha256."""
    if not isinstance(entry, dict) or not isinstance(entry.get("label"), str) or not LABEL.fullmatch(entry["label"]):
        return False
    if "scrypt" in entry:
        return "sha256" not in entry and settings_valid(entry["scrypt"])
    return isinstance(entry.get("sha256"), str) and DIGEST.fullmatch(entry["sha256"]) is not None


def path():
    return config.HOME / FILE


def read():
    """The paired clients, [{label, scrypt (or an older deck's sha256), paired}], from token.hash; [] when there
    is none."""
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
    if not isinstance(entries, list) or not all(valid(entry) for entry in entries):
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
    kept = hashed(token)
    with config.locked():
        pairs, revoked = load()
        if unless_revoked and label in revoked:
            raise ValueError(f"The sign-in of {label} was revoked (`deck pair --revoke`), so it is not paired again by "
                             "itself. To let it sign in again, run FinkyDeck: Reset sign-in in that VS Code profile")
        entries = [entry for entry in pairs if entry["label"] != label]
        if len(entries) >= MOST:
            raise ValueError(f"{MOST} clients are paired already ({', '.join(entry['label'] for entry in entries)}); "
                             "remove one with `python3 -m deck pair --revoke <label>`")
        write([*entries, {"label": label, "scrypt": kept, "paired": int(time.time())}],
              [name for name in revoked if name != label])
    return {"label": label, "pairs": len(entries) + 1}


def renewed(old, token):
    """An older deck's sha256 entry as scrypt of token, under a salt of its own."""
    return {key: value for key, value in old.items() if key != "sha256"} | {"scrypt": hashed(token)}


def upgrade(olds, token):
    """Rewrite an older deck's sha256 entries as scrypt, now that token has passed them. Returns the entries
    token.hash now holds for them; one whose label was revoked or paired again meanwhile is left out, and is not
    written back."""
    with config.locked():
        entries, revoked = load()
        rewritten = [renewed(entry, token) if entry in olds else entry for entry in entries]
        if rewritten != entries:
            write(rewritten, revoked)
    # Another deck may have rewritten one first: the label's entry now, if it is still this token's.
    gone = {old["label"] for old in olds if old not in entries}
    return ([new for new, entry in zip(rewritten, entries, strict=True) if new is not entry]
            + [entry for entry in entries if entry["label"] in gone and "scrypt" in entry and matches(entry, token)])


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
    """The API's bearer check. token.hash is read again whenever it changes (its inode, size or mtime), so a
    pairing or a revoke applies at once.

    scrypt is slow on purpose, too slow to run on every request. Once a bearer passes an entry, the check
    remembers it for the life of this process as an HMAC-SHA-256 under a key made at random for this process,
    never as the token itself, and later requests are checked against that. What is remembered belongs to the
    entry it passed, and goes with it when that label is revoked or paired again."""

    def __init__(self):
        self.lock = threading.Lock()
        self.slow = threading.Lock()  # one scrypt at a time: anyone who can reach the port can send a wrong bearer
        self.seen = None
        self.entries: tuple[dict, ...] = ()
        self.key = os.urandom(32)
        self.remembered: dict[str, bytes] = {}  # an entry's hash: the HMAC of the token that passed it

    def current(self):
        try:
            found = path().lstat()
            key = (str(path()), found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns, found.st_mode)
        except OSError:
            key = None
        with self.lock:
            if key != self.seen:
                try:
                    self.entries = tuple(read()) if key else ()
                except ValueError as error:
                    print(f"Nobody can sign in: {error}", file=sys.stderr, flush=True)
                    self.entries = ()
                hashes = {stored(entry) for entry in self.entries}
                self.remembered = {saved: mac for saved, mac in self.remembered.items() if saved in hashes}
                self.seen = key
            return self.entries

    def mac(self, token):
        return hmac.digest(self.key, token.encode(), "sha256")

    def recalled(self, entries, mac):
        """Whether mac is the remembered token of one of entries."""
        with self.lock:
            remembered = [self.remembered.get(stored(entry), NOT_REMEMBERED) for entry in entries]
        ok = False
        for saved in remembered:  # every one, so the time taken says nothing about which matched
            ok |= hmac.compare_digest(mac, saved)
        return ok

    def allowed(self, header):
        sent = BEARER.fullmatch(header or "")
        entries = self.current()
        if not sent:
            return False
        mac = self.mac(sent[1])
        return self.recalled(entries, mac) or self.verify(sent[1], mac)

    def verify(self, token, mac):
        """The slow check, against each entry no token has passed yet; on a match the token is remembered, and an
        older deck's sha256 entries are rewritten as scrypt."""
        with self.slow:
            entries = self.current()
            if self.recalled(entries, mac):  # another request let this token in while this one waited
                return True
            with self.lock:
                fresh = [entry for entry in entries if stored(entry) not in self.remembered]
            # Every one, so the time taken says nothing about which matched; and every match, as an older deck
            # let one token be paired under several labels.
            passed = [entry for entry in fresh if matches(entry, token)]
            kept, unwritten = self.upgraded(passed, token)
            with self.lock:  # before the next request in line looks
                self.remembered.update((stored(entry), mac) for entry in kept)
        return bool(kept) or unwritten

    @staticmethod
    def upgraded(passed, token):
        """(the entries token.hash holds for the passed ones, with an older deck's sha256 rewritten as scrypt,
        whether that rewrite failed). A failed rewrite still lets the token in, but its entries are not remembered,
        so the next request tries the rewrite again."""
        older = [entry for entry in passed if "sha256" in entry]
        kept = [entry for entry in passed if "sha256" not in entry]
        if not older:
            return kept, False
        try:
            return kept + upgrade(older, token), False
        except (OSError, ValueError) as error:
            print(f"{path()} could not be rewritten as scrypt: {error}", file=sys.stderr, flush=True)
            return kept, True

    def known(self, text):
        """Whether text is a paired token: for redact, which hides the deck's own token if it is ever seen.

        Only a token this check has let in is known, and scrypt is never run here: redact asks about every
        token-shaped string in every line the deck writes. That is enough, because a token reaches the deck's
        output only after it was sent to the deck, and the extension sends its token as the bearer of each
        request, which this check sees first. The one line that can hold a token not sent that way, a refused
        request's path, hides every string of a token's shape itself (web.Handler.log_request)."""
        return TOKEN.fullmatch(text) is not None and self.recalled(self.current(), self.mac(text))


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
