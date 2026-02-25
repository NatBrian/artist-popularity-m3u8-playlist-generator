#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import csv
import json
import math
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Set, Tuple


ITEM_RE = re.compile(r"^\s*\d+\.\s*(.*?)\s*$")
HEADING_RE = re.compile(r"^\s*###\s+\*\*(.*?)\*\*\s*$")
SUBCATEGORY_SECTION_RE = re.compile(r"^\s*##\s+\*\*Subcategories", re.IGNORECASE)
COUNT_SUFFIX_RE = re.compile(r"\s*\((\d+)\)\s*$")
PARENS_RE = re.compile(r"\(([^)]*)\)")

ALT_RE = re.compile(
    r"\b(live|remix|acoustic|demo|deluxe|bonus|instrumental|karaoke|radio edit|extended|version|mix)\b",
    re.IGNORECASE,
)
COLLAB_RE = re.compile(r"\b(feat\.?|ft\.?|with|x)\b", re.IGNORECASE)
TYPE_PRIORITY = {"hit": 0, "single": 1, "album": 2, "collab": 3, "alt": 4}


def normalize_compare(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).casefold()
    chars: List[str] = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat and cat[0] in ("L", "N"):
            chars.append(ch)
    return "".join(chars)


def normalize_artist_key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def parse_int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def parse_float(value: object, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def source_confidence(source_platform: str) -> float:
    source = source_platform.strip().lower()
    if source == "deezer":
        return 1.0
    if source == "itunes":
        return 0.7
    return 0.8


def clamp_01(value: float) -> float:
    return max(0.0, min(1.0, value))


def compute_normalized_popularity(rows: List[Dict[str, object]]) -> None:
    grouped: Dict[tuple[str, str], List[Dict[str, object]]] = {}
    for row in rows:
        artist_key = normalize_artist_key(str(row.get("artist") or ""))
        source_key = str(row.get("source_platform") or "").strip().lower()
        grouped.setdefault((artist_key, source_key), []).append(row)

    for (_, source_key), group in grouped.items():
        raw_values = [parse_int(item.get("popularity_score"), 0) for item in group]
        if not raw_values:
            continue
        min_raw = min(raw_values)
        max_raw = max(raw_values)
        confidence = source_confidence(source_key)

        for item in group:
            raw = parse_int(item.get("popularity_score"), 0)
            if max_raw > min_raw:
                base_norm = (raw - min_raw) / float(max_raw - min_raw)
            else:
                base_norm = 0.5
            weighted_norm = clamp_01(base_norm * confidence)
            item["popularity_score_normalized"] = weighted_norm
            item["popularity_confidence"] = confidence


def mean_or_zero(values: List[float]) -> float:
    if not values:
        return 0.0
    return sum(values) / float(len(values))


def normalize_metric_map(metric: Dict[str, float]) -> Dict[str, float]:
    if not metric:
        return {}
    values = list(metric.values())
    min_value = min(values)
    max_value = max(values)
    if max_value <= min_value:
        return {key: 0.5 for key in metric}
    return {
        key: (value - min_value) / float(max_value - min_value)
        for key, value in metric.items()
    }


def compute_artist_rank_fields(
    artists: List[Dict[str, object]],
    source_rows_by_artist: Dict[str, Dict[str, List[Dict[str, object]]]],
    merged_counts_by_artist: Dict[str, int],
) -> None:
    deezer_metric: Dict[str, float] = {}
    itunes_metric: Dict[str, float] = {}
    coverage_metric: Dict[str, float] = {}

    for entry in artists:
        artist = str(entry.get("artist") or "").strip()
        key = normalize_artist_key(artist)
        source_rows = source_rows_by_artist.get(key, {})

        deezer_rows = source_rows.get("deezer", [])
        deezer_scores = sorted(
            [parse_int(row.get("popularity_score"), 0) for row in deezer_rows],
            reverse=True,
        )
        deezer_top3_mean = mean_or_zero([float(v) for v in deezer_scores[:3]])

        itunes_rows = source_rows.get("itunes", [])
        itunes_ranks = sorted(
            [parse_int(row.get("search_rank"), 9999) for row in itunes_rows]
        )
        itunes_top10 = itunes_ranks[:10]
        if itunes_top10:
            mean_rank = mean_or_zero([float(v) for v in itunes_top10])
            itunes_inverse_rank = 1.0 / (1.0 + mean_rank)
        else:
            itunes_inverse_rank = 0.0

        coverage_metric[key] = math.log1p(float(merged_counts_by_artist.get(key, 0)))
        deezer_metric[key] = deezer_top3_mean
        itunes_metric[key] = itunes_inverse_rank

    deezer_norm = normalize_metric_map(deezer_metric)
    itunes_norm = normalize_metric_map(itunes_metric)
    coverage_norm = normalize_metric_map(coverage_metric)

    rank_items: List[Tuple[float, int, int]] = []
    for idx, entry in enumerate(artists):
        artist = str(entry.get("artist") or "").strip()
        key = normalize_artist_key(artist)
        score = (
            (0.7 * deezer_norm.get(key, 0.5))
            + (0.2 * itunes_norm.get(key, 0.5))
            + (0.1 * coverage_norm.get(key, 0.5))
        )
        entry["artist_rank_score"] = round(score, 6)
        rank_items.append((-score, int(entry.get("order") or (idx + 1)), idx))

    rank_items.sort()
    for rank_value, (_, _, idx) in enumerate(rank_items, start=1):
        artists[idx]["artist_rank"] = rank_value


def unescape_markdown(value: str) -> str:
    return (
        value.replace("\\!", "!")
        .replace("\\*", "*")
        .replace("\\[", "[")
        .replace("\\]", "]")
        .replace("\\_", "_")
    )


def parse_artists(artists_input: str) -> List[Dict[str, object]]:
    entries: List[Dict[str, object]] = []
    index_by_key: Dict[str, int] = {}
    category = "Uncategorized"
    in_subcategory = False

    with open(artists_input, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\n")

            if SUBCATEGORY_SECTION_RE.match(line):
                in_subcategory = True
                continue

            heading = HEADING_RE.match(line)
            if heading:
                category = heading.group(1).strip()
                continue

            item = ITEM_RE.match(line)
            if not item:
                continue

            name = unescape_markdown(item.group(1).strip())
            if not name:
                continue

            requested_count: Optional[int] = None
            count_match = COUNT_SUFFIX_RE.search(name)
            if count_match:
                requested_count = int(count_match.group(1))
                name = COUNT_SUFFIX_RE.sub("", name).strip()
            elif in_subcategory:
                requested_count = 1

            if not name:
                continue

            merge_key = normalize_artist_key(name)
            if merge_key in index_by_key:
                idx = index_by_key[merge_key]
                existing = entries[idx]
                prior_count = existing.get("requested_count")
                if prior_count is None and requested_count is not None:
                    existing["requested_count"] = requested_count
                elif prior_count is not None and requested_count is not None:
                    existing["requested_count"] = int(prior_count) + requested_count
                continue

            index_by_key[merge_key] = len(entries)
            entries.append(
                {
                    "order": len(entries) + 1,
                    "artist": name,
                    "category": category,
                    "requested_count": requested_count,
                }
            )

    for i, entry in enumerate(entries, start=1):
        entry["order"] = i
    return entries


def artist_aliases(artist: str) -> Set[str]:
    aliases: Set[str] = set()
    raw = artist.strip()
    if raw:
        aliases.add(normalize_compare(raw))

    base = re.sub(r"\([^)]*\)", "", raw).strip()
    if base:
        aliases.add(normalize_compare(base))

    for token in PARENS_RE.findall(raw):
        token = token.strip()
        if token and not token.isdigit():
            aliases.add(normalize_compare(token))

    aliases.discard("")
    return aliases


def artist_query_terms(artist: str) -> List[str]:
    terms: List[str] = []
    base = re.sub(r"\([^)]*\)", "", artist).strip()
    if base:
        terms.append(base)
    for token in PARENS_RE.findall(artist):
        token = token.strip()
        if token and not token.isdigit():
            terms.append(token)
    terms.append(artist)

    deduped: List[str] = []
    seen: Set[str] = set()
    for t in terms:
        key = normalize_artist_key(t)
        if key and key not in seen:
            deduped.append(t)
            seen.add(key)
    return deduped


def artist_matches(result_artist: str, target_artist: str) -> bool:
    result = normalize_compare(result_artist)
    if not result:
        return False

    for alias in artist_aliases(target_artist):
        if result == alias:
            return True
        if len(alias) >= 5 and alias in result:
            return True
        if len(result) >= 5 and result in alias:
            return True
    return False


def sanitize_component(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).strip()
    out: List[str] = []
    prev_us = False
    for ch in text:
        if ch.isspace():
            ch = "_"
        cat = unicodedata.category(ch)
        if ch == "_":
            if out and not prev_us:
                out.append("_")
                prev_us = True
            continue
        if cat and cat[0] in ("L", "N"):
            out.append(ch)
            prev_us = False
    cleaned = "".join(out).strip("_")
    return cleaned or "unknown"


def placeholder_uri(artist: str, title: str) -> str:
    return (
        "https://example.com/music/"
        f"{sanitize_component(artist)}/{sanitize_component(title)}"
    )


def classify_track(title: str, collection: str, rank_idx: int) -> str:
    joined = f"{title} {collection}".strip()
    if ALT_RE.search(joined):
        return "alt"
    if COLLAB_RE.search(title):
        return "collab"
    if rank_idx < 5:
        return "hit"
    if rank_idx < 20:
        return "single"
    return "album"


def fetch_json(url: str, timeout: int = 20, retries: int = 3) -> Optional[Dict[str, object]]:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt == retries - 1:
                return None
            time.sleep(0.3 * (2 ** attempt))
    return None


def build_itunes_search_url(term: str, country: str, limit: int) -> str:
    params = {
        "term": term,
        "entity": "song",
        "media": "music",
        "country": country,
        "limit": str(limit),
    }
    return "https://itunes.apple.com/search?" + urllib.parse.urlencode(params)


def fetch_itunes_tracks(
    artist: str,
    country: str,
    limit: int,
    pause_seconds: float,
) -> List[Dict[str, object]]:
    rows: List[Dict[str, object]] = []
    seen_track_ids: Set[str] = set()
    seen_titles: Set[str] = set()

    for term in artist_query_terms(artist):
        search_url = build_itunes_search_url(term, country, limit)
        payload = fetch_json(search_url)
        if not payload:
            time.sleep(pause_seconds)
            continue

        results = payload.get("results", [])
        if not isinstance(results, list):
            time.sleep(pause_seconds)
            continue

        for rank, item in enumerate(results):
            if not isinstance(item, dict):
                continue
            if item.get("wrapperType") != "track":
                continue

            result_artist = str(item.get("artistName", "")).strip()
            if not result_artist or not artist_matches(result_artist, artist):
                continue

            title = str(item.get("trackName", "")).strip()
            if not title:
                continue

            track_id = str(item.get("trackId", "")).strip()
            title_key = normalize_compare(title)
            if track_id:
                if track_id in seen_track_ids:
                    continue
                seen_track_ids.add(track_id)
            elif title_key in seen_titles:
                continue

            seen_titles.add(title_key)

            duration_ms = item.get("trackTimeMillis")
            if isinstance(duration_ms, int) and duration_ms > 0:
                duration = max(30, duration_ms // 1000)
            else:
                duration = 0

            collection = str(item.get("collectionName", "")).strip()
            source_url = str(
                item.get("trackViewUrl")
                or item.get("collectionViewUrl")
                or search_url
            ).strip()
            uri = str(item.get("previewUrl") or "").strip()
            if not uri:
                uri = placeholder_uri(artist, title)

            # iTunes does not expose a numeric popularity score; derive a stable proxy from rank.
            popularity_score = max(1, 200000 - rank * 700)

            rows.append(
                {
                    "artist": artist,
                    "title": title,
                    "duration_seconds": duration,
                    "type": classify_track(title, collection, rank),
                    "source_url": source_url,
                    "uri": uri,
                    "source_artist": result_artist,
                    "search_rank": rank,
                    "popularity_score": popularity_score,
                    "popularity_source": "itunes_rank_proxy",
                    "source_platform": "itunes",
                }
            )
        time.sleep(pause_seconds)

    return rows


def fetch_deezer_artist_meta(artist: str) -> Optional[Dict[str, object]]:
    for term in artist_query_terms(artist):
        q = urllib.parse.urlencode({"q": term, "limit": "10"})
        url = f"https://api.deezer.com/search/artist?{q}"
        payload = fetch_json(url)
        if not payload:
            continue
        data = payload.get("data", [])
        if not isinstance(data, list):
            continue
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            if artist_matches(name, artist):
                return item
    return None


def fetch_deezer_top_tracks(artist: str, limit: int) -> Dict[str, object]:
    meta = fetch_deezer_artist_meta(artist)
    if not meta:
        return {"artist_meta": None, "tracks": [], "error": "deezer_artist_not_found"}

    artist_id = meta.get("id")
    if artist_id is None:
        return {"artist_meta": None, "tracks": [], "error": "deezer_artist_missing_id"}

    params = urllib.parse.urlencode({"limit": str(limit)})
    url = f"https://api.deezer.com/artist/{artist_id}/top?{params}"
    payload = fetch_json(url)
    if not payload:
        return {"artist_meta": meta, "tracks": [], "error": "deezer_top_fetch_failed"}

    data = payload.get("data", [])
    if not isinstance(data, list):
        return {"artist_meta": meta, "tracks": [], "error": "deezer_top_invalid_payload"}

    rows: List[Dict[str, object]] = []
    seen_titles: Set[str] = set()
    for rank_idx, item in enumerate(data):
        if not isinstance(item, dict):
            continue

        title = str(item.get("title", "")).strip()
        if not title:
            continue
        title_key = normalize_compare(title)
        if title_key in seen_titles:
            continue
        seen_titles.add(title_key)

        duration = int(item.get("duration") or 0)
        if duration < 0:
            duration = 0

        popularity_score = int(item.get("rank") or 0)
        if popularity_score <= 0:
            popularity_score = max(1, 150000 - rank_idx * 500)

        source_url = str(item.get("link") or "").strip()
        preview = str(item.get("preview") or "").strip()
        if not preview:
            preview = placeholder_uri(artist, title)

        album = item.get("album") or {}
        album_title = str(album.get("title") or "").strip()
        type_label = classify_track(title, album_title, rank_idx)

        rows.append(
            {
                "artist": artist,
                "title": title,
                "duration_seconds": duration,
                "type": type_label,
                "source_url": source_url or f"https://api.deezer.com/track/{item.get('id', '')}",
                "uri": preview,
                "source_artist": str((item.get("artist") or {}).get("name") or "").strip(),
                "search_rank": rank_idx,
                "popularity_score": popularity_score,
                "popularity_source": "deezer_rank",
                "source_platform": "deezer",
            }
        )

    return {"artist_meta": meta, "tracks": rows, "error": ""}


def merge_tracks(itunes_rows: List[Dict[str, object]], deezer_rows: List[Dict[str, object]]) -> List[Dict[str, object]]:
    candidates = itunes_rows + deezer_rows
    compute_normalized_popularity(candidates)

    def merge_preference_key(row: Dict[str, object]) -> tuple[float, int, int, str]:
        return (
            parse_float(row.get("popularity_score_normalized"), 0.0),
            parse_int(row.get("popularity_score"), 0),
            -parse_int(row.get("search_rank"), 9999),
            normalize_compare(str(row.get("title") or "")),
        )

    merged: Dict[str, Dict[str, object]] = {}
    for row in candidates:
        key = normalize_compare(str(row.get("title") or ""))
        if not key:
            continue
        existing = merged.get(key)
        if existing is None:
            merged[key] = dict(row)
            continue

        if merge_preference_key(row) > merge_preference_key(existing):
            base = dict(row)
            if not base.get("duration_seconds") and existing.get("duration_seconds"):
                base["duration_seconds"] = existing["duration_seconds"]
            if not base.get("uri") and existing.get("uri"):
                base["uri"] = existing["uri"]
            merged[key] = base
            existing = merged[key]

        if not existing.get("duration_seconds") and row.get("duration_seconds"):
            existing["duration_seconds"] = row.get("duration_seconds")
        if not existing.get("uri") and row.get("uri"):
            existing["uri"] = row.get("uri")
        if not existing.get("source_url") and row.get("source_url"):
            existing["source_url"] = row.get("source_url")

    rows = list(merged.values())
    rows.sort(
        key=lambda r: (
            TYPE_PRIORITY.get(str(r.get("type") or "album"), 9),
            -parse_float(r.get("popularity_score_normalized"), 0.0),
            -parse_int(r.get("popularity_score"), 0),
            parse_int(r.get("search_rank"), 9999),
            normalize_compare(str(r.get("title") or "")),
        )
    )
    return rows


def write_artists_json(entries: List[Dict[str, object]], output_path: str) -> None:
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)


def write_tracks_csv(rows: List[Dict[str, object]], output_path: str) -> None:
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    fieldnames = [
        "artist",
        "title",
        "duration_seconds",
        "type",
        "source_url",
        "uri",
        "source_artist",
        "search_rank",
        "popularity_score",
        "popularity_score_normalized",
        "popularity_confidence",
        "popularity_source",
        "source_platform",
    ]
    with open(output_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_fetch_log_json(log_rows: List[Dict[str, object]], output_path: str) -> None:
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(log_rows, f, ensure_ascii=False, indent=2)


def write_fetch_log_csv(log_rows: List[Dict[str, object]], output_path: str) -> None:
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    fieldnames = [
        "order",
        "artist",
        "category",
        "requested_count",
        "status",
        "reason",
        "itunes_tracks",
        "deezer_tracks",
        "merged_tracks",
        "deezer_artist_name",
        "deezer_artist_id",
    ]
    with open(output_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in log_rows:
            writer.writerow(
                {
                    "order": row.get("order"),
                    "artist": row.get("artist"),
                    "category": row.get("category"),
                    "requested_count": row.get("requested_count"),
                    "status": row.get("status"),
                    "reason": row.get("reason"),
                    "itunes_tracks": row.get("itunes_tracks"),
                    "deezer_tracks": row.get("deezer_tracks"),
                    "merged_tracks": row.get("merged_tracks"),
                    "deezer_artist_name": row.get("deezer_artist_name"),
                    "deezer_artist_id": row.get("deezer_artist_id"),
                }
            )


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build artist manifest and web-sourced track dataset.")
    p.add_argument("--artists-input", default="music_artists_taxonomy.txt")
    p.add_argument("--artists-output", default="data/artists_manifest.json")
    p.add_argument("--tracks-output", default="data/ranked_tracks_dataset.csv")
    p.add_argument("--fetch-log-json", default="data/artist_fetch_status_log.json")
    p.add_argument("--fetch-log-csv", default="data/artist_fetch_status_log.csv")
    p.add_argument("--country", default="US")
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--deezer-limit", type=int, default=100)
    p.add_argument("--pause-seconds", type=float, default=0.05)
    return p.parse_args()


def main() -> None:
    args = parse_args()
    artists = parse_artists(args.artists_input)
    if not artists:
        raise SystemExit("No artists were parsed from the taxonomy input.")

    all_tracks: List[Dict[str, object]] = []
    fetch_logs: List[Dict[str, object]] = []
    missing_artists: List[str] = []
    source_rows_by_artist: Dict[str, Dict[str, List[Dict[str, object]]]] = {}
    merged_counts_by_artist: Dict[str, int] = {}

    for idx, entry in enumerate(artists, start=1):
        artist = str(entry["artist"])
        artist_key = normalize_artist_key(artist)
        reasons: List[str] = []

        deezer_result = fetch_deezer_top_tracks(artist=artist, limit=args.deezer_limit)
        deezer_tracks = deezer_result.get("tracks", []) or []
        deezer_error = str(deezer_result.get("error") or "")
        deezer_meta = deezer_result.get("artist_meta") or {}
        if deezer_error:
            reasons.append(deezer_error)

        itunes_tracks = fetch_itunes_tracks(
            artist=artist,
            country=args.country,
            limit=args.limit,
            pause_seconds=args.pause_seconds,
        )
        if not itunes_tracks:
            reasons.append("itunes_no_tracks")

        source_rows_by_artist[artist_key] = {
            "itunes": list(itunes_tracks),
            "deezer": list(deezer_tracks),
        }

        merged = merge_tracks(itunes_tracks, deezer_tracks)
        merged_counts_by_artist[artist_key] = len(merged)
        if not merged:
            reasons.append("no_tracks_after_merge")
            missing_artists.append(artist)

        all_tracks.extend(merged)

        fetch_logs.append(
            {
                "order": entry.get("order"),
                "artist": artist,
                "category": entry.get("category"),
                "requested_count": entry.get("requested_count"),
                "status": "included" if merged else "excluded",
                "reason": ";".join(reasons),
                "itunes_tracks": len(itunes_tracks),
                "deezer_tracks": len(deezer_tracks),
                "merged_tracks": len(merged),
                "deezer_artist_name": deezer_meta.get("name", ""),
                "deezer_artist_id": deezer_meta.get("id", ""),
            }
        )

        if idx % 25 == 0 or idx == len(artists):
            print(
                f"[build_dataset] processed {idx}/{len(artists)} artists; "
                f"tracks={len(all_tracks)}; excluded={len(missing_artists)}"
            )
        time.sleep(args.pause_seconds)

    compute_artist_rank_fields(
        artists=artists,
        source_rows_by_artist=source_rows_by_artist,
        merged_counts_by_artist=merged_counts_by_artist,
    )

    write_artists_json(artists, args.artists_output)
    write_tracks_csv(all_tracks, args.tracks_output)
    write_fetch_log_json(fetch_logs, args.fetch_log_json)
    write_fetch_log_csv(fetch_logs, args.fetch_log_csv)

    print(f"[build_dataset] wrote {args.artists_output}")
    print(f"[build_dataset] wrote {args.tracks_output} with {len(all_tracks)} tracks")
    print(f"[build_dataset] wrote {args.fetch_log_json}")
    print(f"[build_dataset] wrote {args.fetch_log_csv}")
    print(f"[build_dataset] artists without tracks: {len(missing_artists)}")
    if missing_artists:
        print("[build_dataset] first 25 missing artists: " + ", ".join(missing_artists[:25]))


if __name__ == "__main__":
    main()
