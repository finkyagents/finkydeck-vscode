"""The GitHub client against a local double of GitHub's API, which speaks HTTP over socket pairs in place of TLS,
so it runs where no port may be bound: REST and GraphQL calls, errors, redaction, the token's lifetime, redirects."""

import ast
import http.client
import http.server
import io
import json
import socket
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import Mock, patch

from deck import github, tools

BASE = "https://api.example.test"
# Fake tokens, joined at run time so that a secret scanner does not take the source for real ones.
SHAPED = "".join(("gh", "s_", "Fake0123456789" * 3))  # of a GitHub token's shape, which redact knows
PLAIN = "plain.token.value"  # of no shape redact knows: hidden only because the client knows it is the token
RATE = {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": "4990", "X-RateLimit-Used": "10",
        "X-RateLimit-Reset": "1767225600", "X-RateLimit-Resource": "core"}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        double, sent = self.server, self.rfile.read(int(self.headers.get("Content-Length") or 0))
        form = self.headers.get("Content-Type") == "application/x-www-form-urlencoded"
        double.seen.append({"method": self.command, "path": self.path, "headers": self.headers,
                            "body": dict(urllib.parse.parse_qsl(sent.decode())) if form else json.loads(sent) if sent else None})
        if not double.answers:  # GitHub out of reach: the connection closes with no answer
            return
        answer = double.answers.pop(0)
        status, payload, headers = answer() if callable(answer) else answer
        raw = payload if isinstance(payload, bytes) else b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        for name, value in [*headers.items(), ("Content-Length", str(len(raw)))]:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    do_POST = do_DELETE = do_GET

    def finish(self):
        super().finish()
        self.request.close()

    def log_message(self, *args):
        pass


class Double(urllib.request.HTTPSHandler):
    """GitHub as a test scripts it: it keeps each request and answers with the next (status, JSON, headers) or call."""

    def __init__(self, *answers):
        super().__init__()
        self.answers, self.seen = list(answers), []

    def https_open(self, req):
        double = self

        class Paired(http.client.HTTPConnection):
            def connect(self):
                self.sock, theirs = socket.socketpair()
                threading.Thread(target=Handler, args=(theirs, ("127.0.0.1", 50000), double), daemon=True).start()
        return self.do_open(Paired, req)


def client(double, *tokens):
    auth = Mock(token=Mock(side_effect=tokens or [github.Token(PLAIN, None)]))
    return github.Client(auth, BASE, handlers=(double,))


def sent(double):
    return [seen["headers"]["Authorization"].removeprefix("Bearer ") for seen in double.seen]


class GitHubTest(unittest.TestCase):
    def test_a_rest_call_sends_the_token_and_json_and_keeps_the_rate_limit(self):
        double = Double((201, {"number": 7}, RATE))
        reply = client(double).rest("post", "/repos/acme/widgets/issues", {"title": "Find out"})
        self.assertEqual((reply.status, reply.data, reply.headers["x-ratelimit-resource"]), (201, {"number": 7}, "core"))
        self.assertEqual(reply.rate, github.Rate(5000, 4990, 10, 1767225600, "core", None))
        [seen] = double.seen
        self.assertEqual((seen["method"], seen["path"], seen["body"]), ("POST", "/repos/acme/widgets/issues",
                                                                        {"title": "Find out"}))
        self.assertEqual([*sent(double), seen["headers"]["X-GitHub-Api-Version"], seen["headers"]["Content-Type"]],
                         [PLAIN, github.VERSION, "application/json"])

    def test_no_body_or_null_is_no_data_a_body_not_json_a_hold_and_a_missing_rate_header_none(self):
        made = client(Double((204, None, {}), (200, b"null", {}), (200, b"<html>", {})))
        for reply in (made.rest("DELETE", "/repos/acme/widgets/issues/7/labels/blocked"), made.rest("GET", "/x")):
            self.assertIsNone(reply.data)
            self.assertEqual(reply.rate, github.Rate(None, None, None, None, "", None))
        with self.assertRaises(tools.Hold) as caught:
            made.rest("GET", "/user")
        self.assertEqual(str(caught.exception), "GitHub's answer to GET /user is not JSON")

    def test_a_graphql_call_posts_the_query_and_its_variables_and_returns_the_data_or_is_refused_for_errors(self):
        errors = {"data": {"repository": None}, "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]}
        double = Double((200, {"data": {"viewer": {"login": "octocat"}}}, RATE | {"X-RateLimit-Resource": "graphql"}),
                        (200, errors, RATE))
        reply = client(double).graphql("query($n: Int!) { viewer { login } }", {"n": 1})
        self.assertEqual((reply.data, reply.rate.resource), ({"viewer": {"login": "octocat"}}, "graphql"))
        self.assertEqual(double.seen[0]["path"], "/graphql")
        self.assertEqual(double.seen[0]["body"], {"query": "query($n: Int!) { viewer { login } }", "variables": {"n": 1}})
        with self.assertRaises(github.Refused) as caught:
            client(double).graphql("query { repository { id } }")  # gh api graphql fails on errors too
        self.assertEqual((str(caught.exception), caught.exception.status), ("GitHub refused POST /graphql: Could not resolve", 200))

    def test_an_http_error_is_a_refused_hold_with_its_status_message_or_text_and_rate(self):
        limited = RATE | {"X-RateLimit-Remaining": "0", "Retry-After": "60"}
        made = client(Double((403, {"message": "API rate limit exceeded"}, limited), (502, b"Bad gateway", {})))
        with self.assertRaises(github.Refused) as caught:  # a tools.Hold, as the deck's errors are
            made.rest("GET", "/repos/acme/widgets")
        error = caught.exception
        self.assertEqual((error.status, error.rate.remaining, error.rate.retry_after), (403, 0, 60))
        self.assertEqual(str(error), "GitHub refused GET /repos/acme/widgets (403): API rate limit exceeded")
        with self.assertRaises(github.Refused) as caught:
            made.rest("GET", "/rate_limit")
        self.assertEqual(str(caught.exception), "GitHub refused GET /rate_limit (502): Bad gateway")

    def test_the_token_a_call_sent_is_redacted_from_its_error_whatever_its_shape(self):
        def replaced(token):  # by another call while this one waits for its answer
            made.held = github.Token("replaced", None)
            return 200, {"errors": [{"message": f"saw {token}"}]}, {}
        for token in (SHAPED, PLAIN):
            echoed = {"message": f"Bad credentials: Bearer {token}", "errors": [{"message": f"token={token}"}]}
            made = client(Double((400, echoed, {}), lambda token=token: replaced(token)), github.Token(token, None))
            for method, *args in (("rest", "GET", "/user"), ("graphql", "query { viewer { login } }")):
                with self.assertRaises(github.Refused) as caught:
                    getattr(made, method)(*args)
                self.assertNotIn(token, str(caught.exception), token)
                self.assertIn("«redacted:", str(caught.exception))

    def test_a_token_is_held_until_near_its_expiry_or_refused_with_401(self):
        double = Double(*[(200, {}, {})] * 3, (401, {"message": "Bad credentials"}, {}), (200, {}, {}))
        made = client(double, github.Token("soon", time.time() + github.MARGIN - 1),
                      *(github.Token(value, None) for value in ("lasting", "next")))
        for _ in range(3):
            made.rest("GET", "/user")
        with self.assertRaises(github.Refused):
            made.rest("GET", "/user")
        made.rest("GET", "/user")
        self.assertEqual(sent(double), ["soon", "lasting", "lasting", "lasting", "next"])

    def test_a_redirect_keeps_the_token_on_its_origin_and_is_refused_unsaid_off_it(self):
        double = Double((301, None, {"Location": "/repositories/42"}), (200, {"id": 42}, {}))
        self.assertEqual(client(double).rest("GET", "/repos/acme/old").data, {"id": 42})
        self.assertEqual((double.seen[1]["path"], sent(double)), ("/repositories/42", [PLAIN, PLAIN]))
        for target in (f"https://elsewhere.example/steal?access={PLAIN}", "https://api.example.test:99999/x"):
            away = Double((302, None, RATE | {"Location": target}), (200, {}, {}))
            with self.assertRaises(github.Refused, msg=target) as caught:
                client(away).rest("GET", "/repos/acme/old")
            self.assertIn("does not follow", str(caught.exception))
            self.assertNotIn(PLAIN, str(caught.exception))
            self.assertEqual((caught.exception.status, caught.exception.rate.remaining, len(away.seen)), (302, 4990, 1))

    def test_a_token_goes_to_an_https_root_only_and_is_usable(self):
        for base in ("http://api.github.com", "https://user:pw@api.github.com", "https://api.github.com?x=1", "ftp://x"):
            with self.assertRaises(ValueError, msg=base):
                github.Client(Mock(), base)
        made = client(Double())
        for path in ("repos", "@elsewhere.example/x"):
            with self.assertRaises(ValueError, msg=path):
                made.rest("GET", path)
        made.auth.token.assert_not_called()
        for value in ("", "two words", "line\r\nX-Other: 1"):
            with self.assertRaises(tools.Hold, msg=value):
                client(Double((200, {}, {})), github.Token(value, None)).rest("GET", "/user")

    def test_github_out_of_reach_is_a_hold_and_nothing_is_sent_once_the_deck_is_stopping(self):
        with self.assertRaises(tools.Hold) as caught:
            client(Double()).rest("GET", "/user")
        self.assertIn("Could not reach GitHub for GET /user: Remote end closed", str(caught.exception))
        double = Double((200, {}, {}))
        tools.STOPPING.set()
        self.addCleanup(tools.STOPPING.clear)
        with self.assertRaises(tools.Stopping):
            client(double).rest("GET", "/user")
        self.assertEqual(double.seen, [])

    def test_a_token_refused_with_401_is_told_to_its_provider(self):
        made = client(Double((401, {"message": "Bad credentials"}, {})))
        made.auth.refused.side_effect = tools.Hold("the provider's own trouble")
        with self.assertRaisesRegex(github.Refused, "Bad credentials"):
            made.rest("GET", "/user")
        made.auth.refused.assert_called_once_with(PLAIN)

    def test_the_issue_client_asks_gh_for_its_token_on_every_call(self):
        # gh auth switch while the previous account's token still works: the next call goes as the new account.
        github.client.cache_clear()
        self.addCleanup(github.client.cache_clear)
        with patch("deck.tools.run", side_effect=["first-token\n", "second-token\n"]):
            self.assertEqual([github.client().token() for _ in range(2)], ["first-token", "second-token"])

    def test_no_command_line_of_the_deck_runs_gh_but_to_ask_for_its_sign_in(self):
        """The deck's GitHub calls go through the client; gh is run only for the token it is signed in with, by
        doctor for that sign-in's scopes, and by the Copilot worker to tell whether gh, Copilot's fallback, is signed in."""
        found = []
        for path in sorted((Path(__file__).resolve().parent.parent / "deck").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                words = [item.value if isinstance(item, ast.Constant) else None for item in getattr(node, "elts", [])[:2]]
                if isinstance(node, ast.List) and words[:1] == ["gh"]:
                    found.append((path.name, words[1]))
        self.assertEqual(sorted(found), [("__main__.py", "auth"), ("copilot.py", "auth"), ("github.py", "auth")])

    def test_the_gh_provider_reads_gh_auth_token_and_cannot_tell_its_expiry(self):
        with patch("deck.tools.run", side_effect=[f"{SHAPED}\n", "", FileNotFoundError(2, "No such file")]) as run:
            self.assertEqual(github.GhToken(cwd="/work").token(), github.Token(SHAPED, None))
            for provider, text in ((github.GhToken(host="ghe.example"), "gh auth login"), (github.GhToken(), "gh did not")):
                with self.assertRaises(tools.Hold) as caught:
                    provider.token()
                self.assertIn(text, str(caught.exception))
        run.assert_any_call(["gh", "auth", "token", "--hostname=github.com"], cwd="/work", timeout=30, shown="gh auth token")
        run.assert_any_call(["gh", "auth", "token", "--hostname=ghe.example"], cwd=None, timeout=30, shown="gh auth token")

    def test_a_pull_request_reads_as_gh_pr_view_gave_it_with_its_head_commits_checks(self):
        check = {"__typename": "CheckRun", "name": "unit", "status": "COMPLETED", "conclusion": "FAILURE",
                 "detailsUrl": "https://github.com/acme/widgets/actions/runs/1/job/2"}
        status = {"__typename": "StatusContext", "context": "ci/outside", "state": "PENDING", "targetUrl": None}
        node = {"id": "PR_kw", "state": "OPEN", "mergeable": "CONFLICTING", "headRefOid": "a" * 40,
                "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": [check, status]}}}}]}}
        double = Double((200, {"data": {"repository": {"pullRequest": node}}}, RATE),
                        (200, {"data": {"repository": {"pullRequest": node | {"commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]}}}}}, RATE))
        with patch("deck.github.client", return_value=client(double, github.Token(PLAIN, None), github.Token(PLAIN, None))):
            got = github.pull("https://github.com/acme/widgets/pull/7")
            self.assertEqual(github.pull("https://github.com/acme/widgets/pull/7/")["statusCheckRollup"], [])  # no checks yet
        self.assertEqual(got, {"id": "PR_kw", "state": "OPEN", "mergeable": "CONFLICTING", "headRefOid": "a" * 40,
                               "statusCheckRollup": [check, status]})
        self.assertEqual(double.seen[0]["body"]["variables"], {"owner": "acme", "name": "widgets", "number": 7})
        for url in ("https://github.com/acme/widgets/issues/7", "https://example.com/acme/widgets/pull/7", "acme/widgets#7"):
            with self.subTest(url=url), self.assertRaisesRegex(tools.Hold, "not a pull request on github.com"):
                github.pull(url)

    def test_a_job_log_is_fetched_where_github_redirects_without_the_token_and_ends_at_its_last_error(self):
        log = "\n".join([*(f"line {number}" for number in range(300)), "##[error]Process completed with exit code 2.", "Post job cleanup."])
        double = Double((302, None, {"Location": "https://results.example.test/logs/22?sig=signed"}), (200, log.encode(), {}),
                        (302, None, {"Location": "http://results.example.test/logs/22"}))
        with patch("deck.github.client", return_value=client(double, github.Token(SHAPED, None), github.Token(SHAPED, None))):
            got = github.job_log("acme/widgets", "22")
            with self.assertRaisesRegex(tools.Hold, "not over HTTPS"):
                github.job_log("acme/widgets", 22)
        self.assertEqual(got.splitlines()[-1], "##[error]Process completed with exit code 2.")
        self.assertEqual(len(got.splitlines()), github.LOG_LINES)
        self.assertEqual([seen["path"] for seen in double.seen[:2]], ["/repos/acme/widgets/actions/jobs/22/logs", "/logs/22?sig=signed"])
        self.assertEqual(double.seen[0]["headers"]["Authorization"], f"Bearer {SHAPED}")
        self.assertNotIn("Authorization", double.seen[1]["headers"])  # the signed URL is its own permission

    def test_a_job_log_is_redacted_whole_before_its_end_is_kept_and_kept_to_a_byte_limit(self):
        key = ["".join(("-----BEGIN RSA PRIV", "ATE KEY-----")), *(f"MIIEsecret{number}" for number in range(200)),
               "-----END RSA PRIVATE KEY-----"]
        error = "##[error]Process completed with exit code 2."
        log = "\n".join([*(f"line {number}" for number in range(100)), *key, error])
        wide = "\N{GRINNING FACE}" * 16_000 + "\n" + error  # four bytes a character
        redirect = (302, None, {"Location": "https://results.example.test/logs/22?sig=signed"})
        double = Double(redirect, (200, log.encode(), {}), redirect, (200, wide.encode(), {}))
        with patch("deck.github.client", return_value=client(double, github.Token(SHAPED, None), github.Token(SHAPED, None))):
            got, kept = github.job_log("acme/widgets", "22"), github.job_log("acme/widgets", "22")
        # The key's BEGIN line is past the lines kept, and its body is not: it is hidden all the same.
        self.assertNotIn("MIIEsecret", got)
        self.assertEqual(got.splitlines()[-2:], [github.mark("private-key"), error])
        self.assertLessEqual(len(kept.encode()), github.LOG_MOST)
        self.assertTrue(kept.endswith(error))

    def test_a_download_keeps_only_the_end_of_a_large_body(self):
        body = b"x" * 300 + b"end"
        with patch("deck.github.DOWNLOAD_MOST", 100):
            kept = github.tail(io.BytesIO(body))
        self.assertEqual(kept, body[-100:])
