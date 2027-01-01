"""The tickets a research session proposes, in a small JSON file beside its report: what the brief asks for, and how the
deck checks what the session, which may have read text nobody vouches for, wrote there."""

import graphlib
import json
from pathlib import Path

from . import redact, tools

FILE = "DECK_PROPOSALS.json"
SCHEMA = Path(__file__).with_name("proposals.schema.json")
BYTES = 200_000  # the largest file the deck reads

# An example rather than the schema itself: given the schema, a model may answer with the schema.
ASKED = f"""
- Write the implementation tickets this research supports to {FILE} beside the report, and leave it
  uncommitted too: the deck takes it out of the worktree and shows the list to the owner. Create no issue
  yourself. Write the whole list in every round, a revision round too: it replaces the one before. It is one
  JSON object of this shape (an example, not a schema), with exactly these keys:
  {{"proposals": [{{"title": "one line", "why": "...", "change": "...", "acceptance": ["one check"], "files": ["path/it/touches"], "size": "S", "needs_owner": false, "security_review": false, "blocked_by": [12]}}]}}
  `size` is S, M or L. `needs_owner`: only the owner can decide or do part of it. `security_review`: the
  change needs one. `blocked_by` names each blocker by the exact title of another proposal in the file, or by
  an issue number, and never goes round in a circle. `files` and `blocked_by` may be []. No two titles are the
  same. At most 30 proposals; 120 characters in a title, 4,000 in `why` and in `change`; 30 entries in a list,
  each at most 500. `{{"proposals": []}}` says that the research supports no ticket."""


def named(path):
    """Whether a worktree's path is the list, or in a folder of its name. In any letter case: a checkout that ignores
    case gives the deck `deck_proposals.json` when it asks for the file."""
    return path.split("/")[0].casefold() == FILE.casefold()


def clean(value):
    """A parsed value with each text in it redacted and without the space around it."""
    if isinstance(value, str):
        return redact.redact(value).strip()
    if isinstance(value, list):
        return [clean(item) for item in value]
    return {key: clean(item) for key, item in value.items()} if isinstance(value, dict) else value


def read(data):
    """The proposals in the file's bytes, redacted; a Hold says why it holds none the deck takes."""
    if len(data) > BYTES:
        raise tools.Hold(f"{FILE} is larger than {BYTES:,} bytes")
    try:
        found = clean(json.loads(data))
        json.dumps(found, ensure_ascii=False).encode()  # refuses a lone surrogate, which no file or issue takes
    except (ValueError, RecursionError) as error:
        raise tools.Hold(f"{FILE} is not valid JSON") from error
    if not tools.matches(found, json.loads(SCHEMA.read_text(encoding="utf-8"))):
        raise tools.Hold(f"{FILE} does not keep to the fields and limits the brief gives")
    items = found["proposals"]
    if problem := unclear(items):
        raise tools.Hold(f"{FILE} {problem}")
    return items


def unclear(items):
    """What keeps the proposals' titles and blockers from being read one way only, in words; "" for nothing."""
    titles = [item["title"] for item in items]
    if any(len(title.splitlines()) != 1 for title in titles):
        return "does not keep to the fields and limits the brief gives: a title is longer than one line"
    if len(set(titles)) != len(titles):
        return "gives two proposals the same title"
    blockers = {item["title"]: [name for name in item["blocked_by"] if isinstance(name, str)] for item in items}
    if any(name not in blockers for names in blockers.values() for name in names):
        return "has a blocker that names no proposal in it"
    try:
        graphlib.TopologicalSorter(blockers).prepare()
    except graphlib.CycleError:
        return "has proposals that block each other in a circle"
    return ""
