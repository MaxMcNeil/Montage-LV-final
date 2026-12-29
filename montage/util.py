from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import unicodedata
from pathlib import Path

from .config import FPS

log = logging.getLogger("montage")

WORK = Path(os.environ.get("MONTAGE_WORK", "work"))
VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".3gp", ".mts")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif", ".avif")


def _mem_total() -> int:
    try:
        for ln in open("/proc/meminfo", encoding="ascii"):
            if ln.startswith("MemTotal:"):
                return int(ln.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return 0


# GARDE-FOU MÉMOIRE : un ffmpeg qui dépasse cette part de la mémoire de la machine est arrêté AVANT que la machine
# GitHub entière ne soit tuée (sinon tout le montage est perdu, sans message). Le segment concerné passe alors par sa
# version de secours (déjà prévue au rendu) et c'est écrit dans le journal.
MEM_CAP = int(_mem_total() * float(os.environ.get("MONTAGE_FFMPEG_MEM_PART", "0.33"))) or 0


def _rss(pid: int) -> int:
    try:
        for ln in open(f"/proc/{pid}/status", encoding="ascii"):
            if ln.startswith("VmRSS:"):
                return int(ln.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return 0


def _run_guarded(cmd: list, timeout: float | None, quiet: bool) -> subprocess.CompletedProcess:
    import threading
    import time as _t
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE if quiet else None, stderr=subprocess.PIPE if quiet else None,
                         text=True)
    out, err = [], []
    th = []
    if quiet:
        for st, acc in ((p.stdout, out), (p.stderr, err)):
            t = threading.Thread(target=lambda s=st, a=acc: a.append(s.read()), daemon=True)
            t.start()
            th.append(t)
    t0, over = _t.time(), 0
    while p.poll() is None:
        if timeout and _t.time() - t0 > timeout:
            p.kill()
            p.wait()
            raise subprocess.TimeoutExpired(cmd, timeout)
        if MEM_CAP and _rss(p.pid) > MEM_CAP:
            over += 1
            if over >= 3:      # 3 mesures de suite (~1,5 s) : vraie dérive, pas un pic passager
                p.kill()
                p.wait()
                for t in th:
                    t.join(5)
                log.warning("ffmpeg arrêté : plus de %.1f Go de mémoire (garde-fou, la machine aurait été tuée)",
                            MEM_CAP / 1e9)
                return subprocess.CompletedProcess(cmd, 137, "".join(out),
                                                   "".join(err) + f"\ngarde-fou mémoire : ffmpeg arrêté au-delà de "
                                                   f"{MEM_CAP / 1e9:.1f} Go")
        else:
            over = 0
        _t.sleep(0.5)
    for t in th:
        t.join(10)
    return subprocess.CompletedProcess(cmd, p.returncode, "".join(out), "".join(err))


def run(cmd: list, timeout: float | None = None, check: bool = True, quiet: bool = True) -> subprocess.CompletedProcess:
    cmd = [str(c) for c in cmd]
    if cmd and cmd[0] == "ffmpeg" and "-loglevel" not in cmd:
        cmd[1:1] = ["-hide_banner", "-loglevel", "error", "-nostdin"]
    if cmd and Path(cmd[0]).name == "ffmpeg" and MEM_CAP:
        r = _run_guarded(cmd, timeout, quiet)
    else:
        r = subprocess.run(cmd, capture_output=quiet, text=True, timeout=timeout)
    if check and r.returncode != 0:
        err = (r.stderr or "").strip().splitlines()[-12:] if quiet else []
        raise RuntimeError(f"échec de {Path(cmd[0]).name} ({r.returncode}) :\n" + "\n".join(err))
    return r


def probe(path) -> dict:
    """Durée, taille, fps, rotation, présence audio."""
    r = run(["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height,sample_aspect_ratio,avg_frame_rate,r_frame_rate:stream_tags=rotate:stream_side_data=rotation",
             "-of", "json", path])
    j = json.loads(r.stdout or "{}")
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), {})
    a = any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    try:                      # pixels non carrés (vieille TV, certains exports) : largeur RÉELLEMENT affichée, jamais d'image écrasée
        a_, b_ = (int(x) for x in str(v.get("sample_aspect_ratio") or "1:1").split(":"))
        if a_ > 0 and b_ > 0 and abs(a_ / b_ - 1) > 0.02:
            w = int(round(w * a_ / b_ / 2)) * 2
    except ValueError:
        pass
    rot = 0
    try:
        rot = int((v.get("tags") or {}).get("rotate") or 0)
    except ValueError:
        pass
    for sd in v.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(float(sd["rotation"]))
            except (TypeError, ValueError):
                pass
    if abs(rot) % 180 == 90:  # vidéo de téléphone tournée : ffmpeg l'affiche redressée
        w, h = h, w

    def fr(s):
        try:
            n, d = (s or "0/1").split("/")
            return float(n) / float(d) if float(d) else 0.0
        except ValueError:
            return 0.0
    fps = fr(v.get("avg_frame_rate")) or fr(v.get("r_frame_rate")) or FPS
    return {"duration": float((j.get("format") or {}).get("duration") or 0), "w": w, "h": h, "fps": fps, "audio": a,
            "video": bool(v)}


def q(t: float) -> float:
    """Arrondi à l'image (30 i/s) : toutes les coupes tombent pile sur une image."""
    return round(round(t * FPS) / FPS, 6)


def frames(d: float) -> int:
    return int(round(d * FPS))


def tc(t: float) -> str:
    t = max(0.0, t)
    m, s = divmod(int(t), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def load_json(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(p, data) -> Path:
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def norm(s: str) -> str:
    """Comparaison souple (accents, casse, ponctuation, tatweel / diacritiques arabes)."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("ـ", "").lower()
    s = re.sub(r"[أإآ]", "ا", s)
    s = re.sub(r"[^\w]+", " ", s, flags=re.UNICODE)
    return s.strip()


def slug(s: str, n: int = 40) -> str:
    s = norm(s).replace(" ", "-")
    return (s[:n].strip("-") or "x")


def clamp(v, a, b):
    return max(a, min(b, v))
