"""What counts as broken, for the warning button in the top bar: this TV's speaker (the
bundled Sendspin daemon) stopped or keeps stopping, Music Assistant can't be reached or
refused the token, or this TV's player is missing from Music Assistant. A speaker held off
while a video app is in front is none of these. Qt-free."""

from __future__ import annotations

from dataclasses import dataclass

from couchside.core.connection import ConnState

# shown as soon as they are seen; the rest only once they have lasted (a reconnect, or the
# speaker starting up, is not a problem)
AT_ONCE = {"speaker-crashing"}

# After a video app lets go of the speaker it comes back within a few seconds when it dials
# Music Assistant itself. When it can't (no address known, or no server answers it for 20
# seconds and it falls back to listening), Music Assistant takes 15 to 25 seconds more to
# find it, or about 50 when the supervisor's watchdog has to announce it a second time.
# The player being missing for that long is the speaker coming back, not a problem.
RETURNING = 60.0


@dataclass(frozen=True)
class Problem:
    id: str
    message: str


def supervisor_outdated(status: dict | None, running: bool, build: str) -> bool:
    """A supervisor runs, but from another build (or one too old to say which)."""
    return running and (status is None or status.get("build") != build)


def speaker_held(status: dict | None) -> bool:
    """The supervisor keeps the speaker off while a video app is in front: not a fault."""
    return bool(status) and status.get("state") == "held"


def diagnose(*, status: dict | None, running: bool, conn: ConnState, local_player: bool,
             has_token: bool) -> list[Problem]:
    out = []
    if not running:
        out.append(Problem("speaker-stopped", "This TV's speaker isn't running"))
    elif status and status.get("state") == "restarting":
        code = status.get("exit_code")
        out.append(Problem("speaker-crashing", "This TV's speaker keeps stopping"
                           + (f" (exit code {code})" if code is not None else "")))
    if conn in (ConnState.NO_SERVER, ConnState.RECONNECTING):
        out.append(Problem("server", "Can't reach Music Assistant"))
    elif conn is ConnState.AUTH_FAILED and has_token:
        out.append(Problem("login", "Music Assistant refused the token"))
    elif conn is ConnState.CONNECTED and not local_player and not out and not speaker_held(status):
        out.append(Problem("player-missing", "This TV's speaker isn't in Music Assistant"))
    return out


class ProblemWatch:
    """Problems as they should be shown: each from when it has lasted `hold` seconds
    (those in AT_ONCE straight away), gone as soon as it is."""

    def __init__(self, hold: float = 15.0) -> None:
        self._hold = hold
        self._since: dict[str, float] = {}
        self._quiet_until: dict[str, float] = {}

    def expect(self, problem_id: str, until: float) -> None:
        """`problem_id` is expected until `until` (the speaker is on its way back): it is
        not shown before then, however long it has lasted."""
        self._quiet_until[problem_id] = until

    def update(self, problems: list[Problem], now: float) -> list[Problem]:
        self._since = {p.id: self._since.get(p.id, now) for p in problems}
        self._quiet_until = {k: v for k, v in self._quiet_until.items() if now < v}
        return [p for p in problems if p.id not in self._quiet_until
                and (p.id in AT_ONCE or now - self._since[p.id] >= self._hold)]
