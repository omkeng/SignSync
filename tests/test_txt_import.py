"""TXT import contract and its New Section / mapping / project integration."""
import codecs
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import core


class TxtVocabularyTests(unittest.TestCase):
    def test_utf8_lines_preserve_order_phrases_duplicates_and_line_numbers(self):
        with tempfile.TemporaryDirectory(dir=core.ROOT) as folder:
            path = Path(folder) / "Εργασία.TXT"
            content = "\r\n ΣΧΟΛΕΙΟ \r\n\r\nΠαιδικός σταθμός\r\nΑπαντήσεις / Ερωτήσεις\r\nΣΧΟΛΕΙΟ"
            path.write_bytes(content.encode("utf-8"))
            before = core.fingerprint(path)
            vocabulary = core.parse_vocabulary(path)
            self.assertEqual(vocabulary["title"], "Εργασία")
            self.assertEqual([e["text"] for e in vocabulary["entries"]],
                             ["ΣΧΟΛΕΙΟ", "Παιδικός σταθμός", "Απαντήσεις / Ερωτήσεις", "ΣΧΟΛΕΙΟ"])
            self.assertEqual([e["sources"] for e in vocabulary["entries"]],
                             [["Γραμμή 2"], ["Γραμμή 4"], ["Γραμμή 5"], ["Γραμμή 6"]])
            self.assertEqual(len({e["id"] for e in vocabulary["entries"]}), 4)
            self.assertEqual(vocabulary["raw_cells"][0]["text"], " ΣΧΟΛΕΙΟ ")
            self.assertEqual(core.fingerprint(path), before)

    def test_greek_encodings_and_bom_are_read_without_corruption(self):
        text = "Σχολείο\nΜαθητής\nΔάσκαλος"
        payloads = {
            "utf8-bom": text.encode("utf-8-sig"),
            "utf16-le": text.encode("utf-16"),
            "utf16-be": codecs.BOM_UTF16_BE + text.encode("utf-16-be"),
            "windows1253": text.encode("cp1253"),
        }
        with tempfile.TemporaryDirectory(dir=core.ROOT) as folder:
            for name, content in payloads.items():
                with self.subTest(encoding=name):
                    path = Path(folder) / f"{name}.txt"
                    path.write_bytes(content)
                    vocabulary = core.parse_vocabulary(path)
                    self.assertEqual([e["text"] for e in vocabulary["entries"]], text.splitlines())
                    self.assertEqual(path.read_bytes(), content)

    def test_empty_invalid_and_binary_files_produce_actionable_error(self):
        with tempfile.TemporaryDirectory(dir=core.ROOT) as folder:
            for content in [b"", b"\xef\xbb\xbf \r\n\t", b"\x81", b"school\x00word", b"\xff\xfe\x01"]:
                with self.subTest(content=content):
                    path = Path(folder) / "invalid.txt"
                    path.write_bytes(content)
                    with self.assertRaisesRegex(ValueError, "TXT"):
                        core.parse_vocabulary(path)

    def test_txt_vocabulary_round_trips_with_timings_and_utf8_srt(self):
        with tempfile.TemporaryDirectory(dir=core.ROOT) as folder:
            root = Path(folder)
            with patch.object(core, "DATA", root / "projects"):
                source = root / "Λεξιλόγιο.txt"
                source.write_text("Σχολείο\nΠαιδικός σταθμός", encoding="utf-8")
                vocabulary = core.parse_vocabulary(source)
                metadata = {"source": core.fingerprint(source),
                            "frames_us": [i * 40000 for i in range(150)], "duration_us": 6000000}
                video = core.blank_video(metadata)
                video["words"] = [core.occurrence(e) for e in vocabulary["entries"]]
                video["mapping_confirmed"] = True
                core.mark_start(video, 10)
                core.mark_start(video, 60)
                core.mark_end(video, 100)
                project = core.make_project(vocabulary, [video])
                path = core.DATA / "project.json"
                core.save_project(project, path)
                restored = core.load_project(path)
                self.assertFalse(core.verify_sources(restored))
                self.assertEqual(core.srt_text(restored["videos"][0]), core.srt_text(video))
                self.assertIn("Παιδικός σταθμός", core.srt_text(video))


class TxtNewSectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Test our own widgets without opening or controlling a desktop application.
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.qt_app = QApplication.instance() or QApplication([])

    def test_new_section_dialog_accepts_txt_and_mapping_uses_line_order(self):
        import app
        from PySide6.QtWidgets import QLabel

        with tempfile.TemporaryDirectory(dir=core.ROOT) as folder:
            root = Path(folder)
            source = root / "Ενότητα.txt"
            source.write_text("ΣΧΟΛΕΙΟ\nΠαιδικός σταθμός\nΣΧΟΛΕΙΟ", encoding="utf-8")
            media_path = root / "fixture.mov"
            media_path.write_bytes(b"fixture; video decoding is outside TXT import scope")
            metadata = {"source": core.fingerprint(media_path), "frames_us": [0, 40000], "duration_us": 80000}
            captured = []

            def synchronous_worker(window, title, operation, callback):
                callback(operation(lambda message: None))

            with patch.object(core, "DATA", root / "projects"), \
                 patch.object(app.MainWindow, "init_player"), \
                 patch.object(app.MainWindow, "run_worker", synchronous_worker), \
                 patch.object(app.MainWindow, "attach", side_effect=lambda project, path: captured.append((project, path))), \
                 patch.object(app.QFileDialog, "getOpenFileName", return_value=(str(source), "")) as picker, \
                 patch.object(app.QFileDialog, "getOpenFileNames", return_value=([str(media_path)], "")), \
                 patch.object(app, "probe", return_value=metadata):
                window = app.MainWindow(auto_open=False)
                dialog = None
                try:
                    window.new_project()
                    self.assertIn("*.txt", picker.call_args.args[3])
                    project, path = captured[0]
                    restored = core.load_project(path)
                    self.assertEqual(restored["section"], "Ενότητα")
                    self.assertFalse(core.verify_sources(restored))
                    dialog = app.MappingDialog(project["vocabulary"], project["videos"][0], window)
                    self.assertTrue(any("γραμμές του TXT" in item.text() for item in dialog.findChildren(QLabel)))
                    dialog.pool.selectAll()
                    dialog.add_selected()
                    self.assertEqual([e["text"] for e in dialog.entries],
                                     ["ΣΧΟΛΕΙΟ", "Παιδικός σταθμός", "ΣΧΟΛΕΙΟ"])
                    dialog.confirmed.setChecked(True)
                    dialog.accept_mapping()
                    self.assertEqual(dialog.result(), app.QDialog.DialogCode.Accepted)
                finally:
                    if dialog:
                        dialog.close()
                    window.close()


if __name__ == "__main__":
    unittest.main()
