"""WL-BISINDO dataset specifics: file naming and gloss table."""

from __future__ import annotations

import re

GLOSSES = [
    "Air", "Belajar", "Cari", "Hari", "Ingat", "Lagi", "Maaf", "Makan",
    "Motor", "Saya", "Terima kasih", "Tuli", "Apa", "Siapa", "Kapan", "Di mana",
    "Mengapa", "Bagaimana", "Merah", "Kuning", "Hijau", "Hitam", "Dengar", "Berangkat",
    "Datang", "Teman", "Keluarga", "Rumah", "Pagi", "Siang", "Sore", "Malam",
]

# Words signed with both hands: fraction of the active sign span with a raised left hand (WiLoR, mean over the
# 5 signers, 2026-12-15): Rumah 0.97, Teman 0.90, Motor 0.76, Bagaimana 0.69; every other word <= 0.04.
TWO_HAND = ("Bagaimana", "Motor", "Rumah", "Teman")
ONE_HAND = tuple(g for g in GLOSSES if g not in TWO_HAND)

_NAME = re.compile(r"^signer(\d+)_label(\d+)_sample(\d+)$")


def parse_clip_name(stem: str) -> dict:
    """'signer3_label25_sample6' -> {signer: 'signer3', label_id: 25, gloss: 'Teman', sample: 6}."""
    m = _NAME.match(stem)
    if not m:
        raise ValueError(f"unexpected WL-BISINDO clip name: {stem}")
    s, lab, smp = map(int, m.groups())
    return {"signer": f"signer{s}", "label_id": lab, "gloss": GLOSSES[lab], "sample": smp}
