#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import ctypes
import json
import os
import re
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple


@dataclass(frozen=True)
class M3U8Track:
    index: int
    artist: str
    title: str
    duration_seconds: Optional[int]


@dataclass
class MatchCandidate:
    video_id: str
    score: float
    query: str
    source_filter: str
    title: str
    artist: str
    duration_seconds: Optional[int]


EXTINF_RE = re.compile(r"^#EXTINF:(-?\d+)\s*,\s*(.+)$")
BRACKETED_RE = re.compile(r"\([^)]*\)|\[[^]]*\]|\{[^}]*\}")
ARTIST_TITLE_SEPARATORS = (" - ", " – ", " — ", " | ")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Transfer an M3U8 playlist into a YouTube Music playlist using ytmusicapi."
    )
    parser.add_argument("--m3u8", required=True, help="Path to input M3U8 file.")
    parser.add_argument(
        "--auth-json",
        default="ytmusic_transfer/auth/browser.json",
        help="Path to ytmusicapi browser auth JSON.",
    )
    parser.add_argument(
        "--setup-auth-if-missing",
        action="store_true",
        help="If auth JSON is missing, run auth setup before transfer.",
    )
    parser.add_argument(
        "--auth-method",
        choices=("auto", "oauth", "headers"),
        default="oauth",
        help="Auth bootstrap method when --setup-auth-if-missing is used. oauth is recommended.",
    )
    parser.add_argument(
        "--no-auth-open-browser",
        action="store_true",
        help="Do not auto-open browser during OAuth auth setup.",
    )
    parser.add_argument(
        "--auth-headers-file",
        default="",
        help="Raw headers file used for non-interactive auth setup when auth is missing.",
    )
    parser.add_argument(
        "--auth-from-clipboard",
        action="store_true",
        help="Read raw headers from Windows clipboard for auth setup when auth is missing.",
    )
    parser.add_argument(
        "--keep-clipboard",
        action="store_true",
        help="Do not clear clipboard after reading headers (less secure).",
    )
    parser.add_argument(
        "--allow-insecure-headers-auth",
        action="store_true",
        help="Required to use headers auth mode. This mode handles sensitive cookies/tokens.",
    )
    parser.add_argument(
        "--oauth-client-id",
        default="",
        help="OAuth client ID for ytmusicapi OAuth flow (or set YTMUSIC_OAUTH_CLIENT_ID).",
    )
    parser.add_argument(
        "--no-prompt-oauth-credentials",
        action="store_true",
        help="Disable interactive prompt for missing OAuth client credentials.",
    )
    parser.add_argument(
        "--playlist-id",
        default="",
        help="Existing YouTube Music playlist ID. If omitted, a new playlist is created.",
    )
    parser.add_argument(
        "--playlist-name",
        default="",
        help="Playlist name when creating a new playlist. Defaults to M3U8 filename stem.",
    )
    parser.add_argument(
        "--playlist-description",
        default="",
        help="Description for a newly created playlist.",
    )
    parser.add_argument(
        "--privacy-status",
        choices=("PRIVATE", "PUBLIC", "UNLISTED"),
        default="PRIVATE",
        help="Privacy for newly created playlist.",
    )
    parser.add_argument(
        "--search-limit",
        type=int,
        default=8,
        help="Max search results per query/filter attempt.",
    )
    parser.add_argument(
        "--search-filters",
        default="songs,videos",
        help="Comma-separated ytmusic search filters in priority order (for example: songs,videos or songs).",
    )
    parser.add_argument(
        "--max-queries-per-track",
        type=int,
        default=4,
        help="Max query variants to try per track (1-4). Lower is faster.",
    )
    parser.add_argument(
        "--early-exit-score",
        type=float,
        default=0.94,
        help="Stop searching a track early when score reaches this value (0 disables). Lower is faster.",
    )
    parser.add_argument(
        "--min-score",
        type=float,
        default=0.62,
        help="Minimum similarity score to accept a match without fallback.",
    )
    parser.add_argument(
        "--strict-match",
        action="store_true",
        help="If enabled, skip tracks that do not reach --min-score.",
    )
    parser.add_argument(
        "--max-tracks",
        type=int,
        default=0,
        help="Optional cap for number of M3U8 entries to process (0 means all).",
    )
    parser.add_argument(
        "--allow-duplicate-tracks",
        action="store_true",
        help="Keep duplicate artist/title entries from the M3U8.",
    )
    parser.add_argument(
        "--allow-duplicate-video-ids",
        action="store_true",
        help="Allow adding the same matched YouTube video ID multiple times.",
    )
    parser.add_argument(
        "--allow-existing-playlist-duplicates",
        action="store_true",
        help="When --playlist-id is used, do not skip video IDs already present in the playlist.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50,
        help="Tracks added to YouTube Music per API request.",
    )
    parser.add_argument(
        "--progress-every",
        type=int,
        default=50,
        help="Print progress every N tracks.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=0,
        help="Match worker threads. 0 = auto resource-safe value.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run matching and reporting only. Do not create/update playlist.",
    )
    parser.add_argument(
        "--report-json",
        default="",
        help="Output path for match/add report JSON.",
    )
    return parser.parse_args()


def normalize_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).casefold()
    text = BRACKETED_RE.sub(" ", text)
    text = text.replace("&", " and ")
    chars: List[str] = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat and cat[0] in ("L", "N"):
            chars.append(ch)
        else:
            chars.append(" ")
    return " ".join("".join(chars).split())


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def token_overlap(a: str, b: str) -> float:
    a_tokens = set(a.split())
    b_tokens = set(b.split())
    if not a_tokens or not b_tokens:
        return 0.0
    inter = len(a_tokens & b_tokens)
    denom = max(len(a_tokens), len(b_tokens))
    return inter / float(denom)


def parse_duration_seconds(value: Any) -> Optional[int]:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    if not all(part.isdigit() for part in parts):
        return None
    if len(parts) == 2:
        minutes, seconds = int(parts[0]), int(parts[1])
        return minutes * 60 + seconds
    if len(parts) == 3:
        hours, minutes, seconds = int(parts[0]), int(parts[1]), int(parts[2])
        return (hours * 3600) + (minutes * 60) + seconds
    return None


def split_artist_title(label: str) -> Tuple[str, str]:
    for sep in ARTIST_TITLE_SEPARATORS:
        if sep in label:
            left, right = label.split(sep, 1)
            artist = left.strip()
            title = right.strip()
            if artist and title:
                return artist, title
    return "Unknown Artist", label.strip()


def parse_m3u8_tracks(path: Path) -> List[M3U8Track]:
    tracks: List[M3U8Track] = []
    with path.open("r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            text = line.strip()
            if not text.startswith("#EXTINF:"):
                continue
            match = EXTINF_RE.match(text)
            if not match:
                continue
            duration = parse_duration_seconds(match.group(1))
            label = match.group(2).strip()
            if not label:
                continue
            artist, title = split_artist_title(label)
            tracks.append(
                M3U8Track(
                    index=len(tracks) + 1,
                    artist=artist,
                    title=title,
                    duration_seconds=duration,
                )
            )
    return tracks


def dedupe_tracks(tracks: Sequence[M3U8Track]) -> Tuple[List[M3U8Track], int]:
    seen: Set[Tuple[str, str]] = set()
    output: List[M3U8Track] = []
    skipped = 0
    for track in tracks:
        key = (normalize_text(track.artist), normalize_text(track.title))
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        output.append(track)
    return output, skipped


def candidate_artist_name(result: Dict[str, Any]) -> str:
    artists_obj = result.get("artists")
    names: List[str] = []
    if isinstance(artists_obj, list):
        for item in artists_obj:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
            else:
                name = str(item).strip()
            if name:
                names.append(name)
    if names:
        return ", ".join(names)

    artist_obj = result.get("artist")
    if isinstance(artist_obj, dict):
        name = str(artist_obj.get("name") or "").strip()
        if name:
            return name
    elif isinstance(artist_obj, str) and artist_obj.strip():
        return artist_obj.strip()
    return ""


def build_queries(track: M3U8Track, max_queries: int = 4) -> List[str]:
    raw = [
        f"{track.artist} {track.title}",
        f"{track.title} {track.artist}",
        f'"{track.title}" {track.artist}',
        track.title,
    ]
    out: List[str] = []
    seen: Set[str] = set()
    for query in raw:
        compact = " ".join(query.split()).strip()
        if not compact or compact in seen:
            continue
        seen.add(compact)
        out.append(compact)
        if len(out) >= max(1, min(max_queries, 4)):
            break
    return out


def compute_match_score(track: M3U8Track, result: Dict[str, Any]) -> float:
    wanted_title = normalize_text(track.title)
    wanted_artist = normalize_text(track.artist)

    got_title = normalize_text(str(result.get("title") or ""))
    got_artist = normalize_text(candidate_artist_name(result))

    title_score = similarity(wanted_title, got_title)
    artist_score = similarity(wanted_artist, got_artist)
    overlap_score = token_overlap(wanted_title, got_title)

    score = (0.70 * title_score) + (0.25 * artist_score) + (0.05 * overlap_score)

    result_type = str(result.get("resultType") or "").casefold()
    if result_type == "song":
        score += 0.03
    elif result_type == "video":
        score -= 0.02

    got_duration = parse_duration_seconds(
        result.get("duration_seconds") or result.get("duration")
    )
    if track.duration_seconds and got_duration:
        delta = abs(track.duration_seconds - got_duration)
        if delta <= 3:
            score += 0.03
        elif delta <= 10:
            score += 0.015
        elif delta >= 60:
            score -= 0.03

    return max(0.0, min(score, 1.0))


def find_best_candidate(
    ytmusic: Any,
    track: M3U8Track,
    search_limit: int,
    min_score: float,
    strict_match: bool,
    search_filters: Sequence[str],
    max_queries_per_track: int,
    early_exit_score: float,
) -> Tuple[Optional[MatchCandidate], str]:
    best: Optional[MatchCandidate] = None
    filters = tuple(search_filters) if search_filters else ("songs", "videos")
    seen_video_ids: Set[str] = set()

    for query in build_queries(track, max_queries=max_queries_per_track):
        for source_filter in filters:
            try:
                results = ytmusic.search(query, filter=source_filter, limit=search_limit)
            except Exception:
                continue
            if not isinstance(results, list):
                continue

            for result in results:
                if not isinstance(result, dict):
                    continue
                video_id = str(result.get("videoId") or "").strip()
                if not video_id or video_id in seen_video_ids:
                    continue
                seen_video_ids.add(video_id)

                candidate = MatchCandidate(
                    video_id=video_id,
                    score=compute_match_score(track, result),
                    query=query,
                    source_filter=source_filter,
                    title=str(result.get("title") or "").strip(),
                    artist=candidate_artist_name(result),
                    duration_seconds=parse_duration_seconds(
                        result.get("duration_seconds") or result.get("duration")
                    ),
                )

                if best is None or candidate.score > best.score:
                    best = candidate
                    if early_exit_score > 0 and best.score >= early_exit_score:
                        return best, "matched"

    if best is None:
        return None, "not_found"
    if best.score >= min_score:
        return best, "matched"
    if strict_match:
        return None, "below_min_score"
    return best, "fallback_low_score"


def chunked(values: Sequence[str], size: int) -> List[List[str]]:
    out: List[List[str]] = []
    i = 0
    while i < len(values):
        out.append(list(values[i : i + size]))
        i += size
    return out


def fetch_existing_playlist_video_ids(ytmusic: Any, playlist_id: str) -> Set[str]:
    existing: Set[str] = set()
    try:
        payload = ytmusic.get_playlist(playlist_id, limit=None)
    except Exception:
        print(f"[warn] failed to read existing playlist {playlist_id}")
        return existing

    tracks = payload.get("tracks") if isinstance(payload, dict) else None
    if not isinstance(tracks, list):
        return existing

    for item in tracks:
        if not isinstance(item, dict):
            continue
        video_id = str(item.get("videoId") or "").strip()
        if video_id:
            existing.add(video_id)
    return existing


def auth_file_is_oauth(auth_json: Path) -> bool:
    try:
        payload = json.loads(auth_json.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(payload, dict):
        return False
    oauth_keys = {"refresh_token", "access_token", "token_type", "expires_at"}
    return any(key in payload for key in oauth_keys)


def build_oauth_credentials_object(ytmusicapi_module: Any, client_id: str, client_secret: str) -> Any:
    oauth_credentials_cls = None
    if hasattr(ytmusicapi_module, "OAuthCredentials"):
        oauth_credentials_cls = getattr(ytmusicapi_module, "OAuthCredentials")
    else:
        try:
            from ytmusicapi.auth.oauth.credentials import OAuthCredentials as _OAuthCredentials
        except Exception:
            _OAuthCredentials = None
        oauth_credentials_cls = _OAuthCredentials

    if oauth_credentials_cls is None:
        raise SystemExit(
            "Could not import OAuthCredentials from ytmusicapi. Try upgrading: "
            "python -m pip install -U ytmusicapi"
        )
    return oauth_credentials_cls(client_id=client_id, client_secret=client_secret)


def build_ytmusic_client(
    auth_json: Path,
    setup_auth_if_missing: bool = False,
    auth_method: str = "auto",
    auth_open_browser: bool = True,
    auth_headers_file: str = "",
    auth_from_clipboard: bool = False,
    keep_clipboard: bool = False,
    allow_insecure_headers_auth: bool = False,
    oauth_client_id: str = "",
    prompt_oauth_credentials: bool = True,
) -> Any:
    try:
        import ytmusicapi
        from ytmusicapi import YTMusic
    except ImportError as exc:
        raise SystemExit(
            "ytmusicapi is not installed. Run: python -m pip install -r ytmusic_transfer/requirements.txt"
        ) from exc

    if not auth_json.exists():
        if not setup_auth_if_missing:
            raise SystemExit(
                f"Auth file does not exist: {auth_json}\n"
                "Generate it with: python ytmusic_transfer/setup_ytmusic_auth.py\n"
                "Or re-run with --setup-auth-if-missing."
            )

        try:
            from setup_ytmusic_auth import (
                apply_private_file_permissions,
                clear_windows_clipboard,
                read_windows_clipboard,
                resolve_oauth_credentials,
                run_setup,
            )
        except ImportError:
            from ytmusic_transfer.setup_ytmusic_auth import (
                apply_private_file_permissions,
                clear_windows_clipboard,
                read_windows_clipboard,
                resolve_oauth_credentials,
                run_setup,
            )

        headers_raw = ""
        if auth_headers_file:
            headers_raw = Path(auth_headers_file).expanduser().read_text(
                encoding="utf-8", errors="replace"
            )
        elif auth_from_clipboard:
            headers_raw = read_windows_clipboard()
            if not keep_clipboard:
                clear_windows_clipboard()

        resolved_client_id = oauth_client_id
        resolved_client_secret = os.getenv("YTMUSIC_OAUTH_CLIENT_SECRET", "")
        if auth_method in ("auto", "oauth"):
            resolved_client_id, resolved_client_secret = resolve_oauth_credentials(
                cli_client_id=oauth_client_id,
                allow_prompt=prompt_oauth_credentials,
            )

        auth_json.parent.mkdir(parents=True, exist_ok=True)
        if headers_raw:
            print("[info] auth file missing, running non-interactive setup")
        else:
            print("[info] auth file missing, starting auth setup (OAuth preferred)")
        used_provider = run_setup(
            ytmusicapi_module=ytmusicapi,
            ytmusic_class=YTMusic,
            output_path=auth_json,
            mode=auth_method,
            headers_raw=headers_raw,
            open_browser=auth_open_browser,
            oauth_client_id=resolved_client_id,
            oauth_client_secret=resolved_client_secret,
            allow_insecure_headers_auth=allow_insecure_headers_auth,
        )
        headers_raw = ""
        apply_private_file_permissions(auth_json)
        print(f"[info] auth setup provider: {used_provider}")

        if not auth_json.exists():
            raise SystemExit(f"Auth setup completed but file was not created: {auth_json}")

    if auth_file_is_oauth(auth_json):
        try:
            from setup_ytmusic_auth import resolve_oauth_credentials
        except ImportError:
            from ytmusic_transfer.setup_ytmusic_auth import resolve_oauth_credentials

        resolved_client_id, resolved_client_secret = resolve_oauth_credentials(
            cli_client_id=oauth_client_id,
            allow_prompt=prompt_oauth_credentials,
        )
        if not (resolved_client_id and resolved_client_secret):
            raise SystemExit(
                "OAuth auth file detected, but OAuth client credentials are missing.\n"
                "Set YTMUSIC_OAUTH_CLIENT_ID / YTMUSIC_OAUTH_CLIENT_SECRET, or pass:\n"
                "--oauth-client-id <id>"
            )
        oauth_credentials = build_oauth_credentials_object(
            ytmusicapi_module=ytmusicapi,
            client_id=resolved_client_id,
            client_secret=resolved_client_secret,
        )
        return YTMusic(str(auth_json), oauth_credentials=oauth_credentials)

    return YTMusic(str(auth_json))


def create_playlist_if_needed(
    ytmusic: Any,
    playlist_id: str,
    playlist_name: str,
    playlist_description: str,
    privacy_status: str,
    dry_run: bool,
) -> str:
    if playlist_id:
        return playlist_id
    if dry_run:
        return ""
    return str(
        ytmusic.create_playlist(
            title=playlist_name,
            description=playlist_description,
            privacy_status=privacy_status,
        )
    )


def failure_code(exc: Exception) -> str:
    return f"failed:{exc.__class__.__name__}"


def add_video_ids_to_playlist(
    ytmusic: Any,
    playlist_id: str,
    video_ids: Sequence[str],
    batch_size: int,
) -> Tuple[int, Dict[str, str]]:
    if not video_ids:
        return 0, {}

    statuses: Dict[str, str] = {}
    added = 0
    for batch in chunked(list(video_ids), max(1, batch_size)):
        try:
            ytmusic.add_playlist_items(playlist_id, batch)
            for video_id in batch:
                statuses[video_id] = "added"
            added += len(batch)
            continue
        except Exception as batch_exc:
            if len(batch) == 1:
                statuses[batch[0]] = failure_code(batch_exc)
                continue

        for video_id in batch:
            try:
                ytmusic.add_playlist_items(playlist_id, [video_id])
                statuses[video_id] = "added"
                added += 1
            except Exception as single_exc:
                statuses[video_id] = failure_code(single_exc)

    return added, statuses


def default_playlist_description(m3u8_path: Path) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    return f"Imported from {m3u8_path.name} on {ts} via m3u8 transfer script."


def build_default_report_path(m3u8_path: Path) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    filename = f"{m3u8_path.stem}.{timestamp}.json"
    return Path("ytmusic_transfer/reports") / filename


def get_available_memory_bytes() -> Optional[int]:
    if os.name == "posix":
        try:
            with Path("/proc/meminfo").open("r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            return int(parts[1]) * 1024
        except Exception:
            pass

    if os.name == "nt":
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
                return int(status.ullAvailPhys)
        except Exception:
            pass

    return None


def format_memory_mb(value_bytes: Optional[int]) -> str:
    if value_bytes is None or value_bytes <= 0:
        return "unknown"
    return f"{value_bytes // (1024 * 1024)} MB"


def resolve_worker_count(requested_workers: int, total_tracks: int) -> Dict[str, int]:
    cpu_count = max(1, os.cpu_count() or 1)
    available_memory_bytes = get_available_memory_bytes()
    reserved_bytes = 512 * 1024 * 1024
    per_worker_bytes = 300 * 1024 * 1024

    if available_memory_bytes is None:
        memory_cap = max(1, min(cpu_count, 8))
    else:
        usable_bytes = max(0, int(available_memory_bytes) - reserved_bytes)
        memory_cap = max(1, usable_bytes // per_worker_bytes)

    hard_cap = max(1, min(32, cpu_count * 2))
    requested = int(requested_workers)
    if requested <= 0:
        target = cpu_count
    else:
        target = requested

    resolved = max(1, min(target, hard_cap, memory_cap, max(1, total_tracks)))

    return {
        "requested": requested,
        "resolved": int(resolved),
        "cpu_count": int(cpu_count),
        "memory_cap": int(memory_cap),
        "hard_cap": int(hard_cap),
        "available_memory_bytes": int(available_memory_bytes) if available_memory_bytes else -1,
    }


def build_match_record(
    track: M3U8Track, candidate: Optional[MatchCandidate], match_status: str
) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "index": track.index,
        "artist": track.artist,
        "title": track.title,
        "duration_seconds": track.duration_seconds,
        "match_status": match_status,
        "score": None,
        "query": "",
        "search_filter": "",
        "video_id": "",
        "matched_title": "",
        "matched_artist": "",
        "matched_duration_seconds": None,
        "add_status": "not_queued",
    }
    if candidate is None:
        return record

    record["score"] = round(candidate.score, 4)
    record["query"] = candidate.query
    record["search_filter"] = candidate.source_filter
    record["video_id"] = candidate.video_id
    record["matched_title"] = candidate.title
    record["matched_artist"] = candidate.artist
    record["matched_duration_seconds"] = candidate.duration_seconds
    return record


def main() -> None:
    args = parse_args()

    m3u8_path = Path(args.m3u8).expanduser()
    if not m3u8_path.exists():
        raise SystemExit(f"M3U8 file not found: {m3u8_path}")

    auth_json = Path(args.auth_json).expanduser()
    report_json = (
        Path(args.report_json).expanduser()
        if args.report_json
        else build_default_report_path(m3u8_path)
    )

    tracks = parse_m3u8_tracks(m3u8_path)
    if not tracks:
        raise SystemExit(f"No #EXTINF entries found in: {m3u8_path}")
    total_input_tracks = len(tracks)

    duplicates_removed = 0
    if not args.allow_duplicate_tracks:
        tracks, duplicates_removed = dedupe_tracks(tracks)

    if args.max_tracks > 0:
        tracks = tracks[: args.max_tracks]
    if not tracks:
        raise SystemExit("No tracks to process after dedupe/max-tracks filters.")

    search_filters = [
        part.strip().lower()
        for part in str(args.search_filters or "").split(",")
        if part.strip()
    ]
    if not search_filters:
        raise SystemExit("--search-filters cannot be empty.")
    allowed_filters = {
        "songs",
        "videos",
        "albums",
        "artists",
        "playlists",
        "community_playlists",
        "featured_playlists",
        "uploads",
    }
    invalid_filters = [value for value in search_filters if value not in allowed_filters]
    if invalid_filters:
        raise SystemExit(
            "Invalid --search-filters value(s): "
            + ", ".join(invalid_filters)
            + ". Allowed: "
            + ", ".join(sorted(allowed_filters))
        )
    max_queries_per_track = max(1, min(4, int(args.max_queries_per_track)))
    early_exit_score = max(0.0, min(1.0, float(args.early_exit_score)))

    ytmusic = build_ytmusic_client(
        auth_json=auth_json,
        setup_auth_if_missing=args.setup_auth_if_missing,
        auth_method=args.auth_method,
        auth_open_browser=not args.no_auth_open_browser,
        auth_headers_file=args.auth_headers_file,
        auth_from_clipboard=args.auth_from_clipboard,
        keep_clipboard=args.keep_clipboard,
        allow_insecure_headers_auth=args.allow_insecure_headers_auth,
        oauth_client_id=args.oauth_client_id or os.getenv("YTMUSIC_OAUTH_CLIENT_ID", ""),
        prompt_oauth_credentials=not args.no_prompt_oauth_credentials,
    )

    playlist_name = args.playlist_name or m3u8_path.stem
    playlist_description = args.playlist_description or default_playlist_description(m3u8_path)
    playlist_id = create_playlist_if_needed(
        ytmusic=ytmusic,
        playlist_id=args.playlist_id.strip(),
        playlist_name=playlist_name,
        playlist_description=playlist_description,
        privacy_status=args.privacy_status,
        dry_run=args.dry_run,
    )
    if args.dry_run:
        print("[info] dry-run mode: no playlist will be created or modified")
    elif args.playlist_id:
        print(f"[info] using existing playlist id: {playlist_id}")
    else:
        print(f"[info] created playlist id: {playlist_id}")

    existing_video_ids: Set[str] = set()
    if (
        not args.dry_run
        and args.playlist_id
        and not args.allow_existing_playlist_duplicates
    ):
        existing_video_ids = fetch_existing_playlist_video_ids(ytmusic, playlist_id)
        if existing_video_ids:
            print(f"[info] existing playlist contains {len(existing_video_ids)} video IDs")

    records: List[Dict[str, Any]] = []
    queued_video_ids: List[str] = []
    seen_new_video_ids: Set[str] = set()

    total = len(tracks)
    worker_info = resolve_worker_count(args.workers, total)
    workers = worker_info["resolved"]
    oauth_client_id_for_workers = args.oauth_client_id or os.getenv(
        "YTMUSIC_OAUTH_CLIENT_ID", ""
    )
    oauth_client_secret_for_workers = os.getenv("YTMUSIC_OAUTH_CLIENT_SECRET", "")
    if workers > 1 and auth_file_is_oauth(auth_json):
        if not (oauth_client_id_for_workers and oauth_client_secret_for_workers):
            print(
                "[warn] OAuth auth file detected, but OAuth credentials were not found in env/CLI. "
                "Parallel workers disabled; using serial matcher."
            )
            workers = 1

    print(f"[info] processing {total} tracks from {m3u8_path}")
    print(
        "[info] search settings: "
        f"filters={search_filters} max_queries_per_track={max_queries_per_track} "
        f"search_limit={max(1, args.search_limit)} early_exit_score={early_exit_score}"
    )
    print(
        "[info] workers: "
        f"requested={'auto' if worker_info['requested'] <= 0 else worker_info['requested']} "
        f"resolved={workers} cpu={worker_info['cpu_count']} "
        f"memory_available={format_memory_mb(worker_info['available_memory_bytes'])} "
        f"memory_cap={worker_info['memory_cap']}"
    )
    if duplicates_removed:
        print(f"[info] removed {duplicates_removed} duplicate artist/title tracks before matching")

    search_limit = max(1, args.search_limit)
    min_score = max(0.0, min(args.min_score, 1.0))
    progress_every = max(1, args.progress_every)

    if workers <= 1:
        for i, track in enumerate(tracks, start=1):
            candidate, match_status = find_best_candidate(
                ytmusic=ytmusic,
                track=track,
                search_limit=search_limit,
                min_score=min_score,
                strict_match=args.strict_match,
                search_filters=search_filters,
                max_queries_per_track=max_queries_per_track,
                early_exit_score=early_exit_score,
            )
            records.append(build_match_record(track, candidate, match_status))

            if i % progress_every == 0 or i == total:
                print(f"[progress] matched {i}/{total}")
    else:
        preflight_error: Optional[BaseException] = None
        try:
            _ = build_ytmusic_client(
                auth_json=auth_json,
                setup_auth_if_missing=False,
                auth_method=args.auth_method,
                auth_open_browser=False,
                auth_headers_file="",
                auth_from_clipboard=False,
                keep_clipboard=False,
                allow_insecure_headers_auth=args.allow_insecure_headers_auth,
                oauth_client_id=oauth_client_id_for_workers,
                prompt_oauth_credentials=False,
            )
        except (Exception, SystemExit) as exc:
            preflight_error = exc

        if preflight_error is not None:
            print(
                "[warn] failed to initialize parallel search client, using serial matcher: "
                f"{preflight_error}"
            )
            workers = 1
            for i, track in enumerate(tracks, start=1):
                candidate, match_status = find_best_candidate(
                    ytmusic=ytmusic,
                    track=track,
                    search_limit=search_limit,
                    min_score=min_score,
                    strict_match=args.strict_match,
                    search_filters=search_filters,
                    max_queries_per_track=max_queries_per_track,
                    early_exit_score=early_exit_score,
                )
                records.append(build_match_record(track, candidate, match_status))
                if i % progress_every == 0 or i == total:
                    print(f"[progress] matched {i}/{total}")
        else:
            records_by_pos: List[Optional[Dict[str, Any]]] = [None] * total
            thread_local = threading.local()

            def get_worker_client() -> Any:
                client = getattr(thread_local, "ytmusic_client", None)
                if client is None:
                    client = build_ytmusic_client(
                        auth_json=auth_json,
                        setup_auth_if_missing=False,
                        auth_method=args.auth_method,
                        auth_open_browser=False,
                        auth_headers_file="",
                        auth_from_clipboard=False,
                        keep_clipboard=False,
                        allow_insecure_headers_auth=args.allow_insecure_headers_auth,
                        oauth_client_id=oauth_client_id_for_workers,
                        prompt_oauth_credentials=False,
                    )
                    thread_local.ytmusic_client = client
                return client

            def run_match(position: int, track: M3U8Track) -> Tuple[int, Dict[str, Any]]:
                client = get_worker_client()
                candidate, match_status = find_best_candidate(
                    ytmusic=client,
                    track=track,
                    search_limit=search_limit,
                    min_score=min_score,
                    strict_match=args.strict_match,
                    search_filters=search_filters,
                    max_queries_per_track=max_queries_per_track,
                    early_exit_score=early_exit_score,
                )
                return position, build_match_record(track, candidate, match_status)

            completed = 0
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = [
                    executor.submit(run_match, pos, track)
                    for pos, track in enumerate(tracks)
                ]
                for future in as_completed(futures):
                    pos, record = future.result()
                    records_by_pos[pos] = record
                    completed += 1
                    if completed % progress_every == 0 or completed == total:
                        print(f"[progress] matched {completed}/{total}")

            records = [record for record in records_by_pos if record is not None]

    for record in records:
        video_id = str(record.get("video_id") or "")
        if not video_id:
            continue
        if not args.allow_existing_playlist_duplicates and video_id in existing_video_ids:
            record["add_status"] = "already_in_playlist"
            continue
        if not args.allow_duplicate_video_ids and video_id in seen_new_video_ids:
            record["add_status"] = "skipped_duplicate_video_id"
            continue
        queued_video_ids.append(video_id)
        seen_new_video_ids.add(video_id)
        record["add_status"] = "queued"

    added_count = 0
    add_statuses: Dict[str, str] = {}
    if not args.dry_run and queued_video_ids:
        added_count, add_statuses = add_video_ids_to_playlist(
            ytmusic=ytmusic,
            playlist_id=playlist_id,
            video_ids=queued_video_ids,
            batch_size=max(1, args.batch_size),
        )

    for record in records:
        video_id = str(record.get("video_id") or "")
        if not video_id:
            continue
        if record["add_status"] in ("already_in_playlist", "skipped_duplicate_video_id"):
            continue
        if args.dry_run:
            if record["add_status"] == "queued":
                record["add_status"] = "dry_run_not_added"
            continue

        result = add_statuses.get(video_id)
        if result is None:
            if record["add_status"] == "queued":
                record["add_status"] = "not_added"
        elif result == "added":
            record["add_status"] = "added"
        else:
            record["add_status"] = result

    summary = {
        "total_input_tracks": total_input_tracks,
        "processed_tracks": len(tracks),
        "duplicates_removed": duplicates_removed,
        "matched": sum(1 for r in records if r["match_status"] == "matched"),
        "fallback_low_score": sum(1 for r in records if r["match_status"] == "fallback_low_score"),
        "below_min_score": sum(1 for r in records if r["match_status"] == "below_min_score"),
        "not_found": sum(1 for r in records if r["match_status"] == "not_found"),
        "queued_for_add": len(queued_video_ids),
        "added": added_count,
        "add_failed": sum(
            1
            for r in records
            if isinstance(r["add_status"], str) and str(r["add_status"]).startswith("failed:")
        ),
        "dry_run": bool(args.dry_run),
    }

    report_payload = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_m3u8": str(m3u8_path.resolve()),
        "playlist_id": playlist_id,
        "playlist_name": playlist_name,
        "privacy_status": args.privacy_status,
        "summary": summary,
        "tracks": records,
    }

    report_json.parent.mkdir(parents=True, exist_ok=True)
    report_json.write_text(json.dumps(report_payload, indent=2, ensure_ascii=False), encoding="utf-8")

    try:
        from setup_ytmusic_auth import apply_private_file_permissions
    except ImportError:
        from ytmusic_transfer.setup_ytmusic_auth import apply_private_file_permissions
    apply_private_file_permissions(report_json)

    print("[done] transfer summary")
    print(json.dumps(summary, indent=2))
    print(f"[done] report written: {report_json}")


if __name__ == "__main__":
    main()
