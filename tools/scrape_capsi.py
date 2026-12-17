"""Collect the CAPSI (capsi.uns.ac.id) BISINDO video catalogue into one folder.

Usage permission was granted to the user by the site owner.

Output (default ``data/raw/capsi``):
    videos/<NAME>.mp4   one video per catalogue entry (name = file name on the server)
    index.csv           word, categories, contributor, file, video_url, page_url, bytes
    categories.json     category -> list of words

The scraper is sequential with a polite delay and resumable: existing videos with the
expected size are skipped. Run:
    .venv/bin/python tools/scrape_capsi.py [--out data/raw/capsi] [--delay 0.5]
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://capsi.uns.ac.id"
UA = "Mozilla/5.0 (signova-dataset-collector)"
PAGE_SIZE = 8

CARD_RE = re.compile(
    r'<a href="(?P<page>https://capsi\.uns\.ac\.id/post/id/[^"]+)">.*?'
    r'<source src="(?P<video>[^"]+)".*?'
    r'card-title">(?P<title>[^<]*)</h5>.*?'
    r"<small>(?P<contrib>[^<]*)</small>",
    re.S,
)
OPTION_RE = re.compile(r'<option value="([^"]+)"')


def fetch(url: str, retries: int = 10) -> bytes:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            if attempt == retries - 1:
                raise
            wait = min(2 ** attempt * 2, 60)
            print(f"  retry {url} ({e}); wait {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError("unreachable")


def parse_cards(page_html: str) -> list[dict]:
    return [
        {
            "word": html.unescape(m["title"]).strip(),
            "page_url": m["page"],
            "video_url": html.unescape(m["video"]).strip(),
            "contributor": html.unescape(m["contrib"]).strip(),
        }
        for m in CARD_RE.finditer(page_html)
    ]


def crawl_listing(prefix: str, delay: float) -> list[dict]:
    """Walk /post/<prefix>/<offset> until a page has no cards."""
    out, offset = [], 0
    while True:
        url = f"{BASE}/post/{prefix}" + (f"/{offset}" if offset else "")
        cards = parse_cards(fetch(url).decode("utf-8", "replace"))
        if not cards:
            break
        out.extend(cards)
        offset += PAGE_SIZE
        time.sleep(delay)
    return out


def crawl_catalogue(out: Path, delay: float) -> list[dict]:
    """Crawl all entries plus category membership; also writes categories.json."""
    first = fetch(f"{BASE}/post/all").decode("utf-8", "replace")
    cats = [c for c in OPTION_RE.findall(first) if c.lower() not in ("all", "semua", "")]
    print(f"{len(cats)} categories")

    entries = crawl_listing("all", delay)
    by_url: dict[str, dict] = {}
    for e in entries:
        by_url.setdefault(e["video_url"], {**e, "categories": []})
    print(f"{len(entries)} catalogue cards, {len(by_url)} unique videos")

    cat_map: dict[str, list[str]] = {}
    for c in cats:
        cards = crawl_listing(urllib.parse.quote(c), delay)
        cat_map[c] = sorted({e["word"] for e in cards})
        for e in cards:
            rec = by_url.setdefault(e["video_url"], {**e, "categories": []})
            if c not in rec["categories"]:
                rec["categories"].append(c)
        print(f"  {c}: {len(cards)}")
    (out / "categories.json").write_text(json.dumps(cat_map, indent=1, ensure_ascii=False))
    return sorted(by_url.values(), key=lambda r: r["word"])


def write_index(out: Path, records: list[dict]) -> None:
    with open(out / "index.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f, ["word", "categories", "contributor", "file", "video_url", "page_url", "bytes"]
        )
        w.writeheader()
        for r in records:
            w.writerow({**r, "categories": ";".join(r["categories"])})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="data/raw/capsi")
    ap.add_argument("--delay", type=float, default=0.5, help="seconds between requests")
    ap.add_argument("--no-videos", action="store_true", help="only build the index")
    ap.add_argument("--refresh", action="store_true", help="re-crawl the catalogue even if cached")
    args = ap.parse_args()

    out = Path(args.out)
    vid_dir = out / "videos"
    vid_dir.mkdir(parents=True, exist_ok=True)

    cache = out / "catalogue.json"
    if cache.exists() and not args.refresh:
        records = json.loads(cache.read_text())
        print(f"catalogue from cache: {len(records)} videos (--refresh to re-crawl)")
    else:
        records = crawl_catalogue(out, args.delay)
        cache.write_text(json.dumps(records, indent=1, ensure_ascii=False))
    for r in records:
        name = urllib.parse.unquote(Path(urllib.parse.urlparse(r["video_url"]).path).name)
        r["file"] = f"videos/{name}"
        f = out / r["file"]
        r["bytes"] = f.stat().st_size if f.exists() else 0
    write_index(out, records)  # partial index, rewritten at the end

    # Videos.
    for i, r in enumerate(records, 1):
        dest = out / r["file"]
        name = dest.name
        if args.no_videos or r["bytes"]:
            continue
        try:
            data = fetch(urllib.parse.quote(r["video_url"], safe=":/%"))
        except Exception as e:  # noqa: BLE001
            print(f"  FAILED {r['video_url']}: {e}", file=sys.stderr)
            r["bytes"] = 0
            continue
        tmp = dest.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.rename(dest)
        r["bytes"] = len(data)
        print(f"[{i}/{len(records)}] {name} {len(data) / 1e6:.1f} MB")
        time.sleep(args.delay)

    write_index(out, records)
    n_ok = sum(1 for r in records if r.get("bytes"))
    print(f"done: {len(records)} entries, {n_ok} videos on disk -> {out}")


if __name__ == "__main__":
    main()
