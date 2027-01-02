# Your first development task

This walkthrough takes one small task from its prompt to a diff you have read. You make a repository with one
function and one test, ask an agent for three more test cases, and check what comes back. It stops before
anything becomes a pull request. Everything it needs is on this page: the starting files, the prompt and what to
expect belong to the same version of FinkyDeck as the page itself. You need no GitHub Project board.

## Before you start

[Install FinkyDeck and start the deck](index.md#new-to-finkydeck) first.

| System | This walkthrough |
|---|---|
| macOS | Every step |
| Windows | **Not supported**: the deck's own test run in step 4, as Windows has no test sandbox yet. [On Windows](#on-windows) says what else differs |
| Linux and WSL | **Not supported**: FinkyDeck does not run there |

### Accounts and agents

| Who | Choose | What it needs | What it can cost |
|---|---|---|---|
| GitHub | An account that owns the repository you make below | Your account's own GitHub App, installed on that repository, and the deck signed in with it: **Setup** in the sidebar does both | FinkyDeck charges nothing |
| Worker, which writes the change | Claude Code (`claude`) or the Copilot CLI (`copilot`) | The agent installed, and signed in to its own account | At least one session, and one more for each round after the first |
| Reviewer, which reads the change | Codex (`codex`), Claude Code, the Copilot CLI, or no review | The same, for that agent. With no review: nothing | One review for each round whose tests pass. With no review: nothing |

An agent's use counts against its plan's limits or is billed, as you signed in to it: an API key, for one, is billed
by use. This task is small, but FinkyDeck cannot tell you its price beforehand. After failed tests or a serious
finding the deck starts another round by itself, up to three rounds in all
([`review_rounds`](settings.md#work)). [Roles](settings.md#roles) has the agents and versions, and
[Which model and effort runs](settings.md#which-model-and-effort-runs) how to choose what they run on.

### What the agents may do

- **The worker runs as you.** It can read and write what you can, as far as the project's `permission_mode` lets it.
  That is `auto` unless you change it. Its worktree keeps the change apart from your files, but it is not a sandbox.
  When Claude Code asks for a permission or an answer, the task waits for you: **Attach in terminal** opens its session.
  The Copilot CLI cannot ask while it works: what it may not do is refused, and its questions go in its report.
- **The deck's test run** is in a macOS sandbox: it writes only in the worktree and a temporary folder, and its
  network reaches only this machine.
- **The reviewer** is run without write access.
- **The deck's GitHub App** may write code, issues and pull requests in each repository it is installed on. To try
  FinkyDeck out, install it on `first-task` alone.

The prompt and the files the agents read go to the agents' own services:
[what FinkyDeck sends where](privacy.md) lists it all. Read
[what FinkyDeck trusts](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/SECURITY.md#what-finkydeck-trusts)
before you go on.

## 1. Make the starting repository

Set up two things in git first. You commit and push the starting files yourself, and the deck's sign-in to GitHub does
not sign your terminal in.

- **A name and email for commits.** `git config user.name` and `git config user.email` must each print one. If one
  does not, set it with `git config --global user.name "Your Name"` or `git config --global user.email` and your address.
- **A way to push to your account over HTTPS**, such as Git Credential Manager, which comes with Git for Windows, or
  the GitHub CLI: `gh auth login`, then `gh auth setup-git`. If you push with an SSH key instead, use your repository's
  SSH address below.

In a terminal, in a folder of your own that is not inside another git repository:

```sh
mkdir first-task && cd first-task
```

Go on only once the terminal is in the new, empty folder. This writes the four starting files, commits them and runs
the one test:

```sh
cat > .gitignore <<'EOF'
__pycache__/
EOF
cat > README.md <<'EOF'
# first-task

A made-up project for one first FinkyDeck task. Its test command is `python3 -m unittest -v`.
EOF
cat > slug.py <<'EOF'
import re


def slugify(text):
    """Lower-case words joined by single hyphens: "Hello, World" gives "hello-world"."""
    return "-".join(re.findall(r"[a-z0-9]+", text.lower()))
EOF
cat > test_slug.py <<'EOF'
import unittest

from slug import slugify


class SlugifyTest(unittest.TestCase):
    def test_words_are_joined_by_hyphens(self):
        self.assertEqual(slugify("Hello, World"), "hello-world")


if __name__ == "__main__":
    unittest.main()
EOF
git init -q -b main
git add .gitignore README.md slug.py test_slug.py
git commit -q -m "Start"
git rev-parse 'HEAD^{tree}'
python3 -m unittest -v
```

This is the baseline:

```text
c273aa7d76de2ad9e203b99689aea281e56eb27f
test_words_are_joined_by_hyphens (test_slug.SlugifyTest.test_words_are_joined_by_hyphens) ... ok

----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
```

The first line is the id of the files' content. Yours is the same when your four files are the same, whoever
commits them and when. The time varies, and a Python older than 3.11 names the test more briefly.

A task starts from `main` as GitHub has it, so the repository needs a remote. On GitHub, create an **empty**
repository named `first-task` in your own account, private if you like, with no README, license or `.gitignore`.
Then push the baseline, with your account's name in place of `YOUR-ACCOUNT`:

```sh
git remote add origin https://github.com/YOUR-ACCOUNT/first-task.git
git push -u origin main
```

Check that both the commit and the push worked:

```sh
git rev-parse main
git ls-remote origin refs/heads/main
```

The two lines must start with the same commit id. If the first command fails, there is no commit: set your name and
email, then run `git commit -m "Start"` and push. If the second prints nothing, the push did not arrive. Do not add the
project until both are right: a task starts from what GitHub has.

## 2. Add it to FinkyDeck

1. Open the `first-task` folder in VS Code and trust it. A new folder may open in Restricted Mode with no question,
   only a banner at the top of the window, and FinkyDeck is not in the Activity Bar until you trust the folder: choose
   **Manage** in the banner, then **Trust**. If the banner is gone, choose **Restricted Mode** in the Status Bar, then
   **Trust**. Then run **FinkyDeck: Add workspace folder as project**. Keep the name `first-task`.
2. Finish what **Setup** in the sidebar lists. Install the GitHub App on `first-task`. **Create labels** adds the
   deck's labels to that repository; a task is held until they are there. With Claude Code as the worker, **Trust
   folder** has you accept its prompt for this folder. A row about a personal account's Projects board is optional:
   leave it.
3. Open **FinkyDeck: Settings** and find `first-task` under **Projects**. Each field shows its key beside its name:
   - `test`: enter `python3 -m unittest -v`. It is empty at first, and with it empty the deck runs no tests.
   - `worker.agent`: `claude` or `copilot`, one you are signed in to. Until you choose, this and the next field show
     what the deck uses, such as `The deck's (claude)`.
   - `reviewer.agent`: an agent you are signed in to, or press **No review**. The deck may have picked a reviewer when
     it first started. If that one is missing or signed out, the task is held once its tests pass.

Your push of `main` and these labels are all that this walkthrough puts in the repository on GitHub.

## 3. Queue the task

Run **FinkyDeck: New task** and fill in the form:

- **Project**: `first-task`
- **Workflow**: `Development`
- **Title**: `Cover three slugify cases`
- **GitHub issue number**: leave it empty
- **What should the agent do?**: this prompt, as it is:

```text
Add tests to test_slug.py for slugify in slug.py: an empty string, leading and trailing spaces, and repeated separators. Do not change slug.py. Run `python3 -m unittest -v` and make it pass.
```

Press **Add to queue**. The task moves through *Queued*, *Working*, *Running tests* and, with Codex as the reviewer,
*Codex reviewing*. When it is ready it is under **Needs you** in the sidebar. Open it there.

If it stops earlier as *Held* or waits for an answer, its page says why: see
[What each button does](#what-each-button-does).

![A task's page with made-up data: its status, links to a pull request and a tickets task, tabs for the report, findings, changes, tests, session output, attempts and brief, and under them the Accept, Send back and More buttons](images/task-page.png)

The picture shows another, made-up task, reviewed by Codex. Yours has a findings tab only if you chose a reviewer.

## 4. Check the test run

**A ready task is not a tested one.** *Ready to accept* is also what the page says when no test ran at all, with
`test` empty. After a run that failed, it says *Yours to judge: tests failed*. So open two tabs:

1. **Attempts** lists the newest first. Note the round of the newest *Development* or *Revision* entry: that is
   this round.
2. **Tests** must say **Passed** with **that same round**, then `python3 -m unittest -v`, `exit code 0` and the output,
   which ends in `OK`.

No **Tests** tab means that the deck ran no tests: set `test`, then send the task back with a note. An earlier round's
number, or *The deck kept no output of this run.* in place of the output, means that you are not looking at a run of
this round.

The number of tests proves nothing either. The agent may write three tests, or one test with three assertions, and a
test that asserts nothing passes too. Which cases are covered is in the diff.

## 5. Read the change

Open **Changes**. It must list `test_slug.py`, *modified*, and must **not** list `slug.py`. Click `test_slug.py` for a
read-only diff, and find each case in it, compared with the value it must give:

| Case | For example | Must give |
|---|---|---|
| An empty string | `slugify("")` | `""` |
| Leading and trailing spaces | `slugify("  Hello, World  ")` | `"hello-world"` |
| Repeated separators | `slugify("Hello,,  --  World")` | `"hello-world"` |

An agent wrote your change, so its names, strings and layout differ. This is one change that meets the prompt; with
it, the run says `Ran 4 tests`:

```diff
--- a/test_slug.py
+++ b/test_slug.py
@@ -6,6 +6,15 @@
 class SlugifyTest(unittest.TestCase):
     def test_words_are_joined_by_hyphens(self):
         self.assertEqual(slugify("Hello, World"), "hello-world")
+
+    def test_an_empty_string_gives_an_empty_slug(self):
+        self.assertEqual(slugify(""), "")
+
+    def test_leading_and_trailing_spaces_are_dropped(self):
+        self.assertEqual(slugify("  Hello, World  "), "hello-world")
+
+    def test_repeated_separators_give_one_hyphen(self):
+        self.assertEqual(slugify("Hello,,  --  World"), "hello-world")


 if __name__ == "__main__":
```

**Changes** compares the worktree, with anything not committed in it, against the commit the task started from. It is
the check of what is in the worktree now.

To inspect the branch the task works on, go to your `first-task` folder in a terminal. The task's files are in
`.claude/worktrees/deck-<id>`, where `<id>` is the task's number, on the branch its page shows. Put that branch in the
first line:

```sh
branch=deck/1-cover-three-slugify-cases
git worktree list
git diff --stat origin/main..."$branch"
git diff --exit-code origin/main..."$branch" -- slug.py && echo "slug.py has no net committed changes since the merge base"
```

The last line prints `slug.py has no net committed changes since the merge base`, or the change to it. These commands
see only what is committed on the branch, not an edit left in the worktree, so they do not replace **Changes**.

The task's page also has **Open worktree in new window…** under **More**, but do not use it in this walkthrough. VS Code trusts a
folder inside a trusted one too, and you trusted `first-task` in step 2, so the new window would not be in Restricted
Mode: your extensions could run what the agent wrote. The diffs in **Changes** are read-only.

**Report** is the agent's own account of the work. Read it, but it is not evidence: the test run and the diff are.
Its **Decisions** section lists the choices the agent made without asking you. Send the work back to change one.
Leave its **Create ticket and queue development** alone here, as it opens an issue on GitHub.

## 6. Stop here

The walkthrough is done when all four are true:

- **Tests** says **Passed** for this round, with `exit code 0`;
- **Changes** does not list `slug.py`;
- the diff of `test_slug.py` calls `slugify` for each of the three cases;
- each of those calls is compared with the value it must give.

On Windows, where there is no **Tests** tab, this takes the place of the first: your own `py -m unittest -v`, run in
the worktree after this round's session finished, ends in `OK`. Use it in place of the **Tests** line; the other three
are the same. Run it again after each new round.

If one is not, send the task back and say which. Nothing of the task is in the repository on GitHub yet: its branch and
commits are on your machine only. Do not press **Accept: open pull request** unless you want a pull request in your `first-task`
repository.

To clear up, choose **Reject, keep branch** under **More**, then **Remove** the project in **FinkyDeck: Settings**. You can then delete
the folder, and the repository on GitHub.

## What each button does

Each is a step of its own, and none leads to the next. The page shows at most two of them, the likeliest first, in one
row under its tabs. **More** beside them has the rest, with **Open worktree in new window…** and **Refresh**. A link to
a pull request, among the facts under the title, only opens it on GitHub.

| What | When | What happens |
|---|---|---|
| *Held* | The deck cannot go on, such as with an agent signed out or a label missing | Nothing runs. The page gives the reason, and most often the command that fixes it |
| **Retry** | On a held task, once you have fixed the cause | The task goes on from where it stopped. It keeps a finished session's work and a finished test run. A run that [its environment failed](workflows.md#when-the-environment-fails) is run again once a slot is free, with no session. A task held for [your push](getting-started.md#when-something-is-missing) is ready again, with no session. Otherwise a new session starts in the same worktree, and that is more use of the agent |
| **Send back** | On a ready task, or one held because the environment of its lint or test run failed | You say what to change. The note may be blank only when there are failed tests or findings to pass on. A new session works on the same branch, the tests run again and, if they pass, the reviewer reads it again. Then it comes back to you, whatever they show |
| **Reject, keep branch**, under **More** | Until there is a pull request | The task ends. Its session, or the lint run, tests or review under way, is stopped and its worktree removed, with anything not committed in it. A process that [cannot be stopped](workflows.md#rejecting-work-under-way) is named on the task; where it keeps the worktree from being removed, **Reject** answers with an error and the task keeps its slot. The branch stays on your machine, and nothing goes to GitHub |
| **Accept: open pull request** | On a ready task | After you confirm, the deck pushes the branch and opens a pull request, with the agent's report as its text. `main` does not change. Where only you can push the branch, as one that changes a GitHub Actions workflow, the task is held and names the `git push` to run |
| **Merge pull request** | Only once the pull request is open, as a second decision | After you confirm, the deck merges it into `main` on GitHub, or, where the repository allows auto-merge, has GitHub merge it once its required checks pass. Then the worktree and your local copy of the branch are removed. A pull request that changes a GitHub Actions workflow you merge on GitHub: the deck says so, and finishes the task once it is merged there |

## On Windows

The deck has no test sandbox on Windows, so it runs no `test` command there, and holds a task of a project that sets
one before it starts. You can run the task, but not finish step 4:

- **Step 1:** run the commands in Git Bash, which comes with Git for Windows, with `py` in place of `python3`.
- **Step 2:** leave `test` empty.
- **Step 3:** write `py -m unittest -v` in the prompt in place of `python3 -m unittest -v`.
- **Step 4:** there is no **Tests** tab, and *Ready to accept* says nothing about tests. Read the diff in step 5 first.
  Then run `py -m unittest -v` yourself in `.claude/worktrees/deck-<id>`. This runs what the agent wrote as you, with
  no sandbox, and it is your own check, not the deck's. [Step 6](#6-stop-here) says how it counts.
