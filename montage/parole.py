"""Où parles-tu VRAIMENT ? Un détecteur de voix (Silero, embarqué avec faster-whisper : gratuit, hors ligne) juge le son
lui-même, pas son volume : chaise qui grince, claquements, souris, porte, voiture ou moto = pas de parole = coupé.
La transcription seule ne suffit pas : elle étire souvent un mot (ou en invente un) par-dessus ces bruits."""
import logging
import subprocess
from pathlib import Path

import numpy as np

log = logging.getLogger("montage")

SR = 16000
MIN_VIDE = 0.8                 # s sans parole à partir desquelles on coupe
AVANT, APRES = 0.20, 0.15      # respiration gardée avant la reprise / après ta phrase


def detecter(x: np.ndarray) -> list[tuple[float, float]]:
    """Passages SANS parole (entre deux passages parlés) d'au moins MIN_VIDE secondes."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    sp = get_speech_timestamps(x, VadOptions(threshold=0.35, min_silence_duration_ms=300, speech_pad_ms=100))
    return [(a["end"] / SR, b["start"] / SR) for a, b in zip(sp, sp[1:]) if (b["start"] - a["end"]) / SR >= MIN_VIDE]


def zones_vides(src: Path) -> list[tuple[float, float]]:
    """Jamais bloquant : [] si l'analyse est impossible (le montage se fait alors comme avant)."""
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(src), "-vn", "-ac", "1",
                            "-ar", str(SR), "-f", "s16le", "-"], capture_output=True, timeout=1800)
        x = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        return detecter(x) if len(x) > SR else []
    except Exception as e:  # noqa: BLE001
        log.warning("détection de la voix impossible (%s) : silences jugés comme avant", e)
        return []


def fiables(words: list, zones: list) -> list:
    """Une « zone vide » qui contient 3 mots transcrits entiers est douteuse (voix lointaine ?) : on n'y touche pas."""
    return [(a, b) for a, b in zones if sum(1 for w in words if w["t0"] >= a and w["t1"] <= b) < 3]


def caler_mots(words: list, zones: list) -> int:
    """Ramène hors des zones vides les mots étirés (ou inventés) par la transcription par-dessus un bruit."""
    n = 0
    for a, b in zones:
        for w in words:
            t0, t1 = w["t0"], w["t1"]
            if t1 <= a or t0 >= b:
                continue
            if t0 >= a and t1 <= b:            # entièrement dans le vide : replié au début
                w["t0"] = w["t1"] = a
            elif t0 < a:                       # commence avant (ou enjambe tout le vide) : s'arrête au vide
                w["t1"] = a
            else:                              # finit après : commence à la reprise
                w["t0"] = b
            n += (w["t0"], w["t1"]) != (t0, t1)
    return n


def retirer(keep: list, zones: list) -> list:
    """Enlève chaque zone vide des plages gardées (en laissant une courte respiration)."""
    from .util import q
    for a, b in zones:
        x, y = q(a + APRES), q(b - AVANT)
        if y - x < 0.25:
            continue
        out = []
        for k0, k1 in keep:
            if y <= k0 or x >= k1:
                out.append((k0, k1))
                continue
            if x - k0 >= 0.1:
                out.append((k0, x))
            if k1 - y >= 0.1:
                out.append((y, k1))
        keep = out
    return keep


def eteindre(env: dict | None, zones: list) -> None:
    """La protection « aucun son mangé » ne doit pas rallonger un morceau à cause d'un bruit sans parole."""
    if not env or not zones:
        return
    from .pauses import active_frames
    act = active_frames(env).copy()
    fps = env["fps"]
    for a, b in zones:
        act[int((a + 0.05) * fps):int((b - 0.05) * fps)] = False
    env["_act"] = act
