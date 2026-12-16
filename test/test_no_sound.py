"""Tests for running the test suite without sound.

Covers the ``SHAI_NO_SOUND`` environment gate in ``modules.ui.speech``
and the ``--no-sound`` parameter of ``test/run_tests.py``.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.ui import speech  # noqa: E402


class SoundDisabledEnvTests(unittest.TestCase):
    def test_unset_means_sound_enabled(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(speech.is_sound_disabled())

    def test_truthy_values_disable_sound(self):
        for value in ("1", "true", "TRUE", "yes", "on", " On "):
            with self.subTest(value=value):
                with patch.dict(os.environ, {speech.NO_SOUND_ENV_VAR: value}):
                    self.assertTrue(speech.is_sound_disabled())

    def test_falsy_values_mean_sound_enabled(self):
        for value in ("", "0", "false", "no", "off", "anything-else"):
            with self.subTest(value=value):
                with patch.dict(os.environ, {speech.NO_SOUND_ENV_VAR: value}):
                    self.assertFalse(speech.is_sound_disabled())


class SpeechPlaybackGateTests(unittest.TestCase):
    def setUp(self):
        speech._CUE_WAV_CACHE.clear()

    def test_play_speech_cue_skips_playback_when_disabled(self):
        with patch.dict(os.environ, {speech.NO_SOUND_ENV_VAR: "1"}):
            with patch.object(
                speech,
                "build_chime_wav_bytes",
                side_effect=AssertionError("playback attempted while disabled"),
            ):
                speech.play_speech_cue("success")

    def test_play_completion_sound_skips_playback_when_disabled(self):
        with patch.dict(os.environ, {speech.NO_SOUND_ENV_VAR: "1"}):
            with patch.object(
                speech,
                "build_chime_wav_bytes",
                side_effect=AssertionError("playback attempted while disabled"),
            ):
                speech.play_completion_sound("success")

    def test_enabled_false_skips_playback_without_env_var(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(
                speech,
                "build_chime_wav_bytes",
                side_effect=AssertionError("playback attempted while disabled"),
            ):
                speech.play_speech_cue("success", enabled=False)

    def test_env_gate_overrides_explicit_enabled_true(self):
        # SHAI_NO_SOUND is authoritative: even an explicit enabled=True
        # (as passed by the GUI when the sound-cues setting is on) stays silent.
        with patch.dict(os.environ, {speech.NO_SOUND_ENV_VAR: "1"}):
            with patch.object(
                speech,
                "build_chime_wav_bytes",
                side_effect=AssertionError("playback attempted while disabled"),
            ):
                speech.play_speech_cue("success", enabled=True)

    def test_play_speech_cue_delegates_enabled_flag(self):
        with patch.object(speech, "_play_cue_sound") as play:
            speech.play_speech_cue("start", enabled=False)
            play.assert_called_once_with("start", enabled=False)

    def test_play_completion_sound_delegates_enabled_flag(self):
        with patch.object(speech, "_play_cue_sound") as play:
            speech.play_completion_sound("error", enabled=True)
            play.assert_called_once_with("error", enabled=True)

    def test_plays_when_enabled(self):
        if sys.platform != "win32":
            self.skipTest("cue playback is Windows-only")
        fake_thread_cls = MagicMock(name="Thread")
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(
                speech, "build_chime_wav_bytes", return_value=b"wav"
            ) as build:
                with patch.object(speech.threading, "Thread", fake_thread_cls):
                    speech.play_speech_cue("success", enabled=True)
        build.assert_called_once()
        fake_thread_cls.assert_called_once()
        fake_thread_cls.return_value.start.assert_called_once_with()


class GuiSoundCueTests(unittest.TestCase):
    """The GUI forwards its sound-cues setting as ``enabled=``; the
    ``SHAI_NO_SOUND`` gate in speech.py must still silence playback."""

    def _make_app(self, sound_cues):
        # modules.ui.gui uses pathlib.Path.home() at import time; make sure
        # it can resolve even in minimal environments (see test_gui.py).
        import tempfile

        os.environ.setdefault("USERPROFILE", tempfile.gettempdir())
        os.environ.setdefault("HOME", tempfile.gettempdir())
        from modules.ui.gui import ShaiGuiApp

        app = ShaiGuiApp.__new__(ShaiGuiApp)
        app._sound_cues = sound_cues
        return app

    def test_sound_cues_setting_off_skips_playback(self):
        app = self._make_app(sound_cues=False)
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(
                speech,
                "build_chime_wav_bytes",
                side_effect=AssertionError("playback attempted while disabled"),
            ):
                app._play_cue("success")

    def test_env_gate_skips_playback_even_when_setting_on(self):
        app = self._make_app(sound_cues=True)
        with patch.dict(os.environ, {speech.NO_SOUND_ENV_VAR: "1"}):
            with patch.object(
                speech,
                "build_chime_wav_bytes",
                side_effect=AssertionError("playback attempted while disabled"),
            ):
                app._play_cue("success")


class RunTestsParameterTests(unittest.TestCase):
    def setUp(self):
        import importlib.util

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec = importlib.util.spec_from_file_location(
            "run_tests", os.path.join(root, "test", "run_tests.py")
        )
        self.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.runner)

    def test_parse_args_defaults_to_sound_enabled(self):
        args = self.runner.parse_args([])
        self.assertFalse(args.no_sound)

    def test_parse_args_no_sound_flag(self):
        args = self.runner.parse_args(["--no-sound"])
        self.assertTrue(args.no_sound)

    def test_apply_no_sound_sets_env_var(self):
        with patch.dict(os.environ, {}, clear=True):
            self.runner.apply_no_sound(True)
            self.assertEqual(os.environ.get("SHAI_NO_SOUND"), "1")

    def test_apply_no_sound_false_leaves_env_alone(self):
        with patch.dict(os.environ, {}, clear=True):
            self.runner.apply_no_sound(False)
            self.assertNotIn("SHAI_NO_SOUND", os.environ)

    def test_apply_no_sound_false_honours_inherited_env_var(self):
        with patch.dict(os.environ, {"SHAI_NO_SOUND": "1"}):
            self.runner.apply_no_sound(False)
            self.assertEqual(os.environ.get("SHAI_NO_SOUND"), "1")

    def test_env_var_name_matches_speech_module(self):
        self.assertEqual(self.runner.NO_SOUND_ENV_VAR, speech.NO_SOUND_ENV_VAR)


if __name__ == "__main__":
    unittest.main()
