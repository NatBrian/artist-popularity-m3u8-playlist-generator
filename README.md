# Artist Popularity M3U8 Playlist Generator

Build two extended M3U8 playlists from an ordered artist taxonomy:

- Primary playlist: popularity-first selection
- Secondary playlist: deep-cut/alternative selection
- Target size: exactly 1500 tracks each

The project also supports manual per-artist distribution control via CSV edits.

## What This Repo Does

1. Parse artist taxonomy from `music_artists_taxonomy.txt`.
2. Fetch tracks from iTunes + Deezer (including Deezer top tracks for popularity signal).
3. Build ranked dataset in `data/ranked_tracks_dataset.csv`.
4. Generate:
   - `playlists/primary_hits_priority_1500.m3u8`
   - `playlists/secondary_deepcuts_priority_1500.m3u8`
5. Validate structure, counts, duplicates, overlap, and artist coverage.
6. Output logs for fetch status and artist-level distribution decisions.

## Requirements

- Python 3.10+
- Internet access (for iTunes and Deezer API calls)

No external Python package is required.

## Repository Structure

- `music_artists_taxonomy.txt`: source artist list (order matters)
- `run_m3u8_playlist_pipeline.py`: one-command runner (fetch -> build -> validate)
- `scripts/fetch_ranked_tracks_dataset.py`: creates manifest + ranked dataset
- `scripts/build_ranked_m3u8_playlists.py`: automatic quota distribution and playlist build
- `scripts/validate_ranked_m3u8_playlists.py`: playlist validation
- `scripts/regenerate_playlists_from_manual_distribution.py`: rebuild from manually edited quotas
- `scripts/allocate_quota_by_priority_percentage.py`: edit primary/secondary distribution CSVs from priority percentages
- `data/`: generated datasets and logs
- `playlists/`: generated M3U8 files

## Standard Usage

Run full pipeline:

```bash
python3 run_m3u8_playlist_pipeline.py
```

This command regenerates:

- `data/artists_manifest.json`
- `data/ranked_tracks_dataset.csv`
- `data/artist_fetch_status_log.json`
- `data/artist_fetch_status_log.csv`
- `data/primary_artist_distribution_log.csv`
- `data/secondary_artist_distribution_log.csv`
- `data/playlist_exclusions_log.json`
- `playlists/primary_hits_priority_1500.m3u8`
- `playlists/secondary_deepcuts_priority_1500.m3u8`

## Manual Distribution Workflow

Use this when you want direct control over artist counts.

### 1) Edit artist quota files

- `data/primary_artist_distribution_log.csv`
- `data/secondary_artist_distribution_log.csv`

You can set any artist to `0`.

### 2) Regenerate playlists from your edited quotas

```bash
python3 scripts/regenerate_playlists_from_manual_distribution.py
```

If you edited copied files (for example `*.updated.csv`), pass them as input:

```bash
python3 scripts/regenerate_playlists_from_manual_distribution.py \
  --primary-distribution-csv data/primary_artist_distribution_log.updated.csv \
  --secondary-distribution-csv data/secondary_artist_distribution_log.updated.csv
```

Optional column selection:

- default (`--quota-source auto`): use `selected_tracks`, fallback to `quota_assigned`
- `--quota-source selected_tracks`
- `--quota-source quota_assigned`

Important:

- `--primary-distribution-csv` and `--secondary-distribution-csv` are input quota files.
- `--primary-log-csv` and `--secondary-log-csv` are output log files.

Example:

```bash
python3 scripts/regenerate_playlists_from_manual_distribution.py --quota-source quota_assigned
```

## Priority-Based CSV Quota Editor

Use this when you want to auto-fill `quota_assigned` and `selected_tracks` based on `available_tracks` and priority percentages.

Default percentages:

- priority 1: `10%`
- priority 2: `8.5%`
- priority 3: `7.5%`
- priority 4: `6.5%`
- priority 5: `5%`

Behavior:

- starts from percentage-based quotas per artist
- if total is below target, fills with round-robin `+1` track by priority rank until target/capacity
- if total is above target, trims from lower-priority artists first
- reads priority from `priority_rank` (fallback: `priority`, `priority_level`, then `--default-priority`)
- secondary quotas are auto-capped against non-overlap capacity after applying primary quotas
- prints:
  - `base_shortfall`: gap after percentage allocation only
  - `final_shortfall`: remaining gap after round-robin fallback
  - `capped_for_no_overlap`: number of artists capped in secondary because primary consumed overlaps

Example (overwrite the same CSV files):

```bash
python3 scripts/allocate_quota_by_priority_percentage.py
```

Example (custom percentages):

```bash
spython3 scripts/allocate_quota_by_priority_percentage.py \
  --priority-percentages "1:0.10,2:0.085,3:0.075,4:0.065,5:0.05"
```

Disable secondary non-overlap feasibility adjustment (not recommended):

```bash
python3 scripts/allocate_quota_by_priority_percentage.py \
  --disable-secondary-no-overlap-adjustment
```

Example (write updated copies, useful if source CSV is locked by another program):

```bash
python3 scripts/allocate_quota_by_priority_percentage.py \
  --primary-out-csv data/primary_artist_distribution_log.updated.csv \
  --secondary-out-csv data/secondary_artist_distribution_log.updated.csv
```

## Manual Regeneration Rules

The manual regeneration script enforces:

- Primary total must equal target (default 1500)
- Secondary total must equal target (default 1500)
- Secondary must have zero overlap with primary
- Requested artist quota cannot exceed available tracks for that artist in the filtered candidate set

If any rule fails, script exits with a clear error.

## Validation

Run validator directly:

```bash
python3 scripts/validate_ranked_m3u8_playlists.py
```

Validation checks:

- `#EXTM3U` header exists
- exactly 1500 `#EXTINF` entries per playlist
- no blank lines
- each `#EXTINF` has a URI line
- no duplicates within each playlist
- overlap count between primary and secondary
- minimum coverage by artist based on manifest and available tracks

## Transfer M3U8 to YouTube Music

This repo now includes an optional importer utility:

- `ytmusic_transfer/setup_ytmusic_auth.py`
- `ytmusic_transfer/transfer_m3u8_to_ytmusic.py`

Quick start:

```bash
python3 -m pip install -r ytmusic_transfer/requirements.txt
python3 ytmusic_transfer/setup_ytmusic_auth.py
python3 ytmusic_transfer/transfer_m3u8_to_ytmusic.py \
  --m3u8 playlists/primary_hits_priority_1500.updated.m3u8 \
  --playlist-name "Primary Hits 1500"
```

Single-command option (auto auth bootstrap if missing):

```bash
python ytmusic_transfer/transfer_m3u8_to_ytmusic.py \
  --m3u8 playlists/primary_hits_priority_1500.updated.m3u8 \
  --playlist-name "Primary Hits 1500" \
  --setup-auth-if-missing \
  --auth-method oauth
```

See full usage in `ytmusic_transfer/README.md`, including a non-OAuth step-by-step flow (Cookie-Editor + cURL bash -> headers auth).

## Data/Ranking Notes

- Popularity is primarily from Deezer track rank where available.
- iTunes results are used to expand coverage and fill metadata.
- `artists_manifest.json` includes `artist_rank_score` and `artist_rank` (global artist-level ranking signal).
- Playlist quota ordering uses `artist_rank` when present, and falls back to taxonomy order otherwise.
- Track type labels (`hit`, `single`, `album`, `collab`, `alt`) are used in ranking logic.
- URI uses preview links when available; otherwise placeholder URI is generated.

## Common Failure Cases

- `manual quota exceeds available tracks`: your edited quota for one or more artists is too high.
- `Secondary still overlaps with primary`: lower secondary quotas for artists with limited unique tracks.
- `Primary/Secondary manual total is X, expected 1500`: adjust your CSV totals.
