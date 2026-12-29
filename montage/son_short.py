#!/usr/bin/env python3
"""Son d'un Short : voix entre -14 et -12 LUFS (visé -13), crêtes sous -1 dB. L'image n'est pas réencodée.
Usage : son_short.py video.mp4 [...]. Ne bloque jamais une publication : au moindre souci la vidéo reste telle quelle."""
import os
import re
import subprocess
import sys

CIBLE = -13.0


def mesurer(path, af=""):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", (af + "," if af else "") + "ebur128",
                        "-f", "null", "-"], capture_output=True, text=True, errors="replace", timeout=900)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
    return float(m[-1]) if m else None


def normaliser(path) -> str:
    path = str(path)
    tmp = path + ".son.mp4"
    try:
        avant = mesurer(path)
        if avant is None or avant < -60:
            return f"son de {os.path.basename(path)} : illisible ou muet, laissé tel quel"
        if -13.7 <= avant <= -12.3:
            return f"son de {os.path.basename(path)} : déjà bon ({avant:.1f} LUFS)"
        gain = CIBLE - avant
        for _ in range(4):
            af = f"aresample=48000,volume={gain:.2f}dB,alimiter=limit=0.84:attack=3:release=60:level=disabled,aresample=48000"
            res = mesurer(path, af)
            if res is None or abs(res - CIBLE) <= 0.4:
                break
            gain += CIBLE - res
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-map", "0:v?", "-map", "0:a:0", "-c:v", "copy", "-af", af,
                        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", tmp], check=True, timeout=900)
        apres = mesurer(tmp)
        os.replace(tmp, path)
        return f"son de {os.path.basename(path)} : {avant:.1f} → {apres:.1f} LUFS"
    except Exception as e:  # noqa: BLE001
        if os.path.exists(tmp):
            os.remove(tmp)
        return f"son de {os.path.basename(path)} : réglage impossible ({str(e)[:120]}), laissé tel quel"


if __name__ == "__main__":
    for f in sys.argv[1:]:
        print(normaliser(f))
