#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import csv
import json
import re
import sys
import unicodedata
from typing import Dict, List, Set, Tuple


EXTINF_RE = re.compile(r"^#EXTINF:(\d+),(.+?) - (.+)$")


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


def parse_playlist(path: str) -> Tuple[List[Dict[str, str]], List[str]]:
    errors: List[str] = []
    entries: List[Dict[str, str]] = []

    with open(path, "r", encoding="utf-8") as f:
        lines = [line.rstrip("\n") for line in f]

    if not lines:
        return entries, [f"{path}: empty file"]

    if lines[0] != "#EXTM3U":
        errors.append(f"{path}: first line must be #EXTM3U")

    for i, line in enumerate(lines, start=1):
        if line.strip() == "":
            errors.append(f"{path}: blank line found at line {i}")

    idx = 1
    while idx < len(lines):
        extinf_line = lines[idx]
        if not extinf_line.startswith("#EXTINF:"):
            errors.append(f"{path}: expected #EXTINF at line {idx + 1}")
            idx += 1
            continue
        if idx + 1 >= len(lines):
            errors.append(f"{path}: missing URI line after line {idx + 1}")
            break

        uri_line = lines[idx + 1].strip()
        if not uri_line:
            errors.append(f"{path}: empty URI at line {idx + 2}")
        m = EXTINF_RE.match(extinf_line)
        if not m:
            errors.append(f"{path}: malformed #EXTINF at line {idx + 1}")
        else:
            duration, artist, title = m.group(1), m.group(2), m.group(3)
            entries.append(
                {
                    "duration": duration,
                    "artist": artist,
                    "title": title,
                    "uri": uri_line,
                }
            )
        idx += 2

    return entries, errors


def duplicate_keys(entries: List[Dict[str, str]]) -> Set[str]:
    seen: Set[str] = set()
    dups: Set[str] = set()
    for e in entries:
        key = track_key(e["artist"], e["title"])
        if key in seen:
            dups.add(key)
        seen.add(key)
    return dups


def load_manifest_artists(path: str) -> List[str]:
    with open(path, "r", encoding="utf-8") as f:
        rows = json.load(f)
    artists: List[str] = []
    for row in rows:
        name = str(row.get("artist", "")).strip()
        if name:
            artists.append(name)
    return artists


def load_manifest_entries(path: str) -> List[Dict[str, object]]:
    with open(path, "r", encoding="utf-8") as f:
        rows = json.load(f)
    entries: List[Dict[str, object]] = []
    for row in rows:
        name = str(row.get("artist", "")).strip()
        if not name:
            continue
        entries.append(row)
    return entries


def load_track_artists(path: str) -> Set[str]:
    artists: Set[str] = set()
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = (row.get("artist") or "").strip()
            if name:
                artists.add(normalize_artist(name))
    return artists


def load_available_track_counts(path: str) -> Dict[str, int]:
    unique_titles_by_artist: Dict[str, Set[str]] = {}
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            artist = (row.get("artist") or "").strip()
            title = (row.get("title") or "").strip()
            if not artist or not title:
                continue
            key = normalize_artist(artist)
            unique_titles_by_artist.setdefault(key, set()).add(track_key(artist, title))
    return {k: len(v) for k, v in unique_titles_by_artist.items()}


def count_playlist_by_artist(entries: List[Dict[str, str]]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for e in entries:
        key = normalize_artist(e["artist"])
        counts[key] = counts.get(key, 0) + 1
    return counts


def required_min_count(entry: Dict[str, object]) -> int:
    requested = entry.get("requested_count")
    if requested is None:
        return 1
    try:
        value = int(requested)
    except Exception:
        value = 1
    return max(1, value)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Validate generated M3U8 playlists.")
    p.add_argument("--primary", default="playlists/primary_hits_priority_1500.m3u8")
    p.add_argument("--secondary", default="playlists/secondary_deepcuts_priority_1500.m3u8")
    p.add_argument("--artists-json", default="data/artists_manifest.json")
    p.add_argument("--tracks-csv", default="data/ranked_tracks_dataset.csv")
    p.add_argument("--target", type=int, default=1500)
    return p.parse_args()


def main() -> None:
    args = parse_args()
    primary_entries, primary_errors = parse_playlist(args.primary)
    secondary_entries, secondary_errors = parse_playlist(args.secondary)

    errors = primary_errors + secondary_errors

    if len(primary_entries) != args.target:
        errors.append(
            f"{args.primary}: expected {args.target} #EXTINF entries, found {len(primary_entries)}"
        )
    if len(secondary_entries) != args.target:
        errors.append(
            f"{args.secondary}: expected {args.target} #EXTINF entries, found {len(secondary_entries)}"
        )

    primary_dups = duplicate_keys(primary_entries)
    secondary_dups = duplicate_keys(secondary_entries)
    if primary_dups:
        errors.append(f"{args.primary}: duplicate canonical tracks found ({len(primary_dups)})")
    if secondary_dups:
        errors.append(f"{args.secondary}: duplicate canonical tracks found ({len(secondary_dups)})")

    primary_keys = {track_key(e["artist"], e["title"]) for e in primary_entries}
    secondary_keys = {track_key(e["artist"], e["title"]) for e in secondary_entries}
    overlap = primary_keys.intersection(secondary_keys)

    manifest_artists = load_manifest_artists(args.artists_json)
    manifest_entries = load_manifest_entries(args.artists_json)
    track_artists = load_track_artists(args.tracks_csv)
    available_counts = load_available_track_counts(args.tracks_csv)
    skipped = [
        artist for artist in manifest_artists if normalize_artist(artist) not in track_artists
    ]

    primary_by_artist = count_playlist_by_artist(primary_entries)
    secondary_by_artist = count_playlist_by_artist(secondary_entries)

    primary_min_missing: List[str] = []
    secondary_min_missing: List[str] = []
    for entry in manifest_entries:
        artist = str(entry.get("artist") or "").strip()
        key = normalize_artist(artist)
        available = available_counts.get(key, 0)
        required = min(required_min_count(entry), available)

        if primary_by_artist.get(key, 0) < required:
            primary_min_missing.append(artist)
        if secondary_by_artist.get(key, 0) < required:
            secondary_min_missing.append(artist)

    print(f"[validate] {args.primary}: {len(primary_entries)} entries")
    print(f"[validate] {args.secondary}: {len(secondary_entries)} entries")
    print(f"[validate] overlap(primary, secondary): {len(overlap)}")
    print(f"[validate] artists without source tracks: {len(skipped)}")
    print(
        "[validate] artists below required minimum: "
        f"primary={len(primary_min_missing)}, secondary={len(secondary_min_missing)}"
    )
    if skipped:
        print("[validate] first 25 missing artists: " + ", ".join(skipped[:25]))
    if primary_min_missing:
        print("[validate] first 25 primary minimum misses: " + ", ".join(primary_min_missing[:25]))
    if secondary_min_missing:
        print(
            "[validate] first 25 secondary minimum misses: "
            + ", ".join(secondary_min_missing[:25])
        )

    if primary_min_missing:
        errors.append(
            f"{args.primary}: artists below required minimum ({len(primary_min_missing)})"
        )
    if secondary_min_missing:
        errors.append(
            f"{args.secondary}: artists below required minimum ({len(secondary_min_missing)})"
        )

    if errors:
        print("[validate] FAILED")
        for err in errors:
            print(f"- {err}")
        sys.exit(1)

    print("[validate] OK")


if __name__ == "__main__":
    main()
