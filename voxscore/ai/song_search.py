"""
AI feature 4: "What song is this?" in the Studio, part 2 (part 1 is the catalog matcher in
voxscore/songs.py).

    identify(notes)   songs the user may have sung: catalog melody matches first, then (if no
                      catalog match is likely) the AI's guesses, each CHECKED against Apple's
                      music catalog, so a song that does not exist is never suggested.
    search(text)      a typed title/artist, or a description ("that song from Frozen..."):
                      catalog titles, then Apple's catalog; descriptions go through the AI first
                      to become real search terms.
    lookup(track_id)  one Apple track, used to confirm a choice server-side.

Apple's iTunes Search API is public and needs no key. Only text leaves the server (the sung
note names for the AI, a title for Apple), never audio. Every function returns plain data and
never raises; if Apple or Groq can't be reached, the catalog results still come back.

Result shape (one per song):
    {"source": "catalog" | "itunes", "ref": slug or track id, "title", "artist", "album",
     "artwork", "preview", "url", "confidence" (melody matches only), "label", "via"}
"""

import hashlib
import logging
import re

import requests
from django.conf import settings
from django.core.cache import cache

from .. import music, songs
from . import groq_client, guardrails, prompts

logger = logging.getLogger(__name__)

ITUNES_SEARCH = "https://itunes.apple.com/search"
ITUNES_LOOKUP = "https://itunes.apple.com/lookup"
_SAFE_HOSTS = re.compile(r"^https://([a-z0-9-]+\.)*(apple\.com|mzstatic\.com)/", re.IGNORECASE)


def enabled():
    return getattr(settings, "SONG_SEARCH_ENABLED", True)


def _safe_url(url):
    """Only https links on Apple's own domains are passed to the page."""
    return url if isinstance(url, str) and _SAFE_HOSTS.match(url) and len(url) < 500 else ""


def _from_itunes(item):
    if not isinstance(item, dict) or item.get("kind") != "song" or not item.get("trackId"):
        return None
    art = _safe_url(item.get("artworkUrl100", ""))
    return {
        "source": "itunes", "ref": str(item["trackId"]),
        "title": guardrails.clean_text(item.get("trackName", ""), 120),
        "artist": guardrails.clean_text(item.get("artistName", ""), 120),
        "album": guardrails.clean_text(item.get("collectionName", ""), 120),
        "year": str(item.get("releaseDate", ""))[:4],
        "artwork": art.replace("100x100bb", "300x300bb") if art else "",
        "preview": _safe_url(item.get("previewUrl", "")),
        "url": _safe_url(item.get("trackViewUrl", "")),
    }


def _itunes(url, params):
    raw = url + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))
    key = "itunes:" + hashlib.sha256(raw.encode()).hexdigest()
    hit = cache.get(key)
    if hit is not None:
        return hit
    try:
        r = requests.get(url, params=params, timeout=getattr(settings, "SONG_SEARCH_TIMEOUT_SECONDS", 6))
        r.raise_for_status()
        items = [s for s in (_from_itunes(i) for i in r.json().get("results", [])) if s]
    except (requests.RequestException, ValueError) as exc:
        logger.info("iTunes search unavailable: %s", exc.__class__.__name__)
        return None
    cache.set(key, items, 3600)
    return items


def itunes_search(term, limit=5):
    """Songs from Apple's catalog for a search term; [] if none, None if Apple is unreachable."""
    term = guardrails.clean_text(term, 120)
    if not term or not enabled():
        return []
    return _itunes(ITUNES_SEARCH, {"term": term, "media": "music", "entity": "song", "limit": limit,
                                   "country": getattr(settings, "SONG_SEARCH_COUNTRY", "US")})


def lookup(track_id):
    """One Apple track by id (digits only), or None."""
    if not re.fullmatch(r"\d{1,15}", str(track_id or "")) or not enabled():
        return None
    items = _itunes(ITUNES_LOOKUP, {"id": track_id, "country": getattr(settings, "SONG_SEARCH_COUNTRY", "US")})
    return items[0] if items else None


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\(.*?\)|\[.*?\]|feat\..*", "", (text or "").lower()))


def verify(title, artist):
    """The Apple track matching an AI-suggested title + artist, or None if it doesn't exist."""
    found = itunes_search(f"{title} {artist}", limit=5) or []
    t, a = _norm(title), _norm(artist)
    for item in found:
        it, ia = _norm(item["title"]), _norm(item["artist"])
        if it and t and (it.startswith(t) or t.startswith(it)) and (a in ia or ia in a):
            return item
    return None


def _catalog_item(match):
    song = songs.get(match["slug"])
    return {"source": "catalog", "ref": song["slug"], "title": song["title"], "artist": song["credit"],
            "album": "", "year": "", "artwork": "", "preview": "", "url": "",
            "confidence": match.get("confidence"), "label": match.get("label", ""), "via": "melody"}


def _white_key_shift(notes):
    """
    Semitones that move the melody onto the white keys (C major / A minor): pick the 7-note scale
    covering most of the singing, breaking ties with the Krumhansl key profiles, since a short
    tune (F G A C) fits several scales equally well. Returns (shift, original key name).
    """
    weight = [0.0] * 12
    for n in notes:
        weight[int(round(n["midi"])) % 12] += float(n["dur"])
    best = None
    for tonic in range(12):
        cov = sum(weight[(tonic + st) % 12] for st in (0, 2, 4, 5, 7, 9, 11))
        rot = weight[tonic:] + weight[:tonic]
        fit = max(music._correlation(rot, music._MAJOR_PROFILE),
                  music._correlation(rot[9:] + rot[:9], music._MINOR_PROFILE))
        cand = (round(cov, 6), fit, tonic)
        if best is None or cand > best:
            best = cand
    tonic = best[2]
    rot = weight[tonic:] + weight[:tonic]
    minor = music._correlation(rot[9:] + rot[:9], music._MINOR_PROFILE) > music._correlation(rot, music._MAJOR_PROFILE)
    key = (f"{music.key_tonic_name((tonic + 9) % 12, 'minor')} minor" if minor
           else f"{music.key_tonic_name(tonic, 'major')} major")
    shift = -tonic if tonic <= 6 else 12 - tonic
    return shift, key, minor


def _describe(notes):
    """
    The melody for the AI, written the way it is easiest to recognise: moved onto the white keys
    (C major or A minor) so the singer's own key doesn't matter, plus the semitone steps and the
    up/down shape (Parsons code: U up, D down, R repeat), the classic key-free description.
    """
    shift, key, minor = _white_key_shift(notes)
    names = ", ".join(f"{music.midi_to_name(n['midi'] + shift)} ({n['dur']:g})" for n in notes[:24])
    steps = [round(b["midi"] - a["midi"]) for a, b in zip(notes, notes[1:])][:23]
    contour = "".join("U" if s > 0 else "D" if s < 0 else "R" for s in steps)
    target = "A minor" if minor else "C major"
    return (f"{names} (sung in {key}, written here in {target})",
            f"{', '.join(f'{s:+d}' for s in steps)}; shape {contour}")


def identify(notes):
    """
    {"results": [...], "ai": "used" | "skipped" | "unavailable", "model": str}
    Catalog matches always come first. The AI is asked only when no catalog song is a likely
    match, and only its guesses that Apple's catalog confirms are kept.
    """
    notes = [n for n in (notes or []) if isinstance(n, dict) and "midi" in n]
    results = [_catalog_item(m) for m in songs.identify(notes)]
    status, model = "skipped", ""
    if len(notes) >= songs.MIN_NOTES and not (results and results[0]["label"] == "Likely"):
        try:
            reply = groq_client.chat(prompts.build_identify_messages(*_describe(notes)), max_tokens=300)
            guesses = guardrails.validate_song_list(guardrails.parse_json_object(reply["text"]), "guesses")
            status, model = "used", reply["model"]
            for g in guesses:
                item = verify(g["title"], g["artist"])
                if item and not any(r["source"] == "itunes" and r["ref"] == item["ref"] for r in results):
                    results.append({**item, "label": "AI guess", "via": "ai"})
        except groq_client.GroqUnavailable:
            status = "unavailable"
    return {"results": results[:5], "ai": status, "model": model}


_DESCRIPTIVE = re.compile(r"\b(song|songs|goes|that|about|from|movie|film|sounds|like|sung|the one)\b", re.I)


def search(text):
    """
    {"results": [...], "ai": ..., "note": str} for a typed query. Short queries go straight to
    Apple; descriptions ("the song from Frozen about letting go") are turned into real titles by
    the AI first, and each is checked against Apple's catalog.
    """
    cleaned = guardrails.clean_text(text, 200)
    if len(cleaned) < 2:
        return {"results": [], "ai": "skipped", "note": "Type a song title, an artist, or describe the song."}
    reasons = guardrails.find_injection(cleaned)
    if reasons:
        return {"results": [], "ai": "refused", "note": "That search looks like instructions to the AI, so it wasn't run."}
    results = [_catalog_item({"slug": s["slug"]}) for s in songs.search_text(cleaned, 3)]
    for r in results:
        r["via"] = "catalog"
    status, note = "skipped", ""
    if len(cleaned.split()) >= 5 or _DESCRIPTIVE.search(cleaned):
        try:
            reply = groq_client.chat(prompts.build_song_query_messages(cleaned), max_tokens=300)
            status = "used"
            for g in guardrails.validate_song_list(guardrails.parse_json_object(reply["text"]), "songs"):
                item = verify(g["title"], g["artist"])
                if item:
                    results.append({**item, "label": "AI match", "via": "ai"})
        except groq_client.GroqUnavailable:
            status = "unavailable"
    direct = itunes_search(cleaned, limit=6)
    if direct is None:
        note = "Apple's music catalog couldn't be reached, so only VoxScore's built-in songs are shown."
    for item in direct or []:
        if not any(r["source"] == "itunes" and r["ref"] == item["ref"] for r in results):
            results.append({**item, "label": "", "via": "search"})
    return {"results": results[:8], "ai": status, "note": note}
