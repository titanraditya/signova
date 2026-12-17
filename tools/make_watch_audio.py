"""Make the MP3 files of the right watch's DFPlayer from the audio catalogue (text-to-speech).

Reads `app/assets/config/audio_catalog.json` (numbers from `tools/audio_catalog.py`), speaks each entry with
an Indonesian neural voice (edge-tts) and writes DFPlayer-friendly files:

    data/audio_sd/MP3/NNNN.mp3      -> copy the MP3 folder to the root of the watch's microSD card (FAT32)

DFPlayer-friendly = mono 44.1 kHz, 128 kbit/s CBR, no ID3 tag / Xing header, TTS silence trimmed, a short
silence in front (the module swallows the first ~0.1 s of a file) and loudness-normalised so every file
plays equally loud. How letters are written for the voice: LETTER_STYLES / LETTER_OVERRIDE below
(`--compare` = one file with every style per letter, to choose by ear).

A listening preview (all files of the run back to back) and the list of texts are written to reports/audio/.

Usage:
    python tools/make_watch_audio.py                     # letters A-Z (0101-0126)
    python tools/make_watch_audio.py --kinds letter word phrase --voice id-ID-ArdiNeural
    python tools/make_watch_audio.py --only B Q --force  # redo some letters (letter, text or number)
    python tools/make_watch_audio.py --compare           # reports/audio/compare_letter.mp3: styles side by side
    python tools/make_watch_audio.py --letter-style fonetik --force
    python tools/audio_catalog.py check data/audio_sd    # then: is the card complete?

Needs `ffmpeg` and `pip install edge-tts` (online: only the spoken texts are sent to the TTS service).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "app/assets/config/audio_catalog.json"
OUT = ROOT / "data/audio_sd"
REPORT = ROOT / "reports/audio"

# How a letter is written for the TTS. Short syllables such as "ka" are read as an abbreviation ("K-A"),
# so there are several styles; `--compare` makes one file with all of them to choose by ear.
LETTER_STYLES = {
    # the letter itself: an Indonesian voice says its name
    "huruf": {c: c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
    # the name written like a word, so it is not spelled out
    "fonetik": {
        "A": "a", "B": "beh", "C": "ceh", "D": "deh", "E": "eh", "F": "eff", "G": "geh", "H": "hah", "I": "i",
        "J": "jeh", "K": "kah", "L": "ell", "M": "emm", "N": "enn", "O": "o", "P": "peh", "Q": "kih", "R": "err",
        "S": "ess", "T": "teh", "U": "u", "V": "feh", "W": "weh", "X": "eks", "Y": "yeh", "Z": "zet",
    },
    # KBBI letter names as plain syllables (first try: several were spelled out, e.g. "ka" -> "K-A")
    "nama": {
        "A": "a", "B": "be", "C": "ce", "D": "de", "E": "e", "F": "ef", "G": "ge", "H": "ha", "I": "i",
        "J": "je", "K": "ka", "L": "el", "M": "em", "N": "en", "O": "o", "P": "pe", "Q": "ki", "R": "er",
        "S": "es", "T": "te", "U": "u", "V": "fe", "W": "we", "X": "eks", "Y": "ye", "Z": "zet",
    },
}
DEFAULT_LETTER_STYLE = "huruf"
# Per-letter choice after listening (overrides the style), e.g. {"Q": "kih"}.
LETTER_OVERRIDE: dict[str, str] = {}

DEFAULT_VOICE = "id-ID-GadisNeural"   # female; male: id-ID-ArdiNeural
SAMPLE_RATE = 44100
BITRATE = "128k"
BOOST_DB = 9


def spoken_text(track: dict, style: str = DEFAULT_LETTER_STYLE) -> str:
    if track["kind"] == "letter":
        c = track["text"].upper()
        return LETTER_OVERRIDE.get(c) or LETTER_STYLES[style][c]
    return track["text"]


def select_tracks(cat: dict, kinds: list[str], only: list[str] | None) -> list[dict]:
    tracks = [t for t in cat["tracks"] if t["kind"] in kinds]
    if only:
        keys = {o.strip().lower() for o in only}
        tracks = [t for t in tracks if t["text"].lower() in keys or str(t["id"]) in keys or f"{t['id']:04d}" in keys]
    return tracks


def postprocess_cmd(src: Path, dst: Path, lead_ms: int, tail_ms: int) -> list[str]:
    """ffmpeg: trim TTS silence at both ends, normalise loudness, add lead/tail silence, DFPlayer format."""
    trim = "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.02"
    af = ",".join([
        trim, "areverse", trim, "areverse",
        "loudnorm=I=-14:TP=-1.5:LRA=11",
        f"aresample={SAMPLE_RATE}",
        # the watch speaker is small: +9 dB with a limiter (peaks <= -0.5 dBFS) = about twice as loud
        f"volume={BOOST_DB}dB", "alimiter=limit=0.95:attack=1:release=40:level=false",
        f"adelay={lead_ms}:all=1",
        f"apad=pad_dur={tail_ms / 1000:.3f}",
    ])
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-af", af,
            "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "libmp3lame", "-b:a", BITRATE,
            "-map_metadata", "-1", "-id3v2_version", "0", "-write_xing", "0", str(dst)]


def duration_s(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


async def synthesize(text: str, voice: str, rate: str, dst: Path) -> None:
    import edge_tts   # imported here so the rest of the module works without it (tests)
    await edge_tts.Communicate(text, voice, rate=rate).save(str(dst))


def write_preview(files: list[Path], dst: Path, gap_s: float = 0.35) -> None:
    """All files back to back with a short gap, to listen to the whole set at once."""
    if not files:
        return
    inputs, parts = [], []
    for i, f in enumerate(files):
        inputs += ["-i", str(f)]
        parts.append(f"[{i}:a]apad=pad_dur={gap_s}[a{i}]")
    chain = ";".join(parts) + ";" + "".join(f"[a{i}]" for i in range(len(files))) + f"concat=n={len(files)}:v=0:a=1[o]"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex", chain,
                    "-map", "[o]", "-ac", "1", "-c:a", "libmp3lame", "-b:a", BITRATE, str(dst)], check=True)


def compare_letters(tracks: list[dict], args) -> None:
    """Per letter: every style in LETTER_STYLES order, short gap between styles, long gap between letters."""
    styles = list(LETTER_STYLES)
    rows, clips = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for t in tracks:
            c = t["text"].upper()
            for k, st in enumerate(styles):
                text = LETTER_STYLES[st][c]
                raw, out = Path(tmp) / f"{c}_{st}_raw.mp3", Path(tmp) / f"{c}_{k}_{st}.mp3"
                asyncio.run(synthesize(text, args.voice, args.rate, raw))
                last = k == len(styles) - 1
                subprocess.run(postprocess_cmd(raw, out, args.lead_ms, 900 if last else 350), check=True)
                clips.append(out)
                rows.append({"letter": c, "order": k + 1, "style": st, "text": text})
            print(f"  {c}: " + " | ".join(f"{k + 1}={LETTER_STYLES[st][c]}" for k, st in enumerate(styles)))
        dst = REPORT / "compare_letter.mp3"
        write_preview(clips, dst, gap_s=0.0)
    with (REPORT / "compare_letter.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"listen: {dst.relative_to(ROOT)} (per letter: " + ", ".join(f"{k + 1} {s}" for k, s in enumerate(styles)) + ")")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kinds", nargs="+", default=["letter"], choices=["letter", "word", "phrase"])
    ap.add_argument("--only", nargs="+", help="only these entries (text such as B, or number such as 102)")
    ap.add_argument("--voice", default=DEFAULT_VOICE)
    ap.add_argument("--rate", default="-5%", help="speaking rate for edge-tts, e.g. -10%% (slower) or +0%%")
    ap.add_argument("--lead-ms", type=int, default=150, help="silence before the speech (DFPlayer cuts the start)")
    ap.add_argument("--tail-ms", type=int, default=60)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--force", action="store_true", help="overwrite files that already exist")
    ap.add_argument("--letter-style", default=DEFAULT_LETTER_STYLE, choices=list(LETTER_STYLES))
    ap.add_argument("--compare", action="store_true",
                    help="letters only: write reports/audio/compare_letter.mp3 with every style, SD files untouched")
    args = ap.parse_args()

    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found")
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        sys.exit("edge-tts is not installed: .venv/bin/pip install edge-tts")

    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    tracks = select_tracks(cat, args.kinds, args.only)
    if not tracks:
        sys.exit("nothing selected")
    folder = args.out / cat["folder"]
    folder.mkdir(parents=True, exist_ok=True)
    REPORT.mkdir(parents=True, exist_ok=True)

    if args.compare:
        compare_letters([t for t in tracks if t["kind"] == "letter"], args)
        return

    rows, made = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for t in tracks:
            dst = folder / f"{t['id']:04d}.mp3"
            text = spoken_text(t, args.letter_style)
            if dst.exists() and not args.force:
                print(f"  {dst.name}  {t['text']!r}: already there (--force to redo)")
            else:
                raw = Path(tmp) / f"{t['id']}_raw.mp3"
                asyncio.run(synthesize(text, args.voice, args.rate, raw))
                subprocess.run(postprocess_cmd(raw, dst, args.lead_ms, args.tail_ms), check=True)
                made.append(dst)
            d = duration_s(dst)
            print(f"  {dst.name}  {t['text']!r} -> \"{text}\"  {d:.2f} s")
            rows.append({"id": t["id"], "file": f"{cat['folder']}/{dst.name}", "kind": t["kind"], "text": t["text"],
                         "spoken": text, "voice": args.voice, "duration_s": f"{d:.2f}"})

    tag = "_".join(args.kinds)
    with (REPORT / f"audio_{tag}.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    preview = REPORT / f"preview_{tag}.mp3"
    write_preview([folder / Path(r["file"]).name for r in rows], preview)
    print(f"{len(made)} new, {len(rows) - len(made)} kept -> {folder.relative_to(ROOT) if folder.is_relative_to(ROOT) else folder}")
    print(f"listen: {preview.relative_to(ROOT)}   list: {(REPORT / f'audio_{tag}.csv').relative_to(ROOT)}")
    print("SD card: copy the MP3 folder to the card root, then: python tools/audio_catalog.py check <card>")


if __name__ == "__main__":
    main()
