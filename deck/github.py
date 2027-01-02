"""GitHub's REST and GraphQL APIs over urllib: JSON in and out, the token from an AuthProvider, every failure a
tools.Hold with the token redacted, and each reply's rate-limit headers kept. The token goes over HTTPS in a header,
only to the API's own origin, and is dropped when refused with 401, as one can be revoked before it lapses.

The user's own token comes from a GitHub App's device flow (DeviceFlow), which needs the App's client id, the
github_app_client_id setting, and no client secret. DeviceToken keeps the token and its refresh token in the login Keychain, never in a
file, and replaces them both near expiry.

The account's own App (github_app_id, which onboarding sets) opens the deck's pull requests, or a project's own bot
App (its bot.app_id and bot.installation_id) opens that project's: InstallationToken mints the App's installation
tokens with JWTs that AppKey signs with the App's private key, read from the login Keychain for each signing. The
account's App's installation on a project's repository is asked of GitHub with such a JWT, and kept.

The deck's other issue, label and pull request calls, its Projects board's reads and writes, and its reads of checks
and their logs, go as the user the device flow signed in (client), so the deck never runs gh. Only the Projects board of
a personal account, which no App's token reaches, has a sign-in of its own: deck.board_signin."""
import contextlib
import datetime
import functools
import hashlib
import http.client
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, NamedTuple, Protocol

from . import config, rs256, system, tools
from .redact import mark, redact

API = "https://api.github.com"
VERSION = "2022-11-28"  # the REST API version the deck is written against
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": VERSION, "User-Agent": "finkydeck"}
MARGIN = 60  # a token this close to its expiry is replaced before a call, so none lapses on the way
DETAIL_MOST = 400  # of an error's text, as tools.run keeps of a command's output
NOT_JSON = object()
LOGIN = "https://github.com"  # where the device flow's calls go
KEYCHAIN = "finkydeck.github"  # the service of the Keychain items holding the tokens, one item for each deck home
FAILED = "signin-failed.txt"  # in the deck's home: why the last sign-in ended without one (keep_failure)
LOCK = "github.lock"  # in the deck's home: held while the tokens are written, replaced or dropped
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
SIGN_IN = f"sign in with: {system.deck_line('signin')}"
APP_KEYCHAIN = "finkydeck.github-app"  # the service of the Keychain items holding bot Apps' private keys, by App id
STORE_KEY = "store it with: python3 -m deck app-key {} < key.pem"
JWT_SECONDS = 540  # how long an App's JWT lasts: GitHub refuses one that lasts over ten minutes
INSTALLATION_MARGIN = 300  # an installation token this close to its expiry is replaced
BOT_PERMISSIONS = {"pull_requests": "write", "contents": "read"}  # what opening a pull request needs of an installation token
REDIRECTS = {301, 302, 303, 307, 308}
DOWNLOAD_MOST = 4 * 2**20  # bytes of a download kept, from its end: a job's log can run to hundreds of megabytes


class Token(NamedTuple):
    value: str
    expires: float | None  # when it lapses, in epoch seconds; None when the provider cannot tell


class AuthProvider(Protocol):
    cached: bool  # whether a Client may keep the token until near its expiry; False asks before every call

    def token(self) -> Token:
        """A token for GitHub's API, or a tools.Hold that says why there is none."""
        ...

    def refused(self, token: str) -> None:
        """GitHub refused `token` with 401 before the provider expected it to lapse."""
        ...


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

    def __init__(self, text, status, rate, said=""):
        super().__init__(text, said=said)
        self.status, self.rate = status, rate


def usable(value):
    """Whether a token can go in a header as it is: printable ASCII with no space."""
    return isinstance(value, str) and bool(value) and value.isascii() and value.isprintable() and " " not in value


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


def hidden(text, *tokens):
    """text with each token in it hidden, whatever its shape, and every other secret redact knows of."""
    for token in tokens:
        text = text.replace(token, mark("github"))
    return redact(text)


def scrub(text, *tokens):
    """hidden, and cut to what an error's message keeps."""
    return hidden(text, *tokens)[:DETAIL_MOST]


def refusal(text, token, status, rate):
    """A Refused whose message is `text`, scrubbed and cut, and whose `said` is all of it."""
    full = hidden(text, token)
    return Refused(full[:DETAIL_MOST], status, rate, full)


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


def tail(answer):
    """The last DOWNLOAD_MOST bytes of a reply's body, read in chunks so that a large one is never held whole."""
    kept = bytearray()
    while chunk := answer.read(2**16):
        kept += chunk
        if len(kept) > 2 * DOWNLOAD_MOST:
            del kept[:-DOWNLOAD_MOST]
    return bytes(kept[-DOWNLOAD_MOST:])


class Client:
    """Calls to GitHub's API with the token `auth` gives; `handlers` go to urllib's opener, as a test's double does."""

    def __init__(self, auth: AuthProvider, base=API, timeout=30, handlers=()):
        self.auth, self.base, self.timeout, self.handlers = auth, checked_base(base), timeout, handlers
        self.opener = urllib.request.build_opener(SameOrigin(), *handlers)
        self.direct = urllib.request.build_opener(NoRedirect(), *handlers)
        self.lock = threading.Lock()
        self.held: Token | None = None
        self.bound = threading.local()  # the token one_sign_in holds this thread to

    @contextlib.contextmanager
    def one_sign_in(self):
        """While it lasts, this thread's calls go with the token the first of them would, or not at all: each is a
        Hold once `auth` gives another, as after a sign-in as someone else. What was confirmed for one account is
        then never done as another. A refresh of the token is a Hold too."""
        self.bound.token = self.token()
        try:
            yield
        finally:
            del self.bound.token

    def acting_as(self, auth: AuthProvider):
        """A client of the same API with the token `auth` gives, such as a bot App's."""
        return Client(auth, self.base, self.timeout, self.handlers)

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

    def download(self, path):
        """The bytes GitHub serves at `path` by redirecting to a short-lived signed URL on another host, as it serves an
        Actions job's log. The token goes to GitHub alone: the signed URL is its own permission."""
        if tools.STOPPING.is_set():
            raise tools.Stopping("The deck is stopping")
        token, shown = self.token(), f"GET {path.split('?')[0]}"
        request = urllib.request.Request(self.base + path, headers=HEADERS)  # noqa: S310 checked_base allowed the scheme
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with self.direct.open(request, timeout=self.timeout) as answer:
                return tail(answer)  # served from GitHub itself
        except urllib.error.HTTPError as error:
            if error.code not in REDIRECTS:
                raise self.refused(shown, error, token) from None
            with error:
                location = error.headers.get("Location") or ""
        except (OSError, http.client.HTTPException) as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            raise tools.Hold(scrub(f"Could not reach GitHub for {shown}: {reason}", token)) from None
        return self.fetched(location, shown)

    def fetched(self, location, shown):
        """What a URL GitHub redirected `shown` to serves, fetched with no token; the URL is never said, as it signs."""
        if not location.startswith("https://"):
            raise tools.Hold(f"GitHub redirected {shown} to a URL not over HTTPS, which the deck does not follow")
        try:
            with self.direct.open(urllib.request.Request(location, headers={"User-Agent": HEADERS["User-Agent"]}),  # noqa: S310 HTTPS alone
                                  timeout=self.timeout) as answer:
                return tail(answer)
        except urllib.error.HTTPError as error:
            error.close()
            raise tools.Hold(f"The file GitHub redirected {shown} to could not be read ({error.code})") from None
        except (OSError, http.client.HTTPException):
            raise tools.Hold(f"Could not reach the file GitHub redirected {shown} to") from None

    def token(self):
        with self.lock:
            held = self.held
            if held is None or not self.auth.cached or (held.expires is not None and held.expires - time.time() <= MARGIN):
                held = self.auth.token()
                if not usable(held.value):
                    raise tools.Hold("The GitHub token provider gave no usable token")
                self.held = held
        if getattr(self.bound, "token", held.value) != held.value:
            raise tools.Hold("The GitHub sign-in changed while the run was being started; press Run again")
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
                with contextlib.suppress(tools.Hold):  # GitHub's refusal says more than a provider's trouble
                    self.auth.refused(token)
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
            raise refusal(f"GitHub refused {shown}: {said(payload, b'no data')}", token, reply.status, reply.rate)
        return reply._replace(data=payload["data"])

    def refused(self, shown, error, token):
        with error:
            try:
                raw = error.read()
            except (OSError, http.client.HTTPException):
                raw = b""
        return refusal(f"GitHub refused {shown} ({error.code}): {said(parsed(raw), raw)}", token, error.code,
                       rate_of(error.headers or {}))


class Device(NamedTuple):
    code: str  # what the tokens are asked for with, so it is never shown or served
    user_code: str  # what the user enters at uri
    uri: str
    expires: float  # when the code lapses, in epoch seconds
    interval: int  # seconds between polls


class Pair(NamedTuple):
    """An access token and the refresh token that replaces it; an App whose tokens do not lapse sends no refresh."""
    access: str
    expires: float | None
    refresh: str | None
    refresh_expires: float | None


class Denied(tools.Hold):
    """GitHub's sign-in answered with an OAuth error, such as authorization_pending or bad_refresh_token."""

    def __init__(self, text, code):
        super().__init__(text)
        self.code = code


class Lapsed(tools.Hold):
    """The sign-in ran out: its refresh token lapsed, or GitHub would not refresh it, so both tokens were dropped."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Takes no redirect: urllib then raises it as an HTTPError, and a code or token in the body goes nowhere else."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def later(got, key, now):
    seconds = got.get(key)
    return now + seconds if isinstance(seconds, int) and not isinstance(seconds, bool) and seconds > 0 else None


class DeviceFlow:
    """GitHub's OAuth device flow for the account's own App: start gives a code the user enters in a browser, poll waits for
    the tokens, refresh replaces them. Each call is a form POST to `base`, answered with JSON. `again` is how to start
    it over, said when the code lapses."""

    def __init__(self, client_id, base=LOGIN, timeout=30, handlers=(), again=SIGN_IN):
        if not client_id:
            raise tools.Hold("Name the GitHub App to sign in with: set github_app_client_id in config.toml")
        self.client_id, self.again = client_id, again
        self.base, self.timeout = checked_base(base), timeout
        self.opener = urllib.request.build_opener(NoRedirect(), *handlers)

    def answer(self, request):
        """The status and body of GitHub's answer, an error status's too."""
        try:
            with self.opener.open(request, timeout=self.timeout) as answer:
                return answer.status, answer.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read()

    def post(self, path, fields, *shown):
        """GitHub's JSON answer to `fields`; an OAuth error in it is a Denied. The code or token sent is redacted, and
        so is `shown`, the code the user enters: before the text is cut, as part of a code would not be found after."""
        secrets = [secret for secret in (fields.get("device_code"), fields.get("refresh_token"), *shown) if secret]
        data = urllib.parse.urlencode({"client_id": self.client_id} | fields).encode()
        request = urllib.request.Request(self.base + path, data=data, method="POST",  # noqa: S310 checked_base: HTTPS
                                         headers={"Accept": "application/json", "User-Agent": HEADERS["User-Agent"]})
        try:
            status, raw = self.answer(request)
        except (OSError, http.client.HTTPException) as error:  # an error's body cut short too
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            raise tools.Hold(scrub(f"Could not reach GitHub to sign in: {reason}", *secrets)) from None
        got = parsed(raw)
        if isinstance(got, dict) and got.get("error"):
            said = f"GitHub's sign-in refused it: {got['error']}: {got.get('error_description') or ''}"
            raise Denied(scrub(said, *secrets), str(got["error"]))
        if status >= 300 or not isinstance(got, dict):
            raise tools.Hold(f"GitHub's sign-in answered {path} with {status} and no JSON object")
        return got

    def start(self, scope=""):
        """`scope` is what an OAuth App's token may do; a GitHub App's goes by its permissions, and takes none."""
        got = self.post("/login/device/code", {"scope": scope} if scope else {})
        code, user_code, uri = got.get("device_code"), got.get("user_code"), got.get("verification_uri")
        if not (usable(code) and usable(user_code) and usable(uri) and uri.startswith("https://")):
            raise tools.Hold("GitHub's sign-in sent no code to enter")
        now = time.time()
        return Device(code, user_code, uri, later(got, "expires_in", now) or now + 900, int(later(got, "interval", 0) or 5))

    def poll(self, device, wait=tools.STOPPING.wait):
        """The tokens once the user enters the code, asked for every interval seconds; `wait` returns true when the
        deck stops. slow_down adds 5 seconds to the interval, as the device flow's standard says."""
        interval = device.interval
        while time.time() < device.expires:
            if wait(interval):
                raise tools.Stopping("The deck is stopping")
            try:
                return self.pair(self.post("/login/oauth/access_token", {"device_code": device.code,
                                                                         "grant_type": DEVICE_GRANT}, device.user_code))
            except Denied as denied:
                if denied.code not in ("authorization_pending", "slow_down"):
                    raise
                interval += 5 if denied.code == "slow_down" else 0
        raise tools.Hold(f"The code lapsed before it was entered; {self.again}")

    def refresh(self, token):
        return self.pair(self.post("/login/oauth/access_token", {"grant_type": "refresh_token", "refresh_token": token}))

    def pair(self, got):
        now, access, refresh = time.time(), got.get("access_token"), got.get("refresh_token")
        if not usable(access) or (refresh is not None and not usable(refresh)):
            raise tools.Hold("GitHub's sign-in sent no usable token")
        return Pair(access, later(got, "expires_in", now), refresh, later(got, "refresh_token_expires_in", now))


def item(service=KEYCHAIN):
    """The Keychain item, as service and account, of this deck's home. Two homes keep two sign-ins, so the lock in
    each home is the only one that guards its refresh token."""
    return service, "github.com-" + hashlib.sha256(str(config.HOME.resolve()).encode()).hexdigest()[:16]


def keychain(call, *args, service=KEYCHAIN):
    try:
        return call(*item(service), *args)
    except OSError as error:
        raise tools.Hold(str(error)) from None


def stored(service=KEYCHAIN, kind: type = Pair, again=SIGN_IN):
    """The tokens the Keychain keeps for `service`, as a `kind`, or None. An item that is not the deck's is refused,
    and left as it is."""
    raw = keychain(system.keychain_read, service=service)
    if raw is None:
        return None
    try:
        pair = kind(**json.loads(raw))
    except (ValueError, TypeError):
        pair = None
    if pair is None or not usable(pair.access) or (pair.refresh is not None and not usable(pair.refresh)):
        raise tools.Hold(f"The {service} item in {system.secret_store()} is not the deck's: {again}")
    return pair


def signed_mark():
    """What tells the App's sign-in kept now from any other, or None when there is none: a digest of its token, so that
    no token is held for it. A refresh changes it too."""
    pair = stored()
    return pair and hashlib.sha256(pair.access.encode()).hexdigest()


def fresh(pair):
    return pair.expires is None or pair.expires - time.time() > MARGIN


def locked():
    config.make_home()
    return system.locked(config.HOME / LOCK)


def sign_in(pair, app=None):
    """Keep the tokens. With `app`, the client id they came from, only while config.toml names that App: a new App,
    set under the same lock, drops the old one's sign-in, and one that finishes after it must not come back."""
    with locked():
        if app is not None and named_app() != app:
            raise tools.Hold(f"The deck's GitHub App changed while you signed in, so sign in again: {SIGN_IN}")
        keychain(system.keychain_write, json.dumps(pair._asdict()))
        keep_failure(FAILED, "")


def named_app():
    """The client id config.toml names now, or None when it cannot be read."""
    try:
        return config.read().get("github_app_client_id", "")
    except (OSError, ValueError):
        return None


def sign_out():
    with locked():
        keychain(system.keychain_delete)
        keep_failure(FAILED, "")


def failure(name):
    """Why the last sign-in ended without one, as keep_failure kept it in the file `name`; "" when nothing is kept."""
    try:
        with os.fdopen(system.open_no_follow(config.HOME / name, os.O_RDONLY), "rb") as file:
            return file.read(4 * DETAIL_MOST).decode(errors="replace")  # a character is four bytes at most
    except OSError:
        return ""


def keep_failure(name, text):
    """Keep why a sign-in ended without one, so that a deck that restarts still says it, or with no text drop what was
    kept. Whoever calls has scrubbed the text of the sign-in's code and tokens. A file that cannot be written or
    removed is logged, and the answer False: neither a sign-in nor its end fails for it."""
    path = config.HOME / name
    try:
        if text:
            config.make_home()
            config.write_private(path, text.encode(errors="replace").decode(), replace=True)
        else:
            path.unlink(missing_ok=True)
    except OSError as error:
        print(f"Why the last GitHub sign-in ended was not kept or dropped: {error}", file=sys.stderr, flush=True)
        return False
    return True


def status():
    """Whether the Keychain keeps a sign-in, and until when; never a token."""
    pair = stored()
    return {"signed_in": pair is not None, "expires": pair and pair.expires, "refresh_expires": pair and pair.refresh_expires}


class DeviceToken:
    """The token the device flow signed in with, from the Keychain. Near its expiry, or once GitHub refuses it, the
    refresh token replaces both, under LOCK: GitHub takes a refresh token once, so of two processes or threads that
    find the token lapsing, one replaces the pair and the other reads the new one. A refresh that fails drops both,
    as GitHub may have spent the refresh token on a call whose answer did not arrive. A Client asks for the token
    before every call, so a sign-out or a new sign-in reaches calls at once. With no `client_id`, a refresh goes to
    the App config.toml names at the time, so a deck that runs on sees the App onboarding set. A subclass names another
    sign-in: its Keychain item, what is kept there, and the words for it."""
    cached = False
    service, kind, again, name = KEYCHAIN, Pair, SIGN_IN, "The GitHub sign-in"
    absent = "FinkyDeck is not signed in to GitHub"

    def __init__(self, client_id, flow=None):
        self.client_id, self.flow = client_id, flow

    def kept(self):
        return stored(self.service, self.kind, self.again)

    def keep(self, pair):
        keychain(system.keychain_write, json.dumps(pair._asdict()), service=self.service)

    def drop(self):
        keychain(system.keychain_delete, service=self.service)

    def flow_of(self, pair):
        return self.flow or DeviceFlow(self.client_id or named_app())  # no App named keeps the pair for when one is

    def token(self):
        pair = self.kept()
        if pair is None or not fresh(pair):
            with locked():
                pair = self.refreshed(self.kept())  # read again, as another process may have replaced it
        return Token(pair.access, pair.expires)

    def refused(self, token):
        """Mark the pair lapsed, so the next token() refreshes it: GitHub refused its access token early, as when the
        App's access changed. A pair another process has replaced since is left as it is."""
        with locked():
            pair = self.kept()
            if pair is not None and pair.access == token:
                self.keep(pair._replace(expires=0))

    def refreshed(self, pair):
        if pair is not None and fresh(pair):
            return pair
        if pair is None:
            raise tools.Hold(f"{self.absent}; {self.again}")
        if not pair.refresh or (pair.refresh_expires is not None and pair.refresh_expires <= time.time()):
            self.drop()
            raise Lapsed(f"{self.name} lapsed; {self.again}")
        flow = self.flow_of(pair)
        try:
            new = pair._replace(**flow.refresh(pair.refresh)._asdict())
        except tools.Hold as failed:
            self.drop()
            raise Lapsed(f"{failed}. {self.name} was dropped; {self.again}") from None
        self.keep(new)
        return new


# Whether the App reaches each project's repository, as the signed-in user's token sees it. A user's token reaches
# only the installations that user can see, and only their repositories, so each answer below is what that user can
# fix; the install requests an organization's owners have yet to approve are not among them.
PAGES_MOST = 10  # of 100 installations, or of 100 repositories, each
OWN = "not_selected"  # the one problem of a repository alone; the others are of its owner's installation


def listed(client, path, key=None):
    """The entries under `key` of every page of a paginated list at `path`, or of each page itself with no key."""
    found = []
    for page in range(1, PAGES_MOST + 1):
        data = client.rest("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}").data
        got = (data if key is None else (data or {}).get(key)) or []
        found += [one for one in got if isinstance(one, dict)]
        if len(got) < 100:
            break
    return found


def installations(client):
    """The App's installations the signed-in user can reach, by their owner's login in lower case."""
    return {one["account"]["login"].lower(): one for one in listed(client, "/user/installations", "installations")
            if isinstance(one.get("id"), int) and isinstance(one.get("account"), dict) and one["account"].get("login")}


def selected(client, one):
    """The repositories, as lower-case full names, that installation `one` gives the signed-in user. A user's token
    reads a public repository the installation leaves out as well, so only this list says what the App reaches."""
    return {repo["full_name"].lower() for repo in listed(client, f"/user/installations/{one['id']}/repositories", "repositories")
            if isinstance(repo.get("full_name"), str)}


def answered(client, path):
    """The JSON object GitHub answers at `path`, or {} when it refuses, but for a refused token."""
    try:
        got = client.rest("GET", path).data
    except Refused as refused:
        if refused.status == 401:
            raise
        return {}
    return got if isinstance(got, dict) else {}


def owned(client):
    """The organizations the signed-in user owns, by login in lower case. One organization's membership needs the
    App's Members permission, which it has nowhere it is not installed yet, but the user's list of memberships
    needs none, so it is the one read that can say an owner may install the App. A list GitHub refuses owns none."""
    try:
        found = listed(client, "/user/memberships/orgs")
    except Refused as refused:
        if refused.status == 401:
            raise
        return set()
    return {one["organization"]["login"].lower() for one in found
            if one.get("state") == "active" and one.get("role") == "admin" and isinstance(one.get("organization"), dict)
            and isinstance(one["organization"].get("login"), str)}


def missing(client, owner, login, owns):
    """Why `owner` shows no installation: not_installed where the user would see one, on their own account or an
    organization they own, else not_visible, as an installation that gives the user no repository is not listed."""
    own = owner.lower() == login().lower()
    account = answered(client, f"/users/{urllib.parse.quote(owner)}").get("type", "")
    if own:
        return account, "not_installed"
    return account, "not_installed" if account == "Organization" and owner.lower() in owns() else "not_visible"


def owner_problems(one):
    """What keeps installation `one` from its owner's boards, each one problem: none when nothing does. Without
    Issue fields the board still reads, but shows no Priority, the organization's issue field."""
    if one["account"].get("type") == "User":
        return ["user_board"]  # its repositories' issues make a board, but no App's token reaches its own Projects
    has = one.get("permissions") or {}
    return ([] if has.get("organization_projects") == "write" else ["no_projects"]) + \
        ([] if has.get("issue_fields") in ("read", "write") else ["no_issue_fields"])


def issue_fields_fix(owner, url):
    """How an installation on `owner` that lacks Issue fields gets it, where `url` is the page it is granted on."""
    return (f"accept the App's requested permissions at {url}, or ask an owner of {owner} to. An App made before the deck "
            "asked for it needs Issue fields: Read-only in the App's settings, under Permissions, first; GitHub then asks "
            "the installation to accept it")


def row(pairs, owner, account, problem, url):
    """One answer, for one repository or, joined, for all of an owner's."""
    return {"project": ", ".join(project for _, project in pairs), "repo": ", ".join(repo for repo, _ in pairs),
            "owner": owner, "account": account, "problem": problem, "url": url}


def owner_rows(client, owner, one, pairs, login, owns):
    """The answers for one owner's repositories: one for each repository the installation leaves out, one for each
    problem of the whole installation, and one for each repository that has neither. With no installation to see, a
    personal account has its user_board beside that: its Projects boards need no installation."""
    if one is None:
        account, problem = missing(client, owner, login, owns)
        return [row(pairs, owner, account, name, "") for name in (problem, *(["user_board"] if account == "User" else []))]
    url = one.get("html_url") if str(one.get("html_url") or "").startswith("https://github.com/") else ""
    account = one["account"].get("type", "")
    reached = selected(client, one) if one.get("repository_selection") == "selected" else None
    rows = [row([pair], owner, account, OWN, url) for pair in pairs if reached is not None and pair[0].lower() not in reached]
    wide = owner_problems(one)
    if wide:
        return [*rows, *(row(pairs, owner, account, problem, url) for problem in wide)]
    return rows + [row([pair], owner, account, "", url) for pair in pairs if reached is None or pair[0].lower() in reached]


def access(client, repos):
    """For the repositories deck projects work, {project, repo, owner, account, problem, url}: problem is "",
    not_installed, not_visible, not_selected, no_projects, no_issue_fields or user_board (the owner is a personal
    account, whose Projects boards take a sign-in of their own), and url the installation's settings page. An
    installation that lacks both Projects and Issue fields has a row for each, and so has a personal account on which
    no installation shows.
    not_selected is one answer per repository; the others are one per owner, naming all its projects and
    repositories joined by ", ". A token GitHub refuses, or a sign-in that has run out, is a Lapsed."""
    by_owner: dict[str, list[tuple[str, str]]] = {}
    for repo, project in sorted(repos.items()):
        by_owner.setdefault(repo.split("/")[0].lower(), []).append((repo, project))
    try:
        found = installations(client)
        login = functools.cache(lambda: str(answered(client, "/user").get("login") or ""))
        owns = functools.cache(lambda: owned(client))
        return [answer for key, pairs in sorted(by_owner.items())
                for answer in owner_rows(client, pairs[0][0].split("/")[0], found.get(key), pairs, login, owns)]
    except Refused as refused:
        if refused.status == 401:
            raise Lapsed(f"GitHub refused the sign-in; {SIGN_IN}") from None
        raise


class AppKey:
    """JWTs that call GitHub's API as the GitHub App itself, signed with its private key from the login Keychain. The
    key is read for each JWT and dropped once it has signed: no attribute, log or file keeps it."""
    cached = False  # each call gets a JWT of its own, so none outlives the call it was signed for

    def __init__(self, app_id):
        self.app_id = app_id

    def token(self):
        pem = keychain_key(self.app_id)
        now = int(time.time())
        try:  # issued a minute back, as GitHub's clock may be behind ours; GitHub takes ten minutes at most
            return Token(rs256.jwt(pem, {"iat": now - 60, "exp": now + JWT_SECONDS, "iss": int(self.app_id)}), now + JWT_SECONDS)
        except ValueError:
            raise tools.Hold(f"The key for GitHub App {self.app_id} in {system.secret_store()} is not an RSA private key of "
                             f"2048 bits or more in PEM; {STORE_KEY.format(self.app_id)}") from None

    def refused(self, token):
        """Nothing to do: the next call signs a new JWT."""


def keychain_key(app_id):
    """The PEM of a GitHub App's private key, as the Keychain keeps it, for one signing."""
    try:
        pem = system.keychain_read(APP_KEYCHAIN, str(app_id), lines=True)
    except OSError as error:
        raise tools.Hold(str(error)) from None
    if pem is None:
        raise tools.Hold(f"There is no private key for GitHub App {app_id} in {system.secret_store()}; {STORE_KEY.format(app_id)}")
    return pem


def epoch(text):
    """An ISO 8601 time, such as GitHub's expires_at, in epoch seconds; None when it is not one."""
    try:
        return datetime.datetime.fromisoformat(text).timestamp() if isinstance(text, str) else None
    except ValueError:
        return None


class InstallationToken:
    """An installation token of a GitHub App, which calls GitHub's API as the App's bot on one repository of its
    installation, `repo` (owner/name), with BOT_PERMISSIONS only, whatever else the App may do. It is minted with a
    JWT from AppKey and kept until five minutes before it lapses, an hour after. With no installation id, the App's
    installation on `repo` is asked of GitHub and kept; asked again once GitHub no longer knows it, as an App
    uninstalled and installed again has a new one."""
    cached = False  # it keeps the token itself, to its own margin

    def __init__(self, app_id, installation_id, repo, base=API, handlers=()):
        self.app_id, self.repo, self.installation_id = app_id, repo, installation_id
        self.looked_up = not installation_id  # one the project names is its owner's to change
        self.scope = {"repositories": [repo.partition("/")[2]], "permissions": BOT_PERMISSIONS}
        self.app = Client(AppKey(app_id), base, handlers=handlers)
        self.lock = threading.Lock()
        self.held: Token | None = None

    def token(self):
        with self.lock:
            held = self.held
            if not serving(held):
                held = self.held = self.minted()
            return held

    def reaching(self):
        """The token, known to reach the repository now, for Accept to ask before it pushes. One just minted does, as
        GitHub mints it for that repository alone; one kept is tried on the repository first, as an App uninstalled
        or taken off the repository since leaves it refused there, and is dropped and minted again then."""
        with self.lock:
            kept = self.held if serving(self.held) else None
        if kept is not None:
            try:
                client().acting_as(self).rest("GET", repo_path(self.repo))
            except Refused as refused:
                if refused.status not in (401, 403, 404):
                    raise
                self.refused(kept.value)
        return self.token()

    def minted(self):
        try:
            got = self.app.rest("POST", self.path(), self.scope).data
        except Refused as refused:
            if refused.status != 404 or not self.looked_up:
                raise
            self.installation_id = ""
            got = self.app.rest("POST", self.path(), self.scope).data
        value, expires = (got.get("token"), epoch(got.get("expires_at"))) if isinstance(got, dict) else (None, None)
        if not (isinstance(value, str) and usable(value)) or expires is None:
            raise tools.Hold("GitHub minted no usable installation token")
        return Token(value, expires)

    def path(self):
        if not self.installation_id:
            self.installation_id = self.lookup()
        return f"/app/installations/{self.installation_id}/access_tokens"

    def lookup(self):
        """The id of the App's installation on the repository, as GitHub answers the App itself."""
        try:
            got = self.app.rest("GET", f"{repo_path(self.repo)}/installation").data
        except Refused as refused:
            if refused.status != 404:
                raise
            raise tools.Hold(f"GitHub App {self.app_id} is not installed on {self.repo}: install it on that repository, "
                             "or name another App in the project's bot.app_id and bot.installation_id") from None
        found = got.get("id") if isinstance(got, dict) else None
        if type(found) is not int:
            raise tools.Hold(f"GitHub named no installation of App {self.app_id} on {self.repo}")
        return str(found)

    def refused(self, token):
        """Drop the token GitHub refused, so the next call mints another: the App's access may have changed."""
        with self.lock:
            if self.held is not None and self.held.value == token:
                self.held = None


def serving(held):
    """Whether a kept installation token serves a while yet: it is replaced five minutes before it lapses."""
    return held is not None and held.expires is not None and held.expires - time.time() > INSTALLATION_MARGIN


@functools.lru_cache(maxsize=16)
def installation(app_id, installation_id, repo):
    """The one InstallationToken of an App's installation on a repository, so its token, and the installation it
    looked up, serve every call until near expiry."""
    return InstallationToken(app_id, installation_id, repo)


def bot_installation(project, app_id=""):
    """The InstallationToken that opens the project's pull requests: of the bot App its bot.* names, else of the
    account's own App, `app_id`, on its repository; None when neither is set."""
    bot = project.get("bot") or {}
    ids = bot.get("app_id"), bot.get("installation_id")
    if not any(ids) and not app_id:
        return None
    if any(ids) and not all(ids):  # Settings saves one at a time, so the deck loads a project with one alone
        raise tools.Hold("The project's bot App needs both bot.app_id and bot.installation_id; set the other, or clear both")
    if not project.get("repo"):
        raise tools.Hold("The project's remote names no GitHub repository for its bot App to open pull requests in")
    return installation(*(ids if any(ids) else (app_id, "")), project["repo"])


def store_app_key(app_id, pem):
    """Keep a GitHub App's private key in the login Keychain, once it signs as an RSA key."""
    try:
        rs256.sign(pem, b"check")
    except ValueError:
        raise tools.Hold("That is not an RSA private key of 2048 bits or more in PEM, as GitHub gives an App's") from None
    try:
        system.keychain_write(APP_KEYCHAIN, str(app_id), pem)
    except OSError as error:
        raise tools.Hold(str(error)) from None


# The issues and labels of a project's repository, as the deck reads and writes them for its tasks

LABEL_COLOR = "ededed"  # six hexadecimal digits, without the #

@functools.cache
def client():
    """The client of the deck's issue, label, board and pull request calls, as the user the deck signed in."""
    return Client(DeviceToken(""))


def repo_path(repo):
    """/repos/<owner>/<name> of an "owner/name", or a Hold when the project names no GitHub repository."""
    owner, _, name = (repo or "").partition("/")
    if not owner or not name or "/" in name:
        raise tools.Hold(f"{repo} is not a GitHub repository's owner/name" if repo else "The project has no GitHub repository")
    return f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}"


def issue_path(repo, number):
    return f"{repo_path(repo)}/issues/{int(number)}"


def login():
    """The login the deck's issue calls are made as."""
    return client().rest("GET", "/user").data["login"]


def edit_issue(repo, number, add_labels=(), remove_labels=(), add_assignees=(), remove_assignees=()):
    """Add and remove an issue's labels and assignees, one call for each kind of change. A label to remove that the
    issue no longer has is not an error: someone took it off already."""
    path = issue_path(repo, number)
    if add_labels:
        client().rest("POST", f"{path}/labels", {"labels": list(add_labels)})
    for label in remove_labels:
        try:
            client().rest("DELETE", f"{path}/labels/{urllib.parse.quote(label, safe='')}")
        except Refused as refused:
            if refused.status != 404:
                raise
    if add_assignees:
        client().rest("POST", f"{path}/assignees", {"assignees": list(add_assignees)})
    if remove_assignees:
        client().rest("DELETE", f"{path}/assignees", {"assignees": list(remove_assignees)})


def issue_state(repo, number):
    """OPEN or CLOSED. A number that is not an issue, such as a pull request, is a Hold."""
    got = client().rest("GET", issue_path(repo, number)).data
    if not isinstance(got, dict) or "pull_request" in got or got.get("state") not in ("open", "closed"):
        raise tools.Hold(f"{repo}#{int(number)} is not an issue")
    return got["state"].upper()


def issue_text(repo, number):
    """An issue's body and the bodies of its comments by the repository's owner, members and collaborators,
    oldest first: anyone else may comment on an issue too."""
    path = issue_path(repo, number)
    got = client().rest("GET", path).data
    return (got or {}).get("body") or "", [one.get("body") or "" for one in listed(client(), f"{path}/comments")
                                           if one.get("author_association") in tools.TRUSTED]


def issue_labels(repo, number):
    """The names of the labels an issue carries now."""
    got = client().rest("GET", issue_path(repo, number)).data
    labels = got.get("labels") if isinstance(got, dict) else None
    if not isinstance(labels, list):
        raise tools.Hold(f"GitHub gave no labels for {repo}#{int(number)}")
    return [label["name"] for label in labels]


def comment_issue(repo, number, body):
    client().rest("POST", f"{issue_path(repo, number)}/comments", {"body": body})


def comment_once(repo, number, body, mark):
    """Comment `body` with `mark` under it on an issue, unless one of its comments carries the mark already."""
    if all(mark not in (one.get("body") or "") for one in listed(client(), f"{issue_path(repo, number)}/comments")):
        comment_issue(repo, number, f"{body}\n\n{mark}")


def create_issue(repo, title, body):
    """Open an issue: its URL and number."""
    got = client().rest("POST", f"{repo_path(repo)}/issues", {"title": title, "body": body}).data
    return got["html_url"], got["number"]


def close_issue(repo, number, comment):
    """Close an issue as completed, with a comment saying why. One closed already, by hand or by a close whose
    answer was lost, gets neither, as gh issue close leaves it."""
    if issue_state(repo, number) == "CLOSED":
        return
    comment_issue(repo, number, comment)
    complete_issue(repo, number)


def complete_issue(repo, number):
    client().rest("PATCH", issue_path(repo, number), {"state": "closed", "state_reason": "completed"})


def labelled(repo, label, most=200):
    """The open issues that carry `label`, newest first: at most `most` of them. GitHub lists pull requests with
    them, so the pages are read until `most` issues are found or the list ends."""
    path = f"{repo_path(repo)}/issues?state=open&labels={urllib.parse.quote(label, safe='')}&per_page=100"
    found, page = [], 1
    while len(found) < most:
        got = client().rest("GET", f"{path}&page={page}").data or []
        found += [one for one in got if isinstance(one, dict) and "pull_request" not in one]
        if len(got) < 100:
            break
        page += 1
    return found[:most]


def label_names(repo):
    return [one["name"] for one in listed(client(), f"{repo_path(repo)}/labels") if isinstance(one.get("name"), str)]


def create_label(repo, name):
    """Create a label in GitHub's default grey: GitHub asks for a color with the name."""
    client().rest("POST", f"{repo_path(repo)}/labels", {"name": name, "color": LABEL_COLOR})


# The pull requests of a project's repository, the checks of their head commits and the logs of failed Actions jobs

PULL_URL = re.compile(r"https://github\.com/([A-Za-z0-9-]+)/([\w.-]+)/pull/([0-9]+)/?")
# The first 100 of the head commit's check runs and statuses, as gh pr view reads them.
PULL_QUERY = """query PullRequest($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    id url state title body baseRefName headRefOid mergeable mergeStateStatus isMergeQueueEnabled autoMergeRequest { mergeMethod }
    commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) { nodes {
      __typename
      ... on CheckRun { name status conclusion detailsUrl }
      ... on StatusContext { context state targetUrl } } } } } } } } } }"""
OPEN_PULLS = """query OpenPulls($owner: String!, $name: String!, $head: String!, $base: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(headRefName: $head, baseRefName: $base, states: OPEN, first: 100) {
      nodes { url isCrossRepository headRefOid title body } } } }"""
MERGES = {False: ("MergePull", "mergePullRequest", "MergePullRequestInput"),
          True: ("AutoMergePull", "enablePullRequestAutoMerge", "EnablePullRequestAutoMergeInput")}
LOG_LINES = 150  # of a job's log, the end a Fix checks brief carries
LOG_MOST = 16_000  # UTF-8 bytes of those lines


def pull_ref(url):
    """(owner/name, number) of a pull request's URL on github.com, or a Hold for any other."""
    found = PULL_URL.fullmatch(str(url))
    if not found:
        raise tools.Hold(f"{redact(str(url))[:200]} is not a pull request on github.com")
    return f"{found[1]}/{found[2]}", int(found[3])


def repo_names(repo):
    """GraphQL's owner and name of an "owner/name", or a Hold as repo_path gives."""
    repo_path(repo)
    owner, name = repo.split("/")
    return {"owner": owner, "name": name}


def pull(url):
    """The pull request at `url` in the fields gh pr view --json gave: id, url, state (OPEN, CLOSED or MERGED),
    title, body, baseRefName, headRefOid, mergeable (MERGEABLE, CONFLICTING or UNKNOWN), mergeStateStatus (such as
    CLEAN or BLOCKED), isMergeQueueEnabled, autoMergeRequest, and statusCheckRollup, the check runs and statuses of
    its head commit."""
    repo, number = pull_ref(url)
    got = client().graphql(PULL_QUERY, repo_names(repo) | {"number": number}).data
    found = (got.get("repository") or {}).get("pullRequest")
    if not isinstance(found, dict):
        raise tools.Hold(f"GitHub has no pull request {url}")
    heads = (found.pop("commits", None) or {}).get("nodes") or [{}]
    rollup = ((heads[-1] or {}).get("commit") or {}).get("statusCheckRollup") or {}
    contexts = (rollup.get("contexts") or {}).get("nodes") or []
    return found | {"statusCheckRollup": [one for one in contexts if isinstance(one, dict)]}


def open_pulls(repo, head, base):
    """The open pull requests of branch `head` into `base`, a fork's branch of that name among them: each one's
    url, isCrossRepository, headRefOid, title and body."""
    got = client().graphql(OPEN_PULLS, repo_names(repo) | {"head": head, "base": base}).data
    return [one for one in ((got.get("repository") or {}).get("pullRequests") or {}).get("nodes") or [] if isinstance(one, dict)]


def create_pull(repo, head, base, title, body, auth=None):
    """Open a pull request of branch `head` into `base`: its URL. It is opened as `auth` gives, such as a project's
    bot App, else as the deck's own calls go; a token GitHub refuses with 401 is told to `auth`, which drops it."""
    acting = client() if auth is None else client().acting_as(auth)
    got = acting.rest("POST", f"{repo_path(repo)}/pulls", {"title": title, "head": head, "base": base, "body": body}).data
    return got["html_url"]


def edit_pull(url, body):
    repo, number = pull_ref(url)
    client().rest("PATCH", f"{repo_path(repo)}/pulls/{number}", {"body": body})


def merge_pull(pull_id, method, head=None, message=None, auto=False):
    """Merge a pull request by its node id, with `method` (merge, squash or rebase), or with `auto` have GitHub merge it
    once its required checks pass. `head` is the only commit it may merge, `message` the commitHeadline and commitBody
    that replace GitHub's own."""
    operation, field, kind = MERGES[auto]
    sent = {"pullRequestId": pull_id, "mergeMethod": method.upper()} | ({"expectedHeadOid": head} if head else {}) | (message or {})
    client().graphql(f"mutation {operation}($input: {kind}!) {{ done: {field}(input: $input) {{ clientMutationId }} }}", {"input": sent})


def job_log(repo, job):
    """The end of an Actions job's log, up to its last error line: LOG_LINES lines and LOG_MOST bytes at most. It is
    redacted whole first, so that a secret whose first line falls before the end kept is still known for one."""
    lines = client().download(f"{repo_path(repo)}/actions/jobs/{int(job)}/logs").decode(errors="replace").splitlines()
    errors = [index for index, line in enumerate(lines) if "##[error]" in line]
    kept = redact("\n".join(lines[:errors[-1] + 1] if errors else lines)).splitlines()
    return "\n".join(kept[-LOG_LINES:]).encode()[-LOG_MOST:].decode(errors="ignore")
