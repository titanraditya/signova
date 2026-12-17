"""Record glove data for fine-tuning (Phase 4 recorder; right watch): letters (default) or words.

    .venv/bin/python tools/recorder.py --person p01                  # USB, letters C E I J L O R U V Z x 10, 3 idle
    .venv/bin/python tools/recorder.py --person p01 --ble
    .venv/bin/python tools/recorder.py --person p01 --letters CILV --reps 5
    .venv/bin/python tools/recorder.py --person p01 --kind word      # 28 one-hand WL words x 5
    .venv/bin/python tools/recorder.py --person p01 --ble --left ble # BOTH watches: 16 two-hand letters x 10
    .venv/bin/python tools/recorder.py --person p01 --ble --left ble --letters satu --reps 8 --idle 8
                                     # BOTH watches, one-hand letters: the left hand rests in a new position
                                     # each time (lap / table / belly / hanging), idle trials likewise
    (--letters satu = CEIJLORUVZ, dua = the 16 two-hand letters, semua = all 26, or any list like CILV)

At the start hold the right hand FLAT (palm down, fingers straight forward) and still: pose calibration
(with --left BOTH hands). A tilted (> 15 deg) or moving hand is refused with the reason and tried again.
Letters: the window shows the letter. SPACE, form the letter (J / Z: do the motion, then keep the end
pose) and HOLD it still; the trial stops by itself after --hold-s. Change the hand position / angle a little
from one repetition to the next. Words: SPACE = start, rest ~0.5 s, sign, rest, SPACE = stop.
Idle trials ("IDLE", stop by themselves): move casually, rest, scratch, hold random NON-letter hand shapes.
Keys: SPACE start/stop, u = undo the last clip (it is asked again), n = skip, c = recalibrate, q = save & quit.

Output (see signova/glove_data.py): data/glove/raw/<session>.csv + .json, data/glove/letters/<session>_NNN.csv
(or words/) + _manifest.csv. Existing data is never overwritten (new session name each run).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from signova import glove_data as gd  # noqa: E402
from signova import letters as lt  # noqa: E402
from signova import realtime as rt  # noqa: E402
from signova import watch as W  # noqa: E402
from signova import wl_bisindo as wl  # noqa: E402


LETTER_SETS = {"satu": "".join(lt.ONE_HANDED), "one": "".join(lt.ONE_HANDED),
               "dua": "".join(gd.TWO_HAND_LETTERS), "two": "".join(gd.TWO_HAND_LETTERS),
               "semua": "".join(lt.ALL), "all": "".join(lt.ALL)}
REST_TEXT = dict(gd.LEFT_REST_POSES)


class Session:
    def __init__(self, targets, person, name, root, idle_s, max_s, kind="word", rest=None):
        self.targets, self.person, self.name, self.root = list(targets), person, name, root
        self.rest = list(rest) if rest is not None else [""] * len(self.targets)   # left-hand rest per trial
        self.idle_s, self.max_s, self.kind = idle_s, max_s, kind
        self.i = 0                     # next target
        self.index = 0                 # clip counter
        self.rec: list | None = None   # frames of the running trial
        self.saved: list[dict] = []    # manifest rows of this session
        self.log: list[dict] = []
        self.last_msg = ""

    @property
    def target(self):
        return self.targets[self.i] if self.i < len(self.targets) else None

    @property
    def left_rest(self) -> str:
        return self.rest[self.i] if self.i < len(self.rest) else ""

    def start(self, stream: rt.GloveStream):
        self.rec, self.t0 = [], stream.t
        self.lost0 = stream.seq.lost
        self.partial0 = stream.mon.partial_frames

    def add(self, frames, stream):
        if self.rec is None:
            return False
        self.rec += frames
        dur = (stream.t or 0) - self.t0
        return dur >= (self.idle_s if self.target == "idle" else self.max_s)

    def stop(self, stream):
        frames, self.rec = self.rec, None
        word = self.target
        if not frames or len(frames) < 10:
            self.last_msg = "terlalu pendek, ulangi"
            return
        kw = {"left_rest": self.left_rest} if self.kind == "letter" else {}
        save = gd.save_letter_clip if self.kind == "letter" else gd.save_clip
        row = save(frames, word, self.person, self.name, self.index, root=self.root,
                   n_lost=stream.seq.lost - self.lost0, n_partial=stream.mon.partial_frames - self.partial0, **kw)
        self.index += 1
        self.saved.append(row)
        self.log.append({"event": "clip", "t": stream.t, **row})
        self.i += 1
        if self.kind == "letter":
            msg = {"ok": "tersimpan", "bad": "tersimpan TAPI tangan kurang diam (< 0,5 s) - tekan u untuk ulangi"}[
                row["quality"]]
            if row["quality"] == "bad" and word in gd.TWO_HAND_LETTERS and row.get("left_frac", 1) < 0.5:
                msg = "tersimpan TAPI tangan KIRI tidak terbaca saat tahan - tekan u untuk ulangi"
            span = "" if word == "idle" else f", diam {row['still_s']:.1f} s"
        else:
            msg = {"ok": "tersimpan", "warn": "tersimpan (PERIKSA: gerak terputus / mepet tepi)",
                   "bad": "tersimpan TAPI tidak ada gerakan terdeteksi - tekan u untuk ulangi"}[row["quality"]]
            span = "" if word == "idle" else f", isyarat {row['t_sign_start']:.2f}-{row['t_sign_end']:.2f} s"
        self.last_msg = f"{word}: {msg} ({row['duration_s']:.1f} s{span})"

    def undo(self, stream):
        if not self.saved:
            return
        row = self.saved.pop()
        (gd.drop_letter_clip if self.kind == "letter" else gd.drop_clip)(row["clip"], self.root)
        self.log.append({"event": "undo", "t": stream.t, "clip": row["clip"]})
        self.i -= 1
        self.last_msg = f"dibatalkan: {row.get('letter', row.get('word'))} ({row['clip']})"

    def skip(self, stream):
        if self.target is not None:
            self.log.append({"event": "skip", "t": stream.t, "word": self.target})
            self.i += 1


def draw(img, sess: Session, src: rt.GloveSource):
    import cv2
    st = src.stream
    two = src.left is not None
    h, w = img.shape[:2]
    n_done = len(sess.saved)
    cv2.putText(img, f"{sess.name}   klip {n_done}   isyarat {min(sess.i + 1, len(sess.targets))}/{len(sess.targets)}",
                (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
    cv2.putText(img, "[SPASI] mulai/selesai  [u] batal  [n] lewati  [c] kalibrasi  [q] simpan & keluar",
                (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (180, 180, 180), 1)
    ready = src.ready
    if sess.target is None:
        big, col, hint = "SELESAI", (0, 255, 0), "tekan q untuk menyimpan & keluar"
    elif not ready:
        big, col, hint = "KALIBRASI", (0, 200, 255), ("KEDUA tangan" if two else "tangan") + \
            " DATAR (mis. di meja), telapak ke bawah, jari lurus ke depan, diam"
        for st_ in src.streams:            # full reason when a calibration was refused
            if not st_.ready:
                side = "KIRI" if st_ is src.left else "KANAN"
                cv2.putText(img, f"{side}: {st_.msg}"[:110], (10, 215), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                            (0, 140, 255), 1)
                break
    elif sess.rec is not None:
        dur = (st.t or 0) - sess.t0
        big, col = sess.target.upper(), (0, 0, 255)
        rest = REST_TEXT.get(sess.left_rest, "")
        hint = (f"REKAM {dur:4.1f} s: santai / bentuk tangan acak BUKAN huruf" + (f" | {rest}" if rest else "")
                if sess.target == "idle" else
                f"REKAM {dur:4.1f} s: bentuk huruf, TAHAN DIAM | {rest}" if rest else
                f"REKAM {dur:4.1f} s: bentuk huruf lalu TAHAN DIAM (berhenti sendiri)" if sess.kind == "letter"
                else f"REKAM {dur:4.1f} s: diam -> isyarat -> diam -> SPASI")
    else:
        big, col = sess.target.upper(), (255, 255, 255)
        hint = "SPASI untuk mulai" + (" (idle berhenti sendiri)" if sess.target == "idle" else "")
        if sess.left_rest:
            hint = f"{REST_TEXT[sess.left_rest]}, lalu SPASI" + (" (idle berhenti sendiri)" if sess.target == "idle"
                                                                else "  - huruf SATU tangan (kanan)")
    cv2.putText(img, big, (10, 120), cv2.FONT_HERSHEY_SIMPLEX, 2.2, col, 4)
    cv2.putText(img, hint, (10, 160), cv2.FONT_HERSHEY_SIMPLEX, 0.6, col, 1)
    cv2.putText(img, sess.last_msg[:100], (10, 195), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 1)
    rt.draw_glove_panel(img, src, y0=235)
    return img


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--person", required=True, help="person ID, e.g. p01 (becomes the `signer` column)")
    ap.add_argument("--kind", choices=["letter", "word"], default="letter")
    ap.add_argument("--letters", default=None,
                    help="letters to record: satu (CEIJLORUVZ), dua (16 two-hand letters), semua (26) or a list "
                         "like CILV (default: right watch only satu; with --left dua; two-hand letters need --left)")
    ap.add_argument("--hold-s", type=float, default=4.0, help="a letter trial stops by itself after this, s")
    ap.add_argument("--words", default="one-hand",
                    help='"one-hand" = 28 WL words signed with the right hand only (right watch), "two-hand" = '
                         'Bagaimana, Motor, Rumah, Teman (needs the left watch), "all" = 32, or a comma list')
    ap.add_argument("--reps", type=int, default=None, help="repetitions of each item (default letters 10, words 5)")
    ap.add_argument("--idle", type=int, default=3, help="idle trials in this session")
    ap.add_argument("--idle-s", type=float, default=20.0, help="length of an idle trial, s")
    ap.add_argument("--max-s", type=float, default=8.0, help="a word trial stops by itself after this, s")
    src_g = ap.add_mutually_exclusive_group()
    src_g.add_argument("--ble", action="store_true", help="over Bluetooth (default: USB)")
    src_g.add_argument("--replay", help="watch_serial recording instead of the watch (testing)")
    src_g.add_argument("--demo", action="store_true", help="synthetic watch (testing)")
    ap.add_argument("--port", help="USB port of the right watch (default: auto-detect)")
    ap.add_argument("--left", choices=["usb", "ble", "replay", "demo"], default=None, help="also record the LEFT watch")
    ap.add_argument("--port-left", help="USB port of the left watch")
    ap.add_argument("--replay-left", help="left-watch recording for --left replay (testing)")
    ap.add_argument("--root", type=Path, default=gd.GLOVE_DIR, help="output folder (default data/glove)")
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args(argv)

    if args.kind == "letter":
        if args.letters is None:
            args.letters = "".join(gd.TWO_HAND_LETTERS) if args.left else "".join(lt.ONE_HANDED)
        args.letters = LETTER_SETS.get(args.letters.lower(), args.letters)
        words = [c for c in args.letters.upper() if c.strip()]
        allowed = lt.ALL if args.left else lt.ONE_HANDED
        bad = [c for c in words if c not in allowed]
        if bad:
            raise SystemExit(f"{bad}: tidak bisa direkam" + ("" if args.left else " tanpa jam kiri (--left)")
                             + f"; pilih dari {''.join(allowed)}")
        args.reps = args.reps or 10
    args.reps = args.reps or 5
    presets = {"all": wl.GLOSSES, "one-hand": wl.ONE_HAND, "two-hand": wl.TWO_HAND}
    if args.kind == "word":
        words = list(presets[args.words]) if args.words in presets else \
            [w.strip() for w in args.words.split(",") if w.strip()]
        if args.words not in presets and set(words) & set(wl.TWO_HAND):
            print(f"PERINGATAN: {sorted(set(words) & set(wl.TWO_HAND))} memakai dua tangan; jam kiri belum direkam.")
        unknown = [w for w in words if w not in wl.GLOSSES]
        if unknown:
            raise SystemExit(f"bukan kata WL-BISINDO: {unknown}. Pilihan: {', '.join(wl.GLOSSES)}")
    rng = np.random.default_rng(args.seed)
    targets = gd.make_targets(words, args.reps, rng, idle=args.idle)
    name = f"{gd.slug(args.person)}_{datetime.now():%Y%m%d_%H%M%S}"
    raw_dir = args.root / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw = open(raw_dir / f"{name}.csv", "w")
    raw.write("t_pc," + ",".join(W.SERIAL_COLUMNS) + "\n")

    kind = "ble" if args.ble else "replay" if args.replay else "demo" if args.demo else "usb"
    rt.check_glove_ports(kind, args.port, args.left, args.port_left)
    src = rt.GloveSource(kind, port=args.port, path=args.replay, left=args.left, port_left=args.port_left,
                         path_left=args.replay_left)
    src.stream.raw_sink = lambda t, wf: raw.write(gd.raw_line(t, wf) + "\n")
    raw_left = None
    if src.left is not None:                    # unmirrored left-watch frames, replayable like the right ones
        raw_left = open(raw_dir / f"{name}_L.csv", "w")
        raw_left.write("t_pc," + ",".join(W.SERIAL_COLUMNS) + "\n")
        src.left.raw_sink = lambda t, wf: raw_left.write(gd.raw_line(t, wf) + "\n")
    rest = gd.left_rest_plan(targets, two_hands=bool(args.left) and args.kind == "letter")
    sess = Session(targets, args.person, name, args.root, args.idle_s,
                   args.hold_s if args.kind == "letter" else args.max_s, kind=args.kind, rest=rest)
    cal_seen = 0
    meta = {"session": name, "kind": args.kind, "person": args.person, "side": "R+L" if args.left else "R", "source": kind,
            "source_left": args.left, "started": datetime.now().isoformat(),
            "words": words, "reps": args.reps, "targets": targets, "left_rest": rest,
            "cal_limits": W.CAL_LIMITS}

    def save_meta():
        meta.update(log=sess.log, n_clips=len(sess.saved), lost=src.stream.seq.lost)
        (raw_dir / f"{name}.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False, default=float))

    import cv2
    save_meta()
    canvas = np.zeros((420, 900, 3), np.uint8)
    print(f"sesi {name}: {len(targets)} isyarat. Tahan tangan DATAR & diam untuk kalibrasi.", flush=True)
    try:
        while (frames := src.read(0.03)) is not None:
            st = src.stream
            if src.cal_version != cal_seen:
                cal_seen = src.cal_version
                sess.log.append({"event": "calibration", "t": st.t,
                                 **{f"quality_{'L' if s_ is src.left else 'R'}": s_.mon.cal_quality for s_ in src.streams},
                                 "rejected": {('L' if s_ is src.left else 'R'): s_.mon.cal_rejected for s_ in src.streams}})
                if sess.rec is not None:             # recalibrated mid-trial: drop it
                    sess.rec, sess.last_msg = None, "kalibrasi berubah saat merekam: ulangi"
            if sess.add(frames, st):
                sess.stop(st)
                save_meta()
            cv2.imshow("signova recorder", draw(canvas.copy(), sess, src))
            k = cv2.waitKey(1) & 0xFF
            if cv2.getWindowProperty("signova recorder", cv2.WND_PROP_VISIBLE) < 1:   # window closed
                break
            ready = src.ready
            if k == ord("q"):
                break
            if k == ord(" ") and ready and sess.target is not None:
                if sess.rec is None:
                    sess.start(st)
                else:
                    sess.stop(st)
                    save_meta()
            elif k == ord("u") and sess.rec is None:
                sess.undo(st)
                save_meta()
            elif k == ord("n") and sess.rec is None:
                sess.skip(st)
            elif k == ord("c") and sess.rec is None:
                src.recalibrate()
    finally:
        src.close()
        save_meta()
        raw.close()
        if raw_left is not None:
            raw_left.close()
        cv2.destroyAllWindows()
    q = [r["quality"] for r in sess.saved]
    print(f"{len(sess.saved)} klip tersimpan (ok {q.count('ok')}, warn {q.count('warn')}, bad {q.count('bad')}) "
          f"-> {args.root / ('letters' if args.kind == 'letter' else 'words')}; mentah {raw_dir / (name + '.csv')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
