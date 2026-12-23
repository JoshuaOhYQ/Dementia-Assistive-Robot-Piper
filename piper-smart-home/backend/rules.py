"""PIPER backend — the home-monitoring branch.

These are the automatic behaviours from section 3.2 of the report: the things
PIPER does when nobody is talking to it and nobody has fallen. They live in the
backend rather than the ESP32 because they need the clock and the diary.

The engine is deliberately a plain polled state machine, one pass per tick, to
match the report's single-loop design. Each rule is independent and each one
logs what it did and why.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime

import config
from diary import Diary
from smart_home import SmartHome


def _span(seconds: int) -> str:
    """'20 min' for real use, '60 s' for a quick bench test."""
    return f"{seconds // 60} min" if seconds >= 120 else f"{seconds} s"


log = logging.getLogger("piper.rules")


class RuleEngine:
    def __init__(self, home: SmartHome, diary: Diary, speak=None, alert=None):
        self.home = home
        self.diary = diary
        self.speak = speak or (lambda text: log.info("SPEAK: %s", text))
        self.alert = alert or (lambda text: log.warning("TELEGRAM: %s", text))

        self._empty_since: float | None = None      # living room empty since
        self._prev_occupied: bool = False           # for detecting "someone just arrived"
        self._night_light_on_by_rule = False
        self._stove_warned = False
        self.hold_lights = lambda: False            # True during a fall alert: lights stay on

    # -- helpers -----------------------------------------------------------

    def _is_night(self, now: datetime | None = None) -> bool:
        h = (now or datetime.now()).hour
        s, e = config.RULES["night_start_hour"], config.RULES["night_end_hour"]
        return h >= s or h < e          # spans midnight

    def _occupied(self) -> bool | None:
        v = self.home.sensors.get("living_occupancy", {}).get("value")
        return None if v is None else bool(v)

    def _stove_seconds(self) -> int:
        """Seconds the stove has been on with nobody in the kitchen.

        The house board sends this as stove_unattended_seconds (it restarts
        whenever the IR sensor sees someone). Older firmware only sends
        stove_on_seconds, which is used instead."""
        alone = self.home.sensors.get("stove_unattended_seconds", {}).get("value")
        if alone is not None:
            return int(alone)
        return int(self.home.sensors.get("stove_on_seconds", {}).get("value", 0))

    # -- the tick ----------------------------------------------------------

    def tick(self, now: datetime | None = None):
        """Call this once every few seconds from the idle branch of the main loop."""
        if not self.home.house_online:
            return

        occ = self._occupied()
        if occ is None:
            return                       # no occupancy data yet, do nothing

        # keep the "how long has the room been empty" timer
        if occ:
            self._empty_since = None
        elif self._empty_since is None:
            self._empty_since = time.time()

        just_arrived = occ and not self._prev_occupied
        self._prev_occupied = occ

        self._rule_night_path_light(occ, just_arrived, now)
        self._rule_unattended_stove(occ)
        self._rule_empty_room_light(occ)

    # -- rule 1: light the way at night ------------------------------------

    def _rule_night_path_light(self, occupied: bool, just_arrived: bool, now=None):
        light = self.home.states["living_light"]
        # Fire only on the MOMENT someone appears (getting out of bed, walking
        # in) — not continuously while they are there. Otherwise, if the person
        # says "turn the light off" at night while sitting in the room, the rule
        # switches it straight back on five seconds later and fights them.
        if just_arrived and self._is_night(now) and light.state == "off":
            ok, _ = self.home.command("living_light", "on", source="rule")
            if ok:
                self._night_light_on_by_rule = True
                self.diary.log("living_light", "on (night path lighting)", source="rule")
                log.info("RULE night path lighting: living_light ON")

        elif (self._night_light_on_by_rule and not occupied
              and self._empty_since
              and time.time() - self._empty_since > config.RULES["night_light_auto_off_s"]):
            ok, _ = self.home.command("living_light", "off", source="rule")
            if ok:
                self._night_light_on_by_rule = False
                self.diary.log("living_light", "off (auto, room empty)", source="rule")

    # -- rule 2: the stove ---------------------------------------------------

    def _rule_unattended_stove(self, occupied: bool):
        stove = self.home.states["stove"]
        if stove.state != "on":
            self._stove_warned = False
            return

        on_for = self._stove_seconds()

        if occupied:
            # Someone is cooking. Reset the warning so it fires from scratch if
            # they walk away later.
            self._stove_warned = False
            return

        if on_for >= config.RULES["stove_cutoff_after_s"]:
            ok, _ = self.home.command("stove", "off", source="rule")
            self.diary.log("stove", f"cut off automatically after {_span(on_for)}", source="rule")
            self.alert(f"PIPER: the stove was left on for {_span(on_for)} with "
                       f"nobody in the kitchen. It has been switched off automatically.")
            self.speak("I have turned the stove off for you, it was left on for a while.")
            log.warning("RULE stove cutoff after %ss (published=%s)", on_for, ok)

        elif on_for >= config.RULES["stove_warn_after_s"] and not self._stove_warned:
            self._stove_warned = True
            self.diary.log("stove", f"warning, on {_span(on_for)} unattended", source="rule")
            self.speak("The stove has been on for a while and nobody is in the kitchen. "
                       "Please check it, and turn it off with the knob if you've finished. "
                       "If it stays on, I'll switch it off for safety.")
            log.info("RULE stove warning at %ss", on_for)

    # -- rule 3: light left on in an empty room ------------------------------

    def _rule_empty_room_light(self, occupied: bool):
        if occupied or self._empty_since is None:
            return
        if self._night_light_on_by_rule or self.hold_lights():
            return                       # rule 1 (or a fall alert) owns the light right now
        light = self.home.states["living_light"]
        # Count from the later of "room became empty" and "light was switched on".
        # Otherwise a light switched on by voice (or by a fall) after 10 quiet
        # minutes was switched off again at the next tick, 5 s later.
        empty_for = time.time() - max(self._empty_since, light.changed_at)
        if light.state == "on" and empty_for > config.RULES["empty_room_light_off_s"]:
            ok, _ = self.home.command("living_light", "off", source="rule")
            if ok:
                self.diary.log("living_light", f"off (empty {int(empty_for//60)} min)",
                               source="rule")
                log.info("RULE empty-room light off after %.0fs", empty_for)
