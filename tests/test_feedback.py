from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase, mock

from test_shortcut_routing import load_app_module


class FeedbackTest(TestCase):
	@classmethod
	def setUpClass(cls):
		cls.module = load_app_module()

	def setUp(self):
		self.app = object.__new__(self.module.AppModule)
		self.app.controller = mock.Mock()
		self.app._terminated = False
		self.app._help_announcement_counter = 0
		self.now = 0.0
		clock = mock.patch.object(self.module.time, "monotonic", side_effect=lambda: self.now)
		clock.start()
		self.addCleanup(clock.stop)
		self.app._last_shortcut_check = self.module.time.monotonic()
		self.app._schedule_monitor = mock.Mock()
		self.app._is_xmplay_foreground = lambda: True
		self.status = self.module.Status(1, "Track", 10000, 180, 50, 0, 0, 10, 44, 128, 2)
		self.app._last_status = self.status
		self.app._playback_feedback = self.module.PlaybackFeedback(self.status)
		self.module.ui.message.reset_mock()
		self.settings = {}
		self.setting_patch = mock.patch.object(self.module, "get_setting", side_effect=lambda key: self.settings.get(key, True))
		self.setting_patch.start()
		self.addCleanup(self.setting_patch.stop)

	def settle_track(self, status):
		self.app.controller.status.side_effect = None
		self.app.controller.status.return_value = status
		token = self.app._playback_feedback.generation
		self.app._check_track_change(token)
		self.now += 0.25
		self.app._check_track_change(token)

	def test_native_command_without_feedback_still_updates_monitor_baseline(self):
		self.settings["announceCommandFeedback"] = False
		self.app.controller.status.return_value = replace(self.status, volume_percent=51)
		self.app._report_native_shortcut((512,))
		self.app._poll()
		self.module.ui.message.assert_not_called()
		self.assertEqual(self.app._last_status.volume_percent, 51)

	def test_monitor_announces_all_enabled_simultaneous_changes(self):
		self.app.controller.status.return_value = replace(self.status, state=3, volume_percent=49, balance_percent=25)
		self.app._poll()
		self.module.ui.message.assert_called_once_with("Paused. Volume 49%. Balance 25% right")

	def test_multi_action_shortcut_reports_each_action_group(self):
		self.app.controller.status.return_value = replace(self.status, state=3, volume_percent=49)
		with mock.patch.object(self.module.core, "callLater", create=True) as later:
			self.app._report_native_shortcut((513, 80, 516))
			self.module.ui.message.assert_called_once_with("Volume 49%. Paused")
			self.assertTrue(later.called, "Effect feedback was dropped after the volume/playback report")

	def test_delayed_effect_feedback_is_silent_after_termination_or_focus_loss(self):
		self.app._terminated = True
		self.app._report_action_fallback(0, ["Equalizer toggled"])
		self.module.ui.message.assert_not_called()
		self.app._terminated = False
		self.app._is_xmplay_foreground = lambda: False
		self.app._report_action_fallback(0, ["Equalizer toggled"])
		self.module.ui.message.assert_not_called()

	def test_focus_refreshes_existing_main_window_summary(self):
		self.app.controller.status.return_value = replace(self.status, title="New track", position_ms=65000)
		obj = SimpleNamespace(windowClassName="XMPLAY-MAIN", name="Old track", description="Old", value="Raw")
		next_handler = mock.Mock()
		self.app.event_gainFocus(obj, next_handler)
		self.assertIn("New track", obj.name)
		self.assertIn("Elapsed: 1:05", obj.name)
		next_handler.assert_called_once_with()

	def test_native_track_change_waits_for_the_new_track_instead_of_speaking_the_old_one(self):
		self.app._native_shortcuts = {"kb:rightarrow": (128,)}
		gesture = mock.Mock(normalizedIdentifiers=["kb:rightarrow"])
		new = replace(self.status, title="Actual next track", playlist_position=1)
		self.app.controller.status.side_effect = [self.status, self.status]
		with mock.patch.object(self.module.core, "callLater", create=True) as later:
			self.app.script_nativeShortcut(gesture)
			self.module.ui.message.assert_not_called()
			self.settle_track(new)
		self.module.ui.message.assert_called_once_with("Now playing: Actual next track")
		self.app._poll()
		self.module.ui.message.assert_called_once_with("Now playing: Actual next track")

	def test_repeated_skips_invalidate_the_earlier_track_callback(self):
		self.app.controller.status.return_value = self.status
		self.app._begin_track_change()
		first_token = self.app._playback_feedback.generation
		self.app._begin_track_change()
		new = replace(self.status, title="Final selected track", playlist_position=2)
		self.app.controller.status.return_value = new
		with mock.patch.object(self.module.core, "callLater", create=True):
			self.app._check_track_change(first_token)
			self.module.ui.message.assert_not_called()
			self.settle_track(new)
		self.module.ui.message.assert_called_once_with("Now playing: Final selected track")

	def test_standalone_seek_report_has_a_time_label(self):
		self.app.controller.status.return_value = replace(self.status, position_ms=16000)
		self.app._report_native_shortcut((82,))
		self.module.ui.message.assert_called_once_with("Playback time: 0:16")

	def test_new_playlist_index_with_old_title_is_not_announced(self):
		self.app.controller.status.return_value = self.status
		self.app._begin_track_change()
		self.app.controller.status.return_value = replace(self.status, playlist_position=1)
		with mock.patch.object(self.module.core, "callLater", create=True) as later:
			self.app._check_track_change(self.app._playback_feedback.generation)
			self.module.ui.message.assert_not_called()
			self.assertTrue(later.called)

	def test_muted_track_change_is_consumed_without_a_later_monitor_repeat(self):
		self.settings["announceCommandFeedback"] = False
		self.app.controller.status.return_value = self.status
		self.app._begin_track_change()
		new = replace(self.status, title="Muted next track", playlist_position=1)
		self.app.controller.status.return_value = new
		with mock.patch.object(self.module.core, "callLater", create=True):
			self.app._report_native_shortcut((128,))
			self.settle_track(new)
		self.assertIsNone(self.app._playback_feedback.pending)
		self.app._poll()
		self.module.ui.message.assert_not_called()

	def test_addon_next_command_uses_the_same_confirmed_track_path(self):
		new = replace(self.status, title="Add-on next track", playlist_position=1)
		self.app.controller.status.side_effect = [self.status, self.status]
		with mock.patch.object(self.module.core, "callLater", create=True) as later:
			self.app.script_next(None)
			self.module.ui.message.assert_not_called()
			self.settle_track(new)
		self.app.controller.command.assert_called_once_with(128)
		self.module.ui.message.assert_called_once_with("Now playing: Add-on next track")

	def test_addon_seek_reports_time_instead_of_repeating_the_track_title(self):
		self.app.controller.status.return_value = replace(self.status, position_ms=16000)
		self.app.script_seekForward(None)
		self.app.controller.command.assert_called_once_with(82)
		self.module.ui.message.assert_called_once_with("Playback time: 0:16")

	def test_volume_feedback_remains_immediate_while_a_track_is_loading(self):
		self.app.controller.status.return_value = self.status
		self.app._begin_track_change()
		self.app.controller.status.return_value = replace(self.status, volume_percent=51)
		with mock.patch.object(self.module.core, "callLater", create=True) as later:
			self.app._report_native_shortcut((512,))
			later.assert_not_called()
		self.module.ui.message.assert_called_once_with("Volume 51%")

	def test_track_callback_stops_without_announcing_the_old_title_on_timeout(self):
		self.app.controller.status.return_value = self.status
		with mock.patch.object(self.module.time, "monotonic", return_value=0):
			self.app._begin_track_change()
		with (
			mock.patch.object(self.module.time, "monotonic", return_value=10),
			mock.patch.object(self.module.core, "callLater", create=True) as later,
		):
			self.app._check_track_change(self.app._playback_feedback.generation)
			later.assert_not_called()
		self.assertIsNone(self.app._playback_feedback.pending)
		self.module.ui.message.assert_not_called()

	def test_explicit_full_time_report_keeps_elapsed_remaining_and_total_labels(self):
		self.app.controller.status.return_value = replace(self.status, position_ms=16000)
		self.app.script_reportTime(None)
		self.module.ui.message.assert_called_once_with("Elapsed: 0:16. Remaining: 2:44. Total duration: 3:00")

	def test_track_callback_consumes_change_silently_after_focus_loss(self):
		self.app.controller.status.return_value = self.status
		self.app._begin_track_change()
		self.app._is_xmplay_foreground = lambda: False
		with mock.patch.object(self.module.core, "callLater", create=True):
			self.settle_track(replace(self.status, title="Background track"))
		self.assertIsNone(self.app._playback_feedback.pending)
		self.module.ui.message.assert_not_called()

	def test_track_callback_does_not_query_player_after_termination(self):
		self.app.controller.status.return_value = self.status
		self.app._begin_track_change()
		self.app.controller.status.reset_mock()
		self.app._terminated = True
		self.app._check_track_change(self.app._playback_feedback.generation)
		self.app.controller.status.assert_not_called()
		self.module.ui.message.assert_not_called()

	def test_monitor_does_not_announce_a_new_title_while_the_track_is_still_stopped(self):
		self.app.controller.status.return_value = replace(
			self.status, title="Actual next track", playlist_position=1, state=0,
		)
		self.app._poll()
		self.module.ui.message.assert_not_called()

	def test_native_skip_does_not_finish_on_the_first_changed_title(self):
		self.app._native_shortcuts = {"kb:rightarrow": (128,)}
		self.app.controller.status.side_effect = [
			self.status, replace(self.status, title="Previous track metadata refreshed"),
		]
		with mock.patch.object(self.module.core, "callLater", create=True):
			self.app.script_nativeShortcut(mock.Mock(normalizedIdentifiers=["kb:rightarrow"]))
		self.module.ui.message.assert_not_called()

	def test_reported_monitor_sequence_has_one_title_without_loading_states(self):
		new = replace(self.status, title="Actual next track", playlist_position=1)
		for instant, status in (
			(0, replace(self.status, title="Previous track metadata refreshed")),
			(0.1, replace(new, state=0)), (0.25, new), (0.5, new), (0.75, new),
		):
			self.now = instant
			self.app.controller.status.return_value = status
			self.app._poll()
		self.module.ui.message.assert_called_once_with("Now playing: Actual next track")

	def test_explicit_stop_remains_immediate_and_cancels_pending_track_speech(self):
		self.app.controller.status.return_value = self.status
		self.app._begin_track_change()
		self.app.controller.status.return_value = replace(self.status, state=0)
		with mock.patch.object(self.module.core, "callLater", create=True) as later:
			self.app._report_native_shortcut((81,))
			later.assert_not_called()
		self.assertIsNone(self.app._playback_feedback.pending)
		self.module.ui.message.assert_called_once_with("Stopped")
		self.app._poll()
		self.module.ui.message.assert_called_once_with("Stopped")

	def test_volume_status_read_does_not_consume_a_pending_automatic_track_change(self):
		new = replace(self.status, title="Track after volume read", playlist_position=1)
		self.app.controller.status.return_value = new
		self.app._report_native_shortcut((512,))
		self.module.ui.message.reset_mock()
		self.app._poll()
		self.now += 0.25
		self.app._poll()
		self.module.ui.message.assert_called_once_with("Now playing: Track after volume read")

	def test_pre_command_read_cannot_replace_the_confirmed_track_with_a_loading_sample(self):
		new = replace(self.status, title="Actual next track", playlist_position=1)
		self.app._native_shortcuts = {"kb:rightarrow": (128,)}
		self.app.controller.status.side_effect = [replace(new, state=0), self.status]
		with mock.patch.object(self.module.core, "callLater", create=True):
			self.app.script_nativeShortcut(mock.Mock(normalizedIdentifiers=["kb:rightarrow"]))
			self.settle_track(self.status)
			self.module.ui.message.assert_not_called()
			self.settle_track(new)
		self.module.ui.message.assert_called_once_with("Now playing: Actual next track")

	def test_state_only_preference_reports_the_final_state_without_the_track_title(self):
		self.settings["announceTrackChanges"] = False
		self.app._playback_feedback.reset(replace(self.status, state=0))
		self.app.controller.status.return_value = replace(self.status, title="Loaded track", playlist_position=1)
		self.app._poll()
		self.now = 0.25
		self.app._poll()
		self.module.ui.message.assert_called_once_with("Playing")

	def test_failed_post_command_status_cancels_the_transition_without_replaying(self):
		self.app._native_shortcuts = {"kb:rightarrow": (128,)}
		self.app.controller.status.side_effect = [self.status, self.module.XMPlayError("Status unavailable")]
		gesture = mock.Mock(normalizedIdentifiers=["kb:rightarrow"])
		self.app.script_nativeShortcut(gesture)
		self.assertIsNone(self.app._playback_feedback.pending)
		self.app.controller.commands.assert_called_once_with((128,))
		gesture.send.assert_not_called()
