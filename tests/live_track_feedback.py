"""Exercise track speech with a real isolated player and an in-memory NVDA host.

Prepare xmplay.exe and an empty local INI in the supplied test directory.
Only host foreground/gesture permission and the speech/timer sink are simulated;
commands, playlist metadata and playback status use the actual XMPlay process.
"""

from __future__ import annotations

import argparse
import heapq
import io
import itertools
import json
from pathlib import Path
import subprocess
import time
from unittest import mock
import wave

from test_shortcut_routing import load_app_module


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("runtime", type=Path)
	parser.add_argument("--trace", type=Path)
	parser.add_argument("--reuse-fixtures", action="store_true", help="Reuse only byte-identical generated silent WAV files")
	args = parser.parse_args()
	root = args.runtime.absolute()
	if any(path.is_symlink() or path.is_junction() for path in (root, *root.parents)) or not (root / "xmplay.exe").is_file():
		raise ValueError("An explicitly prepared plain isolated runtime is required")
	if "MultiInstance=1" not in (root / "xmplay.ini").read_text():
		raise ValueError("The fixture must allow separate instances")
	paths = []
	for index in range(3):
		path = root / f"Track feedback fixture {index + 1}.wav"
		buffer = io.BytesIO()
		with wave.open(buffer, "wb") as audio:
			audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
			audio.writeframes(b"\0\0" * 8000 * (index + 5))
		data = buffer.getvalue()
		if path.exists():
			if not args.reuse_fixtures or path.is_symlink() or path.read_bytes() != data:
				raise ValueError(f"Fixture exists and cannot be reused: {path}")
		else:
			path.write_bytes(data)
		paths.append(str(path))
	module = load_app_module()
	startup = subprocess.STARTUPINFO()
	startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
	startup.wShowWindow = 0
	process = subprocess.Popen([str(root / "xmplay.exe")], cwd=root, startupinfo=startup)
	controller = module.XMPlayController(process.pid)
	timers = []
	sequence = itertools.count()
	trace = []
	started = time.monotonic()
	phase = "startup"
	original_status = controller.status
	def recorded_status():
		status = original_status()
		trace.append(dict(phase=phase, seconds=round(time.monotonic() - started, 3), state=status.state,
			title=status.title, index=status.playlist_position, elapsed=status.position_ms,
			length=status.length_seconds))
		return status
	controller.status = recorded_status
	try:
		deadline = time.monotonic() + 5
		while not controller.is_available() and time.monotonic() < deadline:
			time.sleep(0.01)
		if not controller.is_available():
			raise RuntimeError("The isolated player did not start")
		controller.open_paths(paths, replace=True)
		app = object.__new__(module.AppModule)
		app.controller = controller
		app._terminated = False
		app._help_announcement_counter = 0
		app._native_shortcuts = {"kb:rightarrow": (128,)}
		app._last_status = controller.status()
		app._playback_feedback = module.PlaybackFeedback(app._last_status)
		app._last_shortcut_check = time.monotonic()
		app._reload_native_shortcuts = mock.Mock()
		app._schedule_monitor = mock.Mock()
		app._is_xmplay_foreground = lambda: True
		controller.can_handle_native_shortcuts = lambda: True
		module.core.callLater = lambda delay, callback, *values: heapq.heappush(
			timers, (time.monotonic() + delay / 1000, next(sequence), callback, values),
		)
		gesture = mock.Mock(normalizedIdentifiers=["kb:rightarrow"])

		def settle(previous, timeout=5):
			deadline = time.monotonic() + timeout
			next_poll = 0
			while time.monotonic() < deadline:
				if time.monotonic() >= next_poll:
					app._poll()
					next_poll = time.monotonic() + module.MONITOR_INTERVAL_MS / 1000
				if timers and timers[0][0] <= time.monotonic():
					_, _, callback, values = heapq.heappop(timers)
					callback(*values)
				else:
					time.sleep(0.005)
				if not app._playback_feedback.pending and app._playback_feedback.baseline.title != previous:
					break
			if app._playback_feedback.pending:
				raise AssertionError("Track feedback did not settle")

		previous = controller.current_title()
		phase = "native_next"
		module.ui.message.reset_mock()
		app.script_nativeShortcut(gesture)
		settle(previous)
		current = controller.current_title()
		messages = [call.args[0] for call in module.ui.message.call_args_list]
		if current == previous or messages != [f"Now playing: {current}"]:
			raise AssertionError(f"Stale/duplicate native track speech: {messages}")
		module.ui.message.reset_mock()
		previous = current
		phase = "addon_previous"
		app.script_previous(None)
		settle(previous)
		current = controller.current_title()
		messages = [call.args[0] for call in module.ui.message.call_args_list]
		if messages != [f"Now playing: {current}"]:
			raise AssertionError(f"Stale/duplicate add-on track speech: {messages}")
		module.ui.message.reset_mock()
		previous = current
		phase = "external_next"
		controller.command(128)
		settle(previous)
		current = controller.current_title()
		messages = [call.args[0] for call in module.ui.message.call_args_list]
		if messages != [f"Now playing: {current}"]:
			raise AssertionError(f"Stale/duplicate monitor track speech: {messages}")
		module.ui.message.reset_mock()
		phase = "explicit_stop"
		app._native_shortcuts["kb:s"] = (81,)
		app.script_nativeShortcut(mock.Mock(normalizedIdentifiers=["kb:s"]))
		app._poll()
		if module.ui.message.call_args_list != [mock.call("Stopped")]:
			raise AssertionError("Explicit stop did not produce one immediate confirmation")
		module.ui.message.reset_mock()
		phase = "natural_advance"
		controller.command(80)
		deadline = time.monotonic() + 2
		while controller.playback_state() != module.PLAYBACK_PLAYING and time.monotonic() < deadline:
			time.sleep(0.01)
		app._last_status = controller.status()
		app._playback_feedback.reset(app._last_status)
		previous = app._last_status.title
		settle(previous, timeout=8)
		current = controller.current_title()
		messages = [call.args[0] for call in module.ui.message.call_args_list]
		if current == previous or messages != [f"Now playing: {current}"]:
			raise AssertionError(f"Stale/duplicate automatic track speech: {messages}")
		print(json.dumps(dict(native_next_one_current_title=True, addon_previous_one_current_title=True,
			monitor_one_current_title_without_loading_states=True, explicit_stop_immediate=True,
			natural_advance_one_current_title=True,
			real_player_metadata=True, foreground_and_speech_host_simulated=True)))
	finally:
		try:
			if process.poll() is None:
				try:
					controller.command(10)
					process.wait(timeout=3)
				except (module.XMPlayError, subprocess.TimeoutExpired):
					if process.poll() is None:
						process.terminate()
						process.wait(timeout=3)
		finally:
			if args.trace:
				args.trace.write_text(json.dumps(trace, indent=2), encoding="utf-8")


if __name__ == "__main__":
	main()
