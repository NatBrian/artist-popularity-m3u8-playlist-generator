#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import subprocess
import sys


def run_step(cmd: list) -> None:
    print("[run] " + " ".join(cmd))
    subprocess.run(cmd, check=True)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build and validate primary/secondary M3U8 playlists.")
    p.add_argument("--artists-input", default="music_artists_taxonomy.txt")
    p.add_argument("--artists-json", default="data/artists_manifest.json")
    p.add_argument("--tracks-csv", default="data/ranked_tracks_dataset.csv")
    p.add_argument("--fetch-log-json", default="data/artist_fetch_status_log.json")
    p.add_argument("--fetch-log-csv", default="data/artist_fetch_status_log.csv")
    p.add_argument("--primary-out", default="playlists/primary_hits_priority_1500.m3u8")
    p.add_argument("--secondary-out", default="playlists/secondary_deepcuts_priority_1500.m3u8")
    p.add_argument("--primary-log-csv", default="data/primary_artist_distribution_log.csv")
    p.add_argument("--secondary-log-csv", default="data/secondary_artist_distribution_log.csv")
    p.add_argument("--playlist-exclusion-json", default="data/playlist_exclusions_log.json")
    p.add_argument("--country", default="US")
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--deezer-limit", type=int, default=100)
    p.add_argument("--pause-seconds", type=float, default=0.05)
    p.add_argument("--target", type=int, default=1500)
    return p.parse_args()


def main() -> None:
    args = parse_args()
    py = sys.executable

    run_step(
        [
            py,
            "scripts/fetch_ranked_tracks_dataset.py",
            "--artists-input",
            args.artists_input,
            "--artists-output",
            args.artists_json,
            "--tracks-output",
            args.tracks_csv,
            "--fetch-log-json",
            args.fetch_log_json,
            "--fetch-log-csv",
            args.fetch_log_csv,
            "--country",
            args.country,
            "--limit",
            str(args.limit),
            "--deezer-limit",
            str(args.deezer_limit),
            "--pause-seconds",
            str(args.pause_seconds),
        ]
    )

    run_step(
        [
            py,
            "scripts/build_ranked_m3u8_playlists.py",
            "--artists-json",
            args.artists_json,
            "--tracks-csv",
            args.tracks_csv,
            "--primary-out",
            args.primary_out,
            "--secondary-out",
            args.secondary_out,
            "--primary-log-csv",
            args.primary_log_csv,
            "--secondary-log-csv",
            args.secondary_log_csv,
            "--playlist-exclusion-json",
            args.playlist_exclusion_json,
            "--target",
            str(args.target),
        ]
    )

    run_step(
        [
            py,
            "scripts/validate_ranked_m3u8_playlists.py",
            "--primary",
            args.primary_out,
            "--secondary",
            args.secondary_out,
            "--artists-json",
            args.artists_json,
            "--tracks-csv",
            args.tracks_csv,
            "--target",
            str(args.target),
        ]
    )


if __name__ == "__main__":
    main()
