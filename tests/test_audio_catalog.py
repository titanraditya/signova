import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("audio_catalog", ROOT / "tools/audio_catalog.py")
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)


def test_build_assigns_ranges_and_reuses_words_for_phrases():
    cat = ac.build_catalog(None, ["Air", "Terima kasih"], ["A", "B"], ["Terima kasih", "Di mana toilet?"])
    ids = {t["text"]: t["id"] for t in cat["tracks"]}
    assert ids == {"Air": 1, "Terima kasih": 2, "A": 101, "B": 102, "Di mana toilet?": 201}
    assert ac.validate(cat) == []


def test_rebuild_keeps_numbers_and_appends():
    old = ac.build_catalog(None, ["Air", "Makan"], ["A"], ["Ya"])
    old["tracks"] = [t for t in old["tracks"] if t["text"] != "Air"]  # a removed class keeps its gap
    new = ac.build_catalog(old, ["Makan", "Minum"], ["A"], ["Ya", "Tidak"])
    ids = {t["text"]: t["id"] for t in new["tracks"]}
    assert ids["Makan"] == 2 and ids["Minum"] == 1 and ids["Ya"] == 201 and ids["Tidak"] == 202


def test_normalize_matches_app():
    assert ac.normalize("  Di mana  toilet? ") == "di mana toilet"


def test_check_sd(tmp_path):
    cat = ac.build_catalog(None, ["Air"], ["A"], [])
    (tmp_path / "MP3").mkdir()
    (tmp_path / "MP3/0001.mp3").write_bytes(b"")
    (tmp_path / "MP3/0500.mp3").write_bytes(b"")
    missing, extra = ac.check_sd(cat, tmp_path)
    assert missing == ["0101.mp3  A"] and extra == ["0500.mp3"]


def test_shipped_catalog_is_valid_and_covers_models():
    import json

    cat = json.loads(ac.CATALOG.read_text())
    assert ac.validate(cat) == []
    keys = {ac.normalize(t["text"]) for t in cat["tracks"]}
    words = [c for c in json.loads(ac.WORD_MODEL.read_text())["classes"] if c != "idle"]
    assert all(ac.normalize(w) in keys for w in words)
    assert all(c.lower() in keys for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
