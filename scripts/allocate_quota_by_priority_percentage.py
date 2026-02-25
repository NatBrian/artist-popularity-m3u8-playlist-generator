#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import csv
from typing import Dict, List, Tuple

from build_ranked_m3u8_playlists import (
    PRIMARY_PRIORITY,
    SECONDARY_PRIORITY,
    build_candidate_map,
    capacities_from_candidates,
    group_tracks_by_artist,
    load_artists,
    load_tracks,
    materialize_primary,
    normalize_artist,
    playlist_keys,
)


def parse_int(value: str) -> int:
    try:
        return int(value)
    except Exception:
        return 0


def parse_float(value: str) -> float:
    try:
        return float(value)
    except Exception:
        return 0.0


def parse_percentage_map(text: str) -> Dict[int, float]:
    mapping: Dict[int, float] = {}
    for part in text.split(","):
        chunk = part.strip()
        if not chunk:
            continue
        if ":" not in chunk:
            raise SystemExit(
                f"Invalid percentage mapping '{chunk}'. Expected format '1:0.10,2:0.085,...'."
            )
        left, right = chunk.split(":", 1)
        rank = parse_int(left.strip())
        pct = parse_float(right.strip())
        if rank <= 0:
            raise SystemExit(f"Invalid priority rank '{left}'. Must be >= 1.")
        if pct < 0:
            raise SystemExit(f"Invalid percentage '{right}'. Must be >= 0.")
        mapping[rank] = pct
    if not mapping:
        raise SystemExit("Percentage mapping cannot be empty.")
    return mapping


def get_priority_rank(row: Dict[str, str], default_rank: int) -> int:
    for key in ("priority_rank", "priority", "priority_level"):
        raw = (row.get(key) or "").strip()
        if raw != "":
            rank = parse_int(raw)
            if rank > 0:
                return rank
    return default_rank


def build_rank_index(priorities: List[int]) -> Tuple[List[int], Dict[int, List[int]]]:
    sorted_ranks = sorted(set(priorities))
    by_rank: Dict[int, List[int]] = {rank: [] for rank in sorted_ranks}
    for idx, rank in enumerate(priorities):
        by_rank.setdefault(rank, []).append(idx)
    return sorted_ranks, by_rank


def round_robin_adjust(
    quotas: List[int],
    capacities: List[int],
    priorities: List[int],
    target: int,
) -> int:
    total = sum(quotas)
    sorted_ranks, by_rank = build_rank_index(priorities)

    if total < target:
        while total < target:
            progressed = False
            for rank in sorted_ranks:
                for idx in by_rank.get(rank, []):
                    if total >= target:
                        break
                    if quotas[idx] < capacities[idx]:
                        quotas[idx] += 1
                        total += 1
                        progressed = True
                if total >= target:
                    break
            if not progressed:
                break
    elif total > target:
        for rank in sorted(sorted_ranks, reverse=True):
            if total <= target:
                break
            for idx in reversed(by_rank.get(rank, [])):
                if total <= target:
                    break
                if quotas[idx] > 0:
                    quotas[idx] -= 1
                    total -= 1

    return max(0, target - total)


def distribute_with_round_robin(
    availabilities: List[int],
    priorities: List[int],
    percentages: Dict[int, float],
    target: int,
) -> Tuple[List[int], int, int]:
    quotas: List[int] = []
    for available, priority in zip(availabilities, priorities):
        pct = percentages.get(priority, 0.0)
        base = int(available * pct)
        quotas.append(min(available, max(0, base)))

    base_shortfall = max(0, target - sum(quotas))
    final_shortfall = round_robin_adjust(
        quotas=quotas,
        capacities=availabilities,
        priorities=priorities,
        target=target,
    )
    return quotas, base_shortfall, final_shortfall


def read_distribution_csv(csv_path: str) -> Tuple[List[str], List[Dict[str, str]]]:
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    if not rows:
        raise SystemExit(f"{csv_path}: no rows.")
    return fieldnames, rows


def ensure_output_fields(fieldnames: List[str]) -> List[str]:
    out = list(fieldnames)
    for field in ("priority_rank", "quota_assigned", "selected_tracks", "status", "reason"):
        if field not in out:
            out.append(field)
    return out


def apply_quotas_to_rows(
    rows: List[Dict[str, str]],
    availabilities: List[int],
    priorities: List[int],
    quotas: List[int],
    reason_overrides: Dict[int, str] | None = None,
) -> int:
    for idx, (row, available, priority, quota) in enumerate(
        zip(rows, availabilities, priorities, quotas)
    ):
        row["priority_rank"] = str(priority)
        row["available_tracks"] = str(available)
        row["quota_assigned"] = str(quota)
        row["selected_tracks"] = str(quota)

        if available <= 0:
            row["status"] = "excluded"
            row["reason"] = "artist_not_found_or_no_tracks"
        elif quota <= 0:
            row["status"] = "excluded"
            row["reason"] = "priority_percentage_zero_or_trimmed"
        else:
            row["status"] = "included"
            row["reason"] = ""

        if reason_overrides and idx in reason_overrides and quota <= 0:
            row["reason"] = reason_overrides[idx]

    return sum(quotas)


def write_distribution_csv(
    csv_path: str,
    fieldnames: List[str],
    rows: List[Dict[str, str]],
) -> None:
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def allocate_rows_by_percentage(
    rows: List[Dict[str, str]],
    target: int,
    percentages: Dict[int, float],
    default_priority: int,
) -> Tuple[List[int], List[int], List[int], int, int]:
    availabilities: List[int] = []
    priorities: List[int] = []
    for row in rows:
        available = max(0, parse_int((row.get("available_tracks") or "0").strip()))
        priority = get_priority_rank(row, default_priority)
        availabilities.append(available)
        priorities.append(priority)

    quotas, base_shortfall, final_shortfall = distribute_with_round_robin(
        availabilities=availabilities,
        priorities=priorities,
        percentages=percentages,
        target=target,
    )
    return availabilities, priorities, quotas, base_shortfall, final_shortfall


def enforce_secondary_no_overlap(
    artists_json: str,
    tracks_csv: str,
    primary_rows: List[Dict[str, str]],
    secondary_rows: List[Dict[str, str]],
    proposed_quotas: List[int],
    proposed_priorities: List[int],
    target: int,
) -> Tuple[List[int], List[int], List[int], int, int]:
    artists = load_artists(artists_json)
    tracks = load_tracks(tracks_csv)
    if not tracks:
        raise SystemExit(f"No tracks found in {tracks_csv}.")

    tracks_by_artist = group_tracks_by_artist(tracks)

    primary_quotas = {
        normalize_artist(str(row.get("artist") or "")): max(
            0, parse_int(row.get("selected_tracks") or row.get("quota_assigned") or "0")
        )
        for row in primary_rows
        if (row.get("artist") or "").strip()
    }

    primary_candidates = build_candidate_map(
        artists,
        tracks_by_artist,
        PRIMARY_PRIORITY,
        prefer_popular=True,
        exclude_keys=None,
    )
    primary_playlist = materialize_primary(artists, primary_candidates, primary_quotas)
    primary_keys = playlist_keys(primary_playlist)

    secondary_candidates_no_overlap = build_candidate_map(
        artists,
        tracks_by_artist,
        SECONDARY_PRIORITY,
        prefer_popular=False,
        exclude_keys=primary_keys,
    )
    no_overlap_capacities = capacities_from_candidates(
        artists, secondary_candidates_no_overlap
    )

    availabilities: List[int] = []
    priorities: List[int] = []
    quotas: List[int] = []
    capped_count = 0

    for idx, row in enumerate(secondary_rows):
        artist = (row.get("artist") or "").strip()
        key = normalize_artist(artist)
        new_capacity = int(no_overlap_capacities.get(key, 0))
        priority = proposed_priorities[idx]
        requested = proposed_quotas[idx]
        assigned = min(requested, new_capacity)

        if requested > new_capacity:
            capped_count += 1
        availabilities.append(new_capacity)
        priorities.append(priority)
        quotas.append(assigned)

    final_shortfall = round_robin_adjust(
        quotas=quotas,
        capacities=availabilities,
        priorities=priorities,
        target=target,
    )
    return availabilities, priorities, quotas, final_shortfall, capped_count


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Update quota_assigned/selected_tracks in distribution CSVs using "
            "priority-based percentages and round-robin fallback."
        )
    )
    p.add_argument(
        "--primary-csv",
        default="data/primary_artist_distribution_log.csv",
        help="Primary distribution CSV to read.",
    )
    p.add_argument(
        "--primary-out-csv",
        default="",
        help="Primary output CSV path. Default empty means overwrite --primary-csv.",
    )
    p.add_argument(
        "--secondary-csv",
        default="data/secondary_artist_distribution_log.csv",
        help="Secondary distribution CSV to read.",
    )
    p.add_argument(
        "--secondary-out-csv",
        default="",
        help="Secondary output CSV path. Default empty means overwrite --secondary-csv.",
    )
    p.add_argument(
        "--artists-json",
        default="data/artists_manifest.json",
        help="Artist manifest used for secondary non-overlap feasibility adjustment.",
    )
    p.add_argument(
        "--tracks-csv",
        default="data/ranked_tracks_dataset.csv",
        help="Track dataset used for secondary non-overlap feasibility adjustment.",
    )
    p.add_argument(
        "--disable-secondary-no-overlap-adjustment",
        action="store_true",
        help="Disable secondary quota adjustment against primary-selected tracks.",
    )
    p.add_argument(
        "--target",
        type=int,
        default=1500,
        help="Desired total tracks per playlist distribution file.",
    )
    p.add_argument(
        "--priority-percentages",
        default="1:0.10,2:0.085,3:0.075,4:0.065,5:0.05",
        help=(
            "Comma-separated mapping of priority to available_tracks percentage. "
            "Example: 1:0.10,2:0.085,3:0.075,4:0.065,5:0.05"
        ),
    )
    p.add_argument(
        "--default-priority",
        type=int,
        default=5,
        help="Priority rank used when row has no priority column value.",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    percentages = parse_percentage_map(args.priority_percentages)

    if args.default_priority <= 0:
        raise SystemExit("--default-priority must be >= 1.")

    primary_out_csv = args.primary_out_csv.strip() or args.primary_csv
    secondary_out_csv = args.secondary_out_csv.strip() or args.secondary_csv

    primary_fieldnames, primary_rows = read_distribution_csv(args.primary_csv)
    primary_fieldnames = ensure_output_fields(primary_fieldnames)
    (
        primary_availabilities,
        primary_priorities,
        primary_quotas,
        primary_base_shortfall,
        primary_final_shortfall,
    ) = allocate_rows_by_percentage(
        rows=primary_rows,
        target=args.target,
        percentages=percentages,
        default_priority=args.default_priority,
    )
    primary_assigned = apply_quotas_to_rows(
        primary_rows,
        primary_availabilities,
        primary_priorities,
        primary_quotas,
    )
    write_distribution_csv(primary_out_csv, primary_fieldnames, primary_rows)
    print(
        f"[quota_allocator] input={args.primary_csv}, output={primary_out_csv}, rows={len(primary_rows)}, "
        f"assigned={primary_assigned}, base_shortfall={primary_base_shortfall}, final_shortfall={primary_final_shortfall}"
    )

    secondary_fieldnames, secondary_rows = read_distribution_csv(args.secondary_csv)
    secondary_fieldnames = ensure_output_fields(secondary_fieldnames)
    (
        secondary_availabilities,
        secondary_priorities,
        secondary_quotas,
        secondary_base_shortfall,
        secondary_final_shortfall,
    ) = allocate_rows_by_percentage(
        rows=secondary_rows,
        target=args.target,
        percentages=percentages,
        default_priority=args.default_priority,
    )

    capped_count = 0
    reason_overrides: Dict[int, str] = {}
    if not args.disable_secondary_no_overlap_adjustment:
        (
            secondary_availabilities,
            secondary_priorities,
            secondary_quotas,
            secondary_final_shortfall,
            capped_count,
        ) = enforce_secondary_no_overlap(
            artists_json=args.artists_json,
            tracks_csv=args.tracks_csv,
            primary_rows=primary_rows,
            secondary_rows=secondary_rows,
            proposed_quotas=secondary_quotas,
            proposed_priorities=secondary_priorities,
            target=args.target,
        )
        for idx, row in enumerate(secondary_rows):
            old_available = max(0, parse_int((row.get("available_tracks") or "0").strip()))
            if old_available > 0 and secondary_availabilities[idx] == 0 and secondary_quotas[idx] == 0:
                reason_overrides[idx] = "no_non_overlap_tracks_after_primary"

    secondary_assigned = apply_quotas_to_rows(
        secondary_rows,
        secondary_availabilities,
        secondary_priorities,
        secondary_quotas,
        reason_overrides=reason_overrides,
    )
    write_distribution_csv(secondary_out_csv, secondary_fieldnames, secondary_rows)
    print(
        f"[quota_allocator] input={args.secondary_csv}, output={secondary_out_csv}, rows={len(secondary_rows)}, "
        f"assigned={secondary_assigned}, base_shortfall={secondary_base_shortfall}, final_shortfall={secondary_final_shortfall}, "
        f"capped_for_no_overlap={capped_count}"
    )


if __name__ == "__main__":
    main()
