"""The named views of each board: a name for a set of filters and a layout, which every window and client shares.

They are kept in <deck home>/views.json, by board key, so they outlive a restart, and stay when the board leaves the
list or its project is removed: unlike the board's saved rows, nothing could bring them back. What a view's `state`
means is the client's affair. The deck checks that it is plain JSON of a bounded size with a version number, by which a
later client can tell how to read it, and gives it back as it was. None of it is sent to GitHub.

A file that cannot be read whole is an error for every board, and nothing is written until it is mended or moved away: a
save would leave out the views it holds."""
import contextlib
import json
import math
import os
import re
import secrets
import threading
import time
from decimal import Decimal, InvalidOperation

from . import config, events, system
from .tools import Hold

FILE = "views.json"
VIEWS_MOST = 50  # the views of one board
NAME_MOST = 80  # the characters of a view's name
STATE_MOST = 32_768  # the bytes of a view's state, as JSON with no spaces and no character outside ASCII
DEPTH_MOST = 20  # the lists and objects inside each other in a state: Python reads and writes only so many
# What no name holds: a control character, a line break of any kind, or half a surrogate pair, which is no text.
UNPRINTED = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")

LOCK = threading.Lock()  # around reading and writing the file: Windows replaces no file that someone is reading
# Held in the home from a read to its replace: another deck may serve the same home, on another port.
FILE_LOCK = "views.lock"


def path():
    return config.HOME / FILE


def number(text):
    """A JSON number with a fraction or an exponent: a float when that has its exact value, else a Decimal, which does."""
    value = float(text)
    if math.isinf(value):  # refused where a state is checked
        return value
    try:
        exact = Decimal(text)
    except InvalidOperation:
        raise ValueError("a number's exponent is too large to hold") from None
    return value if Decimal(repr(value)) == exact else exact


def dumps(value, **how):
    """json.dumps, with each Decimal written as the number it is. json writes none itself, so each goes in as a string
    behind a mark made for this call, which no text in `value` can hold, and comes out without its quotes."""
    mark = secrets.token_hex(16)

    def marked(found):
        if not isinstance(found, Decimal):
            raise TypeError(f"{type(found).__name__} is not plain JSON")
        return f"{mark}{found}"
    return re.sub(f'"{mark}([^"]*)"', r"\1", json.dumps(value, default=marked, **how))


def load():
    """Every board's views, {board key: [{id, name, state, updated}]}, under LOCK. No file is none; one that cannot be
    read, or holds anything else, is a Hold."""
    try:
        found = json.loads(path().read_text(encoding="utf-8"), object_pairs_hook=once, parse_float=number)
        dumps(found, allow_nan=False)  # a client could not read such a number
        if not isinstance(found, dict) or not all(isinstance(kept, list) and all(map(good, kept)) for kept in found.values()):
            raise ValueError("it holds something other than views")
    except FileNotFoundError as error:
        if os.path.lexists(path()):  # a link to somewhere that is away for now: a save would take its place
            raise unread(error) from error
        return {}
    except (OSError, ValueError, RecursionError) as error:
        raise unread(error) from error
    return found


def unread(error):
    return Hold(f"The saved views in {path()} could not be read: {error}. Mend the file, or move it away to start with "
                "no views; the deck does not write over it")


def once(pairs):
    """The object of `pairs`, each key given once: json keeps the last of two alone, and a save would drop the other."""
    found = dict(pairs)
    if len(found) < len(pairs):
        raise ValueError("it gives a key twice")
    return found


def good(view):
    return (isinstance(view, dict) and isinstance(view.get("id"), str) and isinstance(view.get("name"), str)
            and isinstance(view.get("state"), dict) and isinstance(view.get("updated"), int | float | Decimal))


def on_board(key):
    """The views of board `key`, in the order they were first saved."""
    with LOCK:
        return load().get(key, [])


@contextlib.contextmanager
def changing(key):
    """The views of board `key`, to change in place: written once the block ends, and told to the clients. A block that
    raises changes nothing. Written as the board's own copy is: 0600, never through a link, replaced in one step."""
    with LOCK:
        try:
            config.make_home()
            with system.locked(config.HOME / FILE_LOCK):
                found = load()
                mine = found.pop(key, [])
                yield mine
                config.write_private(path(), dumps(found | ({key: mine} if mine else {}), indent=1), replace=True)
        except OSError as error:
            raise Hold(f"The saved views in {path()} could not be written: {error}") from error
    events.bump(f"board:{key}")


def save(key, name, state, view=None):
    """Save a new view, or with the id `view` replace that one, which keeps its name when `name` is None. Returns its id
    and the board's views."""
    check_state(state)
    with changing(key) as mine:
        if view is None:
            if len(mine) >= VIEWS_MOST:
                raise Hold(f"A board has at most {VIEWS_MOST} views: delete one first")
            entry = {"id": secrets.token_hex(8), "name": checked_name(mine, name)}
            mine.append(entry)
        else:
            entry = named(mine, view)
            if name is not None:
                entry["name"] = checked_name(mine, name, entry)
        entry.update(state=state, updated=time.time())
    return entry["id"], mine


def rename(key, view, name):
    """Give a view another name. Returns its id and the board's views."""
    with changing(key) as mine:
        entry = named(mine, view)
        entry.update(name=checked_name(mine, name, entry), updated=time.time())
    return view, mine


def delete(key, view):
    """Delete a view. Returns its id and the views the board still has."""
    with changing(key) as mine:
        mine.remove(named(mine, view))
    return view, mine


def named(mine, view):
    """The view with the id `view`. A window may still show one that another has deleted, so it is never made again."""
    entry = next((entry for entry in mine if entry["id"] == view), None)
    if entry is None:
        raise Hold("The board no longer has that view")
    return entry


def checked_name(mine, name, own=None):
    """`name` without the spaces around it, once it is fit for a view of this board: two would look the same in a menu
    if their names differed in case alone. `own` is the view being named. No refusal repeats the name, as deck.log keeps
    refusals."""
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > NAME_MOST or UNPRINTED.search(name):
        raise Hold(f"A view's name is one line of 1 to {NAME_MOST} characters")
    if any(entry is not own and entry["name"].casefold() == name.casefold() for entry in mine):
        raise Hold("Another view of this board has that name")
    return name


def check_state(state):
    version = state.get("version") if isinstance(state, dict) else None
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise Hold("A view's state is an object whose version is a whole number from 1")
    if not within(state, DEPTH_MOST):
        raise Hold(f"A view's state goes at most {DEPTH_MOST} lists and objects deep")
    try:
        size = len(dumps(state, allow_nan=False, separators=(",", ":")))
    except ValueError:
        raise Hold("A view's state is plain JSON: NaN and Infinity are not") from None
    if size > STATE_MOST:
        raise Hold(f"A view's state is at most {STATE_MOST:,} bytes of JSON; this one has {size:,}")


def within(value, depth):
    """Whether the lists and objects of `value` go no deeper than `depth`. It looks no deeper than that itself."""
    if not isinstance(value, dict | list):
        return True
    return depth > 0 and all(within(item, depth - 1) for item in (value.values() if isinstance(value, dict) else value))
