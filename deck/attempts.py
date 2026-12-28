"""The history of a task's attempts, in task["attempts"], oldest first: one entry for each session or review the deck
started, with what it asked for and where that came from, as it was then, and one for each review it skipped. What an
attempt ran on is `observed`, set from evidence of that attempt alone; without it, it is unknown. Nothing here decides
what runs next.

An entry may also carry `profile` and `override`, each a few words, and `escalation`: {by, reason, usage, previous,
requested}, the last two a {model, effort}. They are shown when they are there."""

import time

from . import redact, workers

STAGES = {"research": "Research", "decision": "Decision", "spec": "Spec", "tickets": "Tickets", "dev": "Development",
          "command": "Command", "revise": "Revision", "fix": "Check fix", "resolve": "Conflict resolution",
          "review": "Review", "recheck": "Recheck"}
LIVE = {"worker": "working", "reviewer": "reviewing"}  # the state a task is in while a role's attempt runs


def begin(task, role, agent, stage, model, effort, **more):
    """Add an attempt that started. `model` and `effort` are each (what was asked for, the setting it came from)."""
    asked = {"model": model[0], "effort": effort[0],
             "source": {"model": model[1] if model[0] else "", "effort": effort[1] if effort[0] else ""}}
    add(task, {"role": role, "agent": agent, "stage": stage} | asked | more)


def skip(task, why):
    """Add the review a round did not get."""
    add(task, {"role": "reviewer", "agent": "", "stage": "review", "skipped": why})


def add(task, attempt):
    task.setdefault("attempts", []).append(attempt | {"round": task["round"], "at": time.time()})


def latest(task, role):
    """The role's last attempt, None when it has none."""
    return next((item for item in reversed(task.get("attempts") or []) if item.get("role") == role), None)


def note(attempt, ran):
    """Keep what an attempt was seen to run on; a reading that shows nothing leaves an earlier one."""
    if attempt and ran and (ran.get("main") or ran.get("helpers")):
        attempt["observed"] = ran


def choice(asked, default="the default model"):
    model, effort = asked.get("model"), asked.get("effort")
    return f"{model or default} at {f'{effort} effort' if effort else 'its default effort'}"


def seen(ran):
    return ", then ".join(item["model"] + (f" at {item['effort']} effort" if item["effort"] else " (effort unknown)") for item in ran)


def title(attempt):
    agent = attempt.get("agent")
    return f"{STAGES.get(attempt['stage'], attempt['stage'])}, round {attempt['round']}" + (f", {workers.label(agent)}" if agent else "")


def requested(attempt):
    return choice(attempt, f"{workers.label(attempt.get('agent'))}'s default model")


def observed(task, attempt):
    if main := (attempt.get("observed") or {}).get("main"):
        return seen(main)
    running = attempt is latest(task, attempt["role"]) and task["state"] == LIVE[attempt["role"]] and not task.get("review_hold")
    return "not known until it ends" if running else "unknown"


def escalated(how):
    """An escalation in words: who chose it, from what to what, why, and what it used."""
    before, after = how.get("previous"), how.get("requested")
    return "; ".join(filter(None, (
        ", ".join(filter(None, (how.get("by"), f"from {choice(before)} to {choice(after)}" if before and after else ""))),
        how.get("reason"), how.get("usage") and f"usage {how['usage']}")))


def unrecorded(task):
    """The request of a task's last session, as an attempt, when its worker started before attempts were kept and none
    has started since; else None."""
    if latest(task, "worker") or not (task.get("model") or task.get("effort")):
        return None
    return {"role": "worker", "agent": workers.named(task.get("worker", "")).name, "at": task.get("launched"),
            "model": task.get("model", ""), "effort": task.get("effort", "")}


def facts(task, attempt):
    """What to show of an attempt, as [label, text] pairs."""
    if attempt.get("skipped"):
        return [["Skipped", attempt["skipped"]]]
    source = ", ".join(f"{field} from {name}" for field, name in (attempt.get("source") or {}).items() if name)
    helpers = "; ".join((item["role"] or "helper") + (f" ({item['sessions']} sessions)" if item["sessions"] > 1 else "") + f": {seen(item['ran'])}"
                        for item in (attempt.get("observed") or {}).get("helpers") or [])
    found = [["Requested", requested(attempt)], ["Source", source], ["Observed", observed(task, attempt)], ["Helpers", helpers],
             ["Profile", attempt.get("profile")], ["Task override", attempt.get("override")],
             ["Escalation", escalated(attempt.get("escalation") or {})]]
    return [[label, redact.redact(str(text))] for label, text in found if text]


def view(task):
    """The attempts for the task's page, newest first."""
    kept = ("role", "agent", "stage", "round", "at", "model", "effort", "source", "observed", "skipped")
    found = [{key: item.get(key) for key in kept} | {"title": title(item), "facts": facts(task, item)}
             for item in reversed(task.get("attempts") or [])]
    if last := unrecorded(task):
        found.append({key: last.get(key) for key in kept} | {
            "title": f"Session from before attempts were kept, {workers.label(last['agent'])}",
            "facts": [["Requested", redact.redact(requested(last))], ["Observed", "unknown"]]})
    return found


def glance(task, skipped=True):
    """A line for each role's latest attempt, and the request of a worker that started before attempts were kept.
    With `skipped` False, a review that was skipped gets no line."""
    found = []
    for attempt in filter(None, (latest(task, role) for role in LIVE)):
        if attempt.get("skipped") and not skipped:
            continue
        said = f"skipped, {attempt['skipped']}" if attempt.get("skipped") else f"requested {requested(attempt)}; observed {observed(task, attempt)}"
        found.append(f"{title(attempt)}: {said}")
    if last := unrecorded(task):
        found.insert(0, f"Requested {requested(last)}; what it ran on was not recorded")
    return found
