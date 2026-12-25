"""Check the documents' links, and before a release the package they go out with:
    python3 scripts/check_docs.py                          the documents as they are; the gate runs this
    python3 scripts/check_docs.py --vsix FILE [--tag TAG]  also FILE, a built .vsix, against the commit checked out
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
LIST_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d+[.)])[ \t]")
CODE_SPAN = re.compile(r"(?<![`\\])(`+)(?!`)(?:(?!\n[ \t]*\n).)*?(?<!`)\1(?!`)", re.DOTALL)
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
TITLE = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:\\.|[^()\\])*\))"""
# From the end of the label, so that a picture inside a link hides neither address. One line ending may come first.
INLINE = re.compile(rf"(?:(?P<image>!)\[[^\[\]]*)?(?<!\\)\]\([ \t]*(?:\n[ \t]*)?(?P<to>{vsix.DESTINATION})(?:\s+{TITLE})?\s*\)")
DEFINITION = re.compile(r"^ {0,3}\[(?!\^)[^\]]+\]:[ \t]*(?P<to><[^>\n]*>|\S+)", re.MULTILINE)
HTML = re.compile(r"""<(?:(?P<image>img)|[a-z]\w*)\b[^>]*?\s(?:href|src)\s*=\s*(?P<q>["'])?(?P<to>(?(q)[^"'\n]*|[^\s"'>]+))""",
                  re.IGNORECASE)
BARE = re.compile(r"(?P<to>https?://[^\s<>()\[\]\"'`|]*[^\s<>()\[\]\"'`|.,;:!?*_])", re.IGNORECASE)
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:|//")


class Link(NamedTuple):
    line: int
    target: str
    image: bool


class Page(NamedTuple):
    name: str
    text: str
    published: range = range(0)  # the lines that lead to a release already published, not to the one checked


EVERY_LINE = range(sys.maxsize)


def blank(match):
    """Spaces in place of a match, so that what is left keeps its line."""
    return re.sub(r"[^\n]", " ", match[0])


def without_blocks(text):
    """The text with its code blocks blanked out. An indented line is code only after a blank line or a heading, and
    never in a list, where it can be the item's own text: a link there is better checked than missed."""
    kept, fence, may_start, listed = [], "", True, False
    for line in text.splitlines(keepends=True):
        code = True
        if fence:
            if re.fullmatch(rf"[\s>]*{re.escape(fence[0])}{{{len(fence)},}}\s*", line):
                fence = ""
        elif opened := FENCE.match(line):
            fence = opened[1]
        elif not line.strip():
            may_start = True
        elif listed or not may_start or not re.match(r" {4}|\t", line):
            code, heading = False, line.startswith("#")
            listed = bool(LIST_ITEM.match(line)) or (listed and (line[0] in " \t" or not (may_start or heading)))
            may_start = heading
        kept.append(re.sub(r"[^\n]", " ", line) if code else line)
    return "".join(kept)


def prose(text):
    """The text outside code and comments, where a link is a link rather than an example of one."""
    return COMMENT.sub(blank, CODE_SPAN.sub(blank, without_blocks(text)))


def links(text):
    """Every address a page points at: inline links and images, definitions, HTML attributes and bare addresses."""
    text, found = prose(text), []

    def take(match):
        to = match["to"][1:-1] if match["to"].startswith("<") else match["to"]
        found.append(Link(text.count("\n", 0, match.start("to")) + 1, html.unescape(vsix.ESCAPED.sub(r"\1", to)),
                          bool(match.groupdict().get("image"))))
        return blank(match)

    for pattern in (INLINE, DEFINITION, HTML, BARE):
        text = pattern.sub(take, text)
    return found


def anchors(text):
    """The anchors GitHub gives a page: each heading in lower case, punctuation dropped, spaces as dashes, a repeated
    one numbered; and each id or name in its HTML."""
    text = COMMENT.sub(blank, without_blocks(text))
    found, seen = set(re.findall(r"""<[a-z]\w*\b[^>]*?\s(?:id|name)=["']([^"']+)""", text)), Counter()
    for heading in re.findall(r"^ {0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", text, re.MULTILINE):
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
        if not (match := self.versioned.fullmatch(link.target)):
            return "" if urlsplit(link.target).netloc or not re.match("(https?:)?//", link.target) else "it names no host; correct it"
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
        linked = {posixpath.normpath(link.target) for link in links(NOTICE.sub(blank, text))}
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
              if re.fullmatch(r"deck/([^/]+\.py|findings\.schema\.json)", name)}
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
    if json.loads(tree.read("vscode/package-lock.json"))["version"] != version:
        yield f"vscode/package-lock.json: version: the package is {version}; run npm install in vscode/ and commit it"
    source = json.loads(tree.read("vscode/package.json"))
    for key in sorted(source.keys() | tree.package.keys()):
        if source.get(key) != tree.package.get(key):
            yield f"extension/package.json: {key}: vscode/package.json differs; build the package from this commit"
    wanted = expected(tree)
    for name in sorted((wanted.keys() | packed.keys()) - {"extension/package.json"}):
        if wanted.get(name) != packed.get(name):
            yield f"{name}: it is not what this commit holds; build the package from this commit"


def notes(tree, text):
    """Whether the packaged changelog opens with the version's own entry, and that says something."""
    due = tree.package["version"] + (" (preview)" if tree.package.get("preview") else "")
    entries = re.split(r"^## +(.*?)[ \t]*$", COMMENT.sub(blank, without_blocks(text)), flags=re.MULTILINE)[1:]
    if not entries or entries[0] != due:
        yield f"extension/CHANGELOG.md: {entries[0] if entries else 'no entry'}: the newest entry must be ## {due}; finish it"
    elif not entries[1].strip():
        yield f"extension/CHANGELOG.md: ## {due}: the entry is empty; say what a user notices"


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
    args = parser.parse_args(argv)
    if args.tag is not None and not args.vsix:
        parser.error("--tag needs --vsix")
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
