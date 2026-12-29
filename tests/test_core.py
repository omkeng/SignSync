import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import core


def fixture():
    media = {"frames_us": [i * 40000 for i in range(500)], "duration_us": 20000000}
    video = core.blank_video(media)
    video["mapping_confirmed"] = True
    video["words"] = [core.occurrence({"text": t}) for t in ["ΣΧΟΛΕΙΟ", "ΜΑΘΗΤΗΣ", "Απαντήσεις / Ερωτήσεις"]]
    return video


class TimingTests(unittest.TestCase):
    def test_one_press_queue_and_unicode_srt(self):
        v = fixture()
        for f in [58, 116, 152]:
            core.mark_start(v, f)
        self.assertEqual(core.end_frame(v, 0), 116)
        self.assertTrue(core.validate(v)[0])  # Last END is mandatory.
        core.mark_end(v, 213)
        text = core.srt_text(v)
        self.assertIn("00:00:02,320 --> 00:00:04,640\nΣΧΟΛΕΙΟ", text)
        self.assertIn("Απαντήσεις / Ερωτήσεις", text)
        v["gap_frames"] = 1
        self.assertIn("00:00:02,320 --> 00:00:04,600", core.srt_text(v))

    def test_pause_override_survives_next_start_and_corrections(self):
        v = fixture()
        core.mark_start(v, 10)
        core.mark_end(v, 40)
        core.mark_start(v, 200)
        self.assertEqual(core.end_frame(v, 0), 40)
        core.move_boundary(v, 1, "start", -1)
        self.assertEqual(core.end_frame(v, 0), 40)
        v["words"][0]["end"] = None
        self.assertEqual(core.end_frame(v, 0), 199)

    def test_accidental_press_undo_redo_restores_queue_atomically(self):
        v, history = fixture(), core.History()
        before = history.snapshot(v)
        core.mark_start(v, 40)
        history.commit(before)
        history.undo(v)
        self.assertEqual(core.next_index(v), 0)
        history.redo(v)
        self.assertEqual(core.next_index(v), 1)
        core.mark_start(v, 90)
        core.remove_last_start(v)
        self.assertEqual(core.next_index(v), 1)

    def test_collision_and_gap_never_silently_clamp(self):
        v = fixture()
        core.mark_start(v, 50)
        with self.assertRaises(ValueError):
            core.mark_start(v, 50)
        core.mark_start(v, 60)
        before = copy.deepcopy(v)
        with self.assertRaises(ValueError):
            core.move_boundary(v, 1, "start", -11)
        self.assertEqual(v, before)
        v["gap_frames"] = 2
        with self.assertRaises(ValueError):
            core.mark_start(v, 62)

    def test_mapping_confirmation_and_missing_word_block_export(self):
        v = fixture()
        v["mapping_confirmed"] = False
        with self.assertRaises(ValueError):
            core.mark_start(v, 10)
        with self.assertRaises(ValueError):
            core.srt_text(v)

    def test_explicit_omission_preserves_order_and_warns(self):
        v = fixture()
        v["words"][1]["excluded"] = True
        core.mark_start(v, 10)
        core.mark_start(v, 100)
        core.mark_end(v, 150)
        errors, warnings = core.validate(v)
        self.assertFalse(errors)
        self.assertTrue(any("παραλείψεις" in w for w in warnings))
        self.assertNotIn("ΜΑΘΗΤΗΣ", core.srt_text(v))
        self.assertIn("\n2\n", core.srt_text(v))

    def test_vfr_indexes_and_final_frame_boundary(self):
        v = fixture()
        v["media"] = {"frames_us": [0, 33000, 71000, 121000, 160000], "duration_us": 200000}
        v["words"] = v["words"][:1]
        core.mark_start(v, 3)
        core.mark_end(v, 5)
        self.assertIn("00:00:00,121 --> 00:00:00,200", core.srt_text(v))
        self.assertEqual(core.frame_at(v, .073), 2)

    def test_submillisecond_rounding_cannot_make_zero_length_caption(self):
        v = fixture()
        v["media"] = {"frames_us": [0, 100, 200], "duration_us": 300}
        v["words"] = v["words"][:1]
        core.mark_start(v, 0)
        core.mark_end(v, 1)
        with self.assertRaises(ValueError):
            core.srt_text(v)


class PersistenceTests(unittest.TestCase):
    def test_save_restore_backup_and_original_hash(self):
        with tempfile.TemporaryDirectory(dir=core.ROOT) as folder:
            root = Path(folder)
            with patch.object(core, "DATA", root / "projects"):
                original = root / "original.mov"
                original.write_bytes(b"immutable test media")
                source = core.fingerprint(original)
                v = fixture()
                v["media"]["source"] = source
                p = core.make_project({"title": "Εκπαίδευση", "source": source}, [v])
                target = core.DATA / "project.json"
                core.save_project(p, target)
                core.mark_start(v, 25)
                core.save_project(p, target)
                loaded = core.load_project(target)
                self.assertEqual(core.next_index(loaded["videos"][0]), 1)
                self.assertEqual(len(list((target.parent / "backups").glob("*.json"))), 1)
                self.assertEqual(core.fingerprint(original), source)
                self.assertFalse(core.verify_sources(loaded))
                original.write_bytes(b"changed fixture")
                self.assertTrue(core.verify_sources(loaded))

    def test_project_write_outside_workspace_storage_is_rejected(self):
        with self.assertRaises(ValueError):
            core.save_project({}, core.ROOT.parent / "original.json")

    def test_failed_atomic_replace_preserves_previous_project(self):
        with tempfile.TemporaryDirectory(dir=core.ROOT) as folder:
            p = Path(folder) / "saved.json"
            core.atomic_write(p, "old")
            with patch("core.os.replace", side_effect=OSError("disk failure")):
                with self.assertRaises(OSError):
                    core.atomic_write(p, "new")
            self.assertEqual(p.read_text(), "old")
            self.assertEqual(list(Path(folder).glob("*.tmp")), [])


class VocabularyTests(unittest.TestCase):
    def test_real_docx_provenance_continuations_and_ambiguities(self):
        source = core.ROOT.parent / "Εκπαίδευση" / "Εκπαίδευση.docx"
        if not source.exists():
            self.skipTest("Source fixture is not on this computer")
        before = core.fingerprint(source)
        parsed = core.parse_vocabulary(source)
        texts = [e["text"] for e in parsed["entries"]]
        self.assertEqual(sum(r["bullet"] for r in parsed["raw_cells"]), 122)
        self.assertEqual(texts[:2], ["Παιδικός σταθμός", "Νηπιαγωγείο"])
        self.assertIn("Μαθητικές Εκλογές", texts)
        self.assertIn("Κοινωνικός λειτουργός", texts)
        self.assertIn("Απαντήσεις / Ερωτήσεις", texts)
        self.assertIn("48ωρη", texts)  # Must not silently merge a separate bullet.
        self.assertNotIn("Ρήματα", texts)
        self.assertEqual(core.fingerprint(source), before)


if __name__ == "__main__":
    unittest.main()
