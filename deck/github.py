"""GitHub's REST and GraphQL APIs over urllib: JSON in and out, the token from an AuthProvider, every failure a
tools.Hold with the token redacted, and each reply's rate-limit headers kept. The token goes over HTTPS in a header,
only to the API's own origin, and is dropped when refused with 401, as one can be revoked before it lapses.

The user's own token comes from a GitHub App's device flow (DeviceFlow), which needs the App's client id, the
github_app_client_id setting, and no client secret. DeviceToken keeps the token and its refresh token in the login Keychain, never in a
file, and replaces them both near expiry."""
import contextlib
import functools
import hashlib
import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, NamedTuple, Protocol

from . import config, system, tools
from .redact import mark, redact

API = "https://api.github.com"
VERSION = "2022-11-28"  # the REST API version the deck is written against
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": VERSION, "User-Agent": "finkydeck"}
MARGIN = 60  # a token this close to its expiry is replaced before a call, so none lapses on the way
DETAIL_MOST = 400  # of an error's text, as tools.run keeps of a command's output
NOT_JSON = object()
LOGIN = "https://github.com"  # where the device flow's calls go
KEYCHAIN = "finkydeck.github"  # the service of the Keychain items holding the tokens, one item for each deck home
LOCK = "github.lock"  # in the deck's home: held while the tokens are written, replaced or dropped
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
SIGN_IN = "sign in with: python3 -m deck signin"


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


class GhToken:
    """The token gh is signed in with, as `gh auth token` prints it. gh does not say when it lapses."""
    cached = True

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

    def refused(self, token):
        """Nothing to do: gh gives back the token it holds, and only gh auth login replaces it."""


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
            if held is None or not self.auth.cached or (held.expires is not None and held.expires - time.time() <= MARGIN):
                held = self.auth.token()
                if not usable(held.value):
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
    """GitHub's OAuth device flow for the public App: start gives a code the user enters in a browser, poll waits for
    the tokens, refresh replaces them. Each call is a form POST to `base`, answered with JSON."""

    def __init__(self, client_id, base=LOGIN, timeout=30, handlers=()):
        if not client_id:
            raise tools.Hold("Name the GitHub App to sign in with: set github_app_client_id in config.toml")
        self.client_id = client_id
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

    def post(self, path, fields):
        """GitHub's JSON answer to `fields`; an OAuth error in it is a Denied. The code or token sent is redacted."""
        secret = fields.get("device_code") or fields.get("refresh_token") or "\0"
        data = urllib.parse.urlencode({"client_id": self.client_id} | fields).encode()
        request = urllib.request.Request(self.base + path, data=data, method="POST",  # noqa: S310 checked_base: HTTPS
                                         headers={"Accept": "application/json", "User-Agent": HEADERS["User-Agent"]})
        try:
            status, raw = self.answer(request)
        except (OSError, http.client.HTTPException) as error:  # an error's body cut short too
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            raise tools.Hold(scrub(f"Could not reach GitHub to sign in: {reason}", secret)) from None
        got = parsed(raw)
        if isinstance(got, dict) and got.get("error"):
            said = f"GitHub's sign-in refused it: {got['error']}: {got.get('error_description') or ''}"
            raise Denied(scrub(said, secret), str(got["error"]))
        if status >= 300 or not isinstance(got, dict):
            raise tools.Hold(f"GitHub's sign-in answered {path} with {status} and no JSON object")
        return got

    def start(self):
        got = self.post("/login/device/code", {})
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
                                                                         "grant_type": DEVICE_GRANT}))
            except Denied as denied:
                if denied.code not in ("authorization_pending", "slow_down"):
                    raise
                interval += 5 if denied.code == "slow_down" else 0
        raise tools.Hold(f"The code lapsed before it was entered; {SIGN_IN}")

    def refresh(self, token):
        return self.pair(self.post("/login/oauth/access_token", {"grant_type": "refresh_token", "refresh_token": token}))

    def pair(self, got):
        now, access, refresh = time.time(), got.get("access_token"), got.get("refresh_token")
        if not usable(access) or (refresh is not None and not usable(refresh)):
            raise tools.Hold("GitHub's sign-in sent no usable token")
        return Pair(access, later(got, "expires_in", now), refresh, later(got, "refresh_token_expires_in", now))


def item():
    """The Keychain item, as service and account, of this deck's home. Two homes keep two sign-ins, so the lock in
    each home is the only one that guards its refresh token."""
    return KEYCHAIN, "github.com-" + hashlib.sha256(str(config.HOME.resolve()).encode()).hexdigest()[:16]


def keychain(call, *args):
    try:
        return call(*item(), *args)
    except OSError as error:
        raise tools.Hold(str(error)) from None


def stored():
    """The tokens the Keychain keeps, or None. An item that is not the deck's is refused, and left as it is."""
    raw = keychain(system.keychain_read)
    if raw is None:
        return None
    try:
        pair = Pair(**json.loads(raw))
    except (ValueError, TypeError):
        pair = None
    if pair is None or not usable(pair.access) or (pair.refresh is not None and not usable(pair.refresh)):
        raise tools.Hold(f"The Keychain's {KEYCHAIN} item is not the deck's: {SIGN_IN}")
    return pair


def fresh(pair):
    return pair.expires is None or pair.expires - time.time() > MARGIN


def locked():
    config.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    return system.locked(config.HOME / LOCK)


def sign_in(pair):
    with locked():
        keychain(system.keychain_write, json.dumps(pair._asdict()))


def sign_out():
    with locked():
        keychain(system.keychain_delete)


def status():
    """Whether the Keychain keeps a sign-in, and until when; never a token."""
    pair = stored()
    return {"signed_in": pair is not None, "expires": pair and pair.expires, "refresh_expires": pair and pair.refresh_expires}


class DeviceToken:
    """The token the device flow signed in with, from the Keychain. Near its expiry, or once GitHub refuses it, the
    refresh token replaces both, under LOCK: GitHub takes a refresh token once, so of two processes or threads that
    find the token lapsing, one replaces the pair and the other reads the new one. A refresh that fails drops both,
    as GitHub may have spent the refresh token on a call whose answer did not arrive. A Client asks for the token
    before every call, so a sign-out or a new sign-in reaches calls at once."""
    cached = False

    def __init__(self, client_id, flow=None):
        self.client_id, self.flow = client_id, flow

    def token(self):
        pair = stored()
        if pair is None or not fresh(pair):
            with locked():
                pair = self.refreshed(stored())  # read again, as another process may have replaced it
        return Token(pair.access, pair.expires)

    def refused(self, token):
        """Mark the pair lapsed, so the next token() refreshes it: GitHub refused its access token early, as when the
        App's access changed. A pair another process has replaced since is left as it is."""
        with locked():
            pair = stored()
            if pair is not None and pair.access == token:
                keychain(system.keychain_write, json.dumps(pair._replace(expires=0)._asdict()))

    def refreshed(self, pair: Pair | None) -> Pair:
        if pair is not None and fresh(pair):
            return pair
        if pair is None:
            raise tools.Hold(f"FinkyDeck is not signed in to GitHub; {SIGN_IN}")
        if not pair.refresh or (pair.refresh_expires is not None and pair.refresh_expires <= time.time()):
            keychain(system.keychain_delete)
            raise Lapsed(f"The GitHub sign-in lapsed; {SIGN_IN}")
        try:
            new = (self.flow or DeviceFlow(self.client_id)).refresh(pair.refresh)
        except tools.Hold as failed:
            keychain(system.keychain_delete)
            raise Lapsed(f"{failed}. The GitHub sign-in was dropped; {SIGN_IN}") from None
        keychain(system.keychain_write, json.dumps(new._asdict()))
        return new


# Whether the App reaches each project's repository, as the signed-in user's token sees it. A user's token reaches
# only the installations that user can see, and only their repositories, so each answer below is what that user can
# fix; the install requests an organization's owners have yet to approve are not among them.
PAGES_MOST = 10  # of 100 installations, or of 100 repositories, each
OWN = "not_selected"  # the one problem of a repository alone; the others are of its owner's installation


def listed(client, path, key):
    """The entries under `key` of every page of a paginated list at `path`."""
    found = []
    for page in range(1, PAGES_MOST + 1):
        got = (client.rest("GET", f"{path}?per_page=100&page={page}").data or {}).get(key) or []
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


def missing(client, owner, login):
    """Why `owner` shows no installation: not_installed where the user would see one, on their own account or an
    organization they own, else not_visible, as an installation that gives the user no repository is not listed."""
    own = owner.lower() == login().lower()
    account = answered(client, f"/users/{urllib.parse.quote(owner)}").get("type", "")
    if own:
        return account, "not_installed"
    member = answered(client, f"/user/memberships/orgs/{urllib.parse.quote(owner)}") if account == "Organization" else {}
    owns = member.get("state") == "active" and member.get("role") == "admin"
    return account, "not_installed" if owns else "not_visible"


def owner_problem(one):
    """What keeps installation `one` from its owner's board, or "" when nothing does."""
    if one["account"].get("type") == "User":
        return "user_board"  # an App's token does not reach a personal account's Projects
    return "" if (one.get("permissions") or {}).get("organization_projects") == "write" else "no_projects"


def row(pairs, owner, account, problem, url):
    """One answer, for one repository or, joined, for all of an owner's."""
    return {"project": ", ".join(project for _, project in pairs), "repo": ", ".join(repo for repo, _ in pairs),
            "owner": owner, "account": account, "problem": problem, "url": url}


def owner_rows(client, owner, one, pairs, login):
    """The answers for one owner's repositories: one for each repository the installation leaves out, one for a
    problem of the whole installation, and one for each repository that has neither."""
    if one is None:
        return [row(pairs, owner, *missing(client, owner, login), "")]
    url = one.get("html_url") if str(one.get("html_url") or "").startswith("https://github.com/") else ""
    account = one["account"].get("type", "")
    reached = selected(client, one) if one.get("repository_selection") == "selected" else None
    rows = [row([pair], owner, account, OWN, url) for pair in pairs if reached is not None and pair[0].lower() not in reached]
    wide = owner_problem(one)
    if wide:
        return [*rows, row(pairs, owner, account, wide, url)]
    return rows + [row([pair], owner, account, "", url) for pair in pairs if reached is None or pair[0].lower() in reached]


def access(client, repos):
    """For the repositories deck projects work, {project, repo, owner, account, problem, url}: problem is "",
    not_installed, not_visible, not_selected, no_projects or user_board, and url the installation's settings page.
    not_selected is one answer per repository; the others are one per owner, naming all its projects and
    repositories joined by ", ". A token GitHub refuses, or a sign-in that has run out, is a Lapsed."""
    by_owner: dict[str, list[tuple[str, str]]] = {}
    for repo, project in sorted(repos.items()):
        by_owner.setdefault(repo.split("/")[0].lower(), []).append((repo, project))
    try:
        found = installations(client)
        login = functools.cache(lambda: str(answered(client, "/user").get("login") or ""))
        return [answer for key, pairs in sorted(by_owner.items())
                for answer in owner_rows(client, pairs[0][0].split("/")[0], found.get(key), pairs, login)]
    except Refused as refused:
        if refused.status == 401:
            raise Lapsed(f"GitHub refused the sign-in; {SIGN_IN}") from None
        raise
