"""Check the documents' links, and before a release the package they go out with:
    python3 scripts/check_docs.py                          the documents as they are; the gate runs this
    python3 scripts/check_docs.py --vsix FILE [--tag TAG]  also FILE, a built .vsix, against the commit checked out
    python3 scripts/check_docs.py --notes FILE             print the changelog entry FILE, a built .vsix, has for its version
It reads files and local git only. A link to this repository at the version's tag is read against the checkout, since
the tag is made only when the release is published. Each problem is one line: the page, the target and what to do."""

import argparse
import hashlib
import html
import json
import posixpath
import re
import subprocess
import sys
import zipfile
from collections import Counter
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from deck import vsix

ROOT = Path(__file__).resolve().parent.parent
INDEX, LISTING, CHANGELOG = "docs/index.md", "vscode/README.md", "vscode/CHANGELOG.md"
PAGES = ("README.md", "SECURITY.md", "CONTRIBUTING.md", "AGENTS.md", "CODE_OF_CONDUCT.md", LISTING, CHANGELOG)
# What a new user needs, which the index links itself, as docs/ names it.
ENTRIES = ("getting-started.md", "getting-started/agent-assisted-setup.md", "first-task.md",
           "public-private.md#choose-a-layout", "settings.md#which-model-and-effort-runs")
NOTICE = re.compile(r"^<!-- development-notice:start -->\n(.*?)^<!-- development-notice:end -->\n", re.MULTILINE | re.DOTALL)

FENCE = re.compile(r"[\s>]*(?:(?:[-*+]|\d+[.)])[ \t]+)?(`{3,}(?=[^`]*$)|~{3,})")
LIST_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d+[.)])[ \t]+")
CODE_SPAN = re.compile(r"(?<![`\\])(`+)(?!`)(?:(?!\n[ \t]*\n).)*?(?<!`)\1(?!`)", re.DOTALL)
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Read from left to right, so that whichever opens first holds the other: a code span, or a comment.
SPAN_OR_COMMENT = re.compile(rf"{CODE_SPAN.pattern}|<!--(?:.*?-->)?", re.DOTALL)
TITLE = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:\\.|[^()\\])*\))"""
# From the end of the label, so that a picture inside a link hides neither address. One line ending may come first.
INLINE = re.compile(rf"(?:(?P<image>!)\[[^\[\]]*)?(?<!\\)\]\([ \t]*(?:\n[ \t]*)?(?P<to>{vsix.DESTINATION})(?:\s+{TITLE})?\s*\)")
DEFINITION = re.compile(r"^ {0,3}\[(?!\^)(?P<label>[^\]]+)\]:[ \t]*(?:\n[ \t]*)?(?P<to><[^>\n]*>|\S+)", re.MULTILINE)
# A bracketed text, with the label after it if any. One that "(" follows is an inline link, which needs no definition.
REFERENCE = re.compile(r"(?<!\\)(?P<image>!)?\[(?P<text>(?:[^\[\]]|\[[^\[\]]*\])*)\](?:\[(?P<label>[^\[\]]*)\])?(?!\()")
HTML = re.compile(r"""<(?:(?P<image>img)|[a-z]\w*)\b[^>]*?\s(?:href|src)\s*=\s*(?P<q>["'])?(?P<to>(?(q)[^"'\n]*|[^\s"'>]+))""",
                  re.IGNORECASE)
BARE = re.compile(r"(?P<to>https?://[^\s<>()\[\]\"'`|]*[^\s<>()\[\]\"'`|.,;:!?*_])", re.IGNORECASE)
# A tag with its attributes, whose quoted values may hold ">" or anything that reads as Markdown.
ONE_ATTRIBUTE = r"""\s+([^\s"'<>/=]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'=<>`]+))?"""  # its name, then its value
ATTRIBUTE = re.compile(ONE_ATTRIBUTE)
TAG = re.compile(rf"<(?P<tag>[A-Za-z][\w-]*)(?P<attributes>(?:{ONE_ATTRIBUTE})*)\s*/?>")
# A line ending between the parts of a link, with the markers a quote puts on the line that follows.
BREAK = r"(?:\n(?:[ \t]*>)*)"
# The markers that quotes and list items put at the start of a line.
MARKERS = re.compile(r"(?:[ \t]*(?:>|(?:[-*+]|\d+[.)])(?=[ \t])))*")
# A link's or a definition's title, which is text, whatever HTML or Markdown it seems to hold.
TITLED = (rf"(?P<before>(?<!\\)\]\([ \t]*(?:{BREAK}[ \t]*)?(?:{vsix.DESTINATION})(?=\s)[ \t]*(?:{BREAK}[ \t]*)?)"
          rf"(?P<title>{TITLE})(?=[ \t]*(?:{BREAK}[ \t]*)?\))"
          rf"|(?P<defined>^ {{0,3}}\[(?!\^)[^\]]+\]:[ \t]*(?:\n[ \t]*)?(?:<[^>\n]*>|\S+)\s+)(?P<own>{TITLE})(?=[ \t]*$)")
# Read from left to right, so that whichever opens first holds the other: a tag's attribute, or a title.
TAG_OR_TITLE = re.compile(f"{TAG.pattern}|{TITLED}", re.MULTILINE)
# The port a scheme already implies, which a browser drops from an address.
DEFAULT_PORT = re.compile(r"\A(https://[^/?#]*?):(?:0*443)?(?=[/?#]|\Z)|\A(http://[^/?#]*?):(?:0*80)?(?=[/?#]|\Z)", re.IGNORECASE)
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:|//")
ATX = re.compile(r" {0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*$")
# What starts something other than a paragraph, so that an underline below it makes no heading.
# A list marker needs a space after it and a rule three of its kind, so that emphasis starts a paragraph.
NO_PARAGRAPH = re.compile(r" {0,3}(?:[>|<]|[-*+](?:[ \t]|$)|\d+[.)][ \t]|#{1,6}(?:\s|$)|\[[^\]]+\]:|([-*_])(?:[ \t]*\1){2,}[ \t]*$)")


class Link(NamedTuple):
    line: int
    target: str
    image: bool
    label: str = ""  # a definition's own, and empty for any other link


def label_key(label):
    """A label as Markdown matches it: in any case, with any run of spaces as one."""
    return " ".join(label.split()).casefold()


class Page(NamedTuple):
    name: str
    text: str
    published: range = range(0)  # the lines that lead to a release already published, not to the one checked


EVERY_LINE = range(sys.maxsize)


def blank(match):
    """Spaces in place of a match, so that what is left keeps its line."""
    return re.sub(r"[^\n]", " ", match[0])


def closes(line, opened, column):
    """Whether `line` ends the fenced block that `opened`, a FENCE match, began: the same mark, no shorter, in as many
    quotes, and indented at most three spaces past the margin of what holds the block: a list item's text, which starts
    at `column`, or else the page or its quote. Any other line of backticks is part of the block."""
    fence, before = opened[1], opened.string[:opened.start(1)]
    closing = re.fullmatch(rf"([\s>]*){re.escape(fence[0])}{{{len(fence)},}}\s*", line)
    if not closing or closing[1].count(">") != before.count(">"):
        return False
    opener = re.sub(r"^(?:\s*>)+ ?", "", before).expandtabs(4)
    if opener.strip():  # a list marker on the opener's own line
        margin = len(opener)
    else:
        margin = column if len(opener) >= column else 0
        if len(opener) > margin + 3:  # deeper than a fence goes, in a list whose margin is not known
            margin = len(opener)
    return len(re.sub(r"^(?:\s*>)+ ?", "", closing[1]).expandtabs(4)) <= margin + 3


def open_comment(line, inside):
    """Whether a comment is still open where `line` ends. One quoted in a code span opens none."""
    if inside:
        if "-->" not in line:
            return True
        line = line.partition("-->")[2]
    return any(match[0] == "<!--" for match in SPAN_OR_COMMENT.finditer(line))


def without_blocks(text):
    """The text with its code blocks blanked out. An indented line is code only after a blank line or a heading, and
    never in a list, where it can be the item's own text: a link there is better checked than missed. A comment's lines
    are kept as they are, so that a fence marked in one opens no block."""
    kept, fence, may_start, listed, commented = [], None, True, False, False
    column = 0  # where the text of the last list item starts
    lines = text.splitlines(keepends=True)
    last_closed = max((number for number, line in enumerate(lines) if "-->" in line), default=0)
    for number, line in enumerate(lines):
        code = True
        if commented:
            code, commented = False, open_comment(line, True)
        elif fence:
            if closes(line, fence, column if listed else 0):
                fence = None
        elif opened := FENCE.match(line):
            fence = opened
            if len(line) - len(line.lstrip()) < column:  # it ends the list item
                column = 0
        elif not line.strip():
            may_start = True
        elif listed or not may_start or not re.match(r" {4}|\t", line):
            code, heading = False, line.startswith("#")
            item = LIST_ITEM.match(line)
            listed = bool(item) or (listed and (line[0] in " \t" or not (may_start or heading)))
            column = len(item[0].expandtabs(4)) if item else column if listed else 0
            may_start = heading
            commented = number < last_closed and open_comment(line, False)  # a "<!--" nothing closes is text
        kept.append(re.sub(r"[^\n]", " ", line) if code else line)
    return "".join(kept)


def prose(text):
    """The text outside code and comments, where a link is a link rather than an example of one."""
    return COMMENT.sub(blank, CODE_SPAN.sub(blank, without_blocks(text)))


def links(text):
    """Every address a page points at: inline links and images, definitions, HTML attributes and bare addresses."""
    return addresses(prose(text))


def addresses(text):
    """The links of a text whose code and comments are already blanked out."""
    found = []

    def take(match):
        to = match["to"][1:-1] if match["to"].startswith("<") else match["to"]
        groups = match.groupdict()
        found.append(Link(text.count("\n", 0, match.start("to")) + 1, html.unescape(vsix.ESCAPED.sub(r"\1", to)),
                          bool(groups.get("image")), label_key(groups.get("label") or "")))
        return blank(match)

    for pattern in (INLINE, DEFINITION, HTML, BARE):
        text = pattern.sub(take, text)
    return found


def paragraph(text):
    """The lines of the text's last paragraph, without their quote and list markers. A blank line starts another, and so
    does a quote deeper than the paragraph is in; a line with fewer markers carries it on."""
    lines, depth = [], 0
    for line in text.split("\n"):
        markers = MARKERS.match(line)[0]
        rest = line[len(markers):]
        if markers.count(">") > depth or not rest.strip():
            lines, depth = [], markers.count(">")
        lines.append(rest)
    return lines


def closes_label(match):
    """Whether the "]" a match starts with ends a link's label, so that what follows is the link's own. It does when a
    "[" of its paragraph is still open, outside any tag, and the paragraph lasts to the link's ")"."""
    label_end = match.start() + 1
    link = match.string[:match.string.index(")", match.end()) + 1]
    before = paragraph(match.string[:label_end])
    if len(paragraph(link)) != len(before) + link.count("\n", label_end):
        return False
    opened = 0
    for escapes, bracket in re.findall(r"(\\*)([\[\]])", TAG.sub(blank, "\n".join(before)[:-1])):
        if len(escapes) % 2 == 0:
            opened = opened + 1 if bracket == "[" else max(opened - 1, 0)
    return opened > 0


def followed(text):
    """The addresses a reader can click through to: each link that is no picture, and each definition such a link uses,
    the first one of its label. In HTML only an <a> tag's href leads anywhere, no attribute is Markdown, and no title
    is HTML or Markdown."""
    found, defined = set(), {}

    def take(tag):
        if title := tag["title"] or tag["own"]:
            # With no label to close, this is not a title but text, whose tags are real ones.
            kept = re.sub(r"[^\n]", " ", title) if tag["own"] or closes_label(tag) else TAG_OR_TITLE.sub(take, title)
            return tag[0].removesuffix(title) + kept
        if tag["tag"].lower() == "a":
            found.update(html.unescape(value.strip("\"'")) for name, value in ATTRIBUTE.findall(tag["attributes"])
                         if name.lower() == "href" and value)
        return blank(tag)

    markdown = TAG_OR_TITLE.sub(take, prose(text))
    for link in addresses(markdown):
        if link.label:
            defined.setdefault(link.label, link.target)
        elif not link.image:
            found.add(link.target)
    for match in REFERENCE.finditer(DEFINITION.sub(blank, markdown)):
        label = label_key(match["label"] or match["text"])
        if not match["image"] and label in defined:
            found.add(defined[label])
    return found


def headings(text):
    """The text of each heading in order, whether it opens with "#" or is a paragraph underlined with "=" or "-"."""
    paragraph, other = [], False  # other: inside a list, a quote or such, which only a blank line or a heading ends
    for line in text.splitlines():
        if atx := ATX.match(line):
            yield atx[1]
            paragraph, other = [], False
        elif paragraph and UNDERLINE.match(line):
            yield " ".join(paragraph)
            paragraph = []
        elif not line.strip():
            paragraph, other = [], False
        elif other or NO_PARAGRAPH.match(line):
            paragraph, other = [], True
        else:
            paragraph.append(line.strip())


def anchors(text):
    """The anchors GitHub gives a page: each heading in lower case, punctuation dropped, spaces as dashes, a repeated
    one numbered; and each id or name in its HTML."""
    text = COMMENT.sub(blank, without_blocks(text))
    found, seen = set(re.findall(r"""<[a-z]\w*\b[^>]*?\s(?:id|name)=["']([^"']+)""", text)), Counter()
    for heading in headings(text):
        words = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
        slug = re.sub(r"[^\w\- ]", "", words.lower()).replace(" ", "-")
        found.add(f"{slug}-{seen[slug]}" if seen[slug] else slug)
        seen[slug] += 1
    return found


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, encoding="utf-8").stdout


class Tree:
    """The checkout, as git lists it: names in their own case, and nothing it ignores. With `candidate`, a package's
    own package.json, each link to this repository must name a release as well."""

    def __init__(self, root, candidate=None):
        self.root, self.candidate = root, candidate is not None
        listed = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
        self.files = {name for name in listed if name and (root / name).is_file()}
        self.folders = {folder.as_posix() for name in self.files for folder in Path(name).parents}
        self.package = candidate or json.loads(self.read("vscode/package.json"))
        self.tag = f"v{self.package['version']}"
        self.repository = vsix.links(self.package)["github"]
        self.releases = {f"v{version}" for version in re.findall(r"^## (\d+\.\d+\.\d+)", self.read(CHANGELOG), re.MULTILINE)}
        slug = re.escape(urlsplit(self.repository).path)
        self.versioned = re.compile(
            rf"https?://(?:(?:www\.)?github\.com{slug}/(?P<kind>blob|tree|raw|blame|releases/tag|releases/download)"
            rf"|raw\.githubusercontent\.com{slug})/(?P<ref>[^/?#]+)/?(?P<path>[^?#]*)[^#]*#?(?P<anchor>.*)", re.IGNORECASE)

    def read(self, name):
        return (self.root / name).read_text(encoding="utf-8")

    def pages(self):
        """The pages to check. The README and the index's notice are for a reader of the release already published."""
        for name in sorted(self.files):
            if name not in PAGES and not (name.startswith("docs/") and name.endswith(".md")):
                continue
            text, published = self.read(name), range(0)
            if name in ("README.md", CHANGELOG):
                published = EVERY_LINE
            elif name == INDEX and (notice := NOTICE.search(text)):
                published = range(*(text.count("\n", 0, end) + 1 for end in notice.span()))
            yield Page(name, text, published)

    def check(self, page):
        for link in links(page.text):
            if wrong := self.address(page, link) if SCHEME.match(link.target) else self.relative(page, link.target):
                yield f"{page.name}:{link.line}: {link.target}: {wrong}"

    def relative(self, page, target):
        path, _, anchor = target.partition("#")
        path, anchor = unquote(path.partition("?")[0]), unquote(anchor)
        if not path:
            return "" if anchor in anchors(page.text) else "the page has no heading with this anchor; correct one of them"
        if page.name.startswith("extension/"):
            return "the Marketplace shows this page away from the repository; write the full address"
        where = posixpath.normpath(posixpath.join(posixpath.dirname(page.name), path))
        if page.name.startswith("docs/") and (path.startswith("/") or where.split("/")[0] != "docs"):
            there = where.lstrip("/")
            return f"it leaves docs/, which is read on its own too; write {self.repository}/blob/{self.tag}/{there}"
        return self.missing(where, anchor)

    def address(self, page, link):
        """What is wrong with an address on the web. Only one that names a version of this repository can be read here."""
        target = f"https:{link.target}" if link.target.startswith("//") else link.target  # read as a browser reads it
        target = DEFAULT_PORT.sub(r"\1\2", target)
        if not (match := self.versioned.fullmatch(target)):
            return "" if urlsplit(target).netloc or not re.match("https?://", target) else "it names no host; correct it"
        kind, ref = (match["kind"] or "raw").lower(), unquote(match["ref"])
        published = link.line in page.published
        if self.candidate and (wrong := self.version(ref, published)):
            return wrong
        if ref != self.tag or (published and not self.candidate) or kind.startswith("releases/"):
            return ""
        if self.candidate and link.image and kind != "raw":
            return f"the Marketplace shows no picture from {kind}/; write /raw/ in its place"
        path = unquote(match["path"]).strip("/")
        if (path or ".") in self.folders and kind != "tree":
            return f"a folder is under tree/, not {kind}/; correct the address"
        return self.missing(path, unquote(match["anchor"]), folder=kind == "tree")

    def version(self, ref, published):
        if published:
            return "" if ref in self.releases else "the changelog has no such release; link the tag of a published one"
        return "" if ref == self.tag else f"it names {ref}, not the version released; write {self.tag}"

    def missing(self, path, anchor, folder=True):
        if folder and (path or ".") in self.folders:
            return ""
        if path not in self.files:
            return "the repository holds no such file, in this case; add it or correct the link"
        if anchor and path.endswith(".md") and anchor not in anchors(self.read(path)):
            return f"{path} has no heading with this anchor; correct one of them"
        return ""

    def index(self):
        """The index's own duties: a notice for a reader on main, and a link to each page a new user starts from."""
        if INDEX not in self.files:
            yield f"{INDEX}: the guides have no index; add it, linking {', '.join(ENTRIES)}"
            return
        text = self.read(INDEX)
        notices = NOTICE.findall(text)
        if (len(notices), text.count("development-notice:")) != (1, 2) or "`main`" not in notices[0] or not re.search(
                r"/tree/v\d+\.\d+\.\d+/docs\b", notices[0]):
            yield (f"{INDEX}: development-notice: a reader on `main` needs one notice, between its start and end comments, "
                   "that names `main` and links docs/ at a published release's tag; write it")
        linked = {posixpath.normpath(target) for target in followed(NOTICE.sub(blank, text))}
        linked |= {target.partition("#")[0] for target in linked}
        for entry in ENTRIES:
            if entry not in linked:
                yield f"{INDEX}: {entry}: a new user starts there; link it outside the notice"


def documents(tree):
    yield from tree.index()
    for page in tree.pages():
        yield from tree.check(page)


def expected(tree):
    """What each file of the package but package.json holds when it is built from this checkout."""
    root, version = tree.root, tree.package["version"]
    files = {f"extension/{vsix.PACKAGED_AS.get(name, name)}": (root / "vscode" / name).read_bytes() for name in vsix.SHIPPED}
    files |= {f"extension/runtime/{name}": (root / name).read_bytes() for name in tree.files
              if re.fullmatch(r"deck/([^/]+\.py|(findings|proposals)\.schema\.json)", name)}
    return files | {
        "[Content_Types].xml": vsix.TYPES.encode(), "extension.vsixmanifest": vsix.manifest(tree.package).encode(),
        "extension/README.md": vsix.readme(tree.read(LISTING), tree.package).encode(),
        "extension/runtime/deck/VERSION": f"{version}\n".encode()}


def identity(tree, file, packed, tag):
    """Whether the package is this commit's, and its version is the one its name, its tag and the sources say."""
    name, version = tree.package["name"], tree.package["version"]
    if dirty := git(tree.root, "status", "--porcelain", "--untracked-files=all").splitlines():
        yield f"{dirty[0][3:]}: the checkout is not a commit, which a tag could name; commit or remove what changed"
    if file.name != f"{name}-{version}.vsix":
        yield f"{file.name}: extension/package.json says {version}; name the package {name}-{version}.vsix"
    if tag is not None and not re.fullmatch(rf"v{re.escape(version)}(-dry-run\.\d+)?", tag):
        yield f"{tag}: extension/package.json says {version}; release it as {tree.tag}"
    lock = json.loads(tree.read("vscode/package-lock.json"))
    if {lock.get("version"), lock.get("packages", {}).get("", {}).get("version")} != {version}:
        yield f"vscode/package-lock.json: version: the package is {version}; run npm install in vscode/ and commit it"
    source = json.loads(tree.read("vscode/package.json"))
    for key in sorted(source.keys() | tree.package.keys()):
        if source.get(key) != tree.package.get(key):
            yield f"extension/package.json: {key}: vscode/package.json differs; build the package from this commit"
    wanted = expected(tree)
    for name in sorted((wanted.keys() | packed.keys()) - {"extension/package.json"}):
        if wanted.get(name) != packed.get(name):
            yield f"{name}: it is not what this commit holds; build the package from this commit"


def sections(text):
    """Each "##" entry of a changelog: its heading, and the whole of it as written. A "##" line in a code block or in a
    comment starts none."""
    found = list(re.finditer(r"^ {0,3}##[ \t]+(.*?)[ \t]*$", COMMENT.sub(blank, without_blocks(text)), re.MULTILINE))
    for heading, after in zip(found, [*found[1:], None], strict=False):
        yield heading[1], text[heading.start():after.start() if after else len(text)].rstrip()


def print_notes(file):
    """Prints the entry that the changelog in the package `file` has for the version its name gives; 1 if none."""
    version = file.stem.rpartition("-")[2]
    with zipfile.ZipFile(file) as archive:
        changelog = archive.read("extension/CHANGELOG.md").decode() if "extension/CHANGELOG.md" in archive.namelist() else ""
    for heading, entry in sections(changelog):
        if heading.split()[:1] == [version]:
            print(entry)
            return 0
    print(f"{file.name}: extension/CHANGELOG.md has no entry for {version}", file=sys.stderr)
    return 1


def notes(tree, text):
    """Whether the packaged changelog opens with the version's own entry, that says something, and keeps nothing under
    Unreleased, wherever that is."""
    due = tree.package["version"] + (" (preview)" if tree.package.get("preview") else "")
    # Code and comments say nothing, so an entry that holds only those is empty.
    entries = [(heading, COMMENT.sub(blank, without_blocks(entry)).partition("\n")[2].strip())
               for heading, entry in sections(text)]
    newest, said = entries[0] if entries else ("no entry", "")
    if newest != due:
        yield f"extension/CHANGELOG.md: {newest}: the newest entry must be ## {due}; finish it"
    elif not said:
        yield f"extension/CHANGELOG.md: ## {due}: the entry is empty; say what a user notices"
    for heading, body in entries:
        if "unreleased" in heading.lower() and body:
            yield f"extension/CHANGELOG.md: ## {heading}: it still has notes; move them into ## {due}"


def release(root, file, tag):
    """Everything wrong with releasing the package `file` from the commit checked out in `root`."""
    with zipfile.ZipFile(file) as archive:
        packed = {name: archive.read(name) for name in archive.namelist()}
    tree = Tree(root, json.loads(packed["extension/package.json"]))
    yield from identity(tree, file, packed, tag)
    yield from documents(tree)
    changelog = packed["extension/CHANGELOG.md"].decode()
    yield from notes(tree, changelog)
    yield from tree.check(Page("extension/README.md", packed["extension/README.md"].decode()))
    yield from tree.check(Page("extension/CHANGELOG.md", changelog, EVERY_LINE))


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description="Check the documents' links, and a built package against its commit.")
    parser.add_argument("--vsix", type=Path, metavar="FILE", help="the built package to release from this commit")
    parser.add_argument("--tag", help="the tag it is to be released under")
    parser.add_argument("--notes", type=Path, metavar="FILE", help="print a built package's changelog entry for its version")
    args = parser.parse_args(argv)
    if args.tag is not None and not args.vsix:
        parser.error("--tag needs --vsix")
    if args.notes:
        return print_notes(args.notes)
    try:
        problems = list(release(root, args.vsix, args.tag) if args.vsix else documents(Tree(root)))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        problems = [f"{args.vsix or root}: could not be checked: {error!r}"]
    if problems:
        print(*problems, f"check_docs: {len(problems)} to fix", sep="\n", file=sys.stderr)
        return 1
    if args.vsix:
        digest = hashlib.sha256(args.vsix.read_bytes()).hexdigest()
        print(f"check_docs: {args.vsix.name} (sha256 {digest}) and its documents are ready to release from commit "
              f"{git(root, 'rev-parse', 'HEAD').strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
