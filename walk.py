#!/usr/bin/env python3
"""
walk.py — Spotify noisy random walk player
Plays continuously through search results, mutating the seed word each track
by extracting words from the track name/album. Breaks out of the recommendation
algorithm by walking through semantic search space rather than Spotify's graph.

Usage:
  python walk.py <seed> [constraint ...]

Examples:
  python walk.py rain ambient electronic
  python walk.py forest dark calm
  python walk.py machines noise experimental
  python walk.py desert drone minimal

Controls:  Ctrl+C to stop
"""

import os
import sys
import re
import json
import time
import base64
import secrets
import webbrowser
import urllib.parse
import random
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent.parent / "keys.env")

CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
REDIRECT_URI = "http://127.0.0.1:8888/callback"
TOKEN_PATH = Path(__file__).parent / "walk_token.json"
SCOPES = (
    "user-read-private "
    "user-read-playback-state "
    "user-modify-playback-state "
    "user-read-currently-playing"
)
API_BASE = "https://api.spotify.com/v1"
AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"

SKIP_WORDS = {
    "feat", "with", "from", "edit", "remix", "version", "remastered",
    "original", "live", "demo", "instrumental", "extended", "radio",
    "mix", "the", "and", "for", "are", "this", "that", "not", "but",
    "part", "side", "vol", "feat", "ost", "lp", "ep", "ft", "your",
    "into", "have", "will", "been", "were", "they", "then", "when",
    "what", "more", "some", "over", "just", "also", "only", "about",
}

# ------------------------------------------------------------------ auth


class _CallbackHandler(BaseHTTPRequestHandler):
    code = None
    error = None

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        if "code" in params:
            _CallbackHandler.code = params["code"][0]
            body = b"<html><body><h2>Auth successful! You can close this tab.</h2></body></html>"
        elif "error" in params:
            _CallbackHandler.error = params["error"][0]
            body = b"<html><body><h2>Auth failed. Check the terminal.</h2></body></html>"
        else:
            body = b"<html><body><h2>Unexpected callback.</h2></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _authorize():
    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "state": secrets.token_urlsafe(16),
    }
    url = f"{AUTH_URL}?{urllib.parse.urlencode(params)}"
    print("\nOpening Spotify login in your browser...")
    print(f"If it doesn't open: {url}\n")
    webbrowser.open(url)

    _CallbackHandler.code = None
    _CallbackHandler.error = None
    server = HTTPServer(("127.0.0.1", 8888), _CallbackHandler)
    server.timeout = 120
    print("Waiting for authorization...")
    server.handle_request()

    if _CallbackHandler.error:
        print(f"Auth error: {_CallbackHandler.error}")
        sys.exit(1)
    if not _CallbackHandler.code:
        print("No code received — timed out.")
        sys.exit(1)
    return _CallbackHandler.code


def _exchange_code(code):
    creds = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    r = requests.post(TOKEN_URL, headers={
        "Authorization": f"Basic {creds}",
        "Content-Type": "application/x-www-form-urlencoded",
    }, data={
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
    }, timeout=10)
    r.raise_for_status()
    return r.json()


def _refresh(refresh_tok):
    creds = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    r = requests.post(TOKEN_URL, headers={
        "Authorization": f"Basic {creds}",
        "Content-Type": "application/x-www-form-urlencoded",
    }, data={
        "grant_type": "refresh_token",
        "refresh_token": refresh_tok,
    }, timeout=10)
    r.raise_for_status()
    data = r.json()
    if "refresh_token" not in data:
        data["refresh_token"] = refresh_tok
    return data


def _save_token(data):
    data["expires_at"] = time.time() + data.get("expires_in", 3600) - 60
    TOKEN_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def get_access_token():
    token = None
    if TOKEN_PATH.exists():
        try:
            token = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass

    if token:
        if time.time() < token.get("expires_at", 0):
            return token["access_token"]
        if token.get("refresh_token"):
            try:
                refreshed = _refresh(token["refresh_token"])
                _save_token(refreshed)
                return refreshed["access_token"]
            except requests.RequestException:
                pass

    code = _authorize()
    data = _exchange_code(code)
    _save_token(data)
    print("Token saved.")
    return data["access_token"]


# ------------------------------------------------------------------ api helpers

def api_get(path, token, params=None):
    r = requests.get(
        f"{API_BASE}{path}",
        headers={"Authorization": f"Bearer {token}"},
        params=params,
        timeout=10,
    )
    r.raise_for_status()
    return r.json() if r.content else None


def api_put(path, token, body=None, params=None):
    r = requests.put(
        f"{API_BASE}{path}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        params=params,
        json=body,
        timeout=10,
    )
    return r.status_code


# ------------------------------------------------------------------ device

def pick_device(token):
    data = api_get("/me/player/devices", token)
    devices = data.get("devices", []) if data else []

    if not devices:
        print("\nNo active Spotify devices found.")
        print("Open Spotify on your phone, desktop, or web player, then re-run.")
        return None

    active = [d for d in devices if d["is_active"]]
    if len(devices) == 1 or len(active) == 1:
        d = (active or devices)[0]
        print(f"Device: {d['name']} ({d['type']})")
        return d["id"]

    print("\nAvailable devices:")
    for i, d in enumerate(devices, 1):
        marker = " ← active" if d["is_active"] else ""
        print(f"  {i}. {d['name']} ({d['type']}){marker}")
    while True:
        try:
            raw = input("Pick a device [1]: ").strip() or "1"
            idx = int(raw) - 1
            if 0 <= idx < len(devices):
                return devices[idx]["id"]
        except (ValueError, KeyboardInterrupt):
            return None


# ------------------------------------------------------------------ search

def search_track(token, query):
    """Return (track, total, unselected). Picks from a random offset across the full result span."""
    try:
        # First call: get total so we can pick a truly random offset
        probe = api_get("/search", token, params={
            "q": query,
            "type": "track",
            "limit": 1,
            "offset": 0,
            "market": "US",
        })
    except requests.RequestException as e:
        print(f"  Search failed: {e}")
        return None, 0, []

    total = probe["tracks"]["total"]
    if not total:
        return None, 0, []

    offset = random.randint(0, min(total - 1, 950))

    try:
        data = api_get("/search", token, params={
            "q": query,
            "type": "track",
            "limit": 10,
            "offset": offset,
            "market": "US",
        })
    except requests.RequestException as e:
        print(f"  Search failed: {e}")
        return None, total, []

    tracks = data["tracks"]["items"]
    if not tracks:
        return None, total, []

    chosen = random.choice(tracks)
    unselected = [t for t in tracks if t["id"] != chosen["id"]]
    return chosen, total, unselected


# ------------------------------------------------------------------ seed mutation

def mutate_seed(track, constraints, current_seed, unselected):
    """Extract a word from the current track to use as the next seed.
    Falls back to mining unselected result titles before giving up."""
    constraint_set = {c.lower() for c in constraints}

    def extract(sources):
        words = []
        for text in sources:
            for w in re.findall(r"\b[a-z]{4,}\b", text.lower()):
                if w not in SKIP_WORDS and w not in constraint_set and w != current_seed:
                    words.append(w)
        return words

    candidates = extract(
        [track["name"], track["album"]["name"]] + [a["name"] for a in track["artists"]]
    )
    if candidates:
        return random.choice(candidates)

    # Mine titles of the tracks we didn't pick this round
    pool_sources = [t["name"] for t in unselected] + [t["album"]["name"] for t in unselected]
    candidates = extract(pool_sources)
    if candidates:
        return random.choice(candidates)

    return current_seed


# ------------------------------------------------------------------ playback

def play_track(token, track_uri, device_id):
    status = api_put(
        "/me/player/play",
        token,
        body={"uris": [track_uri]},
        params={"device_id": device_id} if device_id else None,
    )
    if status == 404:
        print("  Device went offline. Open Spotify and press Enter to retry, or Ctrl+C to quit.")
        try:
            input()
        except KeyboardInterrupt:
            return False
        return False
    return True


def wait_for_track_end(token, track_id, duration_ms):
    """Wait until the track ends or is skipped. Returns 'skipped' or 'ended'."""
    last_progress_ms = 0
    while True:
        try:
            data = api_get("/me/player/currently-playing", token)
            if not data or not data.get("is_playing"):
                return "ended"

            current_id = (data.get("item") or {}).get("id")
            if current_id and current_id != track_id:
                return "skipped"

            progress_ms = data.get("progress_ms", 0)
            if duration_ms - progress_ms <= 2000:
                return "ended"

            # Skip with no queue restarts the track instead of advancing.
            # Detect the progress reset and treat it as a skip.
            if last_progress_ms > 5000 and progress_ms < last_progress_ms - 4000:
                return "skipped"
            last_progress_ms = progress_ms

            time.sleep(3)
        except requests.RequestException:
            time.sleep(5)


# ------------------------------------------------------------------ main loop

def run_walk(seed, constraints):
    token = get_access_token()
    device_id = pick_device(token)
    if not device_id:
        return

    current_seed = seed
    track_count = 0

    rails = " ".join(constraints)
    print(f"\nWalking: seed='{seed}'  rails='{rails or '(none)'}'")
    print("─" * 52)

    try:
        while True:
            query = f"{current_seed} {rails}".strip()
            track, _, unselected = search_track(token, query)

            if not track:
                # Dead end — fall back to rails only
                fallback_query = rails or seed
                track, _, unselected = search_track(token, fallback_query)
                if not track:
                    print("No tracks found. Try different constraints.")
                    break

            track_count += 1
            artist = ", ".join(a["name"] for a in track["artists"])
            name = track["name"]
            album = track["album"]["name"]
            duration_ms = track["duration_ms"]
            mins, secs = divmod(duration_ms // 1000, 60)

            next_seed = mutate_seed(track, constraints, current_seed, unselected)

            print(f"\n[{track_count:03d}] {name}")
            print(f"      {artist}  —  {album}  ({mins}:{secs:02d})")
            print(f"      query: '{query}'  →  next seed: '{next_seed}'")

            token = get_access_token()  # refresh if near expiry
            if not play_track(token, track["uri"], device_id):
                break

            result = wait_for_track_end(token, track["id"], duration_ms)
            if result == "skipped":
                print("  (skipped)")
            current_seed = next_seed

    except KeyboardInterrupt:
        print(f"\n\nStopped after {track_count} track(s).")


if __name__ == "__main__":
    if not CLIENT_ID or not CLIENT_SECRET:
        print("SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET must be set.")
        sys.exit(1)

    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    seed_word = sys.argv[1]
    constraint_words = sys.argv[2:]
    run_walk(seed_word, constraint_words)
