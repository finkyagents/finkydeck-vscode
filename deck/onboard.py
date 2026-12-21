"""Creating the account's own GitHub App from a manifest. A one-shot listener on 127.0.0.1 serves a page that posts the
manifest to GitHub's new-App page, takes GitHub's code back with the state it sent, and converts the code into the
App. The App's private key goes to the login Keychain and its id, client id and name to config.toml; the client secret
and webhook secret GitHub sends with them are kept nowhere, as the deck signs in with the device flow. The listener
exists only while it waits: until one App is created, its page lapses, or a newer creation replaces it."""

import hmac
import html
import http.client
import json
import re
import secrets
import socketserver
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import cast

from . import config, github, system, tools

# What the App may do: open pull requests and work the issues and boards of a project, and read its checks. A board
# reads the organization's Priority field with issue_fields: read; setting an issue's value of it is a write to the
# issue, which issues: write covers, so the App does not ask to change the organization's fields themselves.
PERMISSIONS = {"contents": "write", "issues": "write", "pull_requests": "write", "actions": "read", "checks": "read",
               "statuses": "read", "metadata": "read", "organization_projects": "write", "issue_fields": "read"}
WAIT = 600  # seconds the page waits for GitHub; the code it brings back lapses an hour after the App is made
OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
CODE = re.compile(r"[A-Za-z0-9_-]{1,128}")
NAME_MOST = 34  # GitHub's longest App name
LAPSED = "GitHub no longer takes this page's code: it lapsed, an hour after the App was created, or was taken already"
SET = "A GitHub App is set already (github_app_client_id or github_app_id)"


def app_set(cfg):
    """The App config.toml names, by its client id and its id: either one set alone is an App a creation replaces only
    when told, as its id alone has its bot open pull requests."""
    return cfg.get("github_app_client_id") or "", cfg.get("github_app_id") or ""


class Creation:
    """One App being created: the state GitHub must send back, and how it ended (`app`, or `error`)."""

    def __init__(self, port, org="", name="", previous=("", ""), base=github.API, handlers=()):
        if org and not OWNER.fullmatch(org):
            raise tools.Hold(f"Not a GitHub organization's name: {org[:40]!r}")
        if not isinstance(name, str) or len(name) > NAME_MOST or not name.isprintable():
            raise tools.Hold(f"A GitHub App's name is {NAME_MOST} printable characters at most")
        self.org, self.previous, self.base, self.handlers = org, previous, base, handlers
        self.name = name or f"FinkyDeck {org or secrets.token_hex(3)}"[:NAME_MOST]
        self.url = f"http://127.0.0.1:{port}/"
        self.state, self.nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(16)
        self.expires = time.time() + WAIT
        self.done = threading.Event()
        self.app: dict | None = None
        self.error = ""

    def manifest(self):
        return {"name": self.name, "url": "https://github.com/finkyagents/finkydeck-vscode", "public": False,
                "redirect_url": self.url + "callback", "default_permissions": PERMISSIONS, "default_events": [],
                "request_oauth_on_install": False}

    def settings_page(self, slug):
        return f"https://github.com/{f'organizations/{self.org}/' if self.org else ''}settings/apps/{slug}"

    def answer(self, target):
        """The status and HTML page for a GET of `target`: the form that posts the manifest, or GitHub's callback."""
        path, _, query = target.partition("?")
        if path not in ("/", "/callback"):
            return HTTPStatus.NOT_FOUND, page("Not found", "This page serves only the deck's GitHub App creation.")
        if self.done.is_set() or time.time() > self.expires:
            return HTTPStatus.GONE, page("Done", "This page has done its work. Create a GitHub App again from the deck.")
        if path == "/":
            new = f"https://github.com/{f'organizations/{self.org}/' if self.org else ''}settings/apps/new?state={self.state}"
            return HTTPStatus.OK, page("Create GitHub App", (
                f'<form action="{html.escape(new)}" method="post"><input type="hidden" name="manifest" '
                f'value="{html.escape(json.dumps(self.manifest()))}"><button>Create {html.escape(self.name)} on GitHub</button>'
                f'</form><script nonce="{self.nonce}">document.forms[0].submit()</script>'))
        got = {key: values[0] for key, values in urllib.parse.parse_qs(query).items()}
        if not hmac.compare_digest(got.get("state", "").encode(), self.state.encode()) or not CODE.fullmatch(got.get("code", "")):
            return HTTPStatus.BAD_REQUEST, page("Refused", "This is not the GitHub App the deck asked GitHub to create.")
        try:
            self.app = self.created(got["code"])
        except tools.Hold as problem:
            self.error = str(problem)
            return HTTPStatus.BAD_GATEWAY, page("Not created", html.escape(self.error))
        finally:
            self.done.set()
        slug = self.app["slug"]
        return HTTPStatus.OK, page("Created", (
            f"<p>{html.escape(self.name)} is created. Its private key is in {system.secret_store()}, and the deck's settings "
            f"name it. Next:</p><ol><li><a href='{self.settings_page(slug)}'>Open its settings</a>, tick "
            f"<b>Enable Device Flow</b> and save: the deck signs in with it.</li><li><a href='https://github.com/apps/"
            f"{slug}/installations/new'>Install it</a> on your projects' repositories.</li><li>In VS Code, sign in to "
            f"GitHub from the deck's Setup.</li></ol>"))

    def created(self, code):
        """Convert the code, keep the key and name the App in config.toml. Every sign-in kept is another App's: it is
        dropped under the lock a sign-in is kept under, so one that finishes later finds the new App and is refused,
        and before the App is named, so a sign-in the Keychain keeps never pairs with the new App."""
        got = convert(code, self.base, self.handlers)
        app = {"id": got.get("id"), "slug": got.get("slug"), "client_id": got.get("client_id"),
               "owner": (got.get("owner") or {}).get("login")}
        if not (isinstance(app["id"], int) and isinstance(app["slug"], str) and isinstance(app["client_id"], str)):
            raise tools.Hold("GitHub's answer names no App")
        try:
            config.check(config.setting("deck", "github_app_slug"), app["slug"])
            config.check(config.setting("deck", "github_app_client_id"), app["client_id"])
        except ValueError as problem:
            raise tools.Hold(f"GitHub's answer names an App the deck cannot keep: {problem}") from None
        github.store_app_key(app["id"], got.get("pem"))
        with github.locked():
            try:
                config.rewrite(lambda raw: self.name_app(raw, app))
            except (ValueError, OSError, tools.Hold) as problem:
                raise tools.Hold(f"GitHub App {app['slug']} is created on GitHub, but the deck's settings do not name "
                                 f"it: {problem}. Set it in Settings, or delete it on GitHub.") from None
        return app

    def name_app(self, raw, app):
        """Name the App in config.toml in one write, unless another was set since the user said to replace this one.
        The sign-in kept goes first: one the Keychain does not drop leaves config.toml naming the App it came from."""
        if app_set(raw) != self.previous:
            raise ValueError("another GitHub App was set while this one was created")
        github.keychain(system.keychain_delete)
        raw["github_app_client_id"], raw["github_app_slug"] = app["client_id"], app["slug"]
        raw["github_app_id"] = str(app["id"])  # whose bot opens pull requests, signing with the key just kept


def page(title, body):
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>FinkyDeck: {title}</title></head>"
            f"<body><h1>{title}</h1>{body}</body></html>")


def convert(code, base=github.API, handlers=()):
    """GitHub's answer to the conversion of a manifest's code: the App, with its secrets. It takes no sign-in."""
    request = urllib.request.Request(f"{github.checked_base(base)}/app-manifests/{code}/conversions", data=b"",  # noqa: S310
                                     method="POST", headers=github.HEADERS)
    try:
        with urllib.request.build_opener(github.NoRedirect(), *handlers).open(request, timeout=30) as answer:
            return dict(json.loads(answer.read()))
    except urllib.error.HTTPError as error:
        with error:
            raw = error.read()
        if error.code in (HTTPStatus.NOT_FOUND, HTTPStatus.UNPROCESSABLE_ENTITY):
            raise tools.Hold(LAPSED) from None
        raise tools.Hold(github.scrub(f"GitHub refused to create the App ({error.code}): "
                                      f"{github.said(github.parsed(raw), raw)}", code)) from None
    except (OSError, http.client.HTTPException, ValueError, TypeError) as error:
        raise tools.Hold(github.scrub(f"GitHub's answer to the new App did not arrive whole: {error}", code)) from None


class Page(BaseHTTPRequestHandler):
    """The listener's two pages. It answers only to its own address, so a page elsewhere cannot rebind a name to it."""
    timeout = 30

    def do_GET(self):
        server = cast("Listener", self.server)
        creation = server.creation
        if self.headers.get("Host") != f"127.0.0.1:{server.server_port}":
            status, body = HTTPStatus.BAD_REQUEST, page("Refused", "Use the address the deck opened, 127.0.0.1.")
        else:
            status, body = creation.answer(self.path)
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")  # the callback's address holds the code
        self.send_header("Content-Security-Policy", f"default-src 'none'; script-src 'nonce-{creation.nonce}'; "
                                                    "form-action https://github.com")
        self.end_headers()
        self.wfile.write(data)

    def log_request(self, code="-", size="-"):
        """Nothing: a request line carries the code and state."""

    def log_message(self, format, *args):
        """Nothing, as for a request: an error's line may quote the request."""


class Listener(HTTPServer):
    creation: Creation

    def server_bind(self):
        """Bind without the lookup of the address's host name, as the deck's own server does."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.socket.getsockname()[:2]


def start(org="", name="", previous=("", "")):
    """A Creation and its listener, on a port of 127.0.0.1 the system picks."""
    server = Listener(("127.0.0.1", 0), Page)
    try:
        server.creation = Creation(server.server_port, org, name, previous)
    except tools.Hold:
        server.server_close()
        raise
    return server.creation, server


def serve(creation, server, stopping=lambda: False):
    """Answer the listener's requests until the App is created, its page lapses, or `stopping` says so."""
    server.timeout = 1
    with server:
        while not (creation.done.is_set() or stopping() or time.time() > creation.expires):
            server.handle_request()
    if not creation.done.is_set():
        creation.error = creation.error or "The GitHub App was not created before its page lapsed"
        creation.done.set()
