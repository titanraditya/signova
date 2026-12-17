"""Audio catalogue of the right watch's DFPlayer: which MP3 file number says which text.

The watch can only play pre-recorded files `MP3/NNNN.mp3` from its SD card, so everything the app wants
to say through the watch must be in this list. The app (`app/assets/config/audio_catalog.json`) and the
SD card must agree; numbers are never reused or renumbered once assigned (new entries are appended).

Number ranges:
    0001–0099  words the word model knows (model class order, idle excluded)
    0101–0126  letters A–Z (spelled words are played letter by letter)
    0201–      board phrases that are not already a word

Usage:
    python tools/audio_catalog.py build          # create / extend the catalogue + docs/daftar_audio_jam.csv
    python tools/audio_catalog.py check SD_DIR   # SD_DIR = card root or its MP3 folder: missing / extra files
"""

from __future__ import annotations

import argparse
import csv
import json
import string
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "app/assets/config/audio_catalog.json"
CSV_OUT = ROOT / "docs/daftar_audio_jam.csv"
WORD_MODEL = ROOT / "app/assets/models/words_phase3_combined_cnn27.json"

# Board of the app (spec §3.5), in display order. Texts equal to a word reuse that word's file.
BOARD_PHRASES = [
    "Saya Tuli",
    "Terima kasih",
    "Tolong ulangi",
    "Tolong bicara lebih pelan",
    "Tolong tulis di sini",
    "Ya",
    "Tidak",
    "Maaf",
    "Tunggu sebentar",
    "Di mana toilet?",
    "Saya butuh bantuan",
    "Berapa harganya?",
]

RANGES = {"word": (1, 99), "letter": (101, 126), "phrase": (201, 2999)}


def normalize(text: str) -> str:
    """Lookup key, identical to `AudioCatalog.normalize` in the app."""
    t = "".join(c for c in text.lower() if c not in "?!.,")
    return " ".join(t.split())


def build_catalog(old: dict | None, words: list[str], letters: list[str], board: list[str]) -> dict:
    tracks: list[dict] = list(old["tracks"]) if old else []
    by_key = {normalize(t["text"]): t for t in tracks}

    def add(text: str, kind: str) -> None:
        if normalize(text) in by_key:
            return
        lo, hi = RANGES[kind]
        used = {t["id"] for t in tracks}
        free = next((i for i in range(lo, hi + 1) if i not in used), None)
        if free is None:
            raise SystemExit(f"no free number left for {kind} {text!r}")
        t = {"id": free, "text": text, "kind": kind}
        tracks.append(t)
        by_key[normalize(text)] = t

    for w in words:
        add(w, "word")
    for c in letters:
        add(c, "letter")
    for p in board:
        add(p, "phrase")
    tracks.sort(key=lambda t: t["id"])
    return {
        "version": 1,
        "folder": "MP3",
        "note": "Nomor file = isi kartu SD jam kanan (MP3/NNNN.mp3). Jangan ubah nomor yang sudah ada; "
        "tambah lewat tools/audio_catalog.py build.",
        "tracks": tracks,
        "board": board,
    }


def validate(cat: dict) -> list[str]:
    errors = []
    ids = [t["id"] for t in cat["tracks"]]
    if len(ids) != len(set(ids)):
        errors.append("duplicate ids")
    keys = [normalize(t["text"]) for t in cat["tracks"]]
    if len(keys) != len(set(keys)):
        errors.append("duplicate texts")
    known = set(keys)
    errors += [f"board phrase without a file: {p!r}" for p in cat["board"] if normalize(p) not in known]
    for t in cat["tracks"]:
        lo, hi = RANGES[t["kind"]]
        if not lo <= t["id"] <= hi:
            errors.append(f"{t['text']!r}: id {t['id']} outside {t['kind']} range {lo}–{hi}")
    return errors


def write_csv(cat: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "file", "kind", "text"])
        for t in cat["tracks"]:
            w.writerow([t["id"], f"{cat['folder']}/{t['id']:04d}.mp3", t["kind"], t["text"]])


def check_sd(cat: dict, sd: Path) -> tuple[list[str], list[str]]:
    folder = sd / cat["folder"] if (sd / cat["folder"]).is_dir() else sd
    present = {p.name.lower() for p in folder.glob("*") if p.is_file()}
    want = {f"{t['id']:04d}.mp3": t["text"] for t in cat["tracks"]}
    missing = [f"{name}  {text}" for name, text in want.items() if name not in present]
    extra = sorted(n for n in present if n.endswith(".mp3") and n not in want)
    return missing, extra


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    c = sub.add_parser("check")
    c.add_argument("sd_dir", type=Path)
    args = ap.parse_args()

    if args.cmd == "build":
        words = [c for c in json.loads(WORD_MODEL.read_text())["classes"] if c != "idle"]
        old = json.loads(CATALOG.read_text()) if CATALOG.exists() else None
        cat = build_catalog(old, words, list(string.ascii_uppercase), BOARD_PHRASES)
        if errors := validate(cat):
            sys.exit("\n".join(errors))
        CATALOG.write_text(json.dumps(cat, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        write_csv(cat, CSV_OUT)
        n = {k: sum(t["kind"] == k for t in cat["tracks"]) for k in RANGES}
        print(f"{CATALOG.relative_to(ROOT)}: {len(cat['tracks'])} files ({n}); list: {CSV_OUT.relative_to(ROOT)}")
    else:
        cat = json.loads(CATALOG.read_text())
        missing, extra = check_sd(cat, args.sd_dir)
        print(f"missing {len(missing)}, extra {len(extra)}")
        for m in missing:
            print("  missing", m)
        for e in extra:
            print("  extra  ", e)
        sys.exit(1 if missing else 0)


if __name__ == "__main__":
    main()
