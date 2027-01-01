"""Package the deck's VS Code extension (the vscode/ folder) as a .vsix and install it with `code`.

A .vsix is a zip of the extension under extension/, a manifest and a content-types list. Building it
here keeps the deck free of npm and vsce. The deck itself ships inside it, under extension/runtime/deck/,
so the extension can start the deck with no checkout: VS Code copies it to <deck home>/runtime/<version>
and runs it from there."""
import json
import re
import sys
import zipfile
from html import escape
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from . import redact, system, tools

SOURCE = Path(__file__).resolve().parents[1] / "vscode"
RUNTIME = Path(__file__).resolve().parent  # deck/: its modules and schemas ship
SHIPPED = ("package.json", "README.md", "CHANGELOG.md", "LICENSE", "extension.js", "model.js", "daemon.js", "form.js", "panel.js", "changes.js", "runtime.js",
           "live.js", "signin.js", "github.js", "sidebar.js", "board.js", "settings.js", "webview.js", "media/deck.svg", "media/deck-light.svg", "media/deck-dark.svg",
           "media/icon.png", "media/form.js", "media/form.css", "media/panel.js", "media/panel.css", "media/ui.js", "media/ui.css", "media/sidebar.js", "media/sidebar.css", "media/board.js",
           "media/board.css", "media/settings.js", "media/settings.css", "media/codicon.css", "media/codicon.ttf", "media/codicon-LICENSE.txt")
TYPES = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension=".json" ContentType="application/json"/><Default Extension=".js" ContentType="application/javascript"/>
<Default Extension=".svg" ContentType="image/svg+xml"/><Default Extension=".png" ContentType="image/png"/>
<Default Extension=".css" ContentType="text/css"/><Default Extension=".md" ContentType="text/markdown"/>
<Default Extension=".vsixmanifest" ContentType="text/xml"/><Default Extension=".py" ContentType="text/x-python"/>
<Default Extension=".txt" ContentType="text/plain"/><Default Extension=".ttf" ContentType="font/ttf"/>
<Override PartName="/extension/runtime/deck/VERSION" ContentType="text/plain"/>
</Types>
"""
# vsce gives a licence file with no extension a .txt one in the package, and the Marketplace expects that.
PACKAGED_AS = {"LICENSE": "LICENSE.txt"}
FOLDER = "vscode"  # the extension's folder in its repository, which relative README links start from
PLACEHOLDER = "<!-- SCREENSHOT "
# A link's address as Markdown reads it: in angle brackets, where spaces and parentheses may stand, or bare, where
# parentheses must be escaped or balanced, two deep here. An image whose address goes deeper is refused unread.
DESTINATION = r"<(?:[^<>\n\\]|\\.)*>|(?:[^\s()\\]|\\.|\((?:[^\s()\\]|\\.|\((?:[^\s()\\]|\\.)*\))*\))+"
INLINE = re.compile(rf"""(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(\s*({DESTINATION})((?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?)\s*\)""")
IMAGE_START = re.compile(r"(?<!\\)!\[")
ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")  # a backslash before ASCII punctuation, which Markdown drops
# What Markdown shows as code, not as HTML: fenced blocks, then code spans.
FENCED = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,}).*?(?:^ {0,3}(?P=fence)[`~]*[ \t]*$|\Z)", re.MULTILINE | re.DOTALL)
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)
IMG = re.compile(r"""(<img\b[^>]*?\ssrc\s*=\s*)(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE)
DEFINITION = re.compile(r"^( {0,3}\[[^\]]+\]:[ \t]*<?)([^\s>]+)", re.MULTILINE)
REFERENCE_IMAGE = re.compile(r"!\[[^\]]*\](?!\()")
# The badge hosts whose SVGs vsce lets into a README; the Marketplace team keeps the same list. A host here is
# matched whole, port included, as vsce matches it.
TRUSTED_SVG = frozenset((
    "api.travis-ci.com", "app.fossa.io", "badge.buildkite.com", "badge.fury.io", "badgen.net", "badges.frapsoft.com",
    "badges.gitter.im", "cdn.travis-ci.com", "ci.appveyor.com", "circleci.com", "cla.opensource.microsoft.com",
    "codacy.com", "codeclimate.com", "codecov.io", "coveralls.io", "david-dm.org", "deepscan.io", "dev.azure.com",
    "docs.rs", "flat.badgen.net", "gitlab.com", "godoc.org", "goreportcard.com", "img.shields.io",
    "isitmaintained.com", "marketplace.visualstudio.com", "nodesecurity.io", "opencollective.com", "snyk.io",
    "travis-ci.com", "visualstudio.com", "vsmarketplacebadges.dev"))
WORKFLOW_BADGE = re.compile(r"https://github\.com/[^/]+/[^/]+/(actions/)?workflows/.*badge\.svg")


def links(package):
    """The repository links vsce derives from package.json: its GitHub page, issues for support, the README to learn."""
    source = package["repository"]["url"]
    github = source.removesuffix(".git")
    return {"source": source, "github": github, "support": (package.get("bugs") or {}).get("url") or f"{github}/issues",
            "learn": package.get("homepage") or f"{github}#readme"}


def manifest(package):
    link = {key: escape(value) for key, value in links(package).items()}
    flags = "Public Preview" if package.get("preview") else "Public"
    return f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="{escape(package['name'])}" Version="{escape(package['version'])}" Publisher="{escape(package['publisher'])}"/>
    <DisplayName>{escape(package['displayName'])}</DisplayName>
    <Description xml:space="preserve">{escape(package['description'])}</Description>
    <Tags>{escape(",".join(package.get("keywords", [])))}</Tags>
    <Categories>Other</Categories>
    <GalleryFlags>{flags}</GalleryFlags>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{escape(package['engines']['vscode'])}"/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="{escape(",".join(package['extensionKind']))}"/>
      <Property Id="Microsoft.VisualStudio.Services.Links.Source" Value="{link['source']}"/>
      <Property Id="Microsoft.VisualStudio.Services.Links.Getstarted" Value="{link['source']}"/>
      <Property Id="Microsoft.VisualStudio.Services.Links.GitHub" Value="{link['github']}"/>
      <Property Id="Microsoft.VisualStudio.Services.Links.Support" Value="{link['support']}"/>
      <Property Id="Microsoft.VisualStudio.Services.Links.Learn" Value="{link['learn']}"/>
      <Property Id="Microsoft.VisualStudio.Services.GitHubFlavoredMarkdown" Value="true"/>
      <Property Id="Microsoft.VisualStudio.Services.Content.Pricing" Value="Free"/>
    </Properties>
    <License>extension/LICENSE.txt</License>
    <Icon>extension/{escape(package['icon'])}</Icon>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Icons.Default" Path="extension/{escape(package['icon'])}" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Changelog" Path="extension/CHANGELOG.md" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.License" Path="extension/LICENSE.txt" Addressable="true"/>
  </Assets>
</PackageManifest>
"""


def runtime_files():
    """The deck files the extension ships, as paths under deck/: every module and the schemas they check with."""
    return [*sorted(RUNTIME.glob("*.py")), RUNTIME / "findings.schema.json", RUNTIME / "proposals.schema.json"]


def build(target_dir, checkout=False):
    """Write finkydeck-<version>.vsix into target_dir and return its path. The package can be shared:
    it runs the deck it carries under runtime/, with the first Python 3.11+ it finds. With checkout, the
    packaged package.json instead defaults finkydeck.deckDirectory to this checkout and finkydeck.python
    to the Python running this, so Start runs the checkout, as a developer wants."""
    package = json.loads((SOURCE / "package.json").read_text(encoding="utf-8"))
    if checkout:
        settings = package["contributes"]["configuration"]["properties"]
        settings["finkydeck.deckDirectory"]["default"] = str(SOURCE.parent)
        settings["finkydeck.python"]["default"] = sys.executable
    files = {"[Content_Types].xml": TYPES.encode(), "extension.vsixmanifest": manifest(package).encode()}
    for name in SHIPPED:
        files[f"extension/{PACKAGED_AS.get(name, name)}"] = (SOURCE / name).read_bytes()
    files["extension/package.json"] = (json.dumps(package, indent=2) + "\n").encode()
    files["extension/README.md"] = readme((SOURCE / "README.md").read_text(encoding="utf-8"), package).encode()
    for path in runtime_files():
        files[f"extension/runtime/deck/{path.relative_to(RUNTIME).as_posix()}"] = path.read_bytes()
    # The deck reports this as its version, so VS Code can tell when the running deck is not its own.
    files["extension/runtime/deck/VERSION"] = (package["version"] + "\n").encode()
    scan(files, allowed={"extension/package.json"} if checkout else set())
    target = Path(target_dir) / f"{package['name']}-{package['version']}.vsix"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return target


def readme(text, package):
    """The README as the Marketplace shows it, away from GitHub: relative links point at this version's tag, pages
    under blob/ and images under raw/. vsce's own rewrite would drop the vscode/ folder. Refuses a README that
    still holds a screenshot placeholder, an image by reference, an untrusted SVG or an image not served over https."""
    if PLACEHOLDER in text:
        raise ValueError(f"The .vsix was not built: README.md still holds a screenshot placeholder ({PLACEHOLDER.strip()} ...); "
                         "put the screenshot in or take the placeholder out")
    if REFERENCE_IMAGE.search(text):
        raise ValueError("The .vsix was not built: write each README image inline, as ![alt](url), so its address can be checked")
    tree = f"{links(package)['github']}/%s/v{package['version']}/"
    pages, files = tree % "blob", tree % "raw"
    images, read = [], []

    def image(url):
        target = absolute(url, files)
        images.append(ESCAPED.sub(r"\1", target))
        return target

    def inline(match):
        bang, label, destination, title = match.groups()
        angle = destination.startswith("<")
        url = destination[1:-1] if angle else destination
        read.append(bang)
        target = image(url) if bang else absolute(url, pages)
        return f"{bang}[{INLINE.sub(inline, label)}]({f'<{target}>' if angle else target}{title})"

    def tag(match):
        double, single, bare = match.groups()[1:]
        return f'{match[1]}"{image(double or single or bare or "")}"'

    original = text
    text = INLINE.sub(inline, text)
    if len(IMAGE_START.findall(original)) > read.count("!"):
        raise ValueError("The .vsix was not built: a README image's address could not be read; write it as ![alt](https://...)")
    text = IMG.sub(tag, text)
    text = DEFINITION.sub(lambda match: match[1] + absolute(match[2], pages), text)
    check_images(images, svg_element=re.search(r"<svg\b", outside_code(original), re.IGNORECASE) is not None)
    return text


def outside_code(text):
    """The README without its fenced code blocks and code spans, whose HTML Markdown shows as text."""
    return CODE_SPAN.sub("", FENCED.sub("", text))


def absolute(url, tree):
    """A relative README address made absolute under `tree` (this version's tag): from vscode/, or from the
    repository's top for one that starts with /. An anchor or an address with a scheme stays as it is."""
    if url.startswith("#") or url.startswith("//") or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", url):
        return url
    return urljoin(tree, url[1:]) if url.startswith("/") else urljoin(f"{tree}{FOLDER}/", url)


def check_images(images, svg_element=False):
    """Refuse what the Marketplace would not show, as vsce does: an image not served over https, or an SVG that is
    not a badge from a host it trusts."""
    for url in images:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.netloc:
            raise ValueError(f"The .vsix was not built: the README image {url} is not an absolute https address")
        trusted = parts.netloc.rpartition("@")[2].lower() in TRUSTED_SVG or WORKFLOW_BADGE.match(url)
        if parts.path.lower().endswith(".svg") and not trusted:
            raise ValueError(f"The .vsix was not built: the README image {url} is an SVG from a host vsce does not trust; use a PNG")
    if svg_element:
        raise ValueError("The .vsix was not built: README.md holds an SVG element (<svg>), which the Marketplace refuses; use a PNG")


def scan(files, allowed=(), home=None):
    """Refuse to package a secret or a path of the builder's Mac: every file is read with redact's patterns,
    and for the builder's home folder. `allowed` may hold the home path: --checkout bakes this checkout's
    path into package.json, for the builder's own install."""
    home = str(home or Path.home())
    problems = []
    for name, data in files.items():
        text = data.decode("utf-8", errors="replace")
        kinds = redact.found(text)
        if kinds:
            problems.append(f"{name} holds what looks like a secret ({', '.join(kinds)})")
        if home in text and name not in allowed:
            problems.append(f"{name} holds this Mac's home folder, {home}")
    if problems:
        raise ValueError("The .vsix was not built: " + "; ".join(problems))


def profiles(storage=None):
    """Names of your own VS Code profiles. `code` installs into the Default profile only, and a window
    in another profile does not see that."""
    try:
        listed = json.loads(Path(storage or system.vscode_storage()).read_text(encoding="utf-8")).get("userDataProfiles") or []
    except (OSError, ValueError):
        return []
    return [p["name"] for p in listed if p.get("name") and not str(p.get("location", "")).startswith("builtin")]


def install(target_dir, storage=None, checkout=False):
    """Build the extension and install it into the Default profile and each of your own profiles;
    reload VS Code windows to load it. Returns the package and the profiles it went into. `code` is
    looked for in the folders PATH lists, and on Windows found as its launcher code.cmd."""
    target = build(target_dir, checkout)
    code = system.program("code")
    if not code:
        raise ValueError(f"Wrote {target}, but did not install it: VS Code's `code` is not on PATH. In VS Code, run "
                         "Extensions: Install from VSIX... and pick that file, or put `code` on PATH and run this again.")
    names = profiles(storage)
    tools.run([code, "--install-extension", str(target), "--force"], timeout=120)
    for name in names:
        tools.run([code, "--install-extension", str(target), "--force", "--profile", name], timeout=120)
    return target, ["Default", *names]
