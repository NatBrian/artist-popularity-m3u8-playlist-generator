# M3U8 to YouTube Music

Utilities in this folder import an M3U8 playlist into YouTube Music using `ytmusicapi`.

Inspired by: https://github.com/linsomniac/spotify_to_ytmusic

## 1) Install dependency

```bash
python -m pip install -r ytmusic_transfer/requirements.txt
```

## 2) Create auth JSON (one-time)

```bash
python ytmusic_transfer/setup_ytmusic_auth.py
```

Default mode is `oauth`, which can open a browser for Google login.
For `ytmusicapi` versions that require OAuth client credentials, set:

```bash
export YTMUSIC_OAUTH_CLIENT_ID="your_client_id"
export YTMUSIC_OAUTH_CLIENT_SECRET="your_client_secret"
```

PowerShell:

```powershell
$env:YTMUSIC_OAUTH_CLIENT_ID="your_client_id"
$env:YTMUSIC_OAUTH_CLIENT_SECRET="your_client_secret"
```

The script can also prompt for missing OAuth credentials interactively (secret input is hidden).

Default output:

- `ytmusic_transfer/auth/browser.json`

## 3) Import an M3U8 file into YouTube Music

Create a new playlist:

```bash
python ytmusic_transfer/transfer_m3u8_to_ytmusic.py \
  --m3u8 playlists/primary_hits_priority_1500.updated.m3u8 \
  --playlist-name "Primary Hits 1500" \
  --privacy-status PRIVATE
```

Append to an existing playlist ID:

```bash
python ytmusic_transfer/transfer_m3u8_to_ytmusic.py \
  --m3u8 playlists/primary_hits_priority_1500.updated.m3u8 \
  --playlist-id <YTMUSIC_PLAYLIST_ID>
```

Dry run (match only, no add/create):

```bash
python ytmusic_transfer/transfer_m3u8_to_ytmusic.py \
  --m3u8 playlists/primary_hits_priority_1500.updated.m3u8 \
  --dry-run
```

Faster matching profile (recommended for very large playlists):

```bash
python ytmusic_transfer/transfer_m3u8_to_ytmusic.py \
  --m3u8 playlists/primary_hits_priority_1500.updated.m3u8 \
  --playlist-name "Primary Hits 1500" \
  --privacy-status PRIVATE \
  --search-filters songs \
  --max-queries-per-track 1 \
  --search-limit 3 \
  --early-exit-score 0.9 \
  --workers 0
```

`--workers 0` (default) auto-picks a resource-safe thread count from CPU and available memory.
Use `--workers N` to cap workers manually (for example, `--workers 4`).

Auto-setup auth inside transfer command (if auth JSON is missing):

```bash
python ytmusic_transfer/transfer_m3u8_to_ytmusic.py \
  --m3u8 playlists/primary_hits_priority_1500.updated.m3u8 \
  --playlist-name "Primary Hits 1500" \
  --setup-auth-if-missing
```

Force browser OAuth setup when auth is missing:

```bash
python ytmusic_transfer/transfer_m3u8_to_ytmusic.py \
  --m3u8 playlists/primary_hits_priority_1500.updated.m3u8 \
  --playlist-name "Primary Hits 1500" \
  --setup-auth-if-missing \
  --auth-method oauth
```

If credentials are not in env vars, the script will prompt for them (secret input hidden).

If OAuth is unavailable in your installed `ytmusicapi`, you can still use headers mode (explicitly opt-in because it is less secure):

```bash
python ytmusic_transfer/transfer_m3u8_to_ytmusic.py \
  --m3u8 playlists/primary_hits_priority_1500.updated.m3u8 \
  --playlist-name "Primary Hits 1500" \
  --setup-auth-if-missing \
  --auth-method headers \
  --allow-insecure-headers-auth \
  --auth-from-clipboard
```

## 4) Step-by-step Non-OAuth (Cookie-Editor + cURL Bash)

Use this when OAuth is blocked and you want to authenticate via request headers.

Cookie extension used:

- `Cookie-Editor`: https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm

### A) Capture request as cURL (bash)

1. Open `https://music.youtube.com` and log in.
2. Open browser DevTools -> Network.
3. Play any action that triggers API traffic.
4. Select a `POST` request to `.../youtubei/v1/browse` (or `next` / `search`).
5. Right-click -> `Copy` -> `Copy as cURL (bash)`.
6. Paste into `ytmusic_transfer/request.curl`.

### B) Convert `request.curl` -> `request.headers` (PowerShell one-liner)

```powershell
$curl=Get-Content .\ytmusic_transfer\request.curl -Raw; $norm=$curl -replace '\\\r?\n',' '; $headers=[regex]::Matches($norm,'(?is)-H\s+\$?([''"])(.*?)\1') | ForEach-Object { $_.Groups[2].Value.Trim() } | Where-Object { $_ -match '^[^:]+:\s*' }; if(-not $headers -or $headers.Count -eq 0){ throw "No headers parsed. Re-copy as cURL (bash)." }; $headers | Set-Content .\ytmusic_transfer\request.headers -Encoding UTF8; Get-Content .\ytmusic_transfer\request.headers | Select-String -Pattern '^authorization:|^cookie:'
```

### C) If `cookie:` is missing

Some browser cURL copies omit cookies. Build one line manually from Cookie-Editor (`youtube.com` domain cookies):

```text
cookie: SAPISID=...; APISID=...; SID=...; HSID=...; SSID=...; __Secure-1PAPISID=...; __Secure-3PAPISID=...; ...
```

Append it to `ytmusic_transfer/request.headers`.

### D) Create auth JSON from headers

```powershell
python .\ytmusic_transfer\setup_ytmusic_auth.py --mode headers --allow-insecure-headers-auth --headers-file .\ytmusic_transfer\request.headers
```

Expected:

- `Setup provider: ytmusicapi.setup`
- `Saved auth file to: ytmusic_transfer\auth\browser.json`

### E) Transfer your playlist

```powershell
python .\ytmusic_transfer\transfer_m3u8_to_ytmusic.py --m3u8 playlists\primary_hits_priority_1500.updated.m3u8 --playlist-name primary --privacy-status PRIVATE
```

### F) Cleanup sensitive files

```powershell
Remove-Item .\ytmusic_transfer\request.headers -ErrorAction SilentlyContinue
Remove-Item .\ytmusic_transfer\request.curl -ErrorAction SilentlyContinue
```

## Notes

- Matching is fuzzy (`artist + title`) and writes a JSON report to `ytmusic_transfer/reports/`.
- Default behavior deduplicates repeated artist/title entries and skips duplicate video IDs.
- Use `--strict-match` to skip all matches below `--min-score`.
- Auth tokens stay local in `ytmusic_transfer/auth/` and that folder is git-ignored.
- Prefer env vars or prompt for OAuth credentials; do not pass secrets on command line.
- Clipboard is cleared automatically after `--auth-from-clipboard` unless `--keep-clipboard` is set.
