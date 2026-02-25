#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import csv
import hashlib
import json
import os
import re
import unicodedata
from typing import Dict, List, Optional, Set, Tuple


PRIMARY_PRIORITY = {"hit": 0, "single": 1, "album": 2, "collab": 3, "alt": 4}
SECONDARY_PRIORITY = {"alt": 0, "album": 1, "collab": 2, "single": 3, "hit": 4}


def normalize_artist(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def normalize_title(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).casefold()
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.sub(r"\[[^]]*\]", " ", text)
    chars: List[str] = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat and cat[0] in ("L", "N"):
            chars.append(ch)
        else:
            chars.append(" ")
    return " ".join("".join(chars).split())


def track_key(artist: str, title: str) -> str:
    return f"{normalize_artist(artist)}::{normalize_title(title)}"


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
    return f"https://example.com/music/{sanitize_component(artist)}/{sanitize_component(title)}"


def parse_int(value: str) -> int:
    try:
        return int(value)
    except Exception:
        return 0


def parse_float(value: str) -> Optional[float]:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except Exception:
        return None


def load_artists(path: str) -> List[Dict[str, object]]:
    with open(path, "r", encoding="utf-8") as f:
        artists = json.load(f)
    if not isinstance(artists, list):
        raise SystemExit(f"Invalid artists manifest: {path}")
    return artists


def load_tracks(path: str) -> List[Dict[str, object]]:
    tracks: List[Dict[str, object]] = []
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            artist = (row.get("artist") or "").strip()
            title = (row.get("title") or "").strip()
            if not artist or not title:
                continue
            tracks.append(
                {
                    "artist": artist,
                    "title": title,
                    "duration_seconds": parse_int(row.get("duration_seconds") or "0"),
                    "type": (row.get("type") or "album").strip().lower(),
                    "source_url": (row.get("source_url") or "").strip(),
                    "uri": (row.get("uri") or "").strip(),
                    "search_rank": parse_int(row.get("search_rank") or "9999"),
                    "popularity_score": parse_int(row.get("popularity_score") or "0"),
                    "popularity_score_normalized": parse_float(
                        row.get("popularity_score_normalized") or ""
                    ),
                    "popularity_confidence": parse_float(
                        row.get("popularity_confidence") or ""
                    ),
                }
            )
    return tracks


def fallback_duration(artist: str, title: str, track_type: str) -> int:
    ranges: Dict[str, Tuple[int, int]] = {
        "hit": (200, 240),
        "single": (200, 240),
        "album": (210, 260),
        "alt": (230, 300),
        "collab": (200, 260),
    }
    lo, hi = ranges.get(track_type, (210, 250))
    digest = hashlib.sha256(f"{artist}::{title}".encode("utf-8")).hexdigest()
    value = int(digest[:8], 16)
    return lo + (value % (hi - lo + 1))


def prepare_track(track: Dict[str, object], artist_override: Optional[str] = None) -> Dict[str, object]:
    artist = artist_override or str(track["artist"])
    title = str(track["title"])
    track_type = str(track.get("type") or "album")
    duration = int(track.get("duration_seconds") or 0)
    if duration <= 0:
        duration = fallback_duration(artist, title, track_type)

    uri = str(track.get("uri") or "").strip()
    if not uri:
        uri = placeholder_uri(artist, title)

    return {
        "artist": artist,
        "title": title,
        "duration_seconds": duration,
        "type": track_type,
        "source_url": str(track.get("source_url") or "").strip(),
        "uri": uri,
        "search_rank": int(track.get("search_rank") or 9999),
        "popularity_score": int(track.get("popularity_score") or 0),
        "popularity_score_normalized": track.get("popularity_score_normalized"),
        "popularity_confidence": track.get("popularity_confidence"),
    }


def sort_key(
    track: Dict[str, object],
    priority: Dict[str, int],
    prefer_popular: bool,
) -> Tuple[int, float, int, str]:
    normalized_popularity = track.get("popularity_score_normalized")
    if isinstance(normalized_popularity, (int, float)):
        popularity = float(normalized_popularity)
    else:
        popularity = float(int(track.get("popularity_score") or 0))
    popularity_key = -popularity if prefer_popular else popularity
    return (
        priority.get(str(track.get("type") or "album"), 9),
        popularity_key,
        int(track.get("search_rank") or 9999),
        normalize_title(str(track.get("title") or "")),
    )


def group_tracks_by_artist(tracks: List[Dict[str, object]]) -> Dict[str, List[Dict[str, object]]]:
    grouped: Dict[str, List[Dict[str, object]]] = {}
    for t in tracks:
        key = normalize_artist(str(t["artist"]))
        grouped.setdefault(key, []).append(t)
    return grouped


def artist_order_keys(artists: List[Dict[str, object]]) -> List[str]:
    ranked: List[Tuple[int, int, int, str]] = []
    has_rank = False
    for idx, entry in enumerate(artists):
        artist_name = str(entry.get("artist") or "")
        rank = parse_int(str(entry.get("artist_rank") or "0"))
        if rank > 0:
            has_rank = True
        else:
            rank = 10**9
        order = parse_int(str(entry.get("order") or str(idx + 1)))
        if order <= 0:
            order = idx + 1
        ranked.append((rank, order, idx, normalize_artist(artist_name)))

    if not has_rank:
        return [item[3] for item in ranked]

    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in ranked]


def min_count_for_artist(entry: Dict[str, object]) -> int:
    requested = entry.get("requested_count")
    if requested is None:
        return 1
    return max(1, int(requested))


def build_candidate_map(
    artists: List[Dict[str, object]],
    tracks_by_artist: Dict[str, List[Dict[str, object]]],
    priority: Dict[str, int],
    prefer_popular: bool,
    exclude_keys: Optional[Set[str]] = None,
) -> Dict[str, List[Dict[str, object]]]:
    candidates: Dict[str, List[Dict[str, object]]] = {}
    for entry in artists:
        artist_name = str(entry["artist"])
        key = normalize_artist(artist_name)
        raw_tracks = tracks_by_artist.get(key, [])
        ranked = sorted(raw_tracks, key=lambda t: sort_key(t, priority, prefer_popular))

        deduped: List[Dict[str, object]] = []
        seen: Set[str] = set()
        for raw in ranked:
            canonical_key = track_key(artist_name, str(raw["title"]))
            if canonical_key in seen:
                continue
            if exclude_keys is not None and canonical_key in exclude_keys:
                continue
            seen.add(canonical_key)
            deduped.append(prepare_track(raw, artist_override=artist_name))
        candidates[key] = deduped
    return candidates


def capacities_from_candidates(
    artists: List[Dict[str, object]],
    candidate_map: Dict[str, List[Dict[str, object]]],
) -> Dict[str, int]:
    return {
        normalize_artist(str(entry["artist"])): len(
            candidate_map.get(normalize_artist(str(entry["artist"])), [])
        )
        for entry in artists
    }


def build_min_counts(artists: List[Dict[str, object]]) -> Dict[str, int]:
    return {
        normalize_artist(str(entry["artist"])): min_count_for_artist(entry)
        for entry in artists
    }


def trim_if_over_target(order: List[str], quotas: Dict[str, int], target: int) -> None:
    total = sum(quotas.values())
    if total <= target:
        return
    overflow = total - target
    for key in reversed(order):
        if overflow <= 0:
            break
        reducible = quotas.get(key, 0)
        if reducible <= 0:
            continue
        cut = min(reducible, overflow)
        quotas[key] = reducible - cut
        overflow -= cut


def round_robin_fill(
    order: List[str],
    quotas: Dict[str, int],
    capacities: Dict[str, int],
    remaining: int,
) -> int:
    while remaining > 0:
        progressed = False
        for key in order:
            if remaining <= 0:
                break
            if quotas.get(key, 0) < capacities.get(key, 0):
                quotas[key] = quotas.get(key, 0) + 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    return remaining


def allocate_quotas(
    artists: List[Dict[str, object]],
    capacities: Dict[str, int],
    min_counts: Dict[str, int],
    target: int,
) -> Tuple[Dict[str, int], Dict[str, int], int]:
    order = artist_order_keys(artists)
    quotas: Dict[str, int] = {}
    deficits: Dict[str, int] = {}

    for key in order:
        required = min_counts.get(key, 1)
        available = capacities.get(key, 0)
        assigned = min(required, available)
        quotas[key] = assigned
        if assigned < required:
            deficits[key] = required - assigned

    trim_if_over_target(order, quotas, target)
    remaining = target - sum(quotas.values())
    remaining = round_robin_fill(order, quotas, capacities, remaining)
    return quotas, deficits, remaining


def materialize_primary(
    artists: List[Dict[str, object]],
    candidates: Dict[str, List[Dict[str, object]]],
    quotas: Dict[str, int],
) -> List[Dict[str, object]]:
    playlist: List[Dict[str, object]] = []
    for entry in artists:
        key = normalize_artist(str(entry["artist"]))
        take = quotas.get(key, 0)
        if take > 0:
            playlist.extend(candidates.get(key, [])[:take])
    return playlist


def materialize_secondary(
    artists: List[Dict[str, object]],
    quotas: Dict[str, int],
    candidates_no_overlap: Dict[str, List[Dict[str, object]]],
    candidates_with_overlap: Dict[str, List[Dict[str, object]]],
) -> List[Dict[str, object]]:
    playlist: List[Dict[str, object]] = []
    for entry in artists:
        key = normalize_artist(str(entry["artist"]))
        need = quotas.get(key, 0)
        if need <= 0:
            continue

        selected: List[Dict[str, object]] = []
        selected_keys: Set[str] = set()

        for track in candidates_no_overlap.get(key, []):
            tk = track_key(str(track["artist"]), str(track["title"]))
            if tk in selected_keys:
                continue
            selected.append(track)
            selected_keys.add(tk)
            if len(selected) >= need:
                break

        if len(selected) < need:
            for track in candidates_with_overlap.get(key, []):
                tk = track_key(str(track["artist"]), str(track["title"]))
                if tk in selected_keys:
                    continue
                selected.append(track)
                selected_keys.add(tk)
                if len(selected) >= need:
                    break

        playlist.extend(selected)
    return playlist


def playlist_keys(playlist: List[Dict[str, object]]) -> Set[str]:
    return {track_key(str(t["artist"]), str(t["title"])) for t in playlist}


def count_artists_represented(
    artists: List[Dict[str, object]],
    playlist: List[Dict[str, object]],
) -> int:
    counts: Dict[str, int] = {}
    for t in playlist:
        key = normalize_artist(str(t["artist"]))
        counts[key] = counts.get(key, 0) + 1
    represented = 0
    for entry in artists:
        key = normalize_artist(str(entry["artist"]))
        if counts.get(key, 0) > 0:
            represented += 1
    return represented


def count_tracks_by_artist(playlist: List[Dict[str, object]]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for track in playlist:
        key = normalize_artist(str(track["artist"]))
        counts[key] = counts.get(key, 0) + 1
    return counts


def build_artist_log_rows(
    artists: List[Dict[str, object]],
    quotas: Dict[str, int],
    min_counts: Dict[str, int],
    capacities: Dict[str, int],
    selected_counts: Dict[str, int],
) -> List[Dict[str, object]]:
    rows: List[Dict[str, object]] = []
    for entry in artists:
        artist = str(entry["artist"])
        key = normalize_artist(artist)
        required = int(min_counts.get(key, 1))
        available = int(capacities.get(key, 0))
        selected = int(selected_counts.get(key, 0))
        requested_effective = min(required, available)
        status = "included" if selected > 0 else "excluded"
        reason = ""
        if available == 0:
            reason = "artist_not_found_or_no_tracks"
        elif selected < requested_effective:
            reason = "insufficient_tracks"
        rows.append(
            {
                "order": entry.get("order"),
                "artist": artist,
                "category": entry.get("category"),
                "requested_count": entry.get("requested_count"),
                "required_min": required,
                "available_tracks": available,
                "quota_assigned": int(quotas.get(key, 0)),
                "selected_tracks": selected,
                "status": status,
                "reason": reason,
            }
        )
    return rows


def write_artist_log_csv(path: str, rows: List[Dict[str, object]]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fieldnames = [
        "order",
        "artist",
        "category",
        "requested_count",
        "required_min",
        "available_tracks",
        "quota_assigned",
        "selected_tracks",
        "status",
        "reason",
    ]
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_exclusion_log_json(
    path: str,
    primary_rows: List[Dict[str, object]],
    secondary_rows: List[Dict[str, object]],
) -> None:
    payload = {
        "primary_excluded": [
            row["artist"] for row in primary_rows if row.get("status") == "excluded"
        ],
        "secondary_excluded": [
            row["artist"] for row in secondary_rows if row.get("status") == "excluded"
        ],
        "primary_problematic": [
            row["artist"] for row in primary_rows if row.get("reason")
        ],
        "secondary_problematic": [
            row["artist"] for row in secondary_rows if row.get("reason")
        ],
    }
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def build_primary(
    artists: List[Dict[str, object]],
    tracks_by_artist: Dict[str, List[Dict[str, object]]],
    target: int,
) -> Tuple[List[Dict[str, object]], Dict[str, int], Dict[str, int], Dict[str, int], Dict[str, int]]:
    min_counts = build_min_counts(artists)
    candidates = build_candidate_map(
        artists, tracks_by_artist, PRIMARY_PRIORITY, prefer_popular=True
    )
    capacities = capacities_from_candidates(artists, candidates)
    quotas, deficits, remaining = allocate_quotas(artists, capacities, min_counts, target)
    if remaining > 0:
        raise SystemExit(
            f"Primary playlist cannot reach target {target}; short by {remaining} tracks."
        )
    playlist = materialize_primary(artists, candidates, quotas)
    if len(playlist) != target:
        raise SystemExit(f"Primary playlist ended at {len(playlist)} tracks; expected {target}.")
    return playlist, quotas, deficits, capacities, min_counts


def build_secondary(
    artists: List[Dict[str, object]],
    tracks_by_artist: Dict[str, List[Dict[str, object]]],
    target: int,
    primary_keys: Set[str],
) -> Tuple[List[Dict[str, object]], Dict[str, int], Dict[str, int], Dict[str, int], Dict[str, int]]:
    min_counts = build_min_counts(artists)
    order = artist_order_keys(artists)

    candidates_no_overlap = build_candidate_map(
        artists,
        tracks_by_artist,
        SECONDARY_PRIORITY,
        prefer_popular=False,
        exclude_keys=primary_keys,
    )
    capacities_no_overlap = capacities_from_candidates(artists, candidates_no_overlap)
    candidates_with_overlap = build_candidate_map(
        artists,
        tracks_by_artist,
        SECONDARY_PRIORITY,
        prefer_popular=False,
        exclude_keys=None,
    )
    capacities_with_overlap = capacities_from_candidates(artists, candidates_with_overlap)

    quotas: Dict[str, int] = {}
    deficits: Dict[str, int] = {}
    for key in order:
        minimum = min_counts.get(key, 1)
        capacity = capacities_with_overlap.get(key, 0)
        assigned = min(minimum, capacity)
        quotas[key] = assigned
        if assigned < minimum:
            deficits[key] = minimum - assigned

    trim_if_over_target(order, quotas, target)
    remaining = target - sum(quotas.values())

    # Fill remaining slots with non-overlap tracks first.
    remaining = round_robin_fill(order, quotas, capacities_no_overlap, remaining)
    # If still short, use overlap-capable capacity.
    remaining = round_robin_fill(order, quotas, capacities_with_overlap, remaining)
    if remaining > 0:
        raise SystemExit(
            f"Secondary playlist cannot reach target {target}; short by {remaining} tracks."
        )

    playlist = materialize_secondary(
        artists,
        quotas,
        candidates_no_overlap,
        candidates_with_overlap,
    )
    if len(playlist) != target:
        raise SystemExit(f"Secondary playlist ended at {len(playlist)} tracks; expected {target}.")
    return playlist, quotas, deficits, capacities_with_overlap, min_counts


def write_m3u8(path: str, tracks: List[Dict[str, object]]) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("#EXTM3U\n")
        for t in tracks:
            f.write(f"#EXTINF:{int(t['duration_seconds'])},{t['artist']} - {t['title']}\n")
            f.write(f"{t['uri']}\n")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build primary and secondary M3U8 playlists.")
    p.add_argument("--artists-json", default="data/artists_manifest.json")
    p.add_argument("--tracks-csv", default="data/ranked_tracks_dataset.csv")
    p.add_argument("--primary-out", default="playlists/primary_hits_priority_1500.m3u8")
    p.add_argument("--secondary-out", default="playlists/secondary_deepcuts_priority_1500.m3u8")
    p.add_argument("--primary-log-csv", default="data/primary_artist_distribution_log.csv")
    p.add_argument("--secondary-log-csv", default="data/secondary_artist_distribution_log.csv")
    p.add_argument("--playlist-exclusion-json", default="data/playlist_exclusions_log.json")
    p.add_argument("--target", type=int, default=1500)
    return p.parse_args()


def main() -> None:
    args = parse_args()
    artists = load_artists(args.artists_json)
    tracks = load_tracks(args.tracks_csv)
    if not tracks:
        raise SystemExit(f"No tracks found in {args.tracks_csv}.")

    tracks_by_artist = group_tracks_by_artist(tracks)

    primary, primary_quotas, primary_deficits, primary_capacities, primary_min_counts = build_primary(
        artists, tracks_by_artist, args.target
    )
    primary_keys = playlist_keys(primary)

    secondary, secondary_quotas, secondary_deficits, secondary_capacities, secondary_min_counts = build_secondary(
        artists, tracks_by_artist, args.target, primary_keys
    )

    os.makedirs(os.path.dirname(args.primary_out) or ".", exist_ok=True)
    os.makedirs(os.path.dirname(args.secondary_out) or ".", exist_ok=True)
    write_m3u8(args.primary_out, primary)
    write_m3u8(args.secondary_out, secondary)

    primary_artist_counts = count_tracks_by_artist(primary)
    secondary_artist_counts = count_tracks_by_artist(secondary)
    primary_log_rows = build_artist_log_rows(
        artists,
        primary_quotas,
        primary_min_counts,
        primary_capacities,
        primary_artist_counts,
    )
    secondary_log_rows = build_artist_log_rows(
        artists,
        secondary_quotas,
        secondary_min_counts,
        secondary_capacities,
        secondary_artist_counts,
    )
    write_artist_log_csv(args.primary_log_csv, primary_log_rows)
    write_artist_log_csv(args.secondary_log_csv, secondary_log_rows)
    write_exclusion_log_json(args.playlist_exclusion_json, primary_log_rows, secondary_log_rows)

    represented_primary = count_artists_represented(artists, primary)
    represented_secondary = count_artists_represented(artists, secondary)

    print(f"[build_playlists] wrote {args.primary_out} ({len(primary)} tracks)")
    print(f"[build_playlists] wrote {args.secondary_out} ({len(secondary)} tracks)")
    print(
        f"[build_playlists] represented artists: primary={represented_primary}/{len(artists)}, "
        f"secondary={represented_secondary}/{len(artists)}"
    )
    print(
        f"[build_playlists] artists below requested minimum: "
        f"primary={len(primary_deficits)}, secondary={len(secondary_deficits)}"
    )
    print(f"[build_playlists] wrote {args.primary_log_csv}")
    print(f"[build_playlists] wrote {args.secondary_log_csv}")
    print(f"[build_playlists] wrote {args.playlist_exclusion_json}")


if __name__ == "__main__":
    main()
