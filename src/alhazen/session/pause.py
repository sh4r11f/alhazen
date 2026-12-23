"""The pause screen: what the experimenter can do, listed on the display.

A paused session used to show one line of text naming three keys. That line
was written when three keys were all there was; a session now also has a
reward pump, a curriculum whose stage can be moved, and an eye tracker that
can be recalibrated, and none of those appeared on it. An experimenter who
cannot see that a control exists does not use it — so the pause screen is
built from what this session actually has wired, and says so.

Two groups, because they answer two different questions:

- **now** — the keys the pause screen itself accepts. Press one and something
  happens immediately.
- **during a trial** — the live command keys, shown as reference. They do
  nothing while paused, and the screen says so rather than listing them as if
  they were options. They are here because the pause screen is the one moment
  in a session when somebody has time to read, and "what was the key for a
  manual reward again?" is the question they most often have.

Both groups are derived from the real keymap (`core.commands.DEFAULT_KEYMAP`)
rather than written out again here, so a rig that rebinds a key sees its own
binding on screen. A menu that can disagree with the keyboard is worse than no
menu, because it is believed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from alhazen.core.commands import DEFAULT_KEYMAP, Command

log = logging.getLogger(__name__)

# Orange, in PsychoPy's -1..1 RGB space (0-1 value v maps to 2v-1). Roughly
# #FF9426. The pause screen is the one screen that must never be mistaken for
# a running session at a glance across the room — a session is grey on grey,
# so the pause is warm and saturated. It is also not red: red is for a fault,
# and most pauses are the experimenter choosing to pause.
PAUSE_COLOR = (1.0, 0.16, -0.70)

# The fault case, for a pause nobody asked for (a reward failure). Same screen,
# same keys, different heading and colour, because "the pump did not fire" and
# "I pressed P" want different reactions from whoever looks up.
FAULT_COLOR = (1.0, -0.30, -0.55)
# The between-block break: the terminal green the instructions are drawn in,
# because a rest is the session talking, not the session stopping - and a
# subject looking at the screen during a break must not be looking at the
# colour that means something went wrong.
REST_COLOR = (-0.20, 0.90, 0.10)
# A warning: something to look at and decide on, such as a validation over its
# limit, that the experimenter may accept and resume on. Amber, yellower than
# the pause's orange and well clear of the fault's red, so it reads as "decide"
# rather than "stopped".
WARNING_COLOR = (1.0, 0.62, -0.85)

# The key text of the two rows every menu has. They are labels for a person,
# not key names (the keyboard reports "space", "q" and "escape"), so
# PauseMenu.action_for_key maps the real names onto them; named once here so
# the row and that mapping cannot drift apart.
RESUME_ROW_KEY = "SPACE"
QUIT_ROW_KEY = "Q or ESC"
# What the resume row says on a pause whose resume validates the eye tracker
# first (a block break under BlockConfig.validate_after_break): what follows
# SPACE there is a walk of targets, not the next trial, and the subject has
# to be ready for it.
RESUME_AFTER_VALIDATION = "validate the calibration, then resume"


@dataclass(frozen=True)
class MenuItem:
    """One row: the key to press, what it does, and the action it triggers.

    ``action`` is empty for a reference row — a key that is real but does
    nothing from the pause screen.
    """

    key: str
    label: str
    action: str = ""


@dataclass(frozen=True)
class PauseMenu:
    title: str
    subtitle: str
    now: list[MenuItem]
    in_trial: list[MenuItem] = field(default_factory=list)
    color: tuple[float, float, float] = PAUSE_COLOR

    def actions(self) -> dict[str, str]:
        """Key -> action, for the polling loop. Reference rows are excluded,
        so a key that is only listed can never trigger anything."""
        return {item.key: item.action for item in self.now if item.action}

    def action_for_key(self, key: str) -> str | None:
        """The action a raw key name (as the keyboard reports it: "q",
        "escape", "space", "c") selects on this menu, or None.

        The one place a key press is turned into a menu choice. Every pause
        loop asks it — the blocking keyboard loop (run_pause_menu), and the
        runner's polling loops for a rest that can time out and for a pause
        with the live monitor on — so a key cannot mean one thing on one path
        and another on the next. There used to be two copies of this mapping,
        and a comment claiming there was one.

        Two rows print a label rather than a key name, so their real names are
        mapped here: Q and ESC share the quit row, and the resume row says
        SPACE. Every other row matches its key text case-insensitively, which
        is what lets a rebound key work without the pause screen and the
        keyboard drifting apart — compared both as the name the keyboard
        reports and as that name's printed label (``key_label``), because a
        row prints the label: PsychoPy reports ``]`` as "bracketright", and
        the promote row, which says "]", never matched it. Only rows with an
        action count (``actions``), so a reference row can never be selected.
        """
        spellings = {key.lower(), key_label(key.lower()).lower()}
        for row_key, action in self.actions().items():
            if spellings.intersection(row_key.lower().split(" or ")):
                return action
        return None

    def render(self) -> str:
        """The menu as the block of text a display draws.

        Keys are padded to a common width so the labels line up in a column;
        an unaligned list of eight keys reads as a paragraph, and the point of
        the screen is that it can be scanned in a second.
        """
        rows = [item for item in (*self.now, *self.in_trial) if item.key]
        width = max((len(item.key) for item in rows), default=0)
        lines = [self.subtitle, ""] if self.subtitle else []
        lines += [f"{item.key:<{width}}   {item.label}" for item in self.now]
        if self.in_trial:
            lines += ["", "during a trial (not now)"]
            lines += [f"{item.key:<{width}}   {item.label}" for item in self.in_trial]
        return "\n".join(lines)


# How a key is spelled on screen. PsychoPy names keys the way pyglet does,
# which is right for code and wrong for a person reading a menu across a room.
KEY_LABELS = {
    "space": "SPACE",
    "escape": "ESC",
    "bracketright": "]",
    "bracketleft": "[",
    "ctrl+c": "CTRL-C",
}


def key_label(key: str) -> str:
    """A key name as it should appear on screen."""
    if key in KEY_LABELS:
        return KEY_LABELS[key]
    return "+".join(KEY_LABELS.get(part, part.upper()) for part in key.split("+"))


def command_labels(keymap: Mapping[str, Command]) -> dict[Command, str]:
    labels: dict[Command, list[str]] = {}
    for key, command in keymap.items():
        label = key_label(key)
        if label not in labels.setdefault(command, []):
            labels[command].append(label)
    return {command: " or ".join(items) for command, items in labels.items()}


def command_key_help(keymap: Mapping[str, Command]) -> str:
    return "\n".join(
        f"  {label}: {COMMAND_LABELS[command]}" for command, label in command_labels(keymap).items()
    )


# What each live command does, in the experimenter's words rather than the
# enum's. Keyed by Command so a rebound key still gets the right description.
COMMAND_LABELS = {
    Command.SKIP_TRIAL: "abandon this trial and go to the next",
    Command.PAUSE: "pause",
    Command.CALIBRATE: "recalibrate the eye tracker (only while paused)",
    Command.QUIT: "end the session (data so far is saved)",
    Command.MANUAL_REWARD: "deliver one reward now",
    Command.PROMOTE_STAGE: "move the subject up a training stage",
    Command.DEMOTE_STAGE: "move the subject down a training stage",
    Command.HOLD_STAGE: "hold the training stage where it is",
}

# Which session component each live command needs to do anything. A key whose
# component is absent is not listed at all: an experimenter who presses a
# listed key and gets nothing cannot tell whether the key or the pump is
# broken, and will spend the session's break finding out.
COMMAND_NEEDS: dict[Command, str | None] = {
    Command.SKIP_TRIAL: None,  # always available
    Command.MANUAL_REWARD: "reward",
    Command.PROMOTE_STAGE: "training",
    Command.DEMOTE_STAGE: "training",
    Command.HOLD_STAGE: "training",
}

# The pause-screen action each live command duplicates, where it has one. A
# command already in the "now" group is not listed twice: same key, same
# effect, and two rows would suggest the two presses differ.
COMMAND_ACTIONS = {
    Command.MANUAL_REWARD: "manual_reward",
    Command.PROMOTE_STAGE: "promote_stage",
    Command.DEMOTE_STAGE: "demote_stage",
    Command.HOLD_STAGE: "hold_stage",
}

# Listed in this order when they survive both filters. PAUSE never appears —
# you are reading this because you pressed it — and in a default session the
# two filters leave exactly one row: ESC. That row is the most useful line on
# the screen, because ESC means two different things a second apart (end the
# session from here, abandon one trial from a trial) and nothing else says so.
IN_TRIAL_COMMANDS = (
    Command.SKIP_TRIAL,
    Command.MANUAL_REWARD,
    Command.PROMOTE_STAGE,
    Command.DEMOTE_STAGE,
    Command.HOLD_STAGE,
)


# The reward row while the reward queue is latched (QueuedReward.latched).
REWARD_FAULT_RESET_ROW = (
    "RESET the reward fault — only after inspecting the valve and line "
    "(delivers nothing; R again then delivers one reward)"
)


def free_menu_key(preferred: str, used: set[str]) -> str:
    return next(
        (
            key
            for key in (preferred, "TAB", "RETURN", *(f"F{n}" for n in range(1, 25)), *"0123456789")
            if key not in used
        ),
        preferred,
    )


def instructions_start_key(quit_keys: tuple[str, ...]) -> str:
    return free_menu_key("SPACE", {key_label(key) for key in quit_keys}).lower()


def build_pause_menu(
    *,
    has_tracker: bool = False,
    has_reward: bool = False,
    has_training: bool = False,
    has_live_monitor: bool = False,
    fault: str | None = None,
    rest: str | None = None,
    warning: str | None = None,
    keymap: Mapping[str, Command] | None = None,
    resumes_in_s: float | None = None,
    resume_validates: bool = False,
    reward_fault: bool = False,
) -> PauseMenu:
    """The menu for THIS session — only the controls it actually has.

    A rig with no pump does not list a reward key, and a session with no
    curriculum does not list the stage keys, for the reason in COMMAND_NEEDS.
    Same for calibration without a tracker.

    ``fault`` turns this into the involuntary-pause screen: a different colour
    and a heading naming what went wrong, with the same controls underneath —
    whoever looks up needs to know why the session stopped before they need to
    know which key resumes it. ``rest`` is the scheduled break between blocks,
    headed with how far the session has got and drawn in its own colour, so a
    subject resting is never looking at the screen a fault puts up.
    ``warning`` heads the menu with something to decide rather than a fault,
    such as a validation over its limit, in its own amber and with every
    control kept: resuming on it is allowed, and is the experimenter's call.
    A pause has one heading, so a warning comes without a fault or a rest.
    ``resume_validates`` is a pause whose resume validates the eye tracker's
    calibration first (a block break under ``validate_after_break``), and
    its SPACE row says so; it needs a tracker to validate.
    ``reward_fault`` is a pause while the reward queue is latched: the
    reward row is then the operator's reset, and says so.
    """
    if resume_validates and not has_tracker:
        raise ValueError("a pause can validate before resuming only with an eye tracker wired")
    keymap = DEFAULT_KEYMAP if keymap is None else keymap
    custom = keymap != DEFAULT_KEYMAP
    bindings = command_labels(keymap)
    present = {"reward": has_reward, "training": has_training}
    # Fixed menu choices use another key if an enabled command already uses it here.
    used = {
        part
        for command, label in bindings.items()
        if command is Command.QUIT
        or (has_tracker and command is Command.CALIBRATE)
        or (command in COMMAND_ACTIONS and present.get(COMMAND_NEEDS.get(command) or "", False))
        for part in label.split(" or ")
    }

    def choice(preferred: str) -> str:
        key = free_menu_key(preferred, used)
        used.add(key)
        return key

    def offer(command: Command, label: str, action: str) -> list[MenuItem]:
        return [MenuItem(bindings[command], label, action)] if command in bindings else []

    # Same key and same action either way: only what the row promises
    # changes, because the pause controller runs the validation when the
    # resume action arrives (session/pause_control.py).
    resume_label = RESUME_AFTER_VALIDATION if resume_validates else "resume"
    resume = MenuItem(choice(RESUME_ROW_KEY), resume_label, "resume")
    now: list[MenuItem] = []
    if has_tracker:
        # The three eye-tracker procedures (session/eyetracker.py). Listed
        # together because they are chosen together: a validation that fails
        # is answered with a recalibration, a small offset with a drift
        # correction, and the experimenter picks between them here.
        now += offer(Command.CALIBRATE, "recalibrate the eye tracker", "calibrate")
        now += [
            MenuItem(choice("V"), "validate the calibration", "validate"),
            MenuItem(choice("D"), "drift-correct the eye tracker", "drift_correct"),
        ]
    if has_reward:
        # While the reward queue is latched by an uncertain fault, this row
        # is the operator's reset and delivers nothing; once reset it is the
        # manual reward again (session/pause_control.py).
        reward_label = REWARD_FAULT_RESET_ROW if reward_fault else "deliver one reward"
        if custom and reward_fault:
            reward_label = REWARD_FAULT_RESET_ROW.replace("R again", "the same key again")
        now += offer(Command.MANUAL_REWARD, reward_label, "manual_reward")
    if has_training:
        now += offer(Command.PROMOTE_STAGE, "move up a training stage", "promote_stage")
        now += offer(Command.DEMOTE_STAGE, "move down a training stage", "demote_stage")
        now += offer(Command.HOLD_STAGE, "hold the training stage", "hold_stage")
    if custom:
        now += offer(Command.QUIT, "end the session (data so far is saved)", "quit")
    else:
        now.append(MenuItem(QUIT_ROW_KEY, "end the session (data so far is saved)", "quit"))
    now.insert(0, resume)

    # The live keys, read out of the map so a rebind shows up here, minus the
    # ones this session cannot act on and the ones already offered above.
    offered = {item.action for item in now}
    in_trial = []
    for command in IN_TRIAL_COMMANDS:
        needs = COMMAND_NEEDS[command]
        if command not in bindings:
            continue  # this rig's keymap does not bind it at all
        if needs is not None and not present[needs]:
            continue  # the component it acts on is not in this session
        if COMMAND_ACTIONS.get(command) in offered:
            continue  # already a row in the "now" group
        in_trial.append(MenuItem(bindings[command], COMMAND_LABELS[command]))
    if custom:
        in_trial.extend(
            MenuItem(bindings[command], COMMAND_LABELS[command])
            for command in (Command.PAUSE, Command.QUIT)
            if command in bindings
        )

    if fault is not None and rest is not None:
        raise ValueError("a pause is a fault or a rest, not both")
    if warning is not None and (fault is not None or rest is not None):
        raise ValueError("a warning heads its own pause, without a fault or a rest")
    subtitle = "the session is paused — nothing is being recorded"
    if rest is not None:
        subtitle = (
            f"between blocks — nothing is being recorded; {now[0].key} when the subject is ready"
        )
        if resumes_in_s is not None:
            # A simulation's rest times out (session/pause_control.py), and whoever
            # is watching the screen should know it will not wait for them.
            subtitle += (
                f"\nsimulation: resumes by itself in {resumes_in_s:g} s unless a key is pressed"
            )
    if has_live_monitor:
        subtitle += "\nthe live monitor's buttons are live too"
    return PauseMenu(
        title=fault or warning or rest or "PAUSED",
        subtitle=subtitle,
        now=now,
        in_trial=in_trial,
        color=(
            FAULT_COLOR
            if fault
            else WARNING_COLOR
            if warning
            else REST_COLOR
            if rest
            else PAUSE_COLOR
        ),
    )


def run_pause_menu(
    menu: PauseMenu,
    show: Callable[[PauseMenu], None],
    raw_keys: Callable[[], list[str]],
    wait: Callable[[float], None],
    confirm_quit: Callable[[], bool] | None = None,
) -> str:
    """Draw the menu and block until the experimenter picks something.

    Returns the chosen action ("resume", "quit", "calibrate", ...). The caller
    decides what each one means; this only reads the keyboard, so the same
    loop serves a rig, a test with a scripted key source, and the live monitor
    path.

    ``confirm_quit`` (``QuitConfirmation.ask``, wired for a rig with somebody
    at the keyboard) is asked before a quit key is taken: "quit" is returned
    only once it is confirmed, and a quit that is not confirmed brings the
    menu back.

    The short wait keeps an idle pause from spinning a core — a session can
    sit here for minutes while somebody fetches the experimenter.
    """
    show(menu)
    while True:
        for key in raw_keys():
            # The menu's own key mapping, the one the runner's polling loops
            # use too (PauseMenu.action_for_key).
            action = menu.action_for_key(key)
            if action == "quit" and confirm_quit is not None and not confirm_quit():
                show(menu)
                break
            if action is not None:
                return action
        wait(0.01)


# The screen a quit key brings up first, on the subject's display: a session
# ends on a second ESC, never on one key pressed in passing. Red, the fault's
# colour: what follows ESC here cannot be undone.
QUIT_CONFIRM_TITLE = "QUIT THE SESSION?"
QUIT_CONFIRM_BODY = (
    "Press ESC again to quit. The data recorded so far is saved.\n\nAny other key goes back."
)
QUIT_CONFIRM_KEY = "escape"
QUIT_CONFIRM_COLOR = FAULT_COLOR
# Keys arriving this soon after the question appears are dropped: a held ESC
# (key repeat), or a double press made before anybody read the question, must
# not answer it.
QUIT_CONFIRM_ARMING_S = 0.3


@dataclass
class QuitConfirmation:
    """The question a quit key asks before the session ends: a second ESC
    quits, any other key goes back to the screen it was pressed on.

    Built for a rig with somebody at the keyboard (session/builder.py) and
    asked wherever a key quits: the pause menu, the instructions screen and
    the calibration request before trial 1. The live monitor's Quit asks on
    the page instead, so a command from the page is never asked again here.

    Every answer is on the record: a QUIT_CONFIRMATION session event
    (``emit``, wired by the session runner) and a line in the log. ``on_ask``
    (also the runner's) tells the live monitor the question is up, so the
    operator watching the page knows why the session is waiting.
    """

    show: Callable[[str, str], None]
    raw_keys: Callable[[], list[str]]
    wait: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.monotonic
    emit: Callable[[str, dict[str, Any]], None] | None = None
    on_ask: Callable[[str], None] | None = None
    quit_keys: tuple[str, ...] = (QUIT_CONFIRM_KEY,)

    @property
    def keys_label(self) -> str:
        return " or ".join(key_label(key) for key in self.quit_keys)

    def ask(self, where: str, redraw: Callable[[], None] | None = None) -> bool:
        """Show the question and wait for the next key: True to quit (ESC),
        False to go back. ``where`` names the screen the quit key was pressed
        on (for the record); ``redraw`` puts it back after a False — the
        pause menu redraws itself."""
        self.raw_keys()  # whatever is buffered was pressed before the question
        self.show(QUIT_CONFIRM_TITLE, QUIT_CONFIRM_BODY.replace("ESC", self.keys_label))
        if self.on_ask is not None:
            self.on_ask(where)
        armed_at = self.now() + QUIT_CONFIRM_ARMING_S
        while True:
            keys = self.raw_keys()
            if keys and self.now() >= armed_at:
                key = keys[0].lower()
                break
            self.wait(0.01)
        confirmed = key in self.quit_keys
        log.info(
            "quit at %s %s (key %s)",
            where,
            "confirmed" if confirmed else "not confirmed; going back",
            key,
        )
        if self.emit is not None:
            self.emit("QUIT_CONFIRMATION", {"where": where, "quit": confirmed, "key": key})
        if not confirmed and redraw is not None:
            redraw()
        return confirmed
