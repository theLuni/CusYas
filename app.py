from flask import Flask, render_template, jsonify, request, redirect
from yandex_music import Client
import os
import threading
import time

app = Flask(__name__)

TOKEN_FILE = "token.txt"
PLAYER_BODY_FILE = os.path.join("templates", "player_body.html")
DEFAULT_PLAYER_BODY_FILE = os.path.join("templates", "player_body.default.html")

# ---------- КЭШ ----------
_cache = {}
CACHE_TTL = 300


def cache_get(key):
    if key in _cache:
        val, ts = _cache[key]
        if time.time() - ts < CACHE_TTL:
            return val
    return None


def cache_set(key, val):
    _cache[key] = (val, time.time())


# ---------- КЛИЕНТ ----------
def get_client():
    if os.path.exists(TOKEN_FILE):
        token = open(TOKEN_FILE).read().strip()
        if token:
            try:
                return Client(token).init()
            except Exception as e:
                app.logger.error(f"client init failed: {e}")
                return None
    return None


# ---------- УТИЛИТА ----------
def _track_to_dict(track, liked=False):
    cover = ""
    if getattr(track, "cover_uri", None):
        cover = "https://" + track.cover_uri.replace("%%", "400x400")
    artists = getattr(track, "artists", None) or []
    return {
        "title": getattr(track, "title", "Unknown"),
        "artist": ", ".join(a.name for a in artists) if artists else "",
        "cover": cover,
        "id": track.id,
        "liked": liked,
    }


# ---------- СТРАНИЦЫ ----------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/player")
def player():
    if os.path.exists(PLAYER_BODY_FILE):
        body = open(PLAYER_BODY_FILE, encoding="utf-8").read()
    else:
        body = open(DEFAULT_PLAYER_BODY_FILE, encoding="utf-8").read()
    return body


# ---------- РЕДАКТОР КОДА ----------
@app.route("/api/player_code", methods=["GET"])
def get_player_code():
    if os.path.exists(PLAYER_BODY_FILE):
        body = open(PLAYER_BODY_FILE, encoding="utf-8").read()
    else:
        body = open(DEFAULT_PLAYER_BODY_FILE, encoding="utf-8").read()
    return jsonify({"code": body})


@app.route("/api/player_code", methods=["POST"])
def set_player_code():
    data = request.get_json()
    code = data.get("code", "")
    if not code.strip():
        return jsonify({"error": "empty code"}), 400
    open(PLAYER_BODY_FILE, "w", encoding="utf-8").write(code)
    return jsonify({"ok": True})


@app.route("/api/player_code/reset", methods=["POST"])
def reset_player_code():
    body = open(DEFAULT_PLAYER_BODY_FILE, encoding="utf-8").read()
    open(PLAYER_BODY_FILE, "w", encoding="utf-8").write(body)
    return jsonify({"ok": True})


# ---------- АВТОРИЗАЦИЯ ----------
_auth_state = {"code": None, "url": None, "done": False}


@app.route("/api/auth", methods=["POST"])
def auth():
    _auth_state.update({"code": None, "url": None, "done": False})

    def on_code(code):
        _auth_state["code"] = code.user_code
        _auth_state["url"] = code.verification_url

    def run():
        try:
            client = Client()
            token = client.device_auth(on_code=on_code)
            open(TOKEN_FILE, "w").write(token.access_token)
            _auth_state["done"] = True
        except Exception as e:
            _auth_state["error"] = str(e)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout=2)

    return jsonify({
        "user_code": _auth_state.get("code"),
        "url": _auth_state.get("url"),
        "done": _auth_state.get("done"),
    })


@app.route("/api/auth/status")
def auth_status():
    return jsonify({"done": _auth_state.get("done", False)})


# ---------- ТРЕКИ ----------
@app.route("/api/tracks")
def tracks():
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401
    try:
        cached = cache_get("tracks")
        if cached is not None:
            return jsonify(cached)

        likes = client.users_likes_tracks()
        if not likes:
            cache_set("tracks", [])
            return jsonify([])

        ids = [t.track_id for t in likes[:100]]
        if not ids:
            cache_set("tracks", [])
            return jsonify([])

        tracks_full = client.tracks(ids)
        if not tracks_full:
            app.logger.warning("client.tracks(ids) returned None/empty")
            cache_set("tracks", [])
            return jsonify([])

        result = [_track_to_dict(t, liked=True) for t in tracks_full if t]
        cache_set("tracks", result)
        return jsonify(result)
    except Exception as e:
        app.logger.exception("tracks error")
        return jsonify({"error": str(e)}), 500


# ---------- ПОИСК ----------
@app.route("/api/search")
def search():
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify([])
    try:
        cached = cache_get(f"search:{q}")
        if cached is not None:
            return jsonify(cached)

        res = client.search(q)
        result = []
        if res and res.tracks and res.tracks.results:
            for track in res.tracks.results[:100]:
                if track:
                    result.append(_track_to_dict(track, liked=False))
        cache_set(f"search:{q}", result)
        return jsonify(result)
    except Exception as e:
        app.logger.exception("search error")
        return jsonify({"error": str(e)}), 500


# ---------- ИСПОЛНИТЕЛИ ----------
@app.route("/api/artists")
def artists():
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401
    try:
        cached = cache_get("artists")
        if cached is not None:
            return jsonify(cached)

        likes = client.users_likes_tracks()
        if not likes:
            cache_set("artists", [])
            return jsonify([])

        ids = [t.track_id for t in likes[:100]]
        tracks_full = client.tracks(ids) if ids else []
        seen = {}
        if tracks_full:
            for track in tracks_full:
                if not track:
                    continue
                for a in (track.artists or []):
                    if a.id not in seen:
                        cover = ""
                        if a.cover and a.cover.uri:
                            cover = "https://" + a.cover.uri.replace("%%", "200x200")
                        seen[a.id] = {"id": a.id, "name": a.name, "cover": cover}
        result = list(seen.values())
        cache_set("artists", result)
        return jsonify(result)
    except Exception as e:
        app.logger.exception("artists error")
        return jsonify({"error": str(e)}), 500


# ---------- ЛАЙК / ДИЗЛАЙК ----------
@app.route("/api/like/<int:track_id>", methods=["POST"])
def like(track_id):
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401
    try:
        client.users_likes_tracks_add(track_id)
        _cache.pop("tracks", None)
        _cache.pop("artists", None)
        return jsonify({"ok": True, "liked": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/dislike/<int:track_id>", methods=["POST"])
def dislike(track_id):
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401
    try:
        client.users_likes_tracks_remove(track_id)
        _cache.pop("tracks", None)
        _cache.pop("artists", None)
        return jsonify({"ok": True, "liked": False})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------- ВОЛНА ----------
_wave_session = {"session_id": None, "batch_id": None, "played": []}


def _track_key(track):
    album_id = None
    if getattr(track, "albums", None):
        album_id = track.albums[0].id
    return f"{track.id}:{album_id}" if album_id else str(track.id)


@app.route("/api/wave/start", methods=["POST"])
def wave_start():
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401
    try:
        session = client.rotor_session_new(
            ["user:onyourwave"],
            include_tracks_in_response=True,
            include_wave_model=True,
            interactive=True,
        )
        if not session:
            return jsonify({"error": "no session"}), 500

        _wave_session["session_id"] = session.radio_session_id
        _wave_session["batch_id"] = session.batch_id
        _wave_session["played"] = []

        client.rotor_session_feedback_radio_started(
            session.radio_session_id, session.batch_id
        )

        tracks = []
        for item in session.sequence:
            if item.track:
                track = item.track
                _wave_session["played"].append(_track_key(track))
                tracks.append(_track_to_dict(track))
        return jsonify(tracks)
    except Exception as e:
        app.logger.exception("wave start error")
        return jsonify({"error": str(e)}), 500


@app.route("/api/wave/next", methods=["POST"])
def wave_next():
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401
    sid = _wave_session.get("session_id")
    if not sid:
        return jsonify({"error": "no active session"}), 400
    try:
        more = client.rotor_session_tracks(sid, queue=_wave_session["played"])
        tracks = []
        if more and more.sequence:
            for item in more.sequence:
                if item.track:
                    track = item.track
                    _wave_session["played"].append(_track_key(track))
                    tracks.append(_track_to_dict(track))
        return jsonify(tracks)
    except Exception as e:
        app.logger.exception("wave next error")
        return jsonify({"error": str(e)}), 500


@app.route("/api/wave/feedback", methods=["POST"])
def wave_feedback():
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401
    data = request.get_json() or {}
    sid = _wave_session.get("session_id")
    bid = _wave_session.get("batch_id")
    if not sid:
        return jsonify({"ok": False})
    try:
        event = data.get("event")
        track_id = data.get("track_id")
        if event == "started":
            client.rotor_session_feedback_track_started(sid, track_id, bid)
        elif event == "finished":
            client.rotor_session_feedback_track_finished(sid, track_id, bid)
        return jsonify({"ok": True})
    except Exception:
        return jsonify({"ok": False})


# ---------- ТЕКСТ ПЕСНИ ----------
def _parse_lrc(lrc_text):
    """Парсит LRC в список {time: секунды, text: строка}.
    Поддерживает [mm:ss], [mm:ss.xx], [mm:ss.xxx] и несколько меток в одной строке.
    """
    import re
    lines = []
    # одна метка времени
    time_pat = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]")
    # строка: одна или несколько меток + текст
    line_pat = re.compile(r"^((?:\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\])+)\s*(.*)$")

    def _to_seconds(mins, secs, frac):
        frac = frac or "0"
        if len(frac) == 3:
            ms = int(frac)
        elif len(frac) == 2:
            ms = int(frac) * 10
        else:
            ms = int(frac) * 100
        return mins * 60 + secs + ms / 1000.0

    for raw in (lrc_text or "").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        m = line_pat.match(raw)
        if not m:
            continue
        stamps, text = m.group(1), (m.group(2) or "").strip()
        # служебные теги без нормального времени (ar/ti/al/by/offset) — пропускаем
        if not text and not time_pat.search(stamps):
            continue
        if not text:
            continue
        for tm in time_pat.finditer(stamps):
            t = _to_seconds(int(tm.group(1)), int(tm.group(2)), tm.group(3))
            lines.append({"time": round(t, 3), "text": text})

    lines.sort(key=lambda x: x["time"])
    return lines


@app.route("/api/lyrics/<int:track_id>")
def lyrics(track_id):
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401

    cached = cache_get(f"lyrics:{track_id}")
    if cached is not None:
        return jsonify(cached)

    writers = []
    try:
        # 1) LRC с таймкодами
        try:
            tl_lrc = client.tracks_lyrics(track_id, format_="LRC")
            if tl_lrc:
                lrc_raw = tl_lrc.fetch_lyrics()
                writers = list(getattr(tl_lrc, "writers", None) or [])
                if lrc_raw and lrc_raw.strip():
                    timed = _parse_lrc(lrc_raw)
                    if timed:
                        plain = "\n".join(x["text"] for x in timed)
                        result = {
                            "text": plain,
                            "lines": timed,
                            "synced": True,
                            "writers": writers,
                            "source": "lrc",
                        }
                        cache_set(f"lyrics:{track_id}", result)
                        return jsonify(result)
        except Exception as e:
            app.logger.warning(f"LRC lyrics failed for {track_id}: {e}")

        # 2) обычный текст
        try:
            tl = client.tracks_lyrics(track_id, format_="TEXT")
            if tl:
                text = tl.fetch_lyrics()
                writers = list(getattr(tl, "writers", None) or writers or [])
                if text and text.strip():
                    result = {
                        "text": text.strip(),
                        "lines": [],
                        "synced": False,
                        "writers": writers,
                        "source": "text",
                    }
                    cache_set(f"lyrics:{track_id}", result)
                    return jsonify(result)
        except Exception as e:
            app.logger.warning(f"TEXT lyrics failed for {track_id}: {e}")

        # 3) supplement
        sup = client.track_supplement(track_id)
        if sup and getattr(sup, "lyrics", None):
            ly = sup.lyrics
            text = getattr(ly, "full_lyrics", None) or getattr(ly, "lyrics", None)
            if text and str(text).strip():
                result = {
                    "text": str(text).strip(),
                    "lines": [],
                    "synced": False,
                    "writers": [],
                    "source": "supplement",
                }
                cache_set(f"lyrics:{track_id}", result)
                return jsonify(result)

        result = {"text": None, "lines": [], "synced": False, "writers": [], "error": "no lyrics"}
        cache_set(f"lyrics:{track_id}", result)
        return jsonify(result)
    except Exception as e:
        app.logger.warning(f"lyrics error for {track_id}: {e}")
        return jsonify({"text": None, "lines": [], "synced": False, "writers": [], "error": str(e)})


# ---------- СТРИМ ----------
@app.route("/api/stream/<int:track_id>")
def stream(track_id):
    client = get_client()
    if not client:
        return jsonify({"error": "not authenticated"}), 401

    url = None
    try:
        infos = client.tracks_download_info(track_id, get_direct_links=True)
        if infos:
            best = max(infos, key=lambda i: getattr(i, "bitrate_in_kbps", 0) or 0)
            if best.direct_link:
                url = best.direct_link
    except Exception as e:
        app.logger.warning(f"download_info failed for {track_id}: {e}")

    if not url:
        try:
            track = client.tracks([track_id])[0]
            url = track.get_download_url()
        except Exception as e:
            app.logger.warning(f"get_download_url failed for {track_id}: {e}")

    if not url:
        return jsonify({"error": "no stream url available"}), 404

    return redirect(url)


if __name__ == "__main__":
    app.run(debug=True, port=5000)