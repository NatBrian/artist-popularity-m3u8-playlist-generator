#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import csv
import sys
from typing import Dict, List, Tuple

from build_ranked_m3u8_playlists import (
    PRIMARY_PRIORITY,
    SECONDARY_PRIORITY,
    build_candidate_map,
    build_min_counts,
    capacities_from_candidates,
    count_artists_represented,
    count_tracks_by_artist,
    group_tracks_by_artist,
    load_artists,
    load_tracks,
    normalize_artist,
    playlist_keys,
    track_key,
    write_artist_log_csv,
    write_exclusion_log_json,
    write_m3u8,
)


def parse_int(value: str) -> int:
    try:
        return int(value)
    except Exception:
        return 0


def read_manual_quotas(
    path: str,
    artists: List[Dict[str, object]],
    quota_source: str,
) -> Dict[str, int]:
    by_artist: Dict[str, int] = {}
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            artist = (row.get("artist") or "").strip()
            if not artist:
                continue
            key = normalize_artist(artist)
            selected_raw = (row.get("selected_tracks") or "").strip()
            quota_raw = (row.get("quota_assigned") or "").strip()

            value = 0
            if quota_source == "selected_tracks":
                value = parse_int(selected_raw)
            elif quota_source == "quota_assigned":
                value = parse_int(quota_raw)
            else:
                if selected_raw != "":
                    value = parse_int(selected_raw)
                else:
                    value = parse_int(quota_raw)

            by_artist[key] = max(0, value)

    quotas: Dict[str, int] = {}
    for entry in artists:
        key = normalize_artist(str(entry["artist"]))
        quotas[key] = max(0, int(by_artist.get(key, 0)))
    return quotas


def build_playlist_from_quotas(
    artists: List[Dict[str, object]],
    candidates_by_artist: Dict[str, List[Dict[str, object]]],
    quotas: Dict[str, int],
    label: str,
) -> List[Dict[str, object]]:
    deficits: List[Tuple[str, int, int]] = []
    playlist: List[Dict[str, object]] = []

    for entry in artists:
        artist = str(entry["artist"])
        key = normalize_artist(artist)
        need = int(quotas.get(key, 0))
        available_tracks = candidates_by_artist.get(key, [])
        available = len(available_tracks)
        if need > available:
            deficits.append((artist, need, available))
            continue
        if need > 0:
            playlist.extend(available_tracks[:need])

    if deficits:
        preview = ", ".join([f"{a}({n}>{m})" for a, n, m in deficits[:20]])
        raise SystemExit(
            f"{label}: manual quota exceeds available tracks for {len(deficits)} artists. "
            f"Examples: {preview}"
        )
    return playlist


def build_manual_log_rows(
    artists: List[Dict[str, object]],
    quotas: Dict[str, int],
    capacities: Dict[str, int],
    selected_counts: Dict[str, int],
    min_counts: Dict[str, int],
) -> List[Dict[str, object]]:
    rows: List[Dict[str, object]] = []
    for entry in artists:
        artist = str(entry["artist"])
        key = normalize_artist(artist)
        available = int(capacities.get(key, 0))
        quota = int(quotas.get(key, 0))
        selected = int(selected_counts.get(key, 0))

        status = "included" if selected > 0 else "excluded"
        reason = ""
        if available == 0:
            reason = "artist_not_found_or_no_tracks"
        elif quota == 0:
            reason = "manual_quota_zero"
        elif quota > available:
            reason = "insufficient_tracks_for_manual_quota"

        rows.append(
            {
                "order": entry.get("order"),
                "artist": artist,
                "category": entry.get("category"),
                "requested_count": entry.get("requested_count"),
                "required_min": int(min_counts.get(key, 1)),
                "available_tracks": available,
                "quota_assigned": quota,
                "selected_tracks": selected,
                "status": status,
                "reason": reason,
            }
        )
    return rows


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Regenerate primary/secondary playlists from manually edited "
            "artist distribution CSV files."
        )
    )
    p.add_argument("--artists-json", default="data/artists_manifest.json")
    p.add_argument("--tracks-csv", default="data/ranked_tracks_dataset.csv")
    p.add_argument(
        "--primary-distribution-csv",
        default="data/primary_artist_distribution_log.csv",
    )
    p.add_argument(
        "--primary-csv",
        dest="primary_distribution_csv",
        help=argparse.SUPPRESS,
    )
    p.add_argument(
        "--secondary-distribution-csv",
        default="data/secondary_artist_distribution_log.csv",
    )
    p.add_argument(
        "--secondary-csv",
        dest="secondary_distribution_csv",
        help=argparse.SUPPRESS,
    )
    p.add_argument("--primary-out", default="playlists/primary_hits_priority_1500.m3u8")
    p.add_argument("--secondary-out", default="playlists/secondary_deepcuts_priority_1500.m3u8")
    p.add_argument("--primary-log-csv", default="data/primary_artist_distribution_log.csv")
    p.add_argument("--secondary-log-csv", default="data/secondary_artist_distribution_log.csv")
    p.add_argument("--playlist-exclusion-json", default="data/playlist_exclusions_log.json")
    p.add_argument(
        "--quota-source",
        choices=["auto", "selected_tracks", "quota_assigned"],
        default="auto",
        help="Which CSV column to use as manual quota per artist.",
    )
    p.add_argument(
        "--target",
        type=int,
        default=1500,
        help="Required total tracks per playlist. Set 0 to disable total check.",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()

    default_primary_distribution = "data/primary_artist_distribution_log.csv"
    default_secondary_distribution = "data/secondary_artist_distribution_log.csv"
    if (
        args.primary_distribution_csv == default_primary_distribution
        and args.secondary_distribution_csv == default_secondary_distribution
        and (
            args.primary_log_csv != default_primary_distribution
            or args.secondary_log_csv != default_secondary_distribution
        )
    ):
        print(
            "[manual_regen] note: --primary-log-csv/--secondary-log-csv are output files. "
            "Use --primary-distribution-csv/--secondary-distribution-csv for edited input quotas.",
            file=sys.stderr,
        )

    artists = load_artists(args.artists_json)
    tracks = load_tracks(args.tracks_csv)
    if not tracks:
        raise SystemExit(f"No tracks found in {args.tracks_csv}.")

    tracks_by_artist = group_tracks_by_artist(tracks)
    min_counts = build_min_counts(artists)

    primary_quotas = read_manual_quotas(
        args.primary_distribution_csv, artists, args.quota_source
    )
    secondary_quotas = read_manual_quotas(
        args.secondary_distribution_csv, artists, args.quota_source
    )

    primary_total = sum(primary_quotas.values())
    secondary_total = sum(secondary_quotas.values())
    if args.target > 0 and primary_total != args.target:
        raise SystemExit(
            f"Primary manual total is {primary_total}, expected {args.target}. "
            f"Update {args.primary_distribution_csv}."
        )
    if args.target > 0 and secondary_total != args.target:
        raise SystemExit(
            f"Secondary manual total is {secondary_total}, expected {args.target}. "
            f"Update {args.secondary_distribution_csv}."
        )

    primary_candidates = build_candidate_map(
        artists,
        tracks_by_artist,
        PRIMARY_PRIORITY,
        prefer_popular=True,
        exclude_keys=None,
    )
    primary_capacities = capacities_from_candidates(artists, primary_candidates)
    primary_playlist = build_playlist_from_quotas(
        artists, primary_candidates, primary_quotas, label="primary"
    )
    primary_keys = playlist_keys(primary_playlist)

    secondary_candidates = build_candidate_map(
        artists,
        tracks_by_artist,
        SECONDARY_PRIORITY,
        prefer_popular=False,
        exclude_keys=primary_keys,
    )
    secondary_capacities = capacities_from_candidates(artists, secondary_candidates)
    secondary_playlist = build_playlist_from_quotas(
        artists, secondary_candidates, secondary_quotas, label="secondary"
    )

    overlaps = {
        track_key(str(t["artist"]), str(t["title"])) for t in secondary_playlist
    }.intersection(primary_keys)
    if overlaps:
        raise SystemExit(
            f"Secondary still overlaps with primary on {len(overlaps)} tracks. "
            "Lower secondary quotas for affected artists."
        )

    write_m3u8(args.primary_out, primary_playlist)
    write_m3u8(args.secondary_out, secondary_playlist)

    primary_counts = count_tracks_by_artist(primary_playlist)
    secondary_counts = count_tracks_by_artist(secondary_playlist)
    primary_rows = build_manual_log_rows(
        artists, primary_quotas, primary_capacities, primary_counts, min_counts
    )
    secondary_rows = build_manual_log_rows(
        artists, secondary_quotas, secondary_capacities, secondary_counts, min_counts
    )
    write_artist_log_csv(args.primary_log_csv, primary_rows)
    write_artist_log_csv(args.secondary_log_csv, secondary_rows)
    write_exclusion_log_json(args.playlist_exclusion_json, primary_rows, secondary_rows)

    represented_primary = count_artists_represented(artists, primary_playlist)
    represented_secondary = count_artists_represented(artists, secondary_playlist)
    print(f"[manual_regen] wrote {args.primary_out} ({len(primary_playlist)} tracks)")
    print(f"[manual_regen] wrote {args.secondary_out} ({len(secondary_playlist)} tracks)")
    print(
        f"[manual_regen] represented artists: "
        f"primary={represented_primary}/{len(artists)}, "
        f"secondary={represented_secondary}/{len(artists)}"
    )
    print(f"[manual_regen] wrote {args.primary_log_csv}")
    print(f"[manual_regen] wrote {args.secondary_log_csv}")
    print(f"[manual_regen] wrote {args.playlist_exclusion_json}")


if __name__ == "__main__":
    main()
