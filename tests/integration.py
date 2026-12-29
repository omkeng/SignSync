"""Actual Windows player / keyboard integration. Original media are read only."""
import copy
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core
from media import create_player
from PySide6.QtCore import Qt, QPoint, QEvent
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QFileDialog
from app import MainWindow, MappingDialog, STYLE


def wait_for(predicate, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return
        QTest.qWait(20)
    raise AssertionError("Timed out waiting for player / UI state")


def run():
    state_path = core.ROOT / "last_project.json"
    initial_state = state_path.read_text(encoding="utf-8")
    source_path = Path(json.loads(initial_state)["path"])
    source_project = core.load_project(source_path)
    project = copy.deepcopy(source_project)
    test_root = core.DATA / ("qa-" + core.uid())
    test_path = test_root / "project.json"
    core.save_project(project, test_path)
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = MainWindow(auto_open=False)
    window.show()
    window.activateWindow()
    wait_for(lambda: window.player is not None)
    window.attach(project, test_path)
    try:
        wait_for(lambda: window.ready_to_mark())
        # Verify frame-addressed seeks including the first and last frames in EVERY real video.
        for index, video in enumerate(project["videos"]):
            if index:
                window.video_combo.setCurrentIndex(index)
                wait_for(lambda: window.ready_to_mark())
            targets = [0, 1, 58, 116, 249, len(video["media"]["frames_us"]) - 1, 15, 0]
            for target in targets:
                window.seek_frame(target)
                wait_for(lambda: not window.seek_pending)
                actual = window.current_frame()
                assert actual == target, (index, target, actual, window.player.time_pos)
            print("PASS exact seek", Path(video["media"]["source"]["path"]).name, flush=True)
        window.video_combo.setCurrentIndex(0)
        wait_for(lambda: window.ready_to_mark())
        video = window.video
        video["mapping_confirmed"] = True
        video["words"] = [core.occurrence({"text": t}) for t in ["ΔΟΚΙΜΗ Α", "ΔΟΚΙΜΗ Β", "ΔΟΚΙΜΗ Γ"]]
        window.refresh()
        window.table.setFocus()
        window.activateWindow()
        wait_for(lambda: window.isActiveWindow())
        for index, (start, end) in enumerate([(58, 116), (152, 213), (250, 300)]):
            target = start
            window.seek_frame(target)
            wait_for(lambda: not window.seek_pending)
            QTest.keyClick(window.table, Qt.Key.Key_Space)
            QApplication.processEvents()
            if index == 0:
                QApplication.sendEvent(window.table, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space,
                                      Qt.KeyboardModifier.NoModifier, " ", True, 1))
                assert core.next_index(video) == 1
                assert video["words"][0]["end"] is None
            window.seek_frame(end)
            wait_for(lambda: not window.seek_pending)
            QTest.keyClick(window.table, Qt.Key.Key_Space)
        assert [w["start"] for w in video["words"]] == [58, 152, 250], video["words"]
        assert [w["end"] for w in video["words"]] == [116, 213, 300]
        # Holding Space cannot consume another word.
        QApplication.sendEvent(window.table, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space,
                              Qt.KeyboardModifier.NoModifier, " ", True, 1))
        assert len([w for w in video["words"] if w["start"] is not None]) == 3
        # Boundary edits preserve explicitly marked END and the queue.
        window.table.selectRow(1)
        window.boundary_combo.setCurrentIndex(0)
        QTest.keyClick(window.table, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        wait_for(lambda: not window.seek_pending)
        assert video["words"][1]["start"] == 151
        assert core.end_frame(video, 0) == 116
        QTest.keyClick(window.table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert video["words"][1]["start"] == 152
        QTest.keyClick(window.table, Qt.Key.Key_Backspace)
        wait_for(lambda: not window.seek_pending)
        assert core.next_marker(video) == ("end", 2)
        QTest.keyClick(window.table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert video["words"][-1]["end"] == 300
        window.persist()
        loaded = core.load_project(test_path)
        assert [w["start"] for w in loaded["videos"][0]["words"]] == [58, 152, 250]
        # SRT is deliberately synthetic, never a real guessed vocabulary mapping.
        text = core.srt_text(video)
        assert "00:00:02,320 --> 00:00:04,640" in text
        core.atomic_write(test_root / "synthetic-test.srt", text)
        exported = test_root / "exports" / "chosen-test.srt"
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), patch.object(QMessageBox, "information"), patch.object(QFileDialog, "getSaveFileName", return_value=(str(exported), "")):
            window.export()
            wait_for(exported.exists, timeout=60)
            wait_for(lambda: window.worker is None or not window.worker.isRunning())
        assert exported.read_text(encoding="utf-8") == text
        print("PASS keyboard marking, pause END, frame correction, undo, backspace, autosave and SRT", flush=True)
        # Speed changes affect playback, not stored markers.
        saved_starts = [w["start"] for w in video["words"]]
        for speed_index in range(4):
            window.speed_combo.setCurrentIndex(speed_index)
            assert window.player.speed == [.25, .5, .75, 1][speed_index]
        assert [w["start"] for w in video["words"]] == saved_starts
        # Capture markers WHILE playing at every speed, using media position as the oracle.
        video["words"] = [core.occurrence({"text": f"ΔΟΚΙΜΗ ΤΑΧΥΤΗΤΑΣ {i}"}) for i in range(4)]
        window.refresh()
        window.seek_frame(300)
        wait_for(lambda: not window.seek_pending)
        for i in range(4):
            window.speed_combo.setCurrentIndex(i)
            window.player.pause = False
            QTest.qWait(350)
            before = window.current_frame()
            QTest.keyClick(window.table, Qt.Key.Key_Space)
            after = window.current_frame()
            assert before <= video["words"][i]["start"] <= after, (i, before, after, video["words"][i])
            QTest.qWait(300)
            QTest.keyClick(window.table, Qt.Key.Key_Space)
            assert video["words"][i]["end"] is not None
            window.pause()
        print("PASS key capture during playback at all four speeds", flush=True)
        video["words"][-1]["end"] = None
        window.refresh()
        window.seek_frame(core.frame_count(video) - 4)
        wait_for(lambda: not window.seek_pending)
        window.player.pause = False
        wait_for(lambda: bool(window.player.eof_reached))
        QTest.keyClick(window.table, Qt.Key.Key_Space)
        assert video["words"][-1]["end"] == core.frame_count(video)
        print("PASS playback speeds and last-frame END", flush=True)
        # Restore unconfirmed real project state for screenshots; don't save fabricated timing to it.
        project["videos"][0] = copy.deepcopy(source_project["videos"][0])
        window.load_video()
        wait_for(lambda: window.ready_to_mark())
        window.seek_frame(75)
        wait_for(lambda: not window.seek_pending)
        QTest.qWait(200)
        qa = core.ROOT / "qa"
        qa.mkdir(exist_ok=True)
        app.primaryScreen().grabWindow(int(window.winId())).save(str(qa / "main-window.png"))
        top_left = window.mapToGlobal(QPoint(0, 0))
        window.screen().grabWindow(0, top_left.x(), top_left.y(), window.width(), window.height()).save(str(qa / "main-desktop.png"))
        window.player.command("screenshot-to-file", str(qa / "decoded-frame.png"), "video")
        dialog = MappingDialog(project["vocabulary"], window.video, window)
        dialog.show()
        dialog.pool.selectRow(0)
        dialog.add_selected()
        assert len(dialog.entries) == 1
        dialog.pool.selectRow(1)
        dialog.add_selected()
        assert len(dialog.entries) == 2
        QTest.qWait(150)
        dialog.grab().save(str(qa / "mapping.png"))
        dialog.reject()
        print("PASS mapping dialog and screenshots", flush=True)
        core.atomic_write(qa / "results.json", json.dumps({"passed": True, "tested_videos": [Path(v["media"]["source"]["path"]).name for v in project["videos"]], "checks": ["frame seeks", "keyboard marking", "key repeat", "manual END", "boundary corrections", "undo redo", "autosave resume", "Unicode SRT", "four playback speeds", "EOF boundary", "mapping selection"], "qa_project": str(test_root)}, ensure_ascii=False, indent=2))
        return test_root
    finally:
        window.close()
        core.atomic_write(state_path, initial_state)
        print("QA project:", test_root, flush=True)


if __name__ == "__main__":
    print(run())
