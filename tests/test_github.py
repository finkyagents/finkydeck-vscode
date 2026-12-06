"""The GitHub client against a local double of GitHub's API, which answers over socket pairs, so it runs where
no port may be bound: REST and GraphQL calls, errors, the token's redaction and lifetime, and redirects."""

import http.client
import http.server
import json
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from deck import github, tools

BASE = "http://127.0.0.1:8771"
# Fake tokens, joined at run time so that a secret scanner does not take the source for real ones.
SHAPED = "".join(("gh", "s_", "Fake0123456789" * 3))  # of a GitHub token's shape, which redact knows
PLAIN = "plain.token.value"  # of no shape redact knows: hidden only because the client knows it is the token
RATE = {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": "4990", "X-RateLimit-Used": "10",
        "X-RateLimit-Reset": "1767225600", "X-RateLimit-Resource": "core"}


class Double:
    """GitHub as a test scripts it: each request is kept in `seen` and answered by the next of `answers`, a
    (status, JSON or bytes, headers) each."""

    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        double = self.server
        length = int(self.headers.get("Content-Length") or 0)
        sent = self.rfile.read(length) if length else b""
        double.seen.append({"method": self.command, "path": self.path, "headers": self.headers,
                            "body": json.loads(sent) if sent else None})
        status, payload, headers = double.answers.pop(0)
        raw = payload if isinstance(payload, bytes) else b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_POST = do_PATCH = do_PUT = do_DELETE = do_GET

    def log_message(self, *args):
        pass


class Paired(http.client.HTTPConnection):
    """A connection whose far end is Handler, in a thread of its own, over a socket pair."""

    def __init__(self, host, double, **options):
        super().__init__(host, **options)
        self.double = double

    def connect(self):
        ours, theirs = socket.socketpair()

        def answer():
            with theirs:
                Handler(theirs, ("127.0.0.1", 50000), self.double)
        threading.Thread(target=answer, daemon=True).start()
        self.sock = ours


class ToDouble(urllib.request.HTTPHandler):
    def __init__(self, double):
        super().__init__()
        self.double = double

    def http_open(self, req):
        return self.do_open(lambda host, **options: Paired(host, self.double, **options), req)


class Tokens:
    """An AuthProvider that gives the tokens it was made with, one per ask."""

    def __init__(self, *tokens):
        self.left, self.asked = list(tokens), 0

    def token(self):
        self.asked += 1
        return self.left.pop(0)


def client(double, *tokens, **options):
    tokens = tokens or (github.Token(PLAIN, None),)
    return github.Client(Tokens(*tokens), BASE, handlers=(ToDouble(double),), **options)


class GitHubTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(tools.STOPPING.clear)

    def test_a_rest_call_sends_the_token_and_json_and_keeps_the_rate_limit(self):
        double = Double((201, {"number": 7}, RATE))
        reply = client(double).rest("post", "/repos/acme/widgets/issues", {"title": "Find out"})
        self.assertEqual((reply.status, reply.data), (201, {"number": 7}))
        self.assertEqual(reply.rate, github.Rate(5000, 4990, 10, 1767225600, "core", None))
        self.assertEqual(reply.headers["x-ratelimit-resource"], "core")
        [seen] = double.seen
        self.assertEqual((seen["method"], seen["path"], seen["body"]), ("POST", "/repos/acme/widgets/issues",
                                                                        {"title": "Find out"}))
        self.assertEqual(seen["headers"]["Authorization"], f"Bearer {PLAIN}")
        self.assertEqual(seen["headers"]["Accept"], "application/vnd.github+json")
        self.assertEqual(seen["headers"]["X-GitHub-Api-Version"], github.VERSION)
        self.assertEqual(seen["headers"]["Content-Type"], "application/json")

    def test_a_reply_without_a_body_has_no_data_and_a_missing_rate_header_is_none(self):
        double = Double((204, None, {}))
        reply = client(double).rest("DELETE", "/repos/acme/widgets/issues/7/labels/blocked")
        self.assertEqual((reply.status, reply.data), (204, None))
        self.assertEqual(reply.rate, github.Rate(None, None, None, None, "", None))
        self.assertIsNone(double.seen[0]["body"])

    def test_a_graphql_call_posts_the_query_and_its_variables_and_returns_the_data(self):
        double = Double((200, {"data": {"viewer": {"login": "octocat"}}}, RATE | {"X-RateLimit-Resource": "graphql"}))
        reply = client(double).graphql("query($n: Int!) { viewer { login } }", {"n": 1})
        self.assertEqual(reply.data, {"viewer": {"login": "octocat"}})
        self.assertEqual(reply.rate.resource, "graphql")
        self.assertEqual(double.seen[0]["path"], "/graphql")
        self.assertEqual(double.seen[0]["body"], {"query": "query($n: Int!) { viewer { login } }", "variables": {"n": 1}})

    def test_graphql_errors_are_refused_with_their_messages_as_gh_fails_on_them(self):
        errors = {"data": {"repository": None}, "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]}
        with self.assertRaises(github.Refused) as caught:
            client(Double((200, errors, RATE))).graphql("query { repository { id } }")
        self.assertIn("Could not resolve", str(caught.exception))
        self.assertEqual(caught.exception.status, 200)

    def test_an_http_error_is_a_refused_hold_with_its_status_message_and_rate(self):
        limited = RATE | {"X-RateLimit-Remaining": "0", "Retry-After": "60"}
        with self.assertRaises(tools.Hold) as caught:
            client(Double((403, {"message": "API rate limit exceeded"}, limited))).rest("GET", "/repos/acme/widgets")
        error = caught.exception
        self.assertIsInstance(error, github.Refused)
        self.assertEqual((error.status, error.rate.remaining, error.rate.retry_after), (403, 0, 60))
        self.assertEqual(str(error), "GitHub refused GET /repos/acme/widgets (403): API rate limit exceeded")

    def test_an_error_body_that_is_not_json_is_said_as_text(self):
        with self.assertRaises(github.Refused) as caught:
            client(Double((502, b"Bad gateway", {}))).rest("GET", "/rate_limit")
        self.assertEqual(str(caught.exception), "GitHub refused GET /rate_limit (502): Bad gateway")

    def test_the_token_is_redacted_from_an_error_whatever_its_shape(self):
        for token in (SHAPED, PLAIN):
            echoed = {"message": f"Bad credentials: Bearer {token}", "errors": [{"message": f"token={token}"}]}
            double = Double((400, echoed, {}), (200, {"errors": [{"message": f"saw {token}"}]}, {}))
            made = client(double, github.Token(token, None))
            with self.assertRaises(github.Refused) as caught:
                made.rest("GET", "/user")
            with self.assertRaises(github.Refused) as graphql:
                made.graphql("query { viewer { login } }")
            for error in (caught.exception, graphql.exception):
                self.assertNotIn(token, str(error), token)
                self.assertIn("«redacted:", str(error))

    def test_an_answer_that_is_not_json_is_a_hold(self):
        with self.assertRaises(tools.Hold) as caught:
            client(Double((200, b"<html>", {}))).rest("GET", "/user")
        self.assertEqual(str(caught.exception), "GitHub's answer to GET /user is not JSON")

    def test_a_token_is_asked_for_once_and_again_near_its_expiry(self):
        double = Double(*[(200, {}, {})] * 4)
        lasting = client(double, github.Token("first", None))
        lasting.rest("GET", "/user")
        lasting.rest("GET", "/user")
        self.assertEqual(lasting.auth.asked, 1)
        lapsing = client(double, github.Token("soon", time.time() + github.MARGIN - 1), github.Token("next", None))
        lapsing.rest("GET", "/user")
        lapsing.rest("GET", "/user")
        self.assertEqual([seen["headers"]["Authorization"] for seen in double.seen[2:]], ["Bearer soon", "Bearer next"])

    def test_a_refused_held_token_is_asked_for_again_and_the_call_made_once_more(self):
        double = Double((200, {}, {}), (401, {"message": "Bad credentials"}, {}), (200, {"login": "octocat"}, {}))
        made = client(double, github.Token("old", None), github.Token("new", None))
        made.rest("GET", "/user")
        self.assertEqual(made.rest("GET", "/user").data, {"login": "octocat"})
        self.assertEqual([seen["headers"]["Authorization"] for seen in double.seen],
                         ["Bearer old", "Bearer old", "Bearer new"])
        # A token asked for just now that is refused is not asked for again.
        with self.assertRaises(github.Refused) as caught:
            client(Double((401, {"message": "Bad credentials"}, {}))).rest("GET", "/user")
        self.assertEqual(caught.exception.status, 401)

    def test_a_redirect_keeps_the_token_on_its_origin_and_is_refused_off_it(self):
        double = Double((301, None, {"Location": "/repositories/42"}), (200, {"id": 42}, {}))
        self.assertEqual(client(double).rest("GET", "/repos/acme/old").data, {"id": 42})
        self.assertEqual(double.seen[1]["path"], "/repositories/42")
        self.assertEqual(double.seen[1]["headers"]["Authorization"], f"Bearer {PLAIN}")
        away = Double((302, None, {"Location": "http://127.0.0.2:8771/steal"}), (200, {}, {}))
        with self.assertRaises(github.Refused) as caught:
            client(away).rest("GET", "/repos/acme/old")
        self.assertIn("does not follow", str(caught.exception))
        self.assertEqual(len(away.seen), 1)

    def test_a_token_goes_over_https_or_to_this_machine_and_a_path_stays_on_the_api(self):
        for base in ("http://api.github.com", "https://user:pw@api.github.com", "https://api.github.com?x=1", "ftp://x"):
            with self.assertRaises(ValueError, msg=base):
                github.Client(Tokens(), base)
        for base in ("https://api.github.com", "http://localhost:1", "http://[::1]:2"):
            github.Client(Tokens(), base)
        made = client(Double())
        for path in ("repos", "//elsewhere.example/x", "@elsewhere.example/x"):
            with self.assertRaises(ValueError, msg=path):
                made.rest("GET", path)
        self.assertEqual(made.auth.asked, 0)

    def test_a_provider_that_gives_no_usable_token_is_a_hold(self):
        for value in ("", "two words", "line\r\nX-Other: 1"):
            with self.assertRaises(tools.Hold, msg=value):
                client(Double((200, {}, {})), github.Token(value, None)).rest("GET", "/user")

    def test_github_out_of_reach_or_silent_is_a_hold(self):
        class Failing(urllib.request.HTTPHandler):
            def __init__(self, reason):
                super().__init__()
                self.reason = reason

            def http_open(self, req):
                raise urllib.error.URLError(self.reason)

        for reason, text in ((ConnectionRefusedError(61, "Connection refused"), "Could not reach GitHub for GET /user"),
                             (TimeoutError("timed out"), "GitHub gave no answer to GET /user in 5 seconds")):
            made = github.Client(Tokens(github.Token(PLAIN, None)), BASE, timeout=5, handlers=(Failing(reason),))
            with self.assertRaises(tools.Hold) as caught:
                made.rest("GET", "/user")
            self.assertIn(text, str(caught.exception))

    def test_plain_http_to_this_machine_goes_past_any_proxy_the_environment_names(self):
        double = Double((200, {}, {}))
        with patch.dict("os.environ", {"http_proxy": "http://proxy.example:3128", "no_proxy": ""}):
            client(double).rest("GET", "/user")
        self.assertEqual(double.seen[0]["path"], "/user")  # a proxied request names the whole URL

    def test_nothing_is_sent_once_the_deck_is_stopping(self):
        double = Double((200, {}, {}))
        tools.STOPPING.set()
        with self.assertRaises(tools.Stopping):
            client(double).rest("GET", "/user")
        self.assertEqual(double.seen, [])

    def test_the_gh_provider_reads_gh_auth_token_and_cannot_tell_its_expiry(self):
        ran = []

        def run(args, cwd=None, timeout=60, shown=None, **options):
            ran.append((args, cwd, shown))
            return printed
        printed = f"{SHAPED}\n"
        with patch("deck.tools.run", run):
            self.assertEqual(github.GhToken(cwd="/work").token(), github.Token(SHAPED, None))
            printed = ""
            with self.assertRaises(tools.Hold):
                github.GhToken(host="ghe.example").token()
        with patch("deck.tools.run", side_effect=FileNotFoundError(2, "No such file or directory", "gh")), \
                self.assertRaises(tools.Hold) as caught:
            github.GhToken().token()
        self.assertIn("gh did not run", str(caught.exception))
        self.assertEqual(ran, [(["gh", "auth", "token", "--hostname=github.com"], "/work", "gh auth token"),
                               (["gh", "auth", "token", "--hostname=ghe.example"], None, "gh auth token")])
