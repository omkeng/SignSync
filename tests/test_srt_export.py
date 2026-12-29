"""Destination selection, cancel, overwrite and remembered directory for SRT export."""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import core


class SrtExportTests(unittest.TestCase):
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
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=core.ROOT)))
        self.root = root
        self.stack.enter_context(patch.object(core, "DATA", root / "projects"))
        self.stack.enter_context(patch.object(app.MainWindow, "init_player"))
        self.source = root / "Λεξιλόγιο.txt"
        self.source.write_text("Σχολείο\nΠαιδικός σταθμός", encoding="utf-8")
        self.media_path = root / "video.mov"
        self.media_path.write_bytes(b"read-only fixture media")
        metadata = {"source": core.fingerprint(self.media_path),
                    "frames_us": [i * 40000 for i in range(150)], "duration_us": 6000000}
        video = core.blank_video(metadata)
        vocabulary = core.parse_vocabulary(self.source)
        video["words"] = [core.occurrence(e) for e in vocabulary["entries"]]
        video["mapping_confirmed"] = True
        core.mark_start(video, 10)
        core.mark_start(video, 60)
        core.mark_end(video, 100)
        self.window = app.MainWindow(auto_open=False)
        self.window.project = core.make_project(vocabulary, [video])
        self.window.project_path = core.DATA / "project.json"
        core.save_project(self.window.project, self.window.project_path)
        self.stack.callback(self.window.close)
        self.information = self.stack.enter_context(patch.object(app.QMessageBox, "information"))
        self.warning = self.stack.enter_context(patch.object(app.QMessageBox, "warning"))
        self.question = self.stack.enter_context(patch.object(app.QMessageBox, "question", return_value=app.QMessageBox.StandardButton.Yes))
        self.picker = self.stack.enter_context(patch.object(app.QFileDialog, "getSaveFileName"))
        self.worker = self.stack.enter_context(patch.object(self.window, "run_worker", side_effect=self.synchronous_worker))

    @staticmethod
    def synchronous_worker(title, operation, callback):
        callback(operation(lambda message: None))

    def test_chosen_folder_and_name_get_utf8_srt_and_directory_is_remembered(self):
        chosen = self.root / "Εξαγωγές" / "Υπότιτλοι.v1"
        self.picker.return_value = (str(chosen), "")
        self.window.export()
        actual = chosen.with_name(chosen.name + ".srt")
        self.assertEqual(actual.read_text(encoding="utf-8"), core.srt_text(self.window.video))
        project = core.load_project(self.window.project_path)
        self.assertEqual(project["srt_export_directory"], str(actual.parent))
        self.assertEqual(self.source.read_text(encoding="utf-8"), "Σχολείο\nΠαιδικός σταθμός")
        self.assertEqual(self.media_path.read_bytes(), b"read-only fixture media")
        self.picker.return_value = ("", "")
        self.window.export()
        self.assertEqual(Path(self.picker.call_args.args[2]).parent, actual.parent)

    def test_cancel_does_not_export_or_start_verification(self):
        self.picker.return_value = ("", "")
        self.window.export()
        self.worker.assert_not_called()
        self.assertEqual(list(self.root.rglob("*.srt")), [])
        self.assertNotIn("srt_export_directory", self.window.project)
        self.information.assert_not_called()

    def test_existing_srt_requires_consent_and_is_kept_when_declined(self):
        chosen = self.root / "existing.SRT"
        chosen.write_text("previous subtitles", encoding="utf-8")
        self.picker.return_value = (str(chosen), "")
        self.question.return_value = self.ui.QMessageBox.StandardButton.No
        self.window.export()
        self.assertEqual(chosen.read_text(encoding="utf-8"), "previous subtitles")
        self.worker.assert_not_called()
        self.question.assert_called_once()
        self.question.return_value = self.ui.QMessageBox.StandardButton.Yes
        self.window.export()
        self.assertEqual(chosen.read_text(encoding="utf-8"), core.srt_text(self.window.video))
        self.assertFalse(chosen.with_name(chosen.name + ".srt").exists())

    def test_default_suggestion_avoids_existing_file(self):
        existing = self.window.project_path.parent / (
            "video-" + self.window.video["id"][:6] + ".srt")
        existing.write_text("keep", encoding="utf-8")
        self.picker.return_value = ("", "")
        self.window.export()
        self.assertEqual(Path(self.picker.call_args.args[2]), existing.with_stem(existing.stem + "-v2"))
        self.assertEqual(existing.read_text(encoding="utf-8"), "keep")

    def test_destination_cannot_replace_source_file(self):
        source = self.root / "original.srt"
        source.write_bytes(b"fixture source file")
        self.window.video["media"]["source"] = core.fingerprint(source)
        self.picker.return_value = (str(source), "")
        self.window.export()
        self.assertEqual(source.read_bytes(), b"fixture source file")
        self.warning.assert_called_once()
        self.worker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
