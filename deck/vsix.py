"""Package the deck's VS Code extension (the vscode/ folder) as a .vsix and install it with `code`.

A .vsix is a zip of the extension under extension/, a manifest and a content-types list. Building it
here keeps the deck free of npm and vsce. The deck itself ships inside it, under extension/runtime/deck/,
so the extension can start the deck with no checkout: VS Code copies it to <deck home>/runtime/<version>
and runs it from there."""
import json
import sys
import zipfile
from html import escape
from pathlib import Path

from . import redact, tools

SOURCE = Path(__file__).resolve().parents[1] / "vscode"
RUNTIME = Path(__file__).resolve().parent  # deck/: its modules and the Codex findings schema ship
SHIPPED = ("package.json", "README.md", "extension.js", "model.js", "daemon.js", "form.js", "panel.js", "changes.js", "runtime.js",
           "live.js", "signin.js", "sidebar.js", "board.js", "settings.js", "webview.js", "media/deck.svg", "media/icon.png", "media/form.js", "media/form.css",
           "media/panel.js", "media/panel.css", "media/ui.js", "media/ui.css", "media/sidebar.js", "media/sidebar.css", "media/board.js",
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


def manifest(package):
    return f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="{escape(package['name'])}" Version="{escape(package['version'])}" Publisher="{escape(package['publisher'])}"/>
    <DisplayName>{escape(package['displayName'])}</DisplayName>
    <Description xml:space="preserve">{escape(package['description'])}</Description>
    <Icon>extension/{escape(package['icon'])}</Icon>
    <Categories>Other</Categories>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{escape(package['engines']['vscode'])}"/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="workspace"/>
    </Properties>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Icons.Default" Path="extension/{escape(package['icon'])}" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true"/>
  </Assets>
</PackageManifest>
"""


def runtime_files():
    """The deck files the extension ships, as paths under deck/: every module and the Codex findings schema."""
    return [*sorted(RUNTIME.glob("*.py")), RUNTIME / "findings.schema.json"]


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
        files[f"extension/{name}"] = (json.dumps(package, indent=2) + "\n").encode() if name == "package.json" \
            else (SOURCE / name).read_bytes()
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
    storage = storage or Path.home() / "Library/Application Support/Code/User/globalStorage/storage.json"
    try:
        listed = json.loads(Path(storage).read_text(encoding="utf-8")).get("userDataProfiles") or []
    except (OSError, ValueError):
        return []
    return [p["name"] for p in listed if p.get("name") and not str(p.get("location", "")).startswith("builtin")]


def install(target_dir, storage=None, checkout=False):
    """Build the extension and install it into the Default profile and each of your own profiles;
    reload VS Code windows to load it. Returns the package and the profiles it went into."""
    target = build(target_dir, checkout)
    names = profiles(storage)
    tools.run(["code", "--install-extension", str(target), "--force"], timeout=120)
    for name in names:
        tools.run(["code", "--install-extension", str(target), "--force", "--profile", name], timeout=120)
    return target, ["Default", *names]
