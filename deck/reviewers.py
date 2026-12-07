"""The agents that review finished work, behind one interface.

A reviewer reviews a task's commits in a fresh, read-only session, given a prompt that carries the task and
points it at the repository's own rules. It leaves its findings at `result`, in the shape tools.read_review
accepts, or a .error file beside it, and runs in a thread named for `result`, so tools.running tells whether
it is still going. A recheck is the same call on a revision, with a prompt that lists the earlier findings."""

from typing import Protocol

from . import tools


class Reviewer(Protocol):
    name: str

    def hold(self, cap):
        """Why a new review waits, such as a usage window at `cap` percent or more; None when it may start."""
        ...

    def start(self, cwd, result, prompt, settings, recheck=False, timeout=1800, pass_env=()):
        """Start a review of the commits in `cwd`. `settings` is the project's reviewer role (model, effort,
        recheck_effort), `recheck` says the prompt checks a revision against earlier findings, and
        `pass_env` names the project's own variables the session also gets."""
        ...


class Codex:
    name = "codex"

    def hold(self, cap):
        return tools.codex_hold(cap)

    def start(self, cwd, result, prompt, settings, recheck=False, timeout=1800, pass_env=()):
        effort = (recheck and settings.get("recheck_effort")) or settings.get("effort", "")
        tools.start_review(cwd, result, prompt, settings.get("model", ""), effort, timeout=timeout, pass_env=pass_env)


REVIEWERS: dict[str, Reviewer] = {"codex": Codex()}
FALLBACK = "codex"


def chosen(project):
    """The reviewer a project's reviewer role names, and the role's settings. A role naming an agent the deck
    has no reviewer for yet gets Codex on its own defaults: that agent's model and effort would fail Codex."""
    role = project.get("reviewer", {})
    named = role.get("agent", FALLBACK)
    return (REVIEWERS[named], role) if named in REVIEWERS else (REVIEWERS[FALLBACK], {})
