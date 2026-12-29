"""Offline vocabulary, timing and persistence. No source file writes."""
from __future__ import annotations

import bisect
import copy
import hashlib
import json
import os
import re
import shutil
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "projects"
SCHEMA = 1


def uid():
    return uuid.uuid4().hex


def fingerprint(path):
    path = Path(path).resolve(strict=True)
    if str(path).startswith("\\\\") or not path.is_file():
        raise ValueError("Επιτρέπονται μόνο αρχεία σε τοπικό δίσκο.")
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(block)
    return {"path": str(path.resolve()), "size": path.stat().st_size,
            "sha256": h.hexdigest()}


def normalize(text):
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", text).strip())


def parse_vocabulary(path):
    """Read Word tables or one entry per nonempty TXT line, without changing sources."""
    path = Path(path)
    if path.suffix.lower() == ".txt":
        return _parse_txt_vocabulary(path)
    if path.suffix.lower() == ".docx":
        return _parse_docx_vocabulary(path)
    raise ValueError("Επιλέξτε λεξιλόγιο Word (.docx) ή κειμένου (.txt).")


def _parse_txt_vocabulary(path):
    content = path.read_bytes()
    try:
        if content.startswith((b"\xff\xfe", b"\xfe\xff")):
            encoding = "utf-16"
            text = content.decode(encoding)
        else:
            encoding = "utf-8-sig"
            try:
                text = content.decode(encoding)
            except UnicodeDecodeError:
                # Older Greek Windows Notepad files use this encoding for ANSI.
                encoding = "cp1253"
                text = content.decode(encoding)
    except UnicodeDecodeError as error:
        raise ValueError("Δεν διαβάζεται η κωδικοποίηση του TXT. Αποθηκεύστε το ως UTF-8 ή UTF-16 με BOM.") from error
    if any(unicodedata.category(ch) == "Cc" and ch not in "\r\n\t" for ch in text):
        raise ValueError("Το TXT περιέχει μη έγκυρους χαρακτήρες ελέγχου. Αποθηκεύστε το ως UTF-8 ή UTF-16 με BOM.")
    entries, raw = [], []
    for number, line in enumerate(text.splitlines(), 1):
        value = normalize(line)
        if not value:
            continue
        ref = f"Γραμμή {number}"
        entries.append({"id": uid(), "text": value, "sources": [ref], "notes": ""})
        raw.append({"text": line, "source": ref, "bullet": False, "bold": False})
    if not entries:
        raise ValueError("Το TXT δεν περιέχει λήμματα. Γράψτε μία λέξη ή φράση ανά γραμμή.")
    return {"title": path.stem, "entries": entries, "headings": [], "raw_cells": raw,
            "source": fingerprint(path), "reading_order": "line-order",
            "source_format": "txt", "encoding": encoding}


def _parse_docx_vocabulary(path):
    """Column order is a proposal; provenance and all raw cells are retained."""
    from docx import Document
    from docx.oxml.ns import qn
    document = Document(str(path))
    result, headings, raw = [], [], []
    for ti, table in enumerate(document.tables, 1):
        for ci in range(len(table.columns)):
            previous = None
            seen = set()
            for ri, row in enumerate(table.rows, 1):
                if ci >= len(row.cells):
                    continue
                cell = row.cells[ci]
                # Merged cells must not appear several times within a column.
                if cell._tc in seen:
                    continue
                seen.add(cell._tc)
                for pi, paragraph in enumerate(cell.paragraphs, 1):
                    text = normalize(paragraph.text)
                    if not text:
                        continue
                    ref = f"Π{ti} · στήλη {ci + 1} · γραμμή {ri} · παρ. {pi}"
                    props = paragraph._p.pPr
                    bullet = props is not None and props.find(qn("w:numPr")) is not None
                    bold = any(run.bold for run in paragraph.runs)
                    record = {"text": text, "source": ref, "bullet": bullet, "bold": bold}
                    raw.append(record)
                    if not bullet and bold:
                        headings.append(record)
                        previous = None
                        continue
                    if not bullet and previous is not None:
                        previous["text"] = normalize(previous["text"] + " " + text)
                        previous["sources"].append(ref)
                        previous["notes"] = "Προτεινόμενη ένωση συνέχειας — ελέγξτε"
                        continue
                    previous = {"id": uid(), "text": text, "sources": [ref],
                                "notes": "Ελέγξτε αν χρειάζεται διαχωρισμός" if re.search(r"[/,;&]| - ", text) else ""}
                    result.append(previous)
    if not result:
        for pi, paragraph in enumerate(document.paragraphs, 1):
            text = normalize(paragraph.text)
            if text:
                result.append({"id": uid(), "text": text,
                               "sources": [f"Παράγραφος {pi}"], "notes": "Ελέγξτε τίτλους / σειρά"})
    title = next((p.text.strip() for p in document.paragraphs if p.text.strip()), Path(path).stem)
    return {"title": title, "entries": result, "headings": headings, "raw_cells": raw,
            "source": fingerprint(path), "reading_order": "table-column-row (unconfirmed)"}


def occurrence(entry):
    return {"id": uid(), "word_id": entry.get("id"), "text": entry["text"],
            "sources": entry.get("sources", []), "start": None, "end": None,
            "reviewed": False, "excluded": False}


def make_project(vocabulary, videos):
    return {"schema": SCHEMA, "id": uid(), "section": vocabulary["title"],
            "vocabulary": vocabulary, "videos": videos, "selected_video": 0,
            "created": datetime.now(timezone.utc).isoformat()}


def blank_video(metadata):
    return {"id": uid(), "media": metadata, "words": [], "mapping_confirmed": False,
            "gap_frames": 0, "resume_frame": 0, "speed": 0.75}


def frame_count(video):
    return len(video["media"]["frames_us"])


def frame_us(video, frame):
    if frame == frame_count(video):
        return video["media"]["duration_us"]
    return video["media"]["frames_us"][frame]


def frame_at(video, seconds):
    stamps = video["media"]["frames_us"]
    value = round(seconds * 1_000_000)
    index = bisect.bisect_left(stamps, value)
    if index >= len(stamps):
        return len(stamps) - 1
    if index and abs(stamps[index - 1] - value) <= abs(stamps[index] - value):
        index -= 1
    return index


def active_indices(video):
    return [i for i, w in enumerate(video["words"]) if not w.get("excluded")]


def next_index(video):
    return next((i for i in active_indices(video) if video["words"][i]["start"] is None), None)


def next_marker(video):
    """Derive the next Space action from timings, including sessions made before alternation."""
    last_started = next((i for i in reversed(active_indices(video))
                         if video["words"][i]["start"] is not None), None)
    if last_started is not None and video["words"][last_started]["end"] is None:
        return "end", last_started
    index = next_index(video)
    return ("start", index) if index is not None else (None, None)


def mark_next(video, frame):
    """One Space records START, the next records that same word's END."""
    if not video["mapping_confirmed"]:
        raise ValueError("Επιβεβαιώστε πρώτα την αντιστοίχιση λέξεων.")
    boundary, index = next_marker(video)
    if boundary is None:
        raise ValueError("Η σήμανση όλων των λημμάτων ολοκληρώθηκε.")
    if boundary == "start":
        return boundary, mark_start(video, frame)
    word = video["words"][index]
    if not word["start"] < frame <= frame_count(video):
        raise ValueError("Η λήξη πρέπει να είναι μετά την έναρξη του τρέχοντος λήμματος και εντός βίντεο.")
    word.update(end=frame, reviewed=False)
    return boundary, index


def end_frame(video, index):
    word = video["words"][index]
    if word.get("excluded") or word["start"] is None:
        return None
    if word["end"] is not None:
        return word["end"]
    following = next((w for w in video["words"][index + 1:] if not w.get("excluded")), None)
    if following and following["start"] is not None:
        return following["start"] - video["gap_frames"]
    return None


def mark_start(video, frame):
    if not video["mapping_confirmed"]:
        raise ValueError("Επιβεβαιώστε πρώτα την αντιστοίχιση λέξεων.")
    if not 0 <= frame < frame_count(video):
        raise ValueError("Ο marker είναι εκτός βίντεο.")
    index = next_index(video)
    if index is None:
        raise ValueError("Όλες οι λέξεις έχουν START. Κλείστε το τελευταίο με SPACE.")
    earlier = [i for i in active_indices(video) if i < index]
    if earlier:
        previous = video["words"][earlier[-1]]
        gap = video["gap_frames"] if previous["end"] is None else 0
        if frame <= previous["start"] + gap:
            raise ValueError("Το START πρέπει να ακολουθεί το προηγούμενο και να αφήνει θετική διάρκεια.")
        if previous["end"] is not None and frame < previous["end"]:
            raise ValueError("Το START επικαλύπτει το προηγούμενο χειροκίνητο END.")
    video["words"][index]["start"] = frame
    video["words"][index]["reviewed"] = False
    return index


def mark_end(video, frame):
    candidates = [i for i in active_indices(video) if video["words"][i]["start"] is not None
                  and video["words"][i]["start"] < frame]
    if not candidates:
        raise ValueError("Δεν υπάρχει ενεργό λήμμα πριν από αυτό το όριο END.")
    index = candidates[-1]
    following = next((i for i in active_indices(video) if i > index), None)
    if frame > frame_count(video):
        raise ValueError("Το END είναι εκτός βίντεο.")
    if following is not None:
        start = video["words"][following]["start"]
        if start is not None and frame > start:
            raise ValueError("Το END περνάει το επόμενο START.")
    video["words"][index]["end"] = frame
    video["words"][index]["reviewed"] = False
    return index


def remove_last_start(video):
    indices = [i for i in active_indices(video) if video["words"][i]["start"] is not None]
    if not indices:
        raise ValueError("Δεν υπάρχει START για αναίρεση.")
    index = indices[-1]
    frame = video["words"][index]["start"]
    video["words"][index].update(start=None, end=None, reviewed=False)
    return index, frame


def remove_last_marker(video):
    """Backspace reopens the last END, or removes the last unclosed START."""
    index = next((i for i in reversed(active_indices(video))
                  if video["words"][i]["start"] is not None), None)
    if index is None:
        raise ValueError("Δεν υπάρχει marker για αναίρεση.")
    word = video["words"][index]
    if word["end"] is not None:
        frame = word["end"]
        word.update(end=None, reviewed=False)
        return index, frame
    return remove_last_start(video)


def validate(video, complete=True):
    errors, warnings = [], []
    words = video["words"]
    if complete and not video["mapping_confirmed"]:
        errors.append("Η αντιστοίχιση δεν έχει επιβεβαιωθεί.")
    active = active_indices(video)
    if complete and not active:
        errors.append("Δεν έχουν ανατεθεί λέξεις.")
    previous_start, previous_end = None, None
    missing_seen = False
    for i in active:
        word = words[i]
        label = f"{i + 1}. {word['text']}"
        start, end = word["start"], end_frame(video, i)
        if not normalize(word["text"]):
            errors.append(f"{i + 1}: Κενό κείμενο.")
        if start is None:
            missing_seen = True
            if complete:
                errors.append(f"{label}: Λείπει START.")
            continue
        if missing_seen:
            errors.append(f"{label}: Υπάρχει κενό στη σειρά των START.")
        if not isinstance(start, int) or not 0 <= start < frame_count(video):
            errors.append(f"{label}: Μη έγκυρο START.")
            continue
        if previous_start is not None and start <= previous_start:
            errors.append(f"{label}: Μη αύξουσα σειρά START.")
        if previous_end is not None and previous_end > start:
            errors.append(f"{label}: Επικάλυψη με προηγούμενο caption.")
        previous_start, previous_end = start, end
        if end is None:
            if complete:
                errors.append(f"{label}: Λείπει END (SPACE για λήξη).")
            continue
        if not isinstance(end, int) or not start < end <= frame_count(video):
            errors.append(f"{label}: Το END πρέπει να είναι μετά το START και εντός βίντεο.")
            continue
        duration = (frame_us(video, end) - frame_us(video, start)) / 1_000_000
        if not word.get("reviewed") and (duration < 0.4 or duration > 8):
            warnings.append(f"{label}: Διάρκεια {duration:.2f}s — ελέγξτε παύση / όρια.")
    excluded = [w for w in words if w.get("excluded")]
    if complete and excluded:
        warnings.append(f"{len(excluded)} λέξεις έχουν δηλωθεί ως παραλείψεις και δεν θα εξαχθούν.")
    return errors, warnings


def move_boundary(video, index, boundary, delta):
    original = copy.deepcopy(video["words"][index])
    word = video["words"][index]
    value = word["start"] if boundary == "start" else end_frame(video, index)
    if value is None:
        raise ValueError("Αυτό το όριο δεν έχει οριστεί.")
    word[boundary] = value + delta
    word["reviewed"] = False
    errors, _ = validate(video, complete=False)
    if errors:
        video["words"][index] = original
        raise ValueError(errors[0])


def srt_time(microseconds):
    total = (int(microseconds) + 500) // 1000
    hours, rest = divmod(total, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, ms = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"


def srt_text(video):
    errors, _ = validate(video)
    if errors:
        raise ValueError("\n".join(errors))
    chunks, previous_ms = [], None
    for number, i in enumerate(active_indices(video), 1):
        word = video["words"][i]
        start, end = frame_us(video, word["start"]), frame_us(video, end_frame(video, i))
        start_ms, end_ms = (start + 500) // 1000, (end + 500) // 1000
        if start_ms >= end_ms or previous_ms is not None and start_ms < previous_ms:
            raise ValueError("Σφάλμα χρονικών ορίων μετά τη στρογγυλοποίηση σε milliseconds.")
        previous_ms = end_ms
        chunks.append(f"{number}\n{srt_time(start)} --> {srt_time(end)}\n{normalize(word['text'])}\n")
    return "\n".join(chunks)


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uid() + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def safe_project_path(path):
    path = Path(path).resolve()
    if not path.is_relative_to(DATA.resolve()) or path.suffix != ".json":
        raise ValueError("Τα projects αποθηκεύονται μόνο στον φάκελο SignSync/projects.")
    return path


def save_project(project, path):
    path = safe_project_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backups = path.parent / "backups"
        backups.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        shutil.copy2(path, backups / f"{path.stem}-{stamp}.json")
        for old in sorted(backups.glob(f"{path.stem}-*.json"))[:-30]:
            old.unlink()
    atomic_write(path, json.dumps(project, ensure_ascii=False, indent=2))


def load_project(path):
    path = safe_project_path(path)
    project = json.loads(path.read_text(encoding="utf-8"))
    if project.get("schema") != SCHEMA:
        raise ValueError("Μη υποστηριζόμενη έκδοση project.")
    for video in project["videos"]:
        media = video["media"]
        stamps = media["frames_us"]
        if not stamps or stamps[0] < 0 or any(b <= a for a, b in zip(stamps, stamps[1:])):
            raise ValueError("Το ευρετήριο των frames δεν είναι έγκυρο.")
        if media["duration_us"] <= stamps[-1]:
            raise ValueError("Μη έγκυρη διάρκεια βίντεο.")
        errors, _ = validate(video, complete=False)
        if errors:
            raise ValueError("\n".join(errors))
    return project


def verify_sources(project):
    sources = [project["vocabulary"]["source"]] + [v["media"]["source"] for v in project["videos"]]
    errors = []
    for source in sources:
        try:
            actual = fingerprint(source["path"])
            if actual["sha256"] != source["sha256"]:
                errors.append(f"Έχει αλλάξει: {source['path']}")
        except OSError:
            errors.append(f"Δεν βρέθηκε: {source['path']}")
    return errors


class History:
    """Edits and cursor updates are atomic; immutable media indexes are not copied."""
    def __init__(self):
        self.undo_stack = []
        self.redo_stack = []

    @staticmethod
    def snapshot(video):
        return copy.deepcopy({k: v for k, v in video.items() if k != "media"})

    def commit(self, before):
        self.undo_stack.append(before)
        self.undo_stack = self.undo_stack[-200:]
        self.redo_stack.clear()

    def undo(self, video):
        if not self.undo_stack:
            raise ValueError("Δεν υπάρχει αλλαγή για αναίρεση.")
        self.redo_stack.append(self.snapshot(video))
        video.update(self.undo_stack.pop())

    def redo(self, video):
        if not self.redo_stack:
            raise ValueError("Δεν υπάρχει αλλαγή για επανάληψη.")
        self.undo_stack.append(self.snapshot(video))
        video.update(self.redo_stack.pop())
