"""SignSync — keyboard-first, offline sign vocabulary caption timing."""
from __future__ import annotations

import copy
import json
import os
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QEvent, QLockFile
from PySide6.QtGui import QColor, QPainter, QPen, QFont
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QComboBox, QTableWidget, QTableWidgetItem, QHeaderView,
    QAbstractItemView, QSplitter, QDialog, QDialogButtonBox, QFileDialog,
    QMessageBox, QLineEdit, QPlainTextEdit, QCheckBox, QInputDialog,
    QProgressDialog, QGroupBox, QSpinBox,
)

import core
from media import probe, create_player, local_path


STYLE = """
QMainWindow, QDialog { background: #111923; color: #e9eef5; }
QWidget { color: #e9eef5; font-family: 'Segoe UI'; font-size: 13px; }
QLabel { background: transparent; }
QPushButton { background: #28394a; border: 1px solid #3a5066; border-radius: 6px; padding: 8px 12px; }
QPushButton:hover { background: #36516a; }
QPushButton:disabled { color: #738294; background: #1d2732; }
QPushButton#primary { background: #23796d; border-color: #46baa1; font-weight: 600; }
QTableWidget, QLineEdit, QPlainTextEdit, QComboBox, QSpinBox { background: #182430; border: 1px solid #354b60; selection-background-color: #286f69; padding: 5px; }
QHeaderView::section { background: #233446; color: #bbcada; padding: 7px; border: 0; }
QGroupBox { border: 1px solid #354b60; border-radius: 8px; margin-top: 14px; padding: 12px; }
QGroupBox::title { subcontrol-origin: margin; left: 14px; }
QCheckBox { spacing: 7px; }
QToolTip { background: #233446; color: white; border: 1px solid #4c7089; }
QScrollBar:vertical { background: #182430; width: 12px; }
QScrollBar::handle:vertical { background: #526578; min-height: 25px; }
"""


def button(text, callback, primary=False):
    result = QPushButton(text)
    if primary:
        result.setObjectName("primary")
    result.clicked.connect(callback)
    return result


def label(text, size=13, color=None):
    result = QLabel(text)
    result.setWordWrap(True)
    result.setStyleSheet(f"font-size: {size}px;" + (f"color: {color};" if color else ""))
    return result


class Worker(QThread):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, operation, parent=None):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        try:
            self.done.emit(self.operation(self.progress.emit))
        except Exception as error:
            traceback.print_exc()
            self.failed.emit(str(error))


class Timeline(QWidget):
    seekRequested = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(90)
        self.video = None
        self.frame = 0
        self.zoom = 1

    def bounds(self):
        count = core.frame_count(self.video) if self.video else 1
        span = max(25, count // self.zoom)
        left = max(0, min(self.frame - span // 2, count - span))
        return left, min(count, left + span)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#16222e"))
        if not self.video:
            painter.setPen(QColor("#8096aa"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Ανοίξτε μια ενότητα για να ξεκινήσετε")
            return
        left, right = self.bounds()
        scale = (self.width() - 24) / max(1, right - left)
        x = lambda f: int(12 + (f - left) * scale)
        for i, word in enumerate(self.video["words"]):
            start = word["start"]
            if start is None or word.get("excluded"):
                continue
            end = core.end_frame(self.video, i)
            end = end if end is not None else max(start + 1, self.frame)
            if end < left or start > right:
                continue
            a, b = x(max(left, start)), x(min(right, end))
            painter.fillRect(a, 30, max(2, b - a), 30, QColor("#23796d"))
            painter.setPen(QColor("#72dfc5"))
            painter.drawLine(x(start), 22, x(start), 64)
        painter.setPen(QPen(QColor("#ffcc7a"), 2))
        painter.drawLine(x(self.frame), 12, x(self.frame), 72)
        painter.setPen(QColor("#aabccc"))
        painter.drawText(12, 84, core.srt_time(core.frame_us(self.video, left)))
        painter.drawText(max(12, self.width() - 105), 84, core.srt_time(core.frame_us(self.video, right)))

    def mousePressEvent(self, event):
        if self.video:
            left, right = self.bounds()
            ratio = (event.position().x() - 12) / max(1, self.width() - 24)
            self.seekRequested.emit(max(0, min(core.frame_count(self.video) - 1, round(left + ratio * (right - left)))))

    def wheelEvent(self, event):
        self.zoom = max(1, min(32, self.zoom * 2 if event.angleDelta().y() > 0 else self.zoom // 2))
        self.update()


class MappingDialog(QDialog):
    def __init__(self, vocabulary, video, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Προετοιμασία λέξεων για " + Path(video["media"]["source"]["path"]).name)
        self.resize(1100, 730)
        self.vocabulary = vocabulary
        self.entries = copy.deepcopy(video["words"])
        layout = QVBoxLayout(self)
        layout.addWidget(label("Επιβεβαιώστε ποιες λέξεις εμφανίζονται και με ποια σειρά", 22))
        is_txt = Path(vocabulary["source"]["path"]).suffix.lower() == ".txt"
        order_help = ("Η αριστερή λίστα ακολουθεί τις μη κενές γραμμές του TXT, με μία λέξη ή φράση ανά γραμμή."
                      if is_txt else "Η αριστερή λίστα προτείνει ανάγνωση ανά στήλη του Word.")
        layout.addWidget(label(order_help + " Επιλέξτε εύρος με Shift ή πολλές εγγραφές με Ctrl. Δεξιά μπορείτε να αλλάξετε κείμενο με διπλό κλικ, να ενώσετε, να χωρίσετε ή να επαναλάβετε λήμματα.", color="#aabccc"))
        split = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Αναζήτηση στο λεξιλόγιο…")
        ll.addWidget(self.search)
        self.pool = QTableWidget(0, 3)
        self.pool.setHorizontalHeaderLabels(["Λήμμα", "Πηγή", "Χρειάζεται έλεγχος"])
        self.pool.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pool.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.pool.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pool.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.pool.setColumnWidth(1, 130)
        self.pool.setColumnWidth(2, 155)
        for entry in vocabulary["entries"]:
            r = self.pool.rowCount()
            self.pool.insertRow(r)
            for c, text in enumerate([entry["text"], "; ".join(entry["sources"]), entry["notes"]]):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.pool.setItem(r, c, item)
        ll.addWidget(self.pool)
        ll.addWidget(button("Προσθήκη επιλεγμένων →", self.add_selected, True))
        split.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        self.count = label("")
        rl.addWidget(self.count)
        self.assigned = QTableWidget(0, 1)
        self.assigned.setHorizontalHeaderLabels(["Σειρά εμφάνισης σε αυτό το βίντεο"])
        self.assigned.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.assigned.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.assigned.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        rl.addWidget(self.assigned)
        row = QHBoxLayout()
        for text, callback in [("↑", lambda: self.move(-1)), ("↓", lambda: self.move(1)),
                               ("Ένωση", self.merge), ("Διαχωρισμός", self.split),
                               ("Αφαίρεση", self.remove)]:
            row.addWidget(button(text, callback))
        rl.addLayout(row)
        rl.addWidget(button("Προσθήκη άλλου λήμματος…", self.add_custom))
        split.addWidget(right)
        split.setSizes([570, 470])
        layout.addWidget(split, 1)
        self.confirmed = QCheckBox("Έλεγξα τη σειρά και ότι κάθε γραμμή αντιστοιχεί σε ένα caption αυτού του βίντεο.")
        layout.addWidget(self.confirmed)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        controls.button(QDialogButtonBox.StandardButton.Ok).setText("Επιβεβαίωση λίστας")
        controls.button(QDialogButtonBox.StandardButton.Cancel).setText("Άκυρο")
        controls.accepted.connect(self.accept_mapping)
        controls.rejected.connect(self.reject)
        layout.addWidget(controls)
        self.search.textChanged.connect(self.filter_pool)
        self.refresh()

    def filter_pool(self, text):
        text = text.casefold()
        for r in range(self.pool.rowCount()):
            self.pool.setRowHidden(r, text not in self.pool.item(r, 0).text().casefold())

    def rows(self):
        return sorted({i.row() for i in self.assigned.selectedIndexes()})

    def collect(self):
        for r, entry in enumerate(self.entries):
            entry["text"] = core.normalize(self.assigned.item(r, 0).text())

    def refresh(self):
        self.assigned.setRowCount(len(self.entries))
        for r, entry in enumerate(self.entries):
            self.assigned.setItem(r, 0, QTableWidgetItem(entry["text"]))
        self.count.setText(f"{len(self.entries)} εμφανίσεις λημμάτων")
        self.confirmed.setChecked(False)

    def add_selected(self):
        self.collect()
        for r in sorted({i.row() for i in self.pool.selectedIndexes() if not self.pool.isRowHidden(i.row())}):
            self.entries.append(core.occurrence(self.vocabulary["entries"][r]))
        self.pool.clearSelection()
        self.refresh()

    def add_custom(self):
        text, ok = QInputDialog.getText(self, "Άλλο λήμμα", "Κείμενο caption:")
        if ok and core.normalize(text):
            self.collect()
            self.entries.append(core.occurrence({"text": core.normalize(text)}))
            self.refresh()

    def remove(self):
        self.collect()
        for r in reversed(self.rows()):
            self.entries.pop(r)
        self.refresh()

    def move(self, delta):
        self.collect()
        rows = self.rows()
        if len(rows) == 1 and 0 <= rows[0] + delta < len(self.entries):
            r = rows[0]
            self.entries[r], self.entries[r + delta] = self.entries[r + delta], self.entries[r]
            self.refresh()
            self.assigned.selectRow(r + delta)

    def merge(self):
        self.collect()
        rows = self.rows()
        if len(rows) < 2 or rows != list(range(rows[0], rows[-1] + 1)):
            QMessageBox.information(self, "Ένωση", "Επιλέξτε τουλάχιστον δύο διαδοχικές γραμμές.")
            return
        combined = core.occurrence({"text": " ".join(self.entries[r]["text"] for r in rows),
                                    "sources": sum((self.entries[r].get("sources", []) for r in rows), [])})
        self.entries[rows[0]:rows[-1] + 1] = [combined]
        self.refresh()

    def split(self):
        self.collect()
        rows = self.rows()
        if len(rows) != 1:
            return
        entry = self.entries[rows[0]]
        text, ok = QInputDialog.getMultiLineText(self, "Διαχωρισμός λήμματος", "Ένα caption ανά γραμμή:", entry["text"].replace(" / ", "\n"))
        parts = [core.normalize(t) for t in text.splitlines() if core.normalize(t)]
        if ok and len(parts) > 1:
            self.entries[rows[0]:rows[0] + 1] = [core.occurrence({"text": t, "sources": entry.get("sources", [])}) for t in parts]
            self.refresh()

    def accept_mapping(self):
        self.collect()
        if not self.entries or any(not e["text"] for e in self.entries):
            QMessageBox.warning(self, "Λίστα", "Χρειάζεται τουλάχιστον ένα λήμμα και κανένα κενό κείμενο.")
        elif not self.confirmed.isChecked():
            QMessageBox.information(self, "Επιβεβαίωση", "Ελέγξτε τη λίστα και επιλέξτε το πλαίσιο επιβεβαίωσης.")
        else:
            self.accept()


class MainWindow(QMainWindow):
    def __init__(self, auto_open=True):
        super().__init__()
        self.setWindowTitle("SignSync · Συγχρονισμός λεξιλογίου νοηματικής")
        self.resize(1360, 900)
        self.project = None
        self.project_path = None
        self.project_lock = None
        self.player = None
        self.frame = 0
        self.histories = {}
        self.worker = None
        self.save_failed = False
        self.seek_pending = False
        self.seek_generation = 0
        self.last_preview = None
        self._refreshing = False
        self.setup_ui()
        QApplication.instance().installEventFilter(self)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(30)
        QTimer.singleShot(0, self.init_player)
        if auto_open:
            QTimer.singleShot(100, self.open_last)

    @property
    def video(self):
        if not self.project:
            return None
        return self.project["videos"][self.project["selected_video"]]

    @property
    def history(self):
        return self.histories.setdefault(self.video["id"], core.History())

    def setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        toolbar = QHBoxLayout()
        toolbar.addWidget(label("SignSync", 28, "#77dec7"))
        toolbar.addWidget(label("Τοπικός συγχρονισμός · Τα πρωτότυπα παραμένουν ανέπαφα", color="#aabccc"), 1)
        toolbar.addWidget(button("Νέα ενότητα", self.new_project))
        toolbar.addWidget(button("Άνοιγμα project", self.open_dialog))
        toolbar.addWidget(button("Οδηγίες", self.help))
        layout.addLayout(toolbar)
        navigation = QHBoxLayout()
        self.section = label("Δεν έχει ανοίξει ενότητα", 17)
        navigation.addWidget(self.section, 1)
        self.video_combo = QComboBox()
        self.video_combo.setMinimumWidth(230)
        self.video_combo.currentIndexChanged.connect(self.switch_video)
        self.video_combo.activated.connect(lambda: self.table.setFocus())
        navigation.addWidget(self.video_combo)
        navigation.addWidget(button("Λέξεις / αντιστοίχιση…", self.mapping))
        layout.addLayout(navigation)
        splitter = QSplitter()
        left = QWidget()
        vl = QVBoxLayout(left)
        self.surface = QWidget()
        self.surface.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.surface.setMinimumSize(480, 270)
        self.surface.setStyleSheet("background: black;")
        self.surface.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        vl.addWidget(self.surface, 1)
        self.preview_label = label("Προεπισκόπηση υποτίτλου", 21, "#ffffff")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumHeight(44)
        vl.addWidget(self.preview_label)
        controls = QHBoxLayout()
        self.play_button = button("▶ Αναπαραγωγή · Enter", self.toggle_play)
        controls.addWidget(self.play_button)
        controls.addWidget(button("−1 καρέ", lambda: self.step(-1)))
        controls.addWidget(button("+1 καρέ", lambda: self.step(1)))
        self.speed_combo = QComboBox()
        self.speed_combo.addItems(["0,25×", "0,5×", "0,75×", "1×"])
        self.speed_combo.setCurrentIndex(2)
        self.speed_combo.currentIndexChanged.connect(self.speed_changed)
        self.speed_combo.activated.connect(lambda: self.table.setFocus())
        controls.addWidget(self.speed_combo)
        self.preview_check = QCheckBox("Πάνω στο βίντεο")
        self.preview_check.setChecked(True)
        self.preview_check.toggled.connect(lambda: setattr(self, "last_preview", None))
        controls.addWidget(self.preview_check)
        vl.addLayout(controls)
        self.clock_label = label("00:00:00,000 · καρέ 0", 15, "#ffcc7a")
        vl.addWidget(self.clock_label)
        self.timeline = Timeline()
        self.timeline.seekRequested.connect(self.seek_frame)
        vl.addWidget(self.timeline)
        vl.addWidget(label("Κλικ: μετάβαση · Ροδέλα: zoom · ←/→: ένα καρέ · Shift+←/→: δέκα καρέ", color="#aabccc"))
        splitter.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        group = QGroupBox("Σειρά σήμανσης")
        gl = QVBoxLayout(group)
        self.action_label = label("ΕΠΟΜΕΝΗ ΕΝΕΡΓΕΙΑ · ΕΝΑΡΞΗ", 12, "#77dec7")
        gl.addWidget(self.action_label)
        self.next_label = label("Επιβεβαιώστε τις λέξεις", 28)
        gl.addWidget(self.next_label)
        self.after_label = label("Ακολουθεί: —", 16, "#aabccc")
        gl.addWidget(self.after_label)
        self.counter = label("0 / 0 ολοκληρωμένα λήμματα", 14)
        gl.addWidget(self.counter)
        self.mark_button = button("SPACE · ΕΝΑΡΞΗ λήμματος", self.mark, True)
        gl.addWidget(self.mark_button)
        gl.addWidget(label("Space: έναρξη → λήξη → επόμενο λήμμα", color="#aabccc"))
        rl.addWidget(group)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Λήμμα", "START", "END", "Έλεγχος"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 103)
        self.table.setColumnWidth(2, 103)
        self.table.setColumnWidth(3, 76)
        self.table.cellClicked.connect(self.cell_clicked)
        self.table.cellDoubleClicked.connect(lambda r, c: self.seek_row(r))
        rl.addWidget(self.table, 1)
        edit = QHBoxLayout()
        self.boundary_combo = QComboBox()
        self.boundary_combo.addItems(["START", "END"])
        self.boundary_combo.activated.connect(lambda: self.table.setFocus())
        edit.addWidget(self.boundary_combo)
        edit.addWidget(button("−1", lambda: self.nudge(-1)))
        edit.addWidget(button("+1", lambda: self.nudge(1)))
        edit.addWidget(button("Στην τρέχουσα θέση", self.set_boundary))
        rl.addLayout(edit)
        corrections = QHBoxLayout()
        corrections.addWidget(button("Undo", self.undo))
        corrections.addWidget(button("Redo", self.redo))
        corrections.addWidget(button("Αυτόματο END", self.clear_end))
        rl.addLayout(corrections)
        checks = QHBoxLayout()
        checks.addWidget(button("Ελέγχθηκε ✓", self.review))
        checks.addWidget(button("Παράλειψη λήμματος", self.exclude))
        rl.addLayout(checks)
        gap = QHBoxLayout()
        gap.addWidget(label("Κενό στα αυτόματα END:"))
        self.gap_combo = QComboBox()
        self.gap_combo.addItems(["0 καρέ", "1 καρέ", "2 καρέ"])
        self.gap_combo.setToolTip("Αφορά μόνο END που υπολογίζονται από το επόμενο START. Η λήξη που σημειώνετε με SPACE διατηρείται ακριβώς.")
        self.gap_combo.currentIndexChanged.connect(self.gap_changed)
        self.gap_combo.activated.connect(lambda: self.table.setFocus())
        gap.addWidget(self.gap_combo)
        rl.addLayout(gap)
        splitter.addWidget(right)
        splitter.setSizes([780, 550])
        layout.addWidget(splitter, 1)
        bottom = QHBoxLayout()
        self.status = label("Ανοίξτε μια ενότητα ή ένα αποθηκευμένο project.", color="#aabccc")
        bottom.addWidget(self.status, 1)
        bottom.addWidget(button("Αποθήκευση", self.persist))
        bottom.addWidget(button("Έλεγχος", self.validation_dialog))
        bottom.addWidget(button("Εξαγωγή SRT", self.export, True))
        layout.addLayout(bottom)

    def notify(self, message, error=False):
        self.status.setText(message)
        self.status.setStyleSheet("color: " + ("#ffb087" if error else "#aabccc"))

    def init_player(self):
        try:
            self.player = create_player(self.surface.winId())
        except Exception as error:
            self.notify("Αδυναμία εκκίνησης player: " + str(error), True)

    def run_worker(self, title, operation, callback):
        if self.worker is not None and self.worker.isRunning():
            return
        self.pause()
        progress = QProgressDialog(title, "", 0, 0, self)
        progress.setWindowTitle("SignSync")
        progress.setWindowModality(Qt.WindowModality.ApplicationModal)
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)
        progress.show()
        worker = Worker(operation, self)
        self.worker = worker
        worker.progress.connect(progress.setLabelText)
        def completed(value):
            progress.close()
            try:
                callback(value)
            except Exception as error:
                traceback.print_exc()
                QMessageBox.critical(self, "Δεν ολοκληρώθηκε", str(error))
        worker.done.connect(completed)
        worker.failed.connect(lambda text: (progress.close(), QMessageBox.critical(self, "Δεν ολοκληρώθηκε", text)))
        worker.start()

    def new_project(self):
        if self.project and not self.persist():
            return
        default = core.ROOT.parent / "Εκπαίδευση"
        if not default.is_dir():
            default = core.ROOT.parent
        vocabulary_path, _ = QFileDialog.getOpenFileName(
            self, "Επιλέξτε το λεξιλόγιο Word ή TXT", str(default),
            "Λεξιλόγιο (*.docx *.txt);;Word (*.docx);;Κείμενο TXT (*.txt)")
        if not vocabulary_path:
            return
        videos, _ = QFileDialog.getOpenFileNames(self, "Επιλέξτε τα βίντεο της ενότητας", str(Path(vocabulary_path).parent), "Βίντεο (*.mov *.MOV *.mp4 *.mkv *.avi)")
        if not videos:
            return
        def operation(progress):
            progress("Ανάγνωση λεξιλογίου…")
            vocabulary = core.parse_vocabulary(local_path(vocabulary_path))
            result = []
            for i, path in enumerate(sorted(videos), 1):
                progress(f"Έλεγχος βίντεο {i}/{len(videos)}: {Path(path).name}\nΑνάγνωση frames και αποτυπώματος — χωρίς μετατροπή.")
                result.append(core.blank_video(probe(path)))
            return core.make_project(vocabulary, result)
        def ready(project):
            path = core.DATA / project["id"] / "project.json"
            core.save_project(project, path)
            self.attach(project, path)
        self.run_worker("Προετοιμασία ενότητας…", operation, ready)

    def open_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Άνοιγμα project / backup", str(core.DATA), "SignSync (*.json)")
        if path:
            self.open_project(Path(path))

    def open_last(self):
        state = core.ROOT / "last_project.json"
        if state.exists():
            try:
                path = Path(json.loads(state.read_text(encoding="utf-8"))["path"])
                self.open_project(path)
            except Exception as error:
                self.notify(str(error), True)

    def open_project(self, path):
        if self.project and not self.persist():
            return
        def operation(progress):
            progress("Έλεγχος project και αρχικών αρχείων…")
            project = core.load_project(path)
            errors = core.verify_sources(project)
            if errors:
                raise ValueError("Δεν ανοίγει για επεξεργασία επειδή άλλαξαν ή λείπουν πηγές:\n" + "\n".join(errors))
            return project
        def ready(project):
            target = Path(path)
            if target.parent.name == "backups":
                target = core.DATA / core.uid() / "project.json"
                core.save_project(project, target)
            self.attach(project, target)
        self.run_worker("Έλεγχος αρχείων…", operation, ready)

    def attach(self, project, path):
        lock = QLockFile(str(path) + ".lock")
        lock.setStaleLockTime(0)
        if self.project_path != Path(path) and not lock.tryLock(0):
            QMessageBox.warning(self, "Project ανοιχτό", "Το project χρησιμοποιείται από άλλη εκτέλεση του SignSync.")
            return
        if self.project_path != Path(path):
            if self.project_lock:
                self.project_lock.unlock()
            self.project_lock = lock
        self.project, self.project_path = project, Path(path)
        self.histories.clear()
        self.save_failed = False
        self.section.setText(project["section"])
        self.video_combo.blockSignals(True)
        self.video_combo.clear()
        self.video_combo.addItems([Path(v["media"]["source"]["path"]).name for v in project["videos"]])
        index = min(max(0, project.get("selected_video", 0)), len(project["videos"]) - 1)
        project["selected_video"] = index
        self.video_combo.setCurrentIndex(index)
        self.video_combo.blockSignals(False)
        core.atomic_write(core.ROOT / "last_project.json", json.dumps({"path": str(path)}, ensure_ascii=False))
        self.load_video()

    def switch_video(self, index):
        if self.project and index >= 0:
            if not self.persist():
                self.video_combo.blockSignals(True)
                self.video_combo.setCurrentIndex(self.project["selected_video"])
                self.video_combo.blockSignals(False)
                return
            self.project["selected_video"] = index
            self.load_video()

    def load_video(self):
        self.pause()
        self.frame = self.video.get("resume_frame", 0)
        self.last_preview = None
        self.seek_generation += 1
        generation = self.seek_generation
        self.seek_pending = True
        if self.player:
            self.player.command("loadfile", str(local_path(self.video["media"]["source"]["path"])))
            self.player.pause = True
            QTimer.singleShot(150, lambda: self.finish_load(generation))
        self._refreshing = True
        self.speed_combo.setCurrentIndex(min(range(4), key=lambda i: abs([.25, .5, .75, 1][i] - self.video.get("speed", .75))))
        self.gap_combo.setCurrentIndex(self.video["gap_frames"])
        self._refreshing = False
        self.refresh()
        self.notify("Επιβεβαιώστε τη λίστα από «Λέξεις / αντιστοίχιση» πριν από τη σήμανση." if not self.video["mapping_confirmed"] else "Έτοιμο · Enter για αναπαραγωγή, Space εναλλάξ για έναρξη και λήξη.")

    def finish_load(self, generation, attempt=0):
        if generation != self.seek_generation:
            return
        if self.player.time_pos is None:
            if attempt < 100:
                QTimer.singleShot(100, lambda: self.finish_load(generation, attempt + 1))
            else:
                self.notify("Δεν φορτώθηκε το βίντεο στον player.", True)
            return
        self.player.speed = self.video.get("speed", .75)
        self.seek_frame(self.video.get("resume_frame", 0))

    def mapping(self):
        if not self.video:
            return
        self.pause()
        dialog = MappingDialog(self.project["vocabulary"], self.video, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if any(w["start"] is not None for w in self.video["words"]):
            response = QMessageBox.question(self, "Νέα λίστα", "Η εφαρμογή νέας λίστας θα μηδενίσει τα timings μόνο αυτού του βίντεο. Συνέχεια; Υπάρχει Undo και backup.", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if response != QMessageBox.StandardButton.Yes:
                return
        def action():
            self.video["words"] = dialog.entries
            for word in self.video["words"]:
                word.update(start=None, end=None, reviewed=False, excluded=False)
            self.video["mapping_confirmed"] = True
        self.edit(action)

    def persist(self):
        if not self.project:
            return True
        self.video["resume_frame"] = self.frame
        try:
            core.save_project(self.project, self.project_path)
            self.save_failed = False
            self.notify("Αποθηκεύτηκε τοπικά · αυτόματο backup ενεργό")
            return True
        except Exception as error:
            self.save_failed = True
            self.pause()
            self.notify("Η αποθήκευση απέτυχε. Η εργασία παραμένει στη μνήμη: " + str(error), True)
            return False

    def edit(self, action):
        if not self.video or self.save_failed:
            if self.save_failed:
                self.notify("Διορθώστε το πρόβλημα αποθήκευσης και πατήστε Αποθήκευση.", True)
            return
        before = self.history.snapshot(self.video)
        try:
            result = action()
            errors, _ = core.validate(self.video, complete=False)
            if errors:
                raise ValueError(errors[0])
        except (ValueError, IndexError) as error:
            self.video.update(before)
            self.notify(str(error), True)
            return
        self.history.commit(before)
        self.persist()
        self.refresh()
        return result

    def ready_to_mark(self):
        return self.video and self.player and not self.seek_pending and self.player.time_pos is not None

    def current_frame(self):
        if not self.ready_to_mark():
            raise ValueError("Περιμένετε να ολοκληρωθεί η φόρτωση / μετακίνηση του βίντεο.")
        return core.frame_at(self.video, self.player.time_pos)

    def mark(self):
        if not self.ready_to_mark():
            self.notify("Περιμένετε να ολοκληρωθεί η μετακίνηση του player.", True)
            return
        boundary, _ = core.next_marker(self.video)
        if self.player.eof_reached and boundary == "start":
            self.notify("Φτάσατε στο τέλος. Μετακινηθείτε πίσω για νέο START.", True)
            return
        frame = core.frame_count(self.video) if self.player.eof_reached else self.current_frame()
        result = self.edit(lambda: core.mark_next(self.video, frame))
        if result is not None:
            _, index = result
            self.table.selectRow(index)
            self.table.scrollToItem(self.table.item(index, 0))

    def end(self):
        if not self.ready_to_mark():
            return
        if core.next_marker(self.video)[0] != "end":
            self.notify("Δεν υπάρχει ανοιχτό λήμμα για λήξη.", True)
            return
        self.mark()

    def backspace(self):
        if not self.video:
            return
        self.pause()
        result = self.edit(lambda: core.remove_last_marker(self.video))
        if result:
            _, frame = result
            target = core.frame_at(self.video, max(0, core.frame_us(self.video, frame) / 1e6 - 1))
            boundary, index = core.next_marker(self.video)
            if boundary == "end":
                target = max(target, self.video["words"][index]["start"])
            self.seek_frame(target)

    def pause(self):
        if self.player:
            self.player.pause = True

    def toggle_play(self):
        if self.ready_to_mark():
            if self.save_failed:
                return
            self.player.pause = not self.player.pause
            if self.player.pause:
                self.persist()

    def seek_frame(self, frame):
        if not self.video or not self.player:
            return
        self.pause()
        frame = max(0, min(core.frame_count(self.video) - 1, frame))
        self.seek_generation += 1
        generation = self.seek_generation
        self.seek_pending = True
        self.player.command("seek", core.frame_us(self.video, frame) / 1e6, "absolute+exact")
        QTimer.singleShot(40, lambda: self.finish_seek(generation, frame))

    def finish_seek(self, generation, target, attempt=0):
        if generation != self.seek_generation:
            return
        position = self.player.time_pos
        actual = core.frame_at(self.video, position) if position is not None else -1
        if self.player.seeking or actual != target:
            if attempt < 100:
                QTimer.singleShot(30, lambda: self.finish_seek(generation, target, attempt + 1))
                return
            self.notify("Το seek δεν έφτασε στο ζητούμενο καρέ. Δοκιμάστε άλλη θέση πριν από σήμανση.", True)
            return
        self.frame = actual
        self.seek_pending = False
        self.video["resume_frame"] = actual

    def step(self, delta):
        if self.ready_to_mark():
            self.seek_frame(self.current_frame() + delta)

    def selected(self):
        row = self.table.currentRow()
        if row < 0:
            raise ValueError("Επιλέξτε πρώτα ένα caption.")
        return row

    def nudge(self, delta):
        if not self.video:
            return
        self.pause()
        try:
            row = self.selected()
        except ValueError as error:
            self.notify(str(error), True)
            return
        boundary = "start" if self.boundary_combo.currentIndex() == 0 else "end"
        self.edit(lambda: core.move_boundary(self.video, row, boundary, delta))
        self.table.selectRow(row)
        target = self.video["words"][row]["start"] if boundary == "start" else core.end_frame(self.video, row)
        if target is not None:
            self.seek_frame(target)

    def set_boundary(self):
        if not self.ready_to_mark():
            return
        self.pause()
        def action():
            row = self.selected()
            word = self.video["words"][row]
            boundary = "start" if self.boundary_combo.currentIndex() == 0 else "end"
            if word["start"] is None:
                raise ValueError("Σημάνετε πρώτα το START με Space.")
            word[boundary] = core.frame_count(self.video) if boundary == "end" and self.player.eof_reached else self.current_frame()
            word["reviewed"] = False
        self.edit(action)

    def clear_end(self):
        if self.video:
            self.edit(lambda: self.video["words"][self.selected()].update(end=None, reviewed=False))

    def review(self):
        if self.video:
            self.edit(lambda: self.video["words"][self.selected()].update(reviewed=True))

    def exclude(self):
        if not self.video:
            return
        self.pause()
        def action():
            row = self.table.currentRow()
            row = row if row >= 0 else core.next_index(self.video)
            if row is None:
                raise ValueError("Επιλέξτε λήμμα.")
            word = self.video["words"][row]
            if word["start"] is not None:
                raise ValueError("Για ήδη σημειωμένο λήμμα, αναιρέστε πρώτα το START ή αλλάξτε την αντιστοίχιση.")
            word["excluded"] = not word.get("excluded")
        self.edit(action)

    def undo(self):
        if self.video:
            self.pause()
            try:
                self.history.undo(self.video)
                self.persist()
                self.refresh()
            except ValueError as error:
                self.notify(str(error), True)

    def redo(self):
        if self.video:
            self.pause()
            try:
                self.history.redo(self.video)
                self.persist()
                self.refresh()
            except ValueError as error:
                self.notify(str(error), True)

    def speed_changed(self, index):
        if self.video and self.player and not self._refreshing:
            self.video["speed"] = [.25, .5, .75, 1][index]
            self.player.speed = self.video["speed"]
            self.persist()

    def gap_changed(self, index):
        if self.video and not self._refreshing:
            self.edit(lambda: self.video.update(gap_frames=index))

    def cell_clicked(self, row, col):
        if col in (1, 2):
            self.boundary_combo.setCurrentIndex(col - 1)

    def seek_row(self, row):
        if self.video and 0 <= row < len(self.video["words"]):
            value = self.video["words"][row]["start"]
            if value is not None:
                self.seek_frame(value)

    def refresh(self):
        if not self.video:
            return
        selected = self.table.currentRow()
        video = self.video
        self.table.setRowCount(len(video["words"]))
        active = core.active_indices(video)
        for i, word in enumerate(video["words"]):
            end = core.end_frame(video, i)
            format_frame = lambda value: core.srt_time(core.frame_us(video, value)) if value is not None and 0 <= value <= core.frame_count(video) else "—"
            state = "παράλειψη" if word.get("excluded") else "✓" if word.get("reviewed") else "εκκρεμεί" if word["start"] is None else ""
            if word["start"] is not None and end is not None and not word.get("reviewed"):
                duration = (core.frame_us(video, end) - core.frame_us(video, word["start"])) / 1e6
                if duration < .4 or duration > 8:
                    state = "έλεγχος !"
            for col, text in enumerate([word["text"], format_frame(word["start"]), format_frame(end), state]):
                item = QTableWidgetItem(text)
                if state == "έλεγχος !":
                    item.setForeground(QColor("#ffcc7a"))
                if word.get("excluded"):
                    item.setForeground(QColor("#76899b"))
                if col == 2:
                    item.setToolTip("Χειροκίνητο END" if word["end"] is not None else "Αυτόματο END από το επόμενο START")
                self.table.setItem(i, col, item)
        if selected >= 0 and selected < self.table.rowCount():
            self.table.selectRow(selected)
        boundary, next_i = core.next_marker(video)
        if not video["mapping_confirmed"]:
            self.action_label.setText("ΕΠΟΜΕΝΗ ΕΝΕΡΓΕΙΑ")
            self.next_label.setText("Επιβεβαιώστε τις λέξεις")
        elif boundary is None:
            self.action_label.setText("ΟΛΟΚΛΗΡΩΘΗΚΕ")
            self.next_label.setText("Όλα τα λήμματα σημειώθηκαν")
        else:
            self.action_label.setText("ΕΠΟΜΕΝΗ ΕΝΕΡΓΕΙΑ · " + ("ΕΝΑΡΞΗ" if boundary == "start" else "ΛΗΞΗ"))
            self.next_label.setText(video["words"][next_i]["text"])
        following = next((i for i in active if next_i is not None and i > next_i), None)
        self.after_label.setText("Ακολουθεί: " + (video["words"][following]["text"] if following is not None else "—"))
        completed = sum(core.end_frame(video, i) is not None for i in active)
        self.counter.setText(f"{completed} / {len(active)} ολοκληρωμένα λήμματα")
        self.mark_button.setText("SPACE · " + ("ΕΝΑΡΞΗ λήμματος" if boundary == "start" else "ΛΗΞΗ λήμματος" if boundary == "end" else "Ολοκληρώθηκε"))
        self.mark_button.setEnabled(video["mapping_confirmed"] and boundary is not None)
        self.timeline.video = video
        self.timeline.update()
        self._refreshing = True
        self.gap_combo.setCurrentIndex(video["gap_frames"])
        self._refreshing = False
        self.last_preview = None

    def tick(self):
        if not self.video or not self.player:
            return
        try:
            position = self.player.time_pos
            if position is None:
                return
            if not self.seek_pending:
                self.frame = core.frame_at(self.video, position)
                self.video["resume_frame"] = self.frame
            self.clock_label.setText(f"{core.srt_time(core.frame_us(self.video, self.frame))} / {core.srt_time(self.video['media']['duration_us'])} · καρέ {self.frame} / {core.frame_count(self.video) - 1}" + (" · μετακίνηση…" if self.seek_pending else ""))
            self.play_button.setText("▶ Αναπαραγωγή · Enter" if self.player.pause else "Ⅱ Παύση · Enter")
            self.timeline.frame = self.frame
            self.timeline.update()
            text = ""
            for i in core.active_indices(self.video):
                word = self.video["words"][i]
                if word["start"] is not None and word["start"] <= self.frame:
                    end = core.end_frame(self.video, i)
                    if end is None or self.frame < end:
                        text = word["text"]
            if self.last_preview != (text, self.preview_check.isChecked()):
                self.preview_label.setText(text or "—")
                self.player.osd_align_y = "bottom"
                self.player.osd_font_size = 34
                self.player.show_text(text if self.preview_check.isChecked() else "", 2_000_000)
                self.last_preview = (text, self.preview_check.isChecked())
        except Exception as error:
            self.notify("Player: " + str(error), True)

    def validation_dialog(self):
        if not self.video:
            return
        self.pause()
        errors, warnings = core.validate(self.video)
        text = "\n".join(errors + warnings) if errors or warnings else "Όλοι οι έλεγχοι πέρασαν. Το βίντεο είναι έτοιμο για SRT."
        QMessageBox.information(self, "Έλεγχος timings", text)

    def export(self):
        if not self.video:
            return
        self.pause()
        errors, warnings = core.validate(self.video)
        if errors:
            QMessageBox.warning(self, "Χρειάζονται διορθώσεις", "\n".join(errors[:25]))
            return
        if warnings:
            response = QMessageBox.question(self, "Έλεγχος πριν την εξαγωγή", "\n".join(warnings[:20]) + "\n\nΕξαγωγή με αυτές τις επισημάνσεις;", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if response != QMessageBox.StandardButton.Yes:
                return
        video = self.video
        folder = Path(self.project.get("srt_export_directory", self.project_path.parent / "exports"))
        if not folder.is_dir():
            folder = self.project_path.parent
        base = Path(video["media"]["source"]["path"]).stem + "-" + video["id"][:6]
        suggested = folder / f"{base}.srt"
        version = 2
        while suggested.exists():
            suggested = folder / f"{base}-v{version}.srt"
            version += 1
        filename, _ = QFileDialog.getSaveFileName(
            self, "Αποθήκευση υποτίτλων SRT", str(suggested), "Υπότιτλοι SRT (*.srt)",
            options=QFileDialog.Option.DontConfirmOverwrite)
        if not filename:
            return
        path = Path(filename)
        if str(path).startswith("\\\\"):
            QMessageBox.warning(self, "Φάκελος εξαγωγής", "Επιλέξτε φάκελο σε τοπικό δίσκο.")
            return
        if path.suffix.lower() != ".srt":
            path = path.with_name(path.name + ".srt")
        path = path.resolve()
        source_paths = [Path(self.project["vocabulary"]["source"]["path"]).resolve()]
        source_paths.extend(Path(v["media"]["source"]["path"]).resolve() for v in self.project["videos"])
        if path in source_paths or path == self.project_path.resolve():
            QMessageBox.warning(self, "Φάκελος εξαγωγής", "Επιλέξτε άλλο όνομα. Δεν επιτρέπεται αντικατάσταση αρχικού αρχείου ή project.")
            return
        if path.exists():
            response = QMessageBox.question(
                self, "Αντικατάσταση SRT", f"Το αρχείο υπάρχει ήδη:\n{path}\n\nΝα αντικατασταθεί;",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if response != QMessageBox.StandardButton.Yes:
                return
        if not self.persist():
            return
        def operation(progress):
            progress("Έλεγχος ότι οι πηγές δεν έχουν αλλάξει…")
            errors = core.verify_sources(self.project)
            if errors:
                raise ValueError("\n".join(errors))
            return core.srt_text(video)
        def ready(text):
            core.atomic_write(path, text)
            self.project["srt_export_directory"] = str(path.parent)
            if self.persist():
                self.notify("Εξαγωγή: " + str(path))
            QMessageBox.information(self, "Το SRT είναι έτοιμο", str(path) + "\n\nPremiere: File → Import και μεταφορά στη sequence, στην ίδια αφετηρία με το αντίστοιχο αμοντάριστο βίντεο.")
        self.run_worker("Έλεγχος εξαγωγής…", operation, ready)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.KeyPress or not self.isActiveWindow():
            return super().eventFilter(watched, event)
        if QApplication.activeModalWidget() is not None:
            return False
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QPlainTextEdit, QSpinBox, QComboBox)):
            return False
        key, modifiers = event.key(), event.modifiers()
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        alt = bool(modifiers & Qt.KeyboardModifier.AltModifier)
        handled = True
        if key == Qt.Key.Key_Space and not ctrl and not alt:
            if not event.isAutoRepeat():
                self.end() if shift else self.mark()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not ctrl and not alt:
            if not event.isAutoRepeat():
                self.toggle_play()
        elif key == Qt.Key.Key_Backspace and not ctrl and not alt:
            if not event.isAutoRepeat():
                self.backspace()
        elif ctrl and key == Qt.Key.Key_Z:
            self.redo() if shift else self.undo()
        elif ctrl and key == Qt.Key.Key_S:
            self.persist()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            delta = (-1 if key == Qt.Key.Key_Left else 1) * (10 if shift else 1)
            self.nudge(delta) if alt else self.step(delta)
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            row = max(0, min(self.table.rowCount() - 1, self.table.currentRow() + (-1 if key == Qt.Key.Key_Up else 1)))
            self.table.selectRow(row)
        elif Qt.Key.Key_F5 <= key <= Qt.Key.Key_F8:
            self.speed_combo.setCurrentIndex(key - Qt.Key.Key_F5)
        else:
            handled = False
        return handled or super().eventFilter(watched, event)

    def help(self):
        self.pause()
        QMessageBox.information(self, "Γρήγορες οδηγίες", (
            "1. Νέα ενότητα: επιλέξτε Word ή TXT και βίντεο. Στο TXT γράψτε μία λέξη ή φράση ανά γραμμή· οι κενές γραμμές αγνοούνται.\n"
            "2. Λέξεις / αντιστοίχιση: επιλέξτε και επιβεβαιώστε τη σειρά ανά βίντεο.\n"
            "3. Enter: play/pause. Space: έναρξη του λήμματος.\n"
            "4. Επόμενο Space: λήξη του ίδιου λήμματος. Μετά: έναρξη του επόμενου, λήξη κ.ο.κ. Η οθόνη δείχνει ποια ενέργεια περιμένει.\n"
            "5. Backspace: αναίρεση του τελευταίου END ή START και επιστροφή λίγο πριν. Ctrl+Z / Ctrl+Shift+Z: undo / redo.\n"
            "6. ←/→: προβολή ανά καρέ. Shift: 10 καρέ.\n"
            "7. Επιλέξτε caption και START ή END. Alt+←/→ διορθώνει το όριο.\n"
            "8. F5–F8: 0,25× / 0,5× / 0,75× / 1×.\n"
            "9. Έλεγχος → Εξαγωγή SRT και επιλογή φακέλου / ονόματος.\n\n"
            "Το END είναι το πρώτο καρέ όπου το caption δεν εμφανίζεται. Από το END μέχρι το επόμενο START η εικόνα μένει χωρίς υπότιτλο. "
            "Τα αυτόματα END παλαιότερων συνεδριών διατηρούνται· η ρύθμιση κενού αφορά μόνο αυτά. "
            "Στο τέλος της αναπαραγωγής, ένα Space κλείνει το ανοιχτό λήμμα περιλαμβάνοντας και το τελευταίο καρέ.\n\n"
            "Οι πηγές ανοίγουν μόνο για ανάγνωση. Autosave και 30 προηγούμενα backups βρίσκονται στο SignSync/projects. "
            "Η εναλλαγή έναρξης / λήξης συνεχίζεται από τα αποθηκευμένα timings. Δεν υπάρχουν uploads ή συνδέσεις δικτύου.\n\n"
            "Το SRT μετρά από την αρχή του αρχικού βίντεο. Trims ή αλλαγές ταχύτητας στο Premiere απαιτούν αντίστοιχη μεταφορά χρόνων."))

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "Εργασία σε εξέλιξη", "Περιμένετε να ολοκληρωθεί ο έλεγχος αρχείων πριν κλείσετε την εφαρμογή.")
            event.ignore()
            return
        self.pause()
        if not self.persist():
            event.ignore()
            return
        self.timer.stop()
        if self.player:
            self.player.terminate()
        if self.project_lock:
            self.project_lock.unlock()
        event.accept()


def main():
    if sys.stderr is None:
        sys.stderr = (core.ROOT / "signsync.log").open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = sys.stderr
    app = QApplication(sys.argv)
    app.setApplicationName("SignSync")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
