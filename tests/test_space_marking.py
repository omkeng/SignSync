"""Alternating Space actions, UI feedback, correction and persisted session state."""
import copy
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import core


def video_fixture():
    video = core.blank_video({"frames_us": [i * 40000 for i in range(500)], "duration_us": 20000000})
    video["words"] = [core.occurrence({"text": t}) for t in ["ΣΧΟΛΕΙΟ", "ΜΑΘΗΤΗΣ", "ΔΑΣΚΑΛΟΣ"]]
    video["mapping_confirmed"] = True
    return video


class AlternatingMarkerTests(unittest.TestCase):
    def test_each_space_alternates_start_end_and_preserves_pauses_in_srt(self):
        video = video_fixture()
        for index, (start, end) in enumerate([(10, 50), (80, 120), (150, 200)]):
            self.assertEqual(core.next_marker(video), ("start", index))
            self.assertEqual(core.mark_next(video, start), ("start", index))
            self.assertEqual(core.next_marker(video), ("end", index))
            self.assertEqual(core.mark_next(video, end), ("end", index))
        self.assertEqual(core.next_marker(video), (None, None))
        self.assertFalse(core.validate(video)[0])
        self.assertIn("00:00:00,400 --> 00:00:02,000\nΣΧΟΛΕΙΟ", core.srt_text(video))
        self.assertIn("00:00:03,200 --> 00:00:04,800\nΜΑΘΗΤΗΣ", core.srt_text(video))
        before = copy.deepcopy(video)
        with self.assertRaises(ValueError):
            core.mark_next(video, 250)
        self.assertEqual(video, before)

    def test_invalid_end_never_closes_an_earlier_word_or_advances_phase(self):
        video = video_fixture()
        for frame in [10, 50, 80]:
            core.mark_next(video, frame)
        before = copy.deepcopy(video)
        for frame in [20, 80, 501]:
            with self.subTest(frame=frame), self.assertRaises(ValueError):
                core.mark_next(video, frame)
            self.assertEqual(video, before)
            self.assertEqual(core.next_marker(video), ("end", 1))

    def test_backspace_reopens_end_then_removes_start(self):
        video = video_fixture()
        core.mark_next(video, 10)
        core.mark_next(video, 50)
        self.assertEqual(core.remove_last_marker(video), (0, 50))
        self.assertEqual(core.next_marker(video), ("end", 0))
        self.assertEqual(core.remove_last_marker(video), (0, 10))
        self.assertEqual(core.next_marker(video), ("start", 0))

    def test_legacy_automatic_ends_remain_unchanged_and_omissions_are_skipped(self):
        video = video_fixture()
        for frame in [10, 80, 150]:
            core.mark_start(video, frame)
        self.assertEqual(core.next_marker(video), ("end", 2))
        core.mark_next(video, 200)
        self.assertEqual([core.end_frame(video, i) for i in range(3)], [80, 150, 200])
        self.assertIsNone(video["words"][0]["end"])
        video = video_fixture()
        video["words"][1]["excluded"] = True
        core.mark_next(video, 10)
        core.mark_next(video, 50)
        self.assertEqual(core.next_marker(video), ("start", 2))

    def test_explicit_end_is_not_shortened_by_automatic_gap_setting(self):
        video = video_fixture()
        video["gap_frames"] = 2
        core.mark_next(video, 10)
        core.mark_next(video, 11)
        core.mark_next(video, 11)
        self.assertEqual(core.end_frame(video, 0), 11)
        self.assertEqual(core.next_marker(video), ("end", 1))


class AlternatingSpaceUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.qt_app = QApplication.instance() or QApplication([])

    def setUp(self):
        import app
        self.ui = app
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=core.ROOT)))
        self.stack.enter_context(patch.object(core, "DATA", self.root / "projects"))
        self.stack.enter_context(patch.object(app.MainWindow, "init_player"))
        self.source = self.root / "vocabulary.txt"
        self.source.write_text("ΣΧΟΛΕΙΟ\nΜΑΘΗΤΗΣ\nΔΑΣΚΑΛΟΣ", encoding="utf-8")
        vocabulary = core.parse_vocabulary(self.source)
        video = video_fixture()
        video["media"]["source"] = core.fingerprint(self.source)
        self.window = app.MainWindow(auto_open=False)
        self.window.project = core.make_project(vocabulary, [video])
        self.window.project_path = core.DATA / "project.json"
        self.window.player = SimpleNamespace(time_pos=0.0, eof_reached=False, pause=True, terminate=lambda: None)
        self.stack.callback(self.window.close)
        self.stack.enter_context(patch.object(self.window, "isActiveWindow", return_value=True))
        self.seek = self.stack.enter_context(patch.object(self.window, "seek_frame"))
        self.window.refresh()

    def press_space(self, frame, modifiers=None):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        self.window.player.time_pos = frame * .04
        QTest.keyClick(self.window.table, Qt.Key.Key_Space,
                       modifiers if modifiers is not None else Qt.KeyboardModifier.NoModifier)

    def test_space_updates_word_action_button_and_completion_without_shift(self):
        for index, (start, end) in enumerate([(10, 50), (80, 120), (150, 200)]):
            self.assertIn("ΕΝΑΡΞΗ", self.window.mark_button.text())
            self.press_space(start)
            self.assertIn("ΛΗΞΗ", self.window.action_label.text())
            self.assertIn("ΛΗΞΗ", self.window.mark_button.text())
            self.assertEqual(self.window.next_label.text(), self.window.video["words"][index]["text"])
            self.press_space(end)
            self.assertEqual(self.window.video["words"][index]["end"], end)
            self.assertIn(f"{index + 1} / 3", self.window.counter.text())
        self.assertFalse(self.window.mark_button.isEnabled())
        self.assertEqual(core.next_marker(self.window.video), (None, None))

    def test_hold_and_invalid_press_do_not_consume_end(self):
        from PySide6.QtCore import Qt, QEvent
        from PySide6.QtGui import QKeyEvent
        self.press_space(10)
        self.window.player.time_pos = 1.2
        self.qt_app.sendEvent(self.window.table, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space,
                               Qt.KeyboardModifier.NoModifier, " ", True, 1))
        self.assertIsNone(self.window.video["words"][0]["end"])
        self.press_space(10)
        self.assertEqual(core.next_marker(self.window.video), ("end", 0))
        self.assertIn("ΛΗΞΗ", self.window.mark_button.text())
        self.press_space(50)
        self.assertEqual(core.next_marker(self.window.video), ("start", 1))

    def test_undo_redo_backspace_and_saved_project_restore_correct_action(self):
        self.press_space(10)
        restored = core.load_project(self.window.project_path)
        self.assertEqual(core.next_marker(restored["videos"][0]), ("end", 0))
        self.press_space(50)
        self.window.undo()
        self.assertEqual(core.next_marker(self.window.video), ("end", 0))
        self.window.redo()
        self.assertEqual(core.next_marker(self.window.video), ("start", 1))
        self.window.backspace()
        self.assertEqual(core.next_marker(self.window.video), ("end", 0))
        self.window.backspace()
        self.assertEqual(core.next_marker(self.window.video), ("start", 0))
        self.assertFalse(core.verify_sources(core.load_project(self.window.project_path)))

    def test_eof_closes_last_frame_and_blocks_new_start_and_seeking_blocks_marking(self):
        self.window.video["words"] = self.window.video["words"][:1]
        self.window.refresh()
        self.window.seek_pending = True
        self.press_space(10)
        self.assertIsNone(self.window.video["words"][0]["start"])
        self.window.seek_pending = False
        self.press_space(10)
        self.window.player.eof_reached = True
        self.press_space(499)
        self.assertEqual(self.window.video["words"][0]["end"], 500)
        self.assertIn("00:00:20,000", core.srt_text(self.window.video))
        self.window.video["words"] = video_fixture()["words"]
        self.window.refresh()
        self.press_space(499)
        self.assertIsNone(self.window.video["words"][0]["start"])


if __name__ == "__main__":
    unittest.main()
