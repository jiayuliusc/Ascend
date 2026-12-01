"""Message wording by persona. Extended from Tunnl's ``alerts/messages.py``.

In-session events (drifting/distracted/still_distracted/refocused) keep Tunnl's
wording. Accountability events are new: they speak about the *plan* rather than the
screen. Any persona missing an event falls back to ``base``.

Choice is deterministic per (event, seed) so the UI does not flicker between variants
on every refresh and tests are stable.
"""

from __future__ import annotations

import hashlib

PERSONAS: dict[str, dict[str, list[str]]] = {
    "base": {
        # in-session (Tunnl)
        "drifting": ["You're on {where}. Back to studying within {seconds}s."],
        "distracted": ["You're on {where}. Back to studying."],
        "still_distracted": ["Still on {where}."],
        "refocused": ["Back on track."],
        # accountability (plan level)
        "behind": ["you're {n} {word} behind this week. want to move a goal to next week?"],
        "slipping": ["{task} has slipped {n} {word}. study it next or move it so the plan can adjust."],
        "trimmed": ["your plan has been trimmed to a pace you can sustain. keep it steady."],
        "ready_to_complete": ["you've logged the full estimate for {task}. finish it with evidence of what you made."],
        "low_focus": ["focus was {pct}% this week. {where} took the most time. try a pomodoro next session."],
        "streak": ["{n}-day streak. keep it going with {task}."],
        "on_pace": ["you're on pace this week. keep the streak going."],
        "first": ["your next session is {task} on {when}. start whenever you're ready."],
        "idle": ["nothing scheduled right now. log any study you do and it still counts."],
    },
    "kind": {
        "drifting": ["Looks like you wandered to {where}. You have {seconds}s to head back 🙂"],
        "distracted": ["Hey, looks like you wandered to {where}. Want to head back? 🙂",
                       "Little detour to {where}! Let's get back to it."],
        "still_distracted": ["Still on {where}. You've got this, let's refocus."],
        "refocused": ["Nice, welcome back! 🎉"],
        "behind": ["you're {n} {word} behind this week, and that's okay. want to move one to next week?"],
        "slipping": ["{task} has been waiting {n} {word}. a short session today would get it moving 🙂"],
        "trimmed": ["i lightened your plan so it fits your real week. steady beats heroic."],
        "ready_to_complete": ["you've put the full time into {task}! wrap it up with what you made 🎉"],
        "low_focus": ["focus was {pct}% this week, mostly lost to {where}. a pomodoro might help 🙂"],
        "streak": ["{n} days in a row, nice! {task} is up next."],
        "on_pace": ["you're right on pace. proud of this week 🎉"],
        "first": ["first up: {task} on {when}. you've got this 🙂"],
    },
    "stern": {
        "drifting": ["What do you think you're doing? You have {seconds}s to close it."],
        "distracted": ["{where}? Really? Close it.", "That is not studying. Back to work."],
        "still_distracted": ["Still on {where}. Your exam won't study for itself."],
        "refocused": ["Good. Now, back to work."],
        "behind": ["{n} {word} behind. catch up tonight or move one, but decide now."],
        "slipping": ["{task} is {n} {word} overdue. do it next."],
        "trimmed": ["the plan was cut to what you actually do. now hit that, every week."],
        "ready_to_complete": ["{task}: time's logged. show the evidence and close it."],
        "low_focus": ["{pct}% focus. {where} is costing you. pomodoro, phone away."],
        "streak": ["{n} days. don't break it. {task} next."],
        "on_pace": ["on pace. don't get comfortable."],
        "first": ["{task}, {when}. be there."],
    },
}


def message(persona: str, event: str, seed: str = "", **fields) -> str:
    base = PERSONAS["base"]
    options = PERSONAS.get(persona, base).get(event) or base[event]
    index = int(hashlib.sha1(f"{event}:{seed}".encode()).hexdigest(), 16) % len(options)
    return options[index].format(**fields)


def plural(n: int, word: str) -> str:
    return word if n == 1 else word + "s"
