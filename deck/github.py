"""GitHub's REST and GraphQL APIs over urllib: JSON in and out, the token from an AuthProvider, every failure a
tools.Hold with the token redacted, and each reply's rate-limit headers kept. The token goes over HTTPS in a header,
only to the API's own origin, and is dropped when refused with 401, as one can be revoked before it lapses."""
import http.client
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
MARGIN = 60  # a token this close to its expiry is replaced before a call, so none lapses on the way
DETAIL_MOST = 400  # of an error's text, as tools.run keeps of a command's output
NOT_JSON = object()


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
    data: Any  # the JSON body, None when there is none; a GraphQL reply's "data"
    rate: Rate
    headers: dict[str, str]  # by lowercase name


class Refused(tools.Hold):
    """GitHub answered with an error: an HTTP status of 400 or more, a redirect not taken, or GraphQL errors."""

    def __init__(self, text, status, rate):
        super().__init__(text)
        self.status, self.rate = status, rate


def number(text):
    return int(text) if text and text.isdecimal() else None


def rate_of(headers):
    return Rate(*(number(headers.get(f"x-ratelimit-{name}")) for name in ("limit", "remaining", "used", "reset")),
                headers.get("x-ratelimit-resource", ""), number(headers.get("retry-after")))


def origin(url):
    """The scheme, host and port a URL goes to, or None when its port is not a number."""
    parts = urllib.parse.urlsplit(url)
    try:
        return parts.scheme, (parts.hostname or "").lower(), parts.port or {"https": 443, "http": 80}.get(parts.scheme)
    except ValueError:
        return None


def checked_base(base):
    """The API's root URL, if a token may be sent there: HTTPS, with no user, query or fragment."""
    parts = urllib.parse.urlsplit(base)
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc or parts.query or parts.fragment:
        raise ValueError(f"A GitHub token is sent to an HTTPS API root only, not to {redact(base)}")
    return base.rstrip("/")


def scrub(text, token):
    """text with the token in it hidden, whatever its shape, and every other secret redact knows of."""
    return redact(text.replace(token, mark("github")))[:DETAIL_MOST]


def said(payload, raw):
    """What GitHub said went wrong: the messages of a JSON error body, else the body's text."""
    errors = payload.get("errors") if isinstance(payload, dict) else None
    messages = [payload.get("message")] if isinstance(payload, dict) else []
    messages += [error.get("message") for error in errors if isinstance(error, dict)] if isinstance(errors, list) else []
    return "; ".join(str(message) for message in messages if message) or raw.decode(errors="replace").strip()


def parsed(raw):
    try:
        return json.loads(raw) if raw.strip() else None
    except ValueError:
        return NOT_JSON


class SameOrigin(urllib.request.HTTPRedirectHandler):
    """Follows a redirect with the token only on the call's origin, and refuses others unnamed: a URL can hold a token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if origin(newurl) != origin(req.full_url):
            fp.close()
            raise Refused(f"GitHub redirected a call ({code}) off its origin, which the deck does not follow with "
                          f"its token", code, rate_of(headers))
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.add_unredirected_header("Authorization", req.unredirected_hdrs["Authorization"])
        return new


class Client:
    """Calls to GitHub's API with the token `auth` gives; `handlers` go to urllib's opener, as a test's double does."""

    def __init__(self, auth: AuthProvider, base=API, timeout=30, handlers=()):
        self.auth, self.base, self.timeout = auth, checked_base(base), timeout
        self.opener = urllib.request.build_opener(SameOrigin(), *handlers)
        self.lock = threading.Lock()
        self.held: Token | None = None

    def rest(self, method, path, body=None):
        """A REST call: `path` from the API's root, such as /repos/acme/widgets/issues; `body` sent as JSON."""
        return self.call(method.upper(), path, body, False)

    def graphql(self, query, variables=None):
        """A GraphQL call, whose reply's data is GitHub's "data"; any "errors" make it a Refused, as with gh."""
        return self.call("POST", "/graphql", {"query": query, "variables": variables or {}}, True)

    def call(self, method, path, body, graphql):
        if not path.startswith("/"):  # which keeps it on the root's host, as the root has no user, query or fragment
            raise ValueError(f"A GitHub API path starts with /: {redact(path)}")
        return self.send(method, self.base + path, body, self.token(), graphql)

    def token(self):
        with self.lock:
            held = self.held
            if held is None or (held.expires is not None and held.expires - time.time() <= MARGIN):
                held = self.auth.token()
                if not held.value or not held.value.isascii() or not held.value.isprintable() or " " in held.value:
                    raise tools.Hold("The GitHub token provider gave no usable token")
                self.held = held
            return held.value

    def send(self, method, url, body, token, graphql):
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
            if error.code == 401:
                with self.lock:  # the next call asks the provider again, unless another call already has
                    self.held = None if self.held and self.held.value == token else self.held
            raise self.refused(shown, error, token) from None
        except (OSError, http.client.HTTPException) as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            raise tools.Hold(scrub(f"Could not reach GitHub for {shown}: {reason}", token)) from None
        reply = Reply(status, parsed(raw), rate_of(headers), {name.lower(): value for name, value in headers.items()})
        if reply.data is NOT_JSON:
            raise tools.Hold(f"GitHub's answer to {shown} is not JSON")
        return self.data_of(reply, shown, token) if graphql else reply

    def data_of(self, reply, shown, token):
        """A GraphQL reply with its "data" as its data, or a Refused for its errors redacted of the call's token."""
        payload = reply.data if isinstance(reply.data, dict) else {}
        if payload.get("errors") or not isinstance(payload.get("data"), dict):
            raise Refused(scrub(f"GitHub refused {shown}: {said(payload, b'no data')}", token), reply.status, reply.rate)
        return reply._replace(data=payload["data"])

    def refused(self, shown, error, token):
        with error:
            try:
                raw = error.read()
            except (OSError, http.client.HTTPException):
                raw = b""
        return Refused(scrub(f"GitHub refused {shown} ({error.code}): {said(parsed(raw), raw)}", token), error.code,
                       rate_of(error.headers or {}))
