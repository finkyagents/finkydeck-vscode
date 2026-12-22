"""The sign-in for a Projects board that a personal account owns. GitHub lets no GitHub App's token reach such a board,
so its calls go with a token of their own: the device flow's, from the user's own OAuth App (github_oauth_client_id),
which lapses and is refreshed with the client id alone, or a classic token the user pasted. Either is kept in the login
Keychain beside the App's sign-in, never in a file, and used for that board's calls only.

It has the project scope alone, or project and repo: GitHub has no narrower classic scope that shows the issues of
private repositories. A token with any other scope is refused, as it could do what the deck has no use for."""
import secrets
from typing import NamedTuple

from . import github, system, tools

KEYCHAIN = "finkydeck.github-board"  # the service of its Keychain items, one for each deck home
FAILED = "board-signin-failed.txt"  # in the deck's home: why the last sign-in for the board ended without one
SIGN_IN = f"sign in for the board with: {system.deck_line('board signin')}"
SCOPES = {False: ["project"], True: ["project", "repo"]}  # by whether it covers private repositories


class Kept(NamedTuple):
    """The token and, from the device flow, what replaces it: the refresh token and the client id it came from, which
    the setting may no longer name. `mark`, made up as it is kept, tells one sign-in from another and outlives a refresh."""
    access: str
    expires: float | None
    refresh: str | None
    refresh_expires: float | None
    scopes: list[str]
    client: str
    mark: str = ""


class BoardToken(github.DeviceToken):
    """The kept token. `ended` is why this process last had to drop one, until another is kept."""
    service, kind, again, name = KEYCHAIN, Kept, SIGN_IN, "The sign-in for a personal account's board"
    absent = "FinkyDeck is not signed in for a personal account's board"
    ended = ""

    def flow_of(self, pair):
        return self.flow or flow(pair.client)

    def token(self):
        try:
            return super().token()
        except github.Lapsed as lapsed:
            self.ended = str(lapsed)
            raise


TOKEN = BoardToken("")


class Given:
    """One token, for a call that nothing replaces it in."""
    cached = False

    def __init__(self, value):
        self.value = value

    def token(self):
        return github.Token(self.value, None)

    def refused(self, token):
        """Nothing to do: the caller sees the refusal."""


def scope(private):
    return " ".join(SCOPES[private])


def flow(client_id):
    if not client_id:
        raise tools.Hold("Name your own OAuth App to sign in for the board with: set github_oauth_client_id in config.toml")
    return github.DeviceFlow(client_id, again=SIGN_IN)


def checked(token):
    """The scopes GitHub reports for a token, or a Hold when they are not ones of SCOPES."""
    reply = github.client().acting_as(Given(token)).rest("GET", "/user")
    found = sorted({one.strip() for one in reply.headers.get("x-oauth-scopes", "").split(",")} - {""})
    if found in SCOPES.values():
        return found
    other = [one for one in found if one not in SCOPES[True]]
    why = (f"it also has {', '.join(other)}" if "project" in found else
           f"it has {', '.join(found) or 'no scope GitHub reports'}, without project")
    raise tools.Hold(f"The deck takes a token with the project scope alone, or with project and repo, and {why}. "
                     "read:project is too little: no card can be moved or added with it")


def approved(pair, client_id, private):
    """The device flow's tokens as they are kept, once GitHub says they have the scopes the user chose, no more or less:
    an OAuth App granted more before may be given it again."""
    scopes = checked(pair.access)
    if scopes != SCOPES[private]:
        raise tools.Hold(f"GitHub gave a token with {' and '.join(scopes)}, not {' and '.join(SCOPES[private])} as you chose. Revoke "
                         "your OAuth App at https://github.com/settings/applications, then sign in again")
    return Kept(*pair, scopes, client_id)


def pasted(text):
    """A classic token the user made, as it is kept. It has no refresh token: GitHub refuses it once it lapses."""
    token = text.strip()
    if not github.usable(token):
        raise tools.Hold("That is not a token: paste one classic token, on one line")
    return Kept(token, None, None, None, checked(token), "")


def keep(kept):
    with github.locked():
        TOKEN.keep(kept._replace(mark=secrets.token_hex(8)))
        TOKEN.ended = ""
        github.keep_failure(FAILED, "")


def sign_out():
    with github.locked():
        TOKEN.drop()
        TOKEN.ended = ""
        github.keep_failure(FAILED, "")


def status():
    """Whether a token is kept, and whether it covers private repositories; never the token."""
    kept = TOKEN.kept()
    return {"signed_in": kept is not None, "private": kept is not None and "repo" in kept.scopes}


def mark():
    """What tells the sign-in kept now from any other, or None when there is none. It is no secret: a board's saved copy
    names the sign-in that read it."""
    kept = TOKEN.kept()
    return kept and kept.mark


def graphql(document, variables):
    """A GraphQL call with the board's token. One GitHub refuses with 401 did nothing, so it is made again with the token
    a refresh gives. With none to be had, or that one refused too, the sign-in is dropped: a Lapsed."""
    token = TOKEN.token().value
    try:
        return called(token, document, variables)
    except github.Refused as refused:
        if refused.status != 401:
            raise
    TOKEN.refused(token)
    token = TOKEN.token().value
    try:
        return called(token, document, variables)
    except github.Refused as refused:
        if refused.status != 401:
            raise
    end(token)
    raise github.Lapsed(TOKEN.ended)


def called(token, document, variables):
    return github.client().acting_as(Given(token)).graphql(document, variables).data


def end(token):
    """Drop a token GitHub refuses though it was just refreshed, unless another has been kept since."""
    with github.locked():
        kept = TOKEN.kept()
        if kept is not None and kept.access == token:
            TOKEN.drop()
    TOKEN.ended = f"GitHub refused {TOKEN.name[0].lower()}{TOKEN.name[1:]}; {SIGN_IN}"
