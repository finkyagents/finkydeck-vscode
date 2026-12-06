"""GitHub's REST and GraphQL APIs over urllib, for the deck's own calls: JSON in and out, the token from an
AuthProvider, every failure a tools.Hold whose text is redacted, and the rate-limit headers kept on each reply.

The token goes to the API's own origin and nowhere else: over HTTPS (plain HTTP only to this machine, as a
test's double is), in the Authorization header and never the URL, and not along a redirect that leaves the
origin. A call that GitHub refuses with 401 asks the provider once more, since a token can be revoked or
replaced before the time it said it lasts."""
import http.client
import ipaddress
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, NamedTuple, Protocol

from . import tools
from .redact import mark, redact

API = "https://api.github.com"
VERSION = "2022-11-28"  # the REST API version the deck is written against
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": VERSION, "User-Agent": "finkydeck"}
TIMEOUT = 30
MARGIN = 60  # a token this close to its expiry is replaced before a call, so none lapses on the way
DETAIL_MOST = 400  # of what GitHub said, as tools.run keeps of a command's output
DEFAULT_PORTS = {"https": 443, "http": 80}


class Token(NamedTuple):
    value: str
    expires: float | None  # when it lapses, in epoch seconds; None when the provider cannot tell


class AuthProvider(Protocol):
    def token(self) -> Token:
        """A token for GitHub's API, or a tools.Hold that says why there is none."""
        ...


class GhToken:
    """The token gh is signed in with, as `gh auth token` prints it. gh does not say when it lapses."""

    def __init__(self, host="github.com", cwd=None):
        self.host, self.cwd = host, cwd

    def token(self):
        try:
            value = tools.run(["gh", "auth", "token", f"--hostname={self.host}"], cwd=self.cwd, timeout=30,
                              shown="gh auth token").strip()
        except OSError as error:  # gh is not installed, or cannot be started
            raise tools.Hold(redact(f"gh did not run: {error}")) from None
        if not value:
            raise tools.Hold(f"`gh auth token` printed no token: sign in with gh auth login --hostname {self.host}")
        return Token(value, None)


class Rate(NamedTuple):
    """A reply's rate-limit headers; a number GitHub did not send is None."""
    limit: int | None
    remaining: int | None
    used: int | None
    reset: int | None  # when the window starts again, in epoch seconds
    resource: str  # core, graphql, search...
    retry_after: int | None  # seconds to wait, which GitHub sends with a secondary rate limit


class Reply(NamedTuple):
    status: int
    data: Any  # the JSON body; None when there is none, as with 204. A GraphQL reply's is its "data".
    rate: Rate
    headers: dict[str, str]  # by lowercase name


class Refused(tools.Hold):
    """GitHub answered with an error: an HTTP status of 400 or more, a redirect not taken, or GraphQL errors."""

    def __init__(self, text, status, rate):
        super().__init__(text)
        self.status, self.rate = status, rate


def rate_of(headers):
    def number(name):
        try:
            return int(headers.get(name, ""))
        except ValueError:
            return None
    return Rate(number("x-ratelimit-limit"), number("x-ratelimit-remaining"), number("x-ratelimit-used"),
                number("x-ratelimit-reset"), headers.get("x-ratelimit-resource", ""), number("retry-after"))


def origin(url):
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port or DEFAULT_PORTS.get(parts.scheme)


def loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def checked_base(base):
    """The API's root URL, if a token may be sent there: HTTPS, or plain HTTP to this machine."""
    parts = urllib.parse.urlsplit(base)
    if parts.username or parts.password or parts.query or parts.fragment or not parts.hostname:
        raise ValueError(f"Not a GitHub API root: {redact(base)}")
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback(parts.hostname)):
        raise ValueError(f"A GitHub token is sent over HTTPS only, not to {redact(base)}")
    return base.rstrip("/")


def scrub(text, token):
    """text with the token in it hidden, whatever its shape, and every other secret redact knows of."""
    if token:
        text = text.replace(token, mark("github"))
    return redact(text)


def said(payload, raw):
    """What GitHub said went wrong: the messages of a JSON error body, else the body's text."""
    if isinstance(payload, dict):
        errors = payload.get("errors") if isinstance(payload.get("errors"), list) else []
        messages = [payload.get("message"), *(error.get("message") if isinstance(error, dict) else error
                                              for error in errors)]
        if any(messages):
            return "; ".join(str(message) for message in messages if message)
    return raw.decode(errors="replace").strip()


def parsed(raw):
    try:
        return json.loads(raw) if raw.strip() else None
    except ValueError:
        return None


class SameOrigin(urllib.request.HTTPRedirectHandler):
    """Follows a redirect, with the token, only to the origin the call went to; any other is refused."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if origin(newurl) != origin(req.full_url):
            fp.close()
            raise Refused(f"GitHub redirected a call to {redact(newurl)}, which the deck does not follow with its "
                          f"token", code, rate_of(headers))
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        auth = req.unredirected_hdrs.get("Authorization")
        if new is not None and auth:
            new.add_unredirected_header("Authorization", auth)
        return new


class Client:
    """Calls to GitHub's API with the token `auth` gives. `handlers` are added to urllib's opener: a test
    passes its double's there."""

    def __init__(self, auth: AuthProvider, base=API, timeout=TIMEOUT, handlers=()):
        self.auth, self.base, self.timeout = auth, checked_base(base), timeout
        # Plain HTTP goes to this machine only, and never by way of a proxy the environment names, which
        # would see the token.
        direct = (urllib.request.ProxyHandler({}),) if self.base.startswith("http:") else ()
        self.opener = urllib.request.build_opener(SameOrigin(), *direct, *handlers)
        self.lock = threading.Lock()
        self.held: Token | None = None

    def rest(self, method, path, body=None):
        """A REST call: `path` from the API's root, such as /repos/acme/widgets/issues; `body` sent as JSON."""
        return self.call(method.upper(), path, body)

    def graphql(self, query, variables=None):
        """A GraphQL call. Its reply's data is the "data" GitHub sent; any "errors" make it a Refused, as gh
        api graphql fails on them."""
        reply = self.call("POST", "/graphql", {"query": query, "variables": variables or {}})
        payload = reply.data if isinstance(reply.data, dict) else {}
        if payload.get("errors") or not isinstance(payload.get("data"), dict):
            raise Refused(self.scrubbed(f"GitHub refused POST /graphql: {said(payload, b'no data')}"), reply.status,
                          reply.rate)
        return reply._replace(data=payload["data"])

    def call(self, method, path, body):
        url = self.url(path)
        token, fresh = self.token()
        try:
            return self.send(method, url, body, token)
        except Refused as error:
            if error.status != 401 or fresh:
                raise
        self.forget(token)
        token, _ = self.token()
        return self.send(method, url, body, token)

    def url(self, path):
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError(f"A GitHub API path starts with one /: {redact(path)}")
        url = self.base + path
        if origin(url) != origin(self.base):
            raise ValueError(f"{redact(path)} leaves {self.base}")
        return url

    def token(self):
        """The token to send, and whether it was asked for just now."""
        with self.lock:
            held = self.held
            if held is not None and (held.expires is None or held.expires - time.time() > MARGIN):
                return held.value, False
            held = self.auth.token()
            if not held.value or not held.value.isascii() or not held.value.isprintable() or " " in held.value:
                raise tools.Hold("The GitHub token provider gave no usable token")
            self.held = held
            return held.value, True

    def forget(self, token):
        with self.lock:
            if self.held is not None and self.held.value == token:
                self.held = None

    def scrubbed(self, text):
        held = self.held
        return scrub(text, held.value if held else "")[:DETAIL_MOST * 2]

    def send(self, method, url, body, token):
        if tools.STOPPING.is_set():
            raise tools.Stopping("The deck is stopping")
        shown = f"{method} {url[len(self.base):].split('?')[0]}"
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method,  # noqa: S310 checked_base allowed the scheme
                                         headers=HEADERS | ({"Content-Type": "application/json"} if data else {}))
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with self.opener.open(request, timeout=self.timeout) as answer:
                status, headers, raw = answer.status, answer.headers, answer.read()
        except urllib.error.HTTPError as error:
            raise self.refused(shown, error, token) from None
        except (OSError, http.client.HTTPException) as error:
            raise tools.Hold(self.unreached(shown, error, token)) from None
        headers = {name.lower(): value for name, value in headers.items()}
        payload = parsed(raw)
        if payload is None and raw.strip():
            raise tools.Hold(f"GitHub's answer to {shown} is not JSON")
        return Reply(status, payload, rate_of(headers), headers)

    def refused(self, shown, error, token):
        headers = {name.lower(): value for name, value in error.headers.items()} if error.headers else {}
        try:
            raw = error.read() or b""
        except (OSError, http.client.HTTPException):
            raw = b""
        finally:
            error.close()
        detail = scrub(said(parsed(raw), raw), token)[:DETAIL_MOST]
        return Refused(scrub(f"GitHub refused {shown} ({error.code}): {detail}", token), error.code, rate_of(headers))

    def unreached(self, shown, error, token):
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        if isinstance(reason, TimeoutError):
            return f"GitHub gave no answer to {shown} in {self.timeout} seconds"
        return scrub(f"Could not reach GitHub for {shown}: {reason}", token)[:DETAIL_MOST]
