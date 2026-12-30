from __future__ import annotations

from dataclasses import replace
from unittest import TestCase

from test_formatting import load_dialogs_module


class PlaybackFeedbackTest(TestCase):
	@classmethod
	def setUpClass(cls):
		cls.backend, cls.dialogs = load_dialogs_module()

	def setUp(self):
		self.previous = self.backend.Status(1, "Previous", 10000, 180, 50, 0, 0, 3, 44, 128, 2)
		self.current = replace(self.previous, title="Current", playlist_position=1, position_ms=0)
		self.feedback = self.dialogs.PlaybackFeedback(self.previous)

	def titles(self, updates):
		return [update.track.title for update in updates if update.track]

	def states(self, updates):
		return [update.state for update in updates if update.state is not None]

	def test_loading_title_is_not_announced_until_playback_and_metadata_settle(self):
		self.feedback.begin_track_change(self.previous, 0)
		updates = [self.feedback.observe(status, instant) for instant, status in (
			(0, replace(self.current, state=0)), (0.25, replace(self.current, state=0)),
			(0.5, self.current), (0.75, self.current), (1, self.current),
		)]
		self.assertEqual(self.titles(updates), ["Current"])
		self.assertEqual(self.states(updates), [])

	def test_duration_change_restarts_metadata_confirmation(self):
		self.feedback.begin_track_change(self.previous, 0)
		self.feedback.observe(self.current, 0)
		loaded = replace(self.current, length_seconds=60)
		self.assertIsNone(self.feedback.observe(loaded, 0.15).track)
		self.assertIsNone(self.feedback.observe(loaded, 0.25).track)
		self.assertEqual(self.feedback.observe(loaded, 0.4).track, loaded)

	def test_short_stop_and_playing_samples_do_not_become_two_actions(self):
		updates = [self.feedback.observe(status, instant) for instant, status in (
			(0, replace(self.previous, state=0)), (0.1, self.previous), (0.4, self.previous),
		)]
		self.assertEqual(self.titles(updates), [])
		self.assertEqual(self.states(updates), [])

	def test_sustained_monitor_stop_remains_one_real_notification(self):
		stopped = replace(self.previous, state=0)
		updates = [self.feedback.observe(stopped, instant) for instant in (0, 0.2, 0.4, 0.8)]
		self.assertEqual(self.states(updates), [0])
		self.assertEqual(self.titles(updates), [])

	def test_ordinary_pause_and_resume_need_no_track_wait(self):
		paused = self.feedback.observe(replace(self.previous, state=3), 0)
		playing = self.feedback.observe(self.previous, 0.1)
		self.assertEqual(self.states([paused, playing]), [3, 1])
		self.assertIsNone(self.feedback.pending)

	def test_muted_track_change_is_consumed_without_a_later_automatic_repeat(self):
		self.feedback.begin_track_change(self.previous, 0, announce=False)
		updates = [self.feedback.observe(self.current, instant) for instant in (0, 0.25, 0.5)]
		self.assertEqual(self.titles(updates), [])
		self.assertEqual(self.states(updates), [])
		self.assertIsNone(self.feedback.pending)
		self.assertEqual(self.feedback.baseline, self.current)

	def test_no_changed_title_times_out_without_announcing_old_track(self):
		self.feedback.begin_track_change(self.previous, 0)
		advanced_index = replace(self.previous, playlist_position=1)
		updates = [self.feedback.observe(advanced_index, instant) for instant in (0, 0.25, 4.1)]
		self.assertEqual(self.titles(updates), [])
		self.assertIsNone(self.feedback.pending)

	def test_empty_title_during_loading_is_never_announced(self):
		updates = [self.feedback.observe(status, instant) for instant, status in (
			(0, replace(self.current, title="")), (0.25, replace(self.current, title="")),
			(0.5, self.current), (0.75, self.current),
		)]
		self.assertEqual(self.titles(updates), ["Current"])

	def test_repeated_skip_keeps_confirmed_baseline_and_replaces_candidate(self):
		self.feedback.begin_track_change(self.previous, 0)
		self.feedback.observe(self.current, 0)
		first_generation = self.feedback.generation
		self.feedback.begin_track_change(self.current, 0.1)
		self.assertGreater(self.feedback.generation, first_generation)
		final = replace(self.current, title="Final", playlist_position=2)
		updates = [self.feedback.observe(final, instant) for instant in (0.1, 0.4, 0.5)]
		self.assertEqual(self.titles(updates), ["Final"])

	def test_failed_load_has_no_now_playing_announcement(self):
		self.feedback.begin_track_change(self.previous, 0)
		failed = replace(self.current, state=0)
		updates = [self.feedback.observe(failed, instant) for instant in (0, 0.5, 4.1, 4.5)]
		self.assertEqual(self.titles(updates), [])
		self.assertEqual(self.states(updates), [0])
