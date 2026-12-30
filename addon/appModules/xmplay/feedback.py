"""Settle asynchronous track changes without delaying ordinary control values."""

from __future__ import annotations

from dataclasses import dataclass

from .backend import PLAYBACK_PAUSED, PLAYBACK_PLAYING, PLAYBACK_STOPPED, Status


TRACK_SETTLE_SECONDS = 0.20
STOP_SETTLE_SECONDS = 0.35
TRACK_CHANGE_TIMEOUT_SECONDS = 4


@dataclass(frozen=True)
class PlaybackUpdate:
	track: Status | None = None
	state: int | None = None
	command: bool = False


@dataclass
class _Transition:
	token: int
	previous: Status
	deadline: float
	command: bool
	announce: bool
	candidate: tuple | None = None
	since: float = 0


class PlaybackFeedback:
	"""Keep a confirmed baseline separate from raw, possibly transitional status.

	Volume/status reads must not replace this baseline. A command acknowledgment
	can precede title loading, and a title can change before playback starts.
	"""

	def __init__(self, baseline: Status | None = None):
		self.baseline = baseline
		self.pending: _Transition | None = None
		self.generation = 0

	def reset(self, status: Status | None):
		"""Consume an explicit playback action or a fresh foreground baseline."""
		self.baseline = status
		self.cancel()

	def cancel(self):
		self.generation += 1
		self.pending = None

	def begin_track_change(self, previous: Status, now: float, announce: bool = True):
		if self.baseline is None:
			self.baseline = previous
		self._begin(now, command=True, announce=announce)

	def _begin(self, now: float, *, command: bool, announce: bool = True):
		self.generation += 1
		self.pending = _Transition(
			token=self.generation, previous=self.baseline,
			deadline=now + TRACK_CHANGE_TIMEOUT_SECONDS,
			command=command, announce=announce,
		)

	@staticmethod
	def _track_key(status: Status) -> tuple:
		return status.playlist_position, status.title

	def observe(self, current: Status, now: float) -> PlaybackUpdate:
		previous = self.baseline
		if previous is None:
			self.baseline = current
			return PlaybackUpdate()
		if self.pending is None:
			if self._track_key(current) != self._track_key(previous) or (
				current.state == PLAYBACK_STOPPED and previous.state != PLAYBACK_STOPPED
			):
				self._begin(now, command=False)
			else:
				self.baseline = current
				return PlaybackUpdate(state=current.state if current.state != previous.state else None)

		pending = self.pending
		# Position advances continuously. Settle only track/loading metadata,
		# while a real title, index, state or duration change restarts the wait.
		signature = (*self._track_key(current), current.state, current.length_seconds)
		if signature != pending.candidate:
			pending.candidate = signature
			pending.since = now
		quiet = now - pending.since
		track_changed = self._track_key(current) != self._track_key(pending.previous)
		active = current.state in (PLAYBACK_PLAYING, PLAYBACK_PAUSED)
		new_title = bool(current.title and current.title != pending.previous.title)

		if active and new_title and quiet >= TRACK_SETTLE_SECONDS:
			self.baseline = current
			self.pending = None
			return PlaybackUpdate(
				track=current if pending.announce else None,
				state=current.state if pending.announce and current.state != pending.previous.state else None,
				command=pending.command,
			)

		# A short stop followed by the same playing track was a loading sample,
		# not two user actions. A sustained real stop still has one notification.
		if not pending.command and not track_changed and (
			(active and quiet >= TRACK_SETTLE_SECONDS)
			or (current.state == PLAYBACK_STOPPED and quiet >= STOP_SETTLE_SECONDS)
		):
			self.baseline = current
			self.pending = None
			return PlaybackUpdate(state=current.state if current.state != pending.previous.state else None)

		if now >= pending.deadline:
			self.baseline = current
			self.pending = None
			return PlaybackUpdate(
				state=current.state if pending.announce and current.state != pending.previous.state else None,
				command=pending.command,
			)
		return PlaybackUpdate()
