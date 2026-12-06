# Replik Arama — Video/Subtitle Line Search Tool

A small self-hosted web app that lets you full-text search the subtitle
lines of your own video library and jump straight to the matching moment.
Type a phrase, get a list of every episode/timestamp where it occurs, click
a result to preview the exact clip in the browser, fine-tune the in/out
points to the frame, and download (or share) the result as a video or audio
clip.

Built to search through a personal collection of TV episodes on a home
server; this is the same tool with every show-specific reference, path, IP
address, credential and piece of dialogue removed. Works with any video +
`.srt` subtitle library you own the rights to.

## What it does

- Indexes `.srt` subtitle files (extracted from `.mkv`/`.mp4` via `ffmpeg` if
  not already present) into one flat JSON search index.
- Serves a single static HTML page. Search is client-side substring
  matching, with Turkish case folding handled by hand since JS's
  `toLowerCase()` mishandles `İ`/`I`.
- On click, generates a short low-res preview clip with `ffmpeg` and serves
  it with HTTP Range support so the `<video>` element is seekable.
- Lets you trim the clip with frame-accurate (~0.04s) sliders, see an audio
  waveform, and export a full-quality video or audio clip. The exported
  filename defaults to the matched line.
- Per-user "like" list, synced across devices via a small JSON-backed API.
- TOTP two-factor login (works with Aegis, Google Authenticator, etc.) — no
  username, the 6-digit code alone identifies the user. Simple in-memory
  rate limiting on login and on the ffmpeg endpoints.
- Multi-show support: the data model already handles more than one
  show/library; the UI shows a switcher once more than one is configured.

## Why no framework

The backend is plain Python standard library
(`http.server.ThreadingHTTPServer` + a `SimpleHTTPRequestHandler`
subclass), no Flask/FastAPI. It's a handful of endpoints and didn't need
more. The frontend is one static HTML file with vanilla JS; the subtitle
index gets embedded into the page at build time, so it opens via `file://`
too, without a server.

## Pipeline

```
extract_subs.py   mkv/mp4 -> .srt            (ffmpeg, picks the right subtitle stream)
build_index.py    .srt -> index.json         (flat list of {show, season, episode, video, start, end, text})
build_html.py     index.json -> search.html  (compresses + embeds the index into search_template.html)
```

Run these three in order whenever your subtitle data changes. There is no
CI/automatic trigger by design — the data is static once built.

## Project layout

```
server.py                HTTP server: /search.html, /api/preview, /api/export, /api/thumb,
                          /api/waveform, /api/likes, /login, /health
auth.py                   TOTP login, signed session cookie, rate limiter (stdlib only)
shows_config.py            reads shows.json, resolves the DATA_DIR environment variable
shows.json.example         template for shows.json: {id, name, video_root} per show/library
extract_subs.py             video -> .srt (ffmpeg)
build_index.py               .srt -> index.json
build_html.py                 index.json -> search_template.html -> search.html
search_template.html           hand-edited source (HTML + CSS + JS); DO NOT edit search.html by hand
clip.py                         CLI: cut a clip from the terminal in one command (predates the web UI)
cleanup_cache.py/.bat             clears the generated preview cache
manage_users.py/.bat              manage TOTP users over SSH on a remote deployment
generate_totp_secret.py           add/list/reset/delete local users + their TOTP secret
search.py                         tiny CLI search over index.json, useful for quick lookups
Dockerfile, compose.yaml           container deployment
login.html, manifest.json, icons/  static assets (login page, PWA manifest, icon)
```

## Setup

1. Copy `shows.json.example` to `shows.json` and set `video_root` to the
   folder with your video files (one entry per show/library; subfolders are
   assumed to be named like `S01`, `S02`, ...).
2. Extract subtitles and build the index:
   ```
   python extract_subs.py
   python build_index.py
   python build_html.py
   ```
   This produces `index.json` and `search.html`, neither checked into this
   repo since they contain your media's subtitle text.
3. Copy `.env.example` to `.env` and put a long random string in
   `SESSION_SECRET`.
4. Add at least one user (needed for TOTP login):
   ```
   python generate_totp_secret.py myid "My Name"
   ```
   This prints an `otpauth://` link — scan it with Aegis, Google
   Authenticator, or similar, or type the raw secret in by hand.
5. Run it:
   ```
   python server.py
   ```
   Open `http://127.0.0.1:8743/search.html` and log in with the 6-digit code
   from your authenticator app.

### Docker

`Dockerfile` + `compose.yaml` are included for a containerized deployment
(e.g. a homelab). The IPs, media paths and port bindings in `compose.yaml`
are placeholders, edit them to match your host. `DATA_DIR=/data` is set in
the image so generated data (subtitles, index, cache, clips) lives in a
mounted volume while the code stays in the image. An Intel iGPU with
`/dev/dri` passthrough gets hardware-accelerated (VAAPI) encoding;
otherwise it falls back to software `libx264`.

## A few implementation notes

- Preview/export clips are written to a `.tmp-<uuid>` file first and only
  renamed into the real cache path on success, so a half-written file is
  never served and a crashed ffmpeg process can't leave a bad cache entry.
- A `threading.Semaphore` caps how many `ffmpeg` processes run at once —
  separate from the HTTP rate limiter, which bounds request frequency, not
  concurrency. Added after a burst of "download" clicks OOM-killed the
  container.
- HTTP Range support is implemented by hand so the `<video>` element can
  seek within an in-progress preview.
- JavaScript's `toLowerCase()` turns `İ` into `i̇` (with a combining dot)
  and mishandles `I`/`ı`, so the dotted/dotless I case folding is done by
  hand on both the Python and JS side before any substring comparison.

## What's intentionally not included here

This is the generic tool, not a specific deployment of it. The following
are excluded on purpose because they'd either leak the private media this
was originally built for, or contain secrets:

- `index.json`, `search.html` (generated — contain your subtitle text)
- `subs/`, `cache/`, `clips/`, `thumbs/` (generated/derived media)
- `shows.json`, `users.json`, `likes.json`, `.env` (your own config/secrets —
  use the `.example` files as templates)
- `__pycache__/`

You need your own video files with Turkish (or otherwise) subtitles, and
you're responsible for only indexing content you have the rights to use
this way.
