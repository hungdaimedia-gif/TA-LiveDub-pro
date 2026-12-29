#!/usr/bin/env python3
"""
Tải từng lô nhỏ SRT tiếng Anh từ 3 kênh công nghệ/AI chất lượng với độ nghỉ an toàn
(tránh HTTP 429), xử lý cuốn chiếu ngay khi xong từng video và xuất báo cáo từ viết tắt
còn thiếu trong data/phat_am.txt.
"""
import json
import re
import subprocess
import time
from collections import Counter
from pathlib import Path

CHANNELS = [
    ("Eastern_Engine", "https://www.youtube.com/channel/UCQiq0KNZKEXPgNy-pbqRDBw/videos"),
    ("Prime_Insights", "https://www.youtube.com/channel/UCpQd9myRItXqMsZA_Eq_C9A/videos"),
    ("Byte_Dynasty", "https://www.youtube.com/@Byte_Dynasty/videos"),
]
PER_CHANNEL = 4
OUT_DIR = Path(r"G:\hdsplay\Hds-Player\cache\audit_srts")
DICT_PATH = Path(r"G:\hdsplay\Hds-Player\data\phat_am.txt")
REPORT_PATH = OUT_DIR / "audit_report.json"

STOP_WORDS = {"THE", "AND", "FOR", "ARE", "BUT", "NOT", "YOU", "ALL", "CAN", "HER", "WAS", "ONE", "OUR", "OUT", "HAS", "HIS", "HOW", "ITS", "NEW", "NOW", "OLD", "SEE", "TWO", "WAY", "WHO", "DID", "GET", "MAY", "USE", "USA", "US", "UK", "OK", "IN", "ON", "AT", "TO", "OF", "IS", "IT", "OR", "BY", "AS", "AN", "IF", "SO", "NO", "UP", "GO"}


def load_known() -> set[str]:
    txt = DICT_PATH.read_text(encoding="utf-8", errors="ignore")
    return {m.group(1).strip().upper() for m in re.finditer(r"(?im)^([A-Za-z0-9\-\.\+]+)\s*=", txt)}


def list_recent_ids(channel_url: str, limit: int) -> list[tuple[str, str]]:
    cmd = [
        "yt-dlp", "--flat-playlist", "--playlist-end", str(limit),
        "--print", "%(id)s\t%(title)s", channel_url,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45)
    out = []
    for ln in r.stdout.splitlines():
        if "\t" in ln:
            vid, title = ln.split("\t", 1)
            out.append((vid.strip(), title.strip()))
    return out


def download_sub(vid: str) -> tuple[Path | None, str]:
    existing = next(OUT_DIR.glob(f"{vid}*.vtt"), None) or next(OUT_DIR.glob(f"{vid}*.srt"), None)
    if existing:
        return existing, "cached"
    cmd = [
        "yt-dlp", "--skip-download", "--write-auto-sub", "--write-sub",
        "--sub-lang", "en", "--sub-format", "vtt",
        "--sleep-requests", "2", "--sleep-subtitles", "4",
        "-o", str(OUT_DIR / f"{vid}"),
        f"https://www.youtube.com/watch?v={vid}",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    err = (r.stderr or "").strip()
    if "429" in err:
        return None, "429"
    found = next(OUT_DIR.glob(f"{vid}*.vtt"), None) or next(OUT_DIR.glob(f"{vid}*.srt"), None)
    return found, ("ok" if found else f"miss: {err[:120]}")


def scan_file(path: Path, known: set[str]) -> Counter:
    missing = Counter()
    for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if "-->" in ln or ln.startswith(("WEBVTT", "Kind:", "Language:")):
            continue
        clean = re.sub(r"<[^>]+>", "", ln)
        for tok in re.findall(r"\b[A-Z]{2,6}\b", clean):
            if tok not in known and tok not in STOP_WORDS:
                missing[tok] += 1
    return missing


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    known = load_known()
    total_missing = Counter()
    results = []
    hit_429 = False

    for ch_name, ch_url in CHANNELS:
        if hit_429:
            break
        print(f"[CHANNEL] {ch_name} ...")
        vids = list_recent_ids(ch_url, PER_CHANNEL)
        time.sleep(2.5)
        for vid, title in vids:
            path, status = download_sub(vid)
            item = {"channel": ch_name, "id": vid, "title": title, "status": status}
            if status == "429":
                print(f"  [STOP 429] {vid} | {title[:60]}")
                results.append(item)
                hit_429 = True
                break
            if path:
                m = scan_file(path, known)
                total_missing.update(m)
                item["missing_top"] = dict(m.most_common(10))
                print(f"  [{status.upper()}] {vid} | {title[:55]} | new_acronyms={len(m)}")
            else:
                print(f"  [{status}] {vid} | {title[:55]}")
            results.append(item)
            time.sleep(4.0)

    report = {
        "hit_429": hit_429,
        "processed": len(results),
        "ok_count": sum(1 for r in results if r["status"] in ("ok", "cached")),
        "top_missing_acronyms": total_missing.most_common(30),
        "videos": results,
    }
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"DONE: {report['ok_count']}/{report['processed']} ok | 429={hit_429} | report={REPORT_PATH}")
    print("Top missing:", report["top_missing_acronyms"][:20])


if __name__ == "__main__":
    main()

