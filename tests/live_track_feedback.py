"""Exercise track speech with a real isolated player and an in-memory NVDA host.

Prepare xmplay.exe and an empty local INI in the supplied test directory.
Only host foreground/gesture permission and the speech/timer sink are simulated;
commands, playlist metadata and playback status use the actual XMPlay process.
"""

from __future__ import annotations

import argparse
import heapq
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
	args = parser.parse_args()
	root = args.runtime.resolve()
	if root.is_symlink() or root.is_junction() or not (root / "xmplay.exe").is_file():
		raise ValueError("An explicitly prepared plain isolated runtime is required")
	if "MultiInstance=1" not in (root / "xmplay.ini").read_text():
		raise ValueError("The fixture must allow separate instances")
	paths = []
	for index in range(3):
		path = root / f"Track feedback fixture {index + 1}.wav"
		if path.exists():
			raise ValueError(f"Fixture already exists: {path}")
		with wave.open(str(path), "wb") as audio:
			audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
			audio.writeframes(b"\0\0" * 8000 * (index + 5))
		paths.append(str(path))
	module = load_app_module()
	startup = subprocess.STARTUPINFO()
	startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
	startup.wShowWindow = 0
	process = subprocess.Popen([str(root / "xmplay.exe")], cwd=root, startupinfo=startup)
	controller = module.XMPlayController(process.pid)
	timers = []
	sequence = itertools.count()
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
		app._pending_track_change = None
		app._track_change_token = 0
		app._help_announcement_counter = 0
		app._native_shortcuts = {"kb:rightarrow": (128,)}
		app._last_status = controller.status()
		app._is_xmplay_foreground = lambda: True
		controller.can_handle_native_shortcuts = lambda: True
		module.core.callLater = lambda delay, callback, *values: heapq.heappush(
			timers, (time.monotonic() + delay / 1000, next(sequence), callback, values),
		)
		gesture = mock.Mock(normalizedIdentifiers=["kb:rightarrow"])

		def settle():
			deadline = time.monotonic() + 5
			while app._pending_track_change and time.monotonic() < deadline:
				if timers and timers[0][0] <= time.monotonic():
					_, _, callback, values = heapq.heappop(timers)
					callback(*values)
				else:
					time.sleep(0.005)
			if app._pending_track_change:
				raise AssertionError("Track feedback did not settle")

		previous = controller.current_title()
		module.ui.message.reset_mock()
		app.script_nativeShortcut(gesture)
		settle()
		current = controller.current_title()
		messages = [call.args[0] for call in module.ui.message.call_args_list]
		if current == previous or messages != [f"Now playing: {current}"]:
			raise AssertionError(f"Stale/duplicate native track speech: {messages}")
		module.ui.message.reset_mock()
		app.script_previous(None)
		settle()
		current = controller.current_title()
		messages = [call.args[0] for call in module.ui.message.call_args_list]
		if messages != [f"Now playing: {current}"]:
			raise AssertionError(f"Stale/duplicate add-on track speech: {messages}")
		print(json.dumps(dict(native_next_one_current_title=True, addon_previous_one_current_title=True,
			real_player_metadata=True, foreground_and_speech_host_simulated=True)))
	finally:
		if process.poll() is None:
			try:
				controller.command(10)
				process.wait(timeout=3)
			except (module.XMPlayError, subprocess.TimeoutExpired):
				if process.poll() is None:
					process.terminate()
					process.wait(timeout=3)


if __name__ == "__main__":
	main()
