"""tools/make_watch_audio.py: letter texts, catalogue selection, DFPlayer file format (no TTS needed)."""

import json
import shutil
import string
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import make_watch_audio as mwa  # noqa: E402

CAT = json.loads(mwa.CATALOG.read_text(encoding="utf-8"))


def test_every_catalogue_letter_has_a_spoken_name():
    letters = [t for t in CAT["tracks"] if t["kind"] == "letter"]
    assert [t["text"] for t in letters] == list(string.ascii_uppercase)
    assert [t["id"] for t in letters] == list(range(101, 127))   # firmware AUDIO_LETTER_FIRST = 101
    for style, table in mwa.LETTER_STYLES.items():
        assert sorted(table) == list(string.ascii_uppercase), style
        assert all(mwa.spoken_text(t, style) for t in letters)
    assert mwa.spoken_text({"kind": "letter", "text": "Q"}, "nama") == "ki"
    assert mwa.spoken_text({"kind": "letter", "text": "k"}, "huruf") == "K"
    assert mwa.spoken_text({"kind": "word", "text": "Terima kasih"}) == "Terima kasih"


def test_select_by_text_or_number():
    sel = mwa.select_tracks(CAT, ["letter"], ["b", "0103", "126"])
    assert [t["text"] for t in sel] == ["B", "C", "Z"]
    assert len(mwa.select_tracks(CAT, ["letter"], None)) == 26


def test_firmware_letter_numbers_match_catalogue():
    cfg = (ROOT / "firmware/signova_watch/config.h").read_text()
    assert "AUDIO_LETTER_FIRST = 101;" in cfg


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg missing")
def test_postprocess_gives_dfplayer_friendly_mp3(tmp_path):
    src = tmp_path / "tts.wav"   # 0.3 s silence, 0.4 s tone, 0.5 s silence (like a TTS clip, 24 kHz)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "aevalsrc='if(between(t,0.3,0.7),0.2*sin(2*PI*440*t),0)':s=24000:d=1.2", str(src)], check=True)
    dst = tmp_path / "0102.mp3"
    subprocess.run(mwa.postprocess_cmd(src, dst, lead_ms=150, tail_ms=60), check=True)
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(dst)],
                                     capture_output=True, text=True, check=True).stdout)
    s = info["streams"][0]
    assert (s["codec_name"], int(s["sample_rate"]), s["channels"]) == ("mp3", 44100, 1)
    assert not dst.read_bytes().startswith(b"ID3")
    assert not info["format"].get("tags")
    d = mwa.duration_s(dst)
    assert 0.55 < d < 0.75, d   # 0.4 s tone + 0.15 lead + 0.06 tail, TTS silence trimmed
