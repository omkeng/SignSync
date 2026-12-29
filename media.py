"""Local-only FFprobe indexing and libmpv playback."""
from __future__ import annotations

import json
import os
import subprocess
from decimal import Decimal
from pathlib import Path

from core import ROOT, fingerprint

VENDOR = ROOT / "vendor"
os.environ["PATH"] = str(VENDOR) + os.pathsep + os.environ.get("PATH", "")
if hasattr(os, "add_dll_directory"):
    _DLL_DIRECTORY = os.add_dll_directory(str(VENDOR))


def local_path(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file() or str(path).startswith("\\\\"):
        raise ValueError("Επιτρέπονται μόνο αρχεία σε τοπικό δίσκο.")
    return path


def probe(path):
    path = local_path(path)
    tool = VENDOR / "ffprobe.exe"
    command = [str(tool), "-v", "error", "-protocol_whitelist", "file,pipe", "-select_streams", "v:0",
               "-show_streams", "-show_format", "-show_frames",
               "-show_entries", "frame=best_effort_timestamp_time,duration_time,pkt_duration_time:stream=codec_name,width,height,r_frame_rate,avg_frame_rate,start_time,duration,nb_frames:format=duration,start_time",
               "-of", "json", str(path)]
    result = subprocess.run(command, capture_output=True, timeout=600,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", errors="replace")[-1500:])
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    frames = data.get("frames", [])
    if not streams or not frames:
        raise ValueError(f"Δεν βρέθηκαν αποκωδικοποιήσιμα frames: {path.name}")
    to_us = lambda value: int(Decimal(str(value)) * 1_000_000)
    stream = streams[0]
    origin = to_us(data.get("format", {}).get("start_time", "0"))
    stamps = sorted(set(to_us(f["best_effort_timestamp_time"]) - origin for f in frames
                        if "best_effort_timestamp_time" in f and to_us(f["best_effort_timestamp_time"]) >= origin))
    if len(stamps) < 2:
        raise ValueError("Το βίντεο έχει λιγότερα από δύο έγκυρα frames.")
    last_duration = to_us(frames[-1].get("duration_time", frames[-1].get("pkt_duration_time", "0")))
    duration = stamps[-1] + (last_duration or stamps[-1] - stamps[-2])
    deltas = {b - a for a, b in zip(stamps, stamps[1:])}
    return {"source": fingerprint(path), "width": stream["width"], "height": stream["height"],
            "codec": stream["codec_name"], "fps": stream.get("avg_frame_rate", "0/1"),
            "cfr": len(deltas) == 1, "frames_us": stamps, "duration_us": duration,
            "timestamp_origin_us": origin}


def create_player(window_id=None, **overrides):
    import mpv
    options = dict(config=False, load_scripts=False, ytdl=False, osc=False,
                   input_default_bindings=False, input_vo_keyboard=False,
                   access_references=False, demuxer_lavf_o="protocol_whitelist=file",
                   audio="no", sub_auto="no", keep_open="yes", idle=True,
                   pause=True, hr_seek="yes", hr_seek_framedrop="no",
                   save_position_on_quit=False, watch_later_options="",
                   hwdec="auto-safe")
    if window_id is not None:
        options["wid"] = str(int(window_id))
    options.update(overrides)
    return mpv.MPV(**options)
