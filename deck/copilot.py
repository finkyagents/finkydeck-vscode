"""The Copilot CLI as a worker: each turn is one `copilot -p` run, and a later turn resumes Copilot's own session
by its id. Importing this module adds it to workers.WORKERS.

A turn's standard output is one JSON event per line (--output-format=json). The events the deck reads:
  session.start             data.sessionId: the session's own id; a resumed turn prints session.resume, with none
  assistant.message         data.content: what Copilot said, empty while it only calls tools
  session.usage_checkpoint  data.totalNanoAiu: the AI credits the session has used so far, over all its turns,
                            in nano AIU (10^9 to a credit)
  session.error             data.message: why a model call failed, such as a rate limit
  result                    sessionId and exitCode, last

Every option that takes a value is given it after "=", so an owner's answer that starts with "-" is still
the prompt, not a flag."""

import re

from . import tools, turns, workers

NANO = 10**9  # nano AIU to an AI credit
LEAST_CREDITS = 30  # the smallest --max-ai-credits Copilot takes
LIMITS = re.compile(r"rate limit|quota|AI credit|session limit", re.IGNORECASE)
# What a turn may do without asking, per permission mode. A -p run cannot ask, so it denies anything else:
# the modes with no entry read files and run only the commands Copilot knows to be read-only. auto asks the
# assisted-approval judge alone: Copilot ignores that flag where managed policy blocks it, and --allow-all-tools
# beside it would then allow every tool.
MODES = {"bypassPermissions": ("--allow-all",), "auto": ("--assisted-approval",), "acceptEdits": ("--allow-tool=write",)}


class Copilot(turns.Turns):
    """`copilot -p` with no question form, so a question for the owner ends the turn as its last words, and
    without its built-in MCP servers, which call GitHub as the signed-in owner."""

    name = "copilot"
    totals = True

    def command(self, prompt, mode, model, effort, add_dirs, settings, budget=None):
        if add_dirs:  # Claude's settings file keeps them read-only; Copilot reads no such file
            raise tools.Hold("add_dirs: Copilot cannot be kept from writing in those folders, so the deck gives it "
                             "none; empty add_dirs to run this project's tasks on Copilot")
        if why := self.short(budget):
            raise tools.Hold(why)
        return [self.name, f"--prompt={prompt}", "--output-format=json", "--no-ask-user", "--disable-builtin-mcps",
                *MODES.get(mode, ()), *([f"--model={model}"] if model else []),
                *([f"--reasoning-effort={effort}"] if effort else []),
                *([f"--max-ai-credits={int(budget)}"] if budget is not None else [])]

    def short(self, budget):
        if budget is None or budget >= LEAST_CREDITS:
            return None
        # Copilot would take its least instead, and could spend past the cap before the deck reads a checkpoint.
        return (f"Only {budget:g} AI credits are left of this task's cap, and Copilot takes at least {LEAST_CREDITS} "
                f"for a session: raise agents.copilot.cap by {LEAST_CREDITS - budget:g} to go on")

    def resume(self, own, prompt, mode, model, effort, add_dirs, settings, budget=None):
        return [*self.command(prompt, mode, model, effort, add_dirs, settings, budget), f"--session-id={own}"]

    def reopen(self, own):
        raise tools.Hold("The deck does not attach to a Copilot session yet")

    def own_session(self, events):
        started = next((event.get("data") or {} for event in events if event.get("type") == "session.start"), {})
        ended = next((event for event in reversed(events) if event.get("type") == "result"), {})
        return started.get("sessionId") or ended.get("sessionId") or ""

    def ended(self, events, code):
        if not code:
            return "done", ""
        errors = [message for event in events if event.get("type") == "session.error"
                  and isinstance(message := (event.get("data") or {}).get("message"), str)]
        if errors and LIMITS.search(errors[-1]):
            return "limited", errors[-1]
        return "failed", errors[-1] if errors else f"Copilot ended with exit status {code}"

    def said(self, events):
        return next((content for event in reversed(events) if event.get("type") == "assistant.message"
                     and isinstance(content := (event.get("data") or {}).get("content"), str) and content.strip()), "")

    def used(self, events):
        """The AI credits the session had used by the turn's last checkpoint."""
        totals = [total for event in events if event.get("type") == "session.usage_checkpoint"
                  and isinstance(total := (event.get("data") or {}).get("totalNanoAiu"), int) and not isinstance(total, bool)]
        return max(totals, default=0) / NANO


workers.WORKERS["copilot"] = Copilot()
