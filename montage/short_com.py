"""⚡ COMMENTAIRE EN SHORT (28/12/2026) : même script, même style, monté en 9:16 « tendance ».

Choisi dans le prompteur (format short) : l'information voyage dans la liste des passages / du document ("format": "short").
Montage : silences coupés, zoom qui change à chaque phrase, sous-titres ÉNORMES mot à mot, une transition différente à chaque
section (flash, coup de fouet, zoom flou, glitch), titre choc au début, barre de progression, la vidéo commentée (avec ses
mots) à chaque « écoutez ça », ou le document surligné au fil de ta voix. Sons synthétisés discrets (aucun droit d'auteur)."""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import cadrage
from . import config as C

log = logging.getLogger("montage.short")

W, H, FPS, SR = 1080, 1920, 30, 48000
BAS_TITRE = 1110                  # le titre s'arrête au-dessus des sous-titres
CAP_Y = 1250                      # sous-titres : au-dessus des boutons et du texte de YouTube Shorts
MAX_S = 179.0                     # au-delà, YouTube ne le classe plus en Short
POLICES = Path(__file__).parent / "habillage_v_fonts"
TRANSITIONS = ("flash", "fouet", "zoom", "glitch")
ZOOMS = (1.0, 1.10, 1.05, 1.12)


def est_short(chemins) -> dict | None:
    """La liste (passages ou document) qui demande un Short, ou None."""
    for p in chemins:
        try:
            d = json.loads(Path(p).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(d.get("format") or "").lower() == "short":
            return d
    return None


# ------------------------------------------------------------------ montage : les morceaux
HESITATION = re.compile(r"^(e+u+h+|h+e+u+|h+u+m+|u+m+|b+e+u+h+)[.,…!?]*$", re.I)


def morceaux_parole(words: list, duree: float, trou: float = 0.32) -> list:
    """Intervalles (a, b) de ta vidéo où tu parles : les silences sautent."""
    out, prec = [], ""
    for w in words:
        if HESITATION.match(str(w["w"]).strip()):
            continue
        a, b = max(0.0, w["t0"] - 0.08), min(duree, w["t1"] + 0.14)
        if out and a - out[-1][1] < trou:
            d = a - out[-1][0]
            if d > 4.5 or (d > 2.2 and prec.endswith((".", "!", "?", "…", "؟", ",", ":", "،"))):
                coupe = max(out[-1][0], min(a, out[-1][1]))     # nouveau plan (nouveau cadrage), sans rien répéter
                out[-1][1] = coupe
                out.append([coupe, b])
            else:
                out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
        prec = str(w["w"]).strip()
    return [(a, b) for a, b in out if b - a > 0.12]


def pauses_du_son(src) -> list:
    """Pauses réelles de plus de 0,2 s, mesurées sur le SON (les horaires des mots s'étirent par-dessus) ; [] si impossible."""
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                           capture_output=True, timeout=900)
        x = np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768
        n = len(x) // 160
        if n < 50:
            return []
        d2 = np.diff(x, 2, prepend=[0.0, 0.0])
        bb, hf = (10 * np.log10((v[:n * 160].reshape(n, 160) ** 2).mean(1) + 1e-18) for v in (x, d2))
        seuil = lambda v, m: np.percentile(v, 10) + max(m, 0.22 * (np.percentile(v, 90) - np.percentile(v, 10)))   # noqa: E731
        bb, hf = np.asarray(bb), np.asarray(hf)
        act = np.concatenate([[True], (bb > seuil(bb, 6)) | (hf > seuil(hf, 8)), [True]])
        act[1:-1] &= bb > np.percentile(bb, 90) - 30                 # souffle 30 dB sous la voix : inaudible
        b = np.flatnonzero(np.diff(act.astype(int)))
        for a, c in zip(b[1::2], b[2::2]):                          # déclic isolé (≤ 30 ms) dans un silence : pas une parole
            if c - a <= 3 and not act[max(0, a - 7):a + 1].any() and not act[c + 1:c + 9].any():
                act[a + 1:c + 1] = False
        bords = np.flatnonzero(np.diff(act.astype(int)))
        return [(a / 100 + 0.07, b / 100 - 0.07) for a, b in zip(bords[::2], bords[1::2]) if b - a > 20]
    except Exception as e:  # noqa: BLE001
        log.warning("pauses non mesurées (%s) : coupes d'après la transcription", str(e)[:80])
        return []


def serrer(morceaux: list, pauses: list) -> list:
    """Retire les pauses des morceaux gardés ; résultat douteux (son atypique) : morceaux d'avant."""
    out = list(morceaux)
    for x, y in pauses:
        out = [p for a, b in out for p in ([(a, b)] if y <= a or x >= b else [(a, min(b, x)), (max(a, y), b)]) if p[1] - p[0] >= 0.06]
    duree = lambda v: sum(b - a for a, b in v)   # noqa: E731
    return out if out and duree(out) >= 0.55 * duree(morceaux) else list(morceaux)


def plan_montage(words: list, duree: float, inserts: list, ouverture: list, pauses: list | None = None,
                 pauses_v: list | None = None) -> list:
    """Suite de plans : {"type": "moi"|"clip", "a", "b"}. inserts : [(instant dans ta vidéo, a, b)] dans la vidéo commentée."""
    def clip(a, b, role):                                          # blancs de l'extrait retirés ; un seul « extrait » compté
        return [{"type": "clip", "a": x, "b": y, "role": role if k == 0 else "suite"}
                for k, (x, y) in enumerate(serrer([(a, b)], pauses_v or []))]
    plans = [p for a, b in ouverture for p in clip(a, b, "ouverture")]
    reste = sorted(inserts)
    for a, b in serrer(morceaux_parole(words, duree), pauses or []):
        while reste and reste[0][0] < b:
            t, ca, cb = reste.pop(0)
            if t > a + 0.25:
                plans.append({"type": "moi", "a": a, "b": t})
                a = t
            plans += clip(ca, cb, "extrait")
        if b - a > 0.1:
            plans.append({"type": "moi", "a": a, "b": b})
    plans += [p for _, ca, cb in reste for p in clip(ca, cb, "extrait")]
    t = 0.0
    for p in plans:
        p["t"] = round(t * FPS) / FPS
        p["n"] = max(1, int(round((p["b"] - p["a"]) * FPS)))
        t = p["t"] + p["n"] / FPS
    return plans


def mots_de_sortie(plans: list, mes_mots: list, mots_video: list) -> list:
    """Mots recalés sur la vidéo montée : {"w", "t0", "t1", "src"}."""
    out = []
    for p in plans:
        liste = mes_mots if p["type"] == "moi" else mots_video
        for w in liste:
            milieu = (w["t0"] + w["t1"]) / 2
            if p["a"] <= milieu < p["b"]:
                t0 = p["t"] + max(0.0, w["t0"] - p["a"])
                out.append({"w": str(w["w"]).strip(), "t0": t0, "t1": min(p["t"] + p["n"] / FPS, p["t"] + w["t1"] - p["a"]),
                            "src": p["type"]})
    # mot étiré par la transcription dont le milieu tombe dans une pause coupée : rattaché au plan où on l'entend
    moi = [p for p in plans if p["type"] == "moi"]
    for w in mes_mots:
        m = (w["t0"] + w["t1"]) / 2
        if not moi or any(p["a"] <= m < p["b"] for p in moi):
            continue
        p = max(moi, key=lambda p: min(p["b"], w["t1"]) - max(p["a"], w["t0"]))
        if min(p["b"], w["t1"]) - max(p["a"], w["t0"]) > 0.03:
            out.append({"w": str(w["w"]).strip(), "t0": p["t"] + max(0.0, w["t0"] - p["a"]),
                        "t1": min(p["t"] + p["n"] / FPS, p["t"] + w["t1"] - p["a"]), "src": "moi"})
    return sorted(out, key=lambda w: w["t0"])


def groupes(mots: list, max_mots: int = 3, max_car: int = 17) -> list:
    out, g = [], []
    for w in mots:
        if g and (len(g) >= max_mots or len(" ".join(x["w"] for x in g + [w])) > max_car or w["t0"] - g[-1]["t1"] > 0.45
                  or w["src"] != g[-1]["src"] or g[-1]["w"].endswith((".", "!", "?", "…", "؟"))):
            out.append(g)
            g = []
        g.append(w)
    if g:
        out.append(g)
    return out


# ------------------------------------------------------------------ dessin
def _police(taille: int, texte: str = ""):
    if any("\u0600" <= c <= "\u06ff" for c in texte):
        f = C.font_file("sans_ar", True)
    else:
        f = str(POLICES / "Oswald-Bold.ttf")
    return ImageFont.truetype(f, taille)


def _lignes(d, mots: list, police, largeur: int) -> list:
    lignes, cur = [], []
    for i, m in enumerate(mots):
        essai = " ".join(mots[j] for j in cur + [i])
        if cur and d.textlength(essai, font=police) > largeur:
            lignes.append(cur)
            cur = []
        cur.append(i)
    return lignes + ([cur] if cur else [])


def image_sous_titre(mots: list, actif: int, rtl: bool, extrait: bool, lignes: int = 2) -> np.ndarray:
    """Bandeau RGBA : le mot en cours sur fond jaune (rouge pendant un extrait), les autres blancs cerclés de noir."""
    im = Image.new("RGBA", (W, 420), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    txt = [m if rtl else m.upper() for m in mots]
    taille = 118
    while True:
        f = _police(taille, " ".join(txt))
        lg = _lignes(d, txt, f, W - 324)
        if (len(lg) <= lignes and all(d.textlength(t, font=f) <= W - 324 for t in txt)) or taille <= 54:
            break
        taille -= 8
    pas = int(taille * 1.32)
    y = 210 - pas * len(lg) // 2
    esp = d.textlength(" ", font=f) + 10
    for ligne in lg:
        ordre = list(reversed(ligne)) if rtl else ligne
        larg = [d.textlength(txt[i], font=f) for i in ordre]
        x = (W - sum(larg) - esp * (len(ordre) - 1)) / 2
        for i, lw in zip(ordre, larg):
            if i == actif:
                d.rounded_rectangle((x - 14, y + 4, x + lw + 14, y + pas - 2), 18, fill=(222, 24, 36, 255) if extrait else (255, 214, 10, 255))
                d.text((x, y), txt[i], font=f, fill=(255, 255, 255, 255) if extrait else (12, 12, 16, 255))
            else:
                d.text((x, y), txt[i], font=f, fill=(255, 255, 255, 255), stroke_width=9, stroke_fill=(0, 0, 0, 255))
            x += lw + esp
        y += pas
    return np.asarray(im)


def image_bandeau(texte: str, taille: int, fond: tuple, haut: int = 300) -> np.ndarray:
    im = Image.new("RGBA", (W, haut), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    rtl = any("\u0600" <= c <= "\u06ff" for c in texte)
    mots = (texte if rtl else texte.upper()).split()
    while True:
        f = _police(taille, texte)
        lg = _lignes(d, mots, f, W - 324)
        if (len(lg) * taille * 1.3 <= haut - 10 and all(d.textlength(m, font=f) <= W - 324 for m in mots)) or taille <= 40:
            break
        taille -= 6
    y = (haut - len(lg) * taille * 1.3) / 2
    for ligne in lg:
        t = " ".join(mots[i] for i in ligne)
        lw = d.textlength(t, font=f)
        d.rounded_rectangle(((W - lw) / 2 - 22, y + 2, (W + lw) / 2 + 22, y + taille * 1.27), 12, fill=fond)
        d.text(((W - lw) / 2, y), t, font=f, fill=(255, 255, 255, 255))
        y += taille * 1.3
    return np.asarray(im)


def poser(img: np.ndarray, calque: np.ndarray, y: int, echelle: float = 1.0, alpha: float = 1.0) -> None:
    """Pose un calque RGBA pleine largeur sur l'image (centre du calque conservé si agrandi)."""
    import cv2
    if abs(echelle - 1.0) > 0.01:
        h0, w0 = calque.shape[:2]
        gr = cv2.resize(calque, (int(w0 * echelle), int(h0 * echelle)), interpolation=cv2.INTER_LINEAR)
        x0, y0 = (gr.shape[1] - w0) // 2, (gr.shape[0] - h0) // 2
        calque = gr[y0:y0 + h0, x0:x0 + w0] if echelle > 1 else gr
        if echelle < 1:
            pad = np.zeros((h0, w0, 4), np.uint8)
            ph, pw = calque.shape[:2]
            pad[(h0 - ph) // 2:(h0 - ph) // 2 + ph, (w0 - pw) // 2:(w0 - pw) // 2 + pw] = calque
            calque = pad
    h = min(calque.shape[0], H - y)
    a = calque[:h, :, 3:4].astype(np.uint16)
    if alpha < 1:
        a = (a * alpha).astype(np.uint16)
    z = img[y:y + h]
    z[:] = ((z.astype(np.uint16) * (255 - a) + calque[:h, :, :3].astype(np.uint16) * a) // 255).astype(np.uint8)


def cadrer(img: np.ndarray, zoom: float, dx: float = 0.0, dy: float = 0.0, ancre=(0.5, 0.36)) -> np.ndarray:
    import cv2
    ax, ay = W * ancre[0], H * ancre[1]
    M = np.float32([[zoom, 0, ax - zoom * ax + dx], [0, zoom, ay - zoom * ay + dy]])
    return cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def transition(img: np.ndarray, genre: str, k: int, n: int = 7) -> np.ndarray:
    """Les n premières images d'une section : k = 0 (le choc) → n (image normale)."""
    import cv2
    f = max(0.0, 1.0 - k / n)
    if f <= 0:
        return img
    if genre == "flash":
        return cv2.addWeighted(cadrer(img, 1 + 0.12 * f), 1 - 0.75 * f * f, np.full_like(img, 255), 0.75 * f * f, 0)
    if genre == "fouet":
        g = cadrer(img, 1.0, dx=W * 0.55 * f * f)
        k_ = max(1, int(160 * f))
        return cv2.blur(g, (k_, 1))
    if genre == "zoom":
        acc = cadrer(img, 1 + 0.45 * f).astype(np.uint16)
        for s in (0.30, 0.18, 0.08):
            acc += cadrer(img, 1 + s * f)
        return (acc // 4).astype(np.uint8)
    g = img.copy()                                              # glitch : couleurs décalées + bandes déchirées
    d = int(46 * f)
    g[:, :, 0] = np.roll(img[:, :, 0], d, axis=1)
    g[:, :, 2] = np.roll(img[:, :, 2], -d, axis=1)
    rng = np.random.default_rng(k + 11)
    for _ in range(9):
        y, hb = int(rng.integers(0, H - 90)), int(rng.integers(20, 90))
        g[y:y + hb] = np.roll(g[y:y + hb], int(int(rng.integers(-140, 140)) * f), axis=1)
    return g


# ------------------------------------------------------------------ lecture / son
def _lire(path, a: float, n: int, vf: str, w: int, h: int):
    """n images (RGB, w×h, 30 i/s) à partir de a ; la dernière est répétée si la source finit avant."""
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{a:.3f}", "-i", str(path), "-an", "-vf", f"{vf},fps={FPS}",
                          "-frames:v", str(n), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    taille, dern = w * h * 3, np.zeros((h, w, 3), np.uint8)
    try:
        for _ in range(n):
            buf = p.stdout.read(taille)
            if len(buf) == taille:
                dern = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            yield dern
    finally:
        p.stdout.close()
        p.kill()
        p.wait()


def _son(path, a: float, dur: float) -> np.ndarray:
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{a:.3f}", "-t", f"{dur:.3f}", "-i", str(path), "-vn",
                        "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True)
    x = np.frombuffer(r.stdout, np.float32).reshape(-1, 2)
    n = int(round(dur * SR))
    out = np.zeros((n, 2), np.float32)
    out[: min(n, len(x))] = x[:n]
    f = min(n // 2, int(0.012 * SR))
    if f:
        r_ = np.linspace(0, 1, f, dtype=np.float32)[:, None]
        out[:f] *= r_
        out[-f:] *= r_[::-1]
    return out


def _niveau(x: np.ndarray, cible_db: float) -> np.ndarray:
    v = x[np.abs(x).max(1) > 0.01]
    if len(v) < SR // 4:
        return x
    g = min(8.0, 10 ** ((cible_db - 20 * np.log10(np.sqrt((v ** 2).mean()) + 1e-9)) / 20))
    return x * g


def bande_son(plans: list, moi: Path, video: Path | None, sortie: Path, impacts: list) -> None:
    from .render import sfx_whoosh
    total = int(round((plans[-1]["t"] + plans[-1]["n"] / FPS) * SR))
    mix = np.zeros((total + SR, 2), np.float32)
    for p in plans:
        src = moi if p["type"] == "moi" else video
        x = _niveau(_son(src, p["a"], p["n"] / FPS), -17.0 if p["type"] == "moi" else -19.0)
        i = int(round(p["t"] * SR))
        mix[i:i + len(x)] += x
    for k, t in enumerate(impacts):
        s = sfx_whoosh(k) * 0.9
        i = max(0, int((t - 0.18) * SR))
        mix[i:i + len(s)] += s[: max(0, len(mix) - i)]
        n = int(0.35 * SR)                                         # petit coup grave au moment de la coupe
        tt = np.arange(n) / SR
        boum = (np.sin(2 * np.pi * (52 + 30 * np.exp(-tt * 14)) * tt) * np.exp(-tt * 11) * 0.11).astype(np.float32)
        j = int(t * SR)
        mix[j:j + n] += boum[: max(0, len(mix) - j), None]
    brut = sortie.with_suffix(".f32")
    np.clip(mix[:total], -1, 1).astype(np.float32).tofile(brut)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", str(brut), "-af",
                    "highpass=f=70,acompressor=threshold=-20dB:ratio=3:attack=6:release=140:makeup=1.6,loudnorm=I=-13:TP=-1.5:LRA=9,"
                    "alimiter=limit=0.79:level=disabled,aresample=48000", "-c:a", "pcm_s16le", str(sortie)], check=True)
    brut.unlink(missing_ok=True)


def visage(path, t: float, src_w: int, src_h: int) -> tuple | None:
    """(x du centre, y des yeux) de ton visage à l'instant t, en fraction de l'image ; None s'il n'est pas trouvé."""
    import cv2
    w = 640
    h = int(round(w * src_h / src_w / 2)) * 2
    img = next(_lire(path, t, 1, f"scale={w}:{h}", w, h))
    g = cv2.cvtColor(np.ascontiguousarray(img), cv2.COLOR_RGB2GRAY)
    cas = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    f = cas.detectMultiScale(g, 1.1, 6, minSize=(max(40, h // 8),) * 2)
    if len(f) == 0:
        return None
    x, y, fw, fh = max(f, key=lambda r: r[2] * r[3])
    return (x + fw / 2) / w, (y + fh * 0.4) / h, (y - fh * 0.28) / h, (y + fh * 1.1) / h     # + haut du crâne, menton (barbe)


def tete_a_l_ecran(v: tuple, dims: tuple) -> tuple:
    """(haut, bas) de ta tête en pixels dans le 9:16, au zoom le plus fort."""
    sw, sh = dims
    if not sw or not sh:
        return 290, 800
    nh = sh * max(W / sw, H / sh)
    ys = [y * nh - (nh - H) / 2 for y in v[2:4]]
    ancre = H * 0.36
    return tuple(min(y, ancre + 1.15 * (y - ancre)) if k == 0 else max(y, ancre + 1.15 * (y - ancre)) for k, y in enumerate(ys))


def place_titre(tete: tuple, haut: int) -> tuple:
    """(y, hauteur) du titre : jamais sur ta tête, jamais sous l'interface (15 % du haut), jamais sur les sous-titres."""
    if tete[0] - 290 >= haut:
        return 290, haut
    y = int(min(max(300, tete[1] + 14), BAS_TITRE - 120))
    return y, min(haut, BAS_TITRE - y)


TETE_MAX = 1150                    # au-delà, ton visage « déborde » de l'écran (tu es filmé en large ET de près)


def tete_geante(v: tuple, dims: tuple) -> bool:
    sw, sh = dims
    return bool(sw and sh) and (v[3] - v[2]) * sh * max(W / sw, H / sh) > TETE_MAX


def cadre_moi(path, p: dict, dims: tuple, dernier: list) -> str:
    """Filtre ffmpeg qui met TON VISAGE au milieu du 9:16 (filmé en large ou décentré), plein écran, sans déformer."""
    sw, sh = dims
    if not sw or not sh:
        return f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    v = visage(path, p["a"] + min(1.0, (p["b"] - p["a"]) / 2), sw, sh)
    if v:
        dernier[0] = v
    cx = dernier[0][0]
    if tete_geante(dernier[0], dims):   # la plus grande fenêtre où ta tête tient, sur fond flouté
        hf = int(max(960, min(H, TETE_MAX / (dernier[0][3] - dernier[0][2]))) / 2) * 2
        return _sur_fond(panneau_moi(dims, dernier[0], hf), (H - hf) // 3)
    k = max(W / sw, H / sh)
    nw, nh = int(round(sw * k / 2)) * 2, int(round(sh * k / 2)) * 2
    x = int(min(max(0, cx * nw - W / 2), nw - W))
    return f"scale={nw}:{nh},crop={W}:{H}:{x}:{(nh - H) // 2}"


def panneau_moi(dims: tuple, v: tuple, ph: int) -> str:
    """Toi dans la moitié basse de l'écran partagé (toute la largeur) : tête entière, un peu d'air au-dessus, jamais déformé."""
    sw, sh = dims if dims[0] and dims[1] else (W, H)
    k = max(W / sw, ph / sh)
    nw, nh = max(W, int(round(sw * k / 2)) * 2), max(ph, int(round(sh * k / 2)) * 2)
    x = int(min(max(0, v[0] * nw - W / 2), nw - W))
    tete = (v[3] - v[2]) * nh
    air = max(40.0, min(120.0, (ph - tete) * 0.45))
    y = int(min(max(0, v[2] * nh - air), nh - ph))
    return f"scale={nw}:{nh}:flags=bicubic,crop={W}:{ph}:{x}:{y},setsar=1"


def moi_ecoute(moi: Path, pauses: list, duree: float, filtre: str, ph: int, dur: float, work: Path, k: int):
    """Toi qui ÉCOUTES l'extrait, bouche fermée (ecoute.py) ; sinon une image fixe prise dans une de tes pauses."""
    from types import SimpleNamespace
    ctx = SimpleNamespace(src=Path(moi).resolve(), info={"duration": duree}, work=work, decor=None, full_chain=lambda z=1.0: filtre)
    t = None
    try:
        from .ecoute import Ecoute, best_frame, build
        e = Ecoute(ctx.src, work)
        c = build(ctx, e.pick(dur, 0.0), dur, work / f"ecoute-{k}.mp4", flou=False)      # Short : tu restes net
        if c:
            return _lire(c, 0.0, int(dur * FPS) + 2, f"scale={W}:{ph}", W, ph)
        t = best_frame(e.data(), 0.0)
    except Exception as x:  # noqa: BLE001 - jamais bloquant
        log.warning("toi qui écoutes : image fixe (%s)", str(x)[:100])
    if t is None:
        a, b = max(pauses, key=lambda p: p[1] - p[0]) if pauses else (0.2, 0.4)
        t = (a + b) / 2
    im = np.array(next(_lire(moi, max(0.0, t), 1, filtre, W, ph)))
    return iter(lambda: im, None)


def doux(img: np.ndarray, z: float, ay: float = 0.45) -> np.ndarray:
    """Zoom lent d'un panneau (taille inchangée)."""
    import cv2
    h, w = img.shape[:2]
    return cv2.warpAffine(img, np.float32([[z, 0, w / 2 * (1 - z)], [0, z, h * ay * (1 - z)]]), (w, h), flags=cv2.INTER_LINEAR)


def zone_textes(menton: int, coupe: int, haut: int) -> int:
    """y du bloc de textes à cheval sur la coupure de l'écran partagé, sous le menton de la vidéo si possible."""
    return int(min(max(menton + 8, coupe - haut + 30), coupe - haut + 170)) if menton else coupe - haut + 60


# ------------------------------------------------------------------ rendu
ECOUTE = {"fr": "ÉCOUTEZ ÇA", "ar": "اسمعوا هذا", "it": "ASCOLTATE", "en": "LISTEN TO THIS"}
def ecran_noir(path, duree: float, src_w: int, src_h: int) -> bool:
    """Objectif caché (chaîne arabe sans visage) : 5 images de ton enregistrement, toutes presque noires."""
    if not src_w or not src_h:
        return False
    lum = []
    for pc in (0.1, 0.3, 0.5, 0.7, 0.9):
        lum.append(float(next(_lire(path, duree * pc, 1, "scale=32:32", 32, 32)).mean()))
    return float(np.mean(lum)) < 25


Y_NOIR, H_NOIR = 0, 1400            # sans visage : fenêtre de la vidéo / du document (toute la largeur)


def _sur_fond(vf: str, y0: int) -> str:
    return (f"split[x][y];[x]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},scale=270:480,"
            f"boxblur=10:2,scale={W}:{H},eq=brightness=-0.24[bg];[y]{vf}[fg];[bg][fg]overlay=0:{y0}")


def fond_sans_visage(video: Path, wh: tuple, a: float, n: int, dv: float, vis: tuple | None = None):
    """À la place de ta caméra : la vidéo commentée SANS son, toute la largeur et cadrée sur les visages (jamais plein écran)."""
    f = cadrage.fenetre(*wh, W, H_NOIR, vis, 1100)
    a = a % max(0.5, dv - n / FPS - 0.2) if dv > n / FPS + 0.7 else 0.0
    return _lire(video, a, n, _sur_fond(cadrage.filtre(f), Y_NOIR + (H_NOIR - f["vh"]) // 2), W, H)


def fond_document(page: Path, n: int):
    """Sans visage et sans vidéo (PDF / photo) : la page entre deux citations, toute la largeur, lent défilement."""
    from PIL import ImageEnhance, ImageFilter
    with Image.open(page) as im:
        im = im.convert("RGB")
        k = max(W / im.width, H / im.height)
        bg = im.resize((int(im.width * k) + 1, int(im.height * k) + 1)).crop((0, 0, W, H)).filter(ImageFilter.GaussianBlur(28))
        bg = np.array(ImageEnhance.Brightness(bg).enhance(0.4))
        fg = np.array(im.resize((W, max(2, int(im.height * W / im.width))), Image.LANCZOS))
    h = min(H_NOIR, fg.shape[0])
    y0 = Y_NOIR + (H_NOIR - h) // 2
    for i in range(n):
        d = int(min(fg.shape[0] - h, i * 1.2))
        bg[y0:y0 + h] = fg[d:d + h]
        yield bg


def calque_drapeaux(codes: list) -> np.ndarray | None:
    """Drapeau(x) du pays traité (Shorts arabes), juste sous les sous-titres : jamais dessus (2 lignes comprises), jamais sur un visage."""
    if not codes:
        return None
    from .drapeaux import coller
    fond = Image.new("RGB", (W, 200), (0, 0, 0))
    larg = 170
    droite = (W + len(codes) * larg + (len(codes) - 1) * 16) // 2
    h = coller(fond, codes, droite, 24, larg)
    if not h:
        return None
    alpha = Image.new("L", (W, 200), 0)
    d = ImageDraw.Draw(alpha)
    d.rounded_rectangle((droite - len(codes) * (larg + 16) + 12, 20, droite + 4, 24 + h + 4), radius=13, fill=255)
    fond.putalpha(alpha)
    return np.asarray(fond)


def deja_sous_titree(video) -> bool:
    """Vidéo traduite par le prompteur : ses gros sous-titres sont déjà incrustés dans un bandeau en haut."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=comment", "-of", "csv=p=0", str(video)],
                       capture_output=True, text=True, timeout=120)
    return "sous-titres incrustés" in r.stdout


def probe_duree(path) -> float:
    from .util import probe
    return float(probe(path)["duration"])


def rendre(plans: list, mots: list, moi: Path, video: Path | None, video_wh: tuple, titre: str, source: str,
           sortie_muette: Path, docs: list | None = None, lang: str = "fr",
           noir: bool = False, pages: list | None = None, drapeaux: list | None = None,
           pauses: list | None = None) -> list:
    """Écrit la vidéo (sans son). docs : [(t0, t1, clip_document)]. Renvoie les instants des transitions (pour le son)."""
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
                            "-i", "-", "-c:v", "libx264", "-preset", os.environ.get("X264_PRESET", "veryfast"), "-crf", "19",
                            "-pix_fmt", "yuv420p", str(sortie_muette)], stdin=subprocess.PIPE)
    total = plans[-1]["t"] + plans[-1]["n"] / FPS
    grp = groupes(mots)
    # ▶ SANS VISAGE : après l'accroche, la vidéo commentée (ou la page) CONTINUE sous ta voix, puis cartes animées (cartes_short.py)
    cartes, k_carte = None, 0
    if noir and (video or pages):
        from . import cartes_short as K
        try:
            cartes, decoupes = K.Cartes(mots), K.repartir(plans, docs or [])
            plans = decoupes
        except Exception as x:  # noqa: BLE001 - jamais bloquant
            cartes = None
            log.warning("cartes animées impossibles (%s) : vidéo seule", str(x)[:120])
    cache: dict = {}
    bandeaux: dict = {}

    def bandeau_titre(gros: bool) -> tuple:
        if duo:                       # au-dessus du sous-titre, sur la coupure
            y, h = zone_textes(partage["menton"], partage["vh"], 216) - (100 if gros else 40), 160 if gros else 100
        else:
            y, h = place_titre((Y_NOIR, 1000) if noir else tete_a_l_ecran(dernier[0], dims), 290 if gros else 120)
        if (gros, h) not in bandeaux:                              # fond plein rouge (accroche), puis contour (rappel)
            bandeaux[(gros, h)] = image_bandeau(titre, 100, (214, 20, 32, 255), h) if gros else image_bandeau(titre, 50, (10, 10, 14, 200), h)
        return bandeaux[(gros, h)], y
    b_ecoute = image_bandeau(ECOUTE.get((lang or "fr")[:2], ECOUTE["fr"]), 70, (214, 20, 32, 255), 130).copy()
    b_coin = np.roll(image_bandeau(ECOUTE.get((lang or "fr")[:2], ECOUTE["fr"]), 46, (214, 20, 32, 255), 74), 0, axis=1)
    xs = np.flatnonzero(b_coin[:, :, 3].any(0))
    b_coin = np.roll(b_coin, 40 - int(xs[0]), axis=1) if len(xs) else b_coin          # en haut à gauche, à côté du visage
    b_source = image_bandeau(source[:60], 34, (10, 10, 14, 190), 90) if source else None
    docs = docs or []
    lecteurs_doc = {}
    drap = calque_drapeaux(drapeaux or [])
    dv = float(probe_duree(video)) if noir and video else 0.0
    curseur, k_page = 0.0, 0
    impacts, k_tr, k_zoom, gi, image_n, dernier_tr = [], 0, 0, 0, 0, 0.0
    t_cadre, suite, filtre_moi, place = 0.0, total, "", None
    # le Short s'ouvre sur l'extrait choc : le grand titre arrive avec ta 1re image (avant, « écoutez ça » occupe l'écran)
    fin_titre = next((p["t"] for p in plans if p["type"] == "moi"), 0.0) + 2.8
    vw, vh = video_wh
    vertical_v = vh > vw * 1.15 if vw else False
    st = bool(video) and deja_sous_titree(video)        # jamais deux couches de sous-titres, rien sur son bandeau
    from .util import probe
    info_m = probe(moi)
    dims, dernier = (info_m["w"], info_m["h"]), [(0.5, 0.36, 0.12, 0.42)]
    duree_m = float(info_m["duration"])
    # ÉCRAN PARTAGÉ pendant un extrait : la vidéo commentée en haut, toi qui écoutes en bas, bord à bord, sans aucun vide.
    # La hauteur de chacun dépend du contenu : visage serré → moitié / moitié ; plan large, plusieurs personnes ou texte →
    # la vidéo garde ce qu'il faut de largeur et tu prends le reste.
    partage, ecoute, vis_v = None, None, None
    if video:
        clips = [q for q in plans if q["type"] == "clip"]
        vis_v = cadrage.visages(video, min(q["a"] for q in clips), max(q["b"] for q in clips)) if clips else cadrage.visages(video)
        # vidéo verticale : partagée aussi dès qu'on y voit quelqu'un (ta présence = contenu transformé) ; sinon plein écran
        if not noir and (not vertical_v or (vis_v and not st)):
            partage = cadrage.fenetre(vw, vh, W, 960, vis_v, 800) if not st else \
                cadrage.fenetre(vw, vh, W, max(400, int(round(W * vh / vw / 2)) * 2), None)      # sous-titrée : rien de coupé
            v0 = next((v for v in (visage(moi, duree_m * x, *dims) for x in (0.2, 0.4, 0.6, 0.8)) if v), None)
            if v0:
                dernier[0] = v0
            log.info("écran partagé : vidéo %d px de haut, toi %d px (visages dans la vidéo : %s)", partage["vh"], H - partage["vh"],
                     "oui" if vis_v else "non")
    # filmé en large et de près : plein écran, ton visage serait géant → écran partagé aussi quand tu parles (vidéo en pause en haut)
    duo = partage is not None and tete_geante(dernier[0], dims)
    if duo:
        log.info("visage trop près pour le plein écran : écran partagé pendant toute la vidéo")
    hdoc = (docs[0][3] if docs and len(docs[0]) > 3 else 0)
    n_ec, pause_v = 0, None
    for ip, p in enumerate(plans):
        nouveau = ip == 0 or plans[ip - 1]["type"] != p["type"] or p.get("role") == "ouverture" \
            or plans[ip - 1].get("fond") != p.get("fond")
        # beaucoup de petites coupes (pauses retirées) : cadrage et fond ne changent qu'après ≥ 1,8 s, jamais de clignotement
        change = nouveau or p["t"] - t_cadre >= 1.8
        if change:
            t_cadre = p["t"]
            suite = next((q["t"] for q in plans[ip + 1:] if q["type"] != p["type"] or q["t"] - t_cadre >= 1.8), total)
        if p["type"] == "moi" and change:
            k_zoom += 1
        if nouveau or p["t"] - dernier_tr >= 3.6:          # jamais plus de quelques secondes sans un effet
            dernier_tr = p["t"]
            genre = TRANSITIONS[k_tr % len(TRANSITIONS)]
            k_tr += 1
            if p["t"] > 0.2:
                impacts.append(p["t"])
        else:
            genre = None
        carte = cartes is not None and p.get("fond") == "carte"
        if carte:
            k_carte += 1 if nouveau else 0
            flux = (cartes.image(p["t"] + q / FPS, k_carte) for q in range(p["n"]))
        elif p["type"] == "moi" and noir and video:
            if nouveau:
                bloc = 0.0                                         # durée de ce passage muet
                for q in plans[ip:]:
                    if q["type"] != "moi" or q.get("fond") != p.get("fond"):
                        break
                    bloc += q["n"] / FPS
                av = plans[ip - 1] if ip else None
                if av and av["type"] == "clip":                    # la vidéo CONTINUE là où l'extrait vient de s'arrêter
                    curseur = av["b"] if av["b"] + bloc <= dv - 0.1 else max(0.0, av["a"] - bloc)
                elif av:
                    curseur += 5.0
            flux = fond_sans_visage(video, video_wh, curseur, p["n"], dv, vis_v)
            curseur += p["n"] / FPS
        elif p["type"] == "moi" and noir and pages:
            k_page += 1 if change else 0
            flux = fond_document(pages[(k_page - 1) % len(pages)], p["n"])
        elif p["type"] == "moi" and duo:
            flux = _lire(moi, p["a"], p["n"], panneau_moi(dims, dernier[0], H - partage["vh"]), W, H - partage["vh"])
            if change or pause_v is None:
                q = next((q for q in plans[ip:] if q["type"] == "clip"), None) or next(q for q in reversed(plans) if q["type"] == "clip")
                pause_v = np.array(next(_lire(video, q["a"] + 0.6, 1, cadrage.filtre(partage), W, partage["vh"])))
        elif p["type"] == "moi":
            if change or not filtre_moi:
                filtre_moi = cadre_moi(moi, p, dims, dernier)
            flux = _lire(moi, p["a"], p["n"], filtre_moi, W, H)
        else:
            if vertical_v and partage is None and not (noir and vis_v and not st):
                # sous-titrée : aucun rognage (le bandeau du haut reste entier)
                vf = (f"split[x][y];[x]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},scale=270:480,boxblur=10:2,"
                      f"scale={W}:{H},eq=brightness=-0.22[bg];[y]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
                      f"[bg][fg]overlay=(W-w)/2:(H-h)/2" if st else
                      f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}")
                flux = _lire(video, p["a"], p["n"], vf, W, H)
            else:
                if noir:
                    f_ = cadrage.fenetre(vw, vh, W, H_NOIR, vis_v, 1100) if not st else cadrage.fenetre(vw, vh, W, int(round(W * vh / vw / 2)) * 2, None)
                    flux = _lire(video, p["a"], p["n"], _sur_fond(cadrage.filtre(f_), Y_NOIR + (H_NOIR - f_["vh"]) // 2), W, H)
                else:
                    flux = _lire(video, p["a"], p["n"], cadrage.filtre(partage), W, partage["vh"])
                    if nouveau or ecoute is None:
                        t_ec = p["t"]
                        fin_ec = next((q["t"] for q in plans[ip:] if q["type"] == "moi"), total)
                        hb = H - partage["vh"]
                        n_ec += 1
                        ecoute = moi_ecoute(moi, pauses or [], duree_m, panneau_moi(dims, dernier[0], hb), hb, fin_ec - t_ec + 0.5,
                                            sortie_muette.parent, n_ec)
        bas = None
        if hdoc and p["type"] == "moi" and not noir and any(d[0] < p["t"] + p["n"] / FPS and d[1] > p["t"] for d in docs):
            # document en haut, toi qui le lis en bas (mêmes images que ton plan, donc lèvres synchro)
            bas = _lire(moi, p["a"], p["n"], panneau_moi(dims, dernier[0], H - hdoc), W, H - hdoc)
        split = p["type"] == "clip" and partage is not None and not noir
        for k, src in enumerate(flux):
            t = p["t"] + k / FPS
            moi_bas = next(bas, None) if bas is not None else None
            if duo and p["type"] == "moi":
                src = np.vstack([doux(pause_v, 1.0 + 0.04 * min(1.0, (t - t_cadre) / 4)), src])
            if split:
                av = min(1.0, (t - t_ec) / max(0.5, fin_ec - t_ec))
                src = np.vstack([doux(src, 1.0 if st else 1.0 + 0.05 * av), doux(next(ecoute, src[:1]), 1.0 + 0.03 * av, 0.2)])
            zoom = ZOOMS[k_zoom % len(ZOOMS)] + 0.03 * min(1.0, (t - t_cadre) / max(0.5, suite - t_cadre)) if p["type"] == "moi" else 1.0 + 0.05 * k / max(1, p["n"])
            secousse = 0.0
            while gi + 1 < len(grp) and grp[gi + 1][0]["t0"] <= t + 0.02:
                gi += 1
            g = grp[gi] if grp else None
            if g and p["type"] == "moi" and 0 <= t - g[0]["t0"] < 0.2 and g[-1]["w"].endswith(("!", "?")):
                secousse = 14 * (1 - (t - g[0]["t0"]) / 0.2)
            zoom = 1.0 if duo else zoom
            img = cadrer(src, zoom, dx=secousse * np.sin(image_n * 2.4), dy=secousse * np.cos(image_n * 1.7)) \
                if (p["type"] == "moi" and not carte) or (vertical_v and not st and partage is None and not carte) else src.copy()
            doc = next((d for d in docs if d[0] <= t < d[1]), None)
            if doc:
                if doc[2] not in lecteurs_doc:
                    n_d = int(round((doc[1] - doc[0]) * FPS)) + 2
                    lecteurs_doc[doc[2]] = _lire(doc[2], 0.0, n_d, f"scale={W}:{H}", W, H)
                    impacts.append(doc[0])
                img = next(lecteurs_doc[doc[2]], img).copy()
                if moi_bas is not None:
                    img[hdoc:] = moi_bas
                img = transition(img, "zoom", int(round((t - doc[0]) * FPS)))
            elif genre:
                img = transition(img, genre, k)
            if img is src or not img.flags.writeable:
                img = img.copy()
            if not doc:                                            # le document affiche déjà son propre texte
                y_st = CAP_Y - 210
                if duo and p["type"] == "moi":
                    y_st = zone_textes(partage["menton"], partage["vh"], 216) + 216 - 75 - 210
                if split:
                    # à cheval sur la coupure : source (ou titre d'accroche au début) puis sous-titre ; « écoutez ça » en haut à gauche
                    ouvre = bool(titre) and t < 2.8
                    haut = (170 if ouvre else 66) + (0 if st else 150)
                    y_t = zone_textes(partage["menton"], partage["vh"], haut)
                    if ouvre:
                        if "ouv2" not in bandeaux:
                            bandeaux["ouv2"] = image_bandeau(titre, 78, (214, 20, 32, 255), 170)
                        poser(img, bandeaux["ouv2"], y_t, echelle=1.0 + 0.09 * max(0.0, 1 - t / 0.2))
                    elif b_source is not None:
                        poser(img, b_source, y_t - 12)
                    if not ouvre:
                        poser(img, b_coin, 292)
                    y_st = y_t + haut - 75 - 210
                elif p["type"] == "clip" and titre and t < 2.8 and not st:
                    # 1re seconde comprise SANS le son : le titre d'accroche est déjà là, sous la vidéo
                    if "ouv" not in bandeaux:
                        bandeaux["ouv"] = image_bandeau(titre, 92, (214, 20, 32, 255), 205)
                    poser(img, bandeaux["ouv"], 900, echelle=1.0 + 0.09 * max(0.0, 1 - t / 0.2))
                elif p["type"] == "clip" and noir and not st:
                    poser(img, b_coin, 292)
                    if b_source is not None:
                        poser(img, b_source, 990)
                elif p["type"] == "clip":
                    poser(img, b_ecoute, 1240 if st else 905)
                    if b_source is not None:
                        poser(img, b_source, 1350 if st else 1020)
                if not (st and p["type"] == "clip") and not carte and g and g[0]["t0"] - 0.05 <= t <= g[-1]["t1"] + 0.35 and g[0]["src"] == p["type"]:
                    actif = max(i for i, w in enumerate(g) if w["t0"] <= t + 0.05) if g[0]["t0"] <= t + 0.05 else 0
                    cle = (gi, actif)
                    if cle not in cache:
                        rtl = any("\u0600" <= c <= "\u06ff" for w in g for c in w["w"])
                        cache[cle] = image_sous_titre([w["w"] for w in g], actif, rtl, p["type"] == "clip", 1 if split or duo else 2)
                    age = t - g[0]["t0"]
                    poser(img, cache[cle], y_st, echelle=1.0 + 0.16 * max(0.0, 1 - age / 0.13))
            if titre and not doc and p["type"] == "moi":
                if change or k == 0 or place is None:
                    place = bandeau_titre(t < fin_titre)
                if t >= fin_titre and place[0].shape[0] > 120:
                    place = bandeau_titre(False)
                if t < fin_titre:
                    poser(img, place[0], place[1], echelle=1.0 + 0.09 * max(0.0, 1 - (t - fin_titre + 2.8) / 0.2),
                          alpha=min(1.0, (fin_titre - t) / 0.25))
                else:
                    poser(img, *place)
            if drap is not None:
                poser(img, drap, 1396)
            img[0:12, : int(W * min(1.0, t / total))] = (255, 214, 10)          # barre de progression
            enc.stdin.write(img.tobytes())
            image_n += 1
    enc.stdin.close()
    if enc.wait():
        raise RuntimeError("encodage du Short impossible")
    return impacts


def assembler(moi: Path, words: list, duree: float, data: dict, video: Path | None, inserts: list, out: Path, work: Path,
              pages_dir: Path | None = None, lang: str = "") -> dict:
    """Monte le Short complet dans `out`. Renvoie {"duree", "plans", "docs", "extraits"}."""
    work.mkdir(parents=True, exist_ok=True)
    yt = data.get("youtube") or {}
    titre = str(yt.get("accroche") or "").strip()
    doc_mode = str(data.get("mode") or "") == "document"
    ouv = []
    mots_video, wh, source = [], (0, 0), ""
    if not doc_mode and video:
        from .util import probe
        i = probe(video)
        wh = (i["w"], i["h"])
        dv = float(i["duration"])
        from .commentaire import ouvertures_sans_doublon
        ouv = [(max(0.0, o["start"]), min(dv, o["end"])) for o in ouvertures_sans_doublon(None, data)][:1]
        inserts = [(t, max(0.0, a), min(dv, b)) for t, a, b in inserts]
        mots_video = data.get("transcription") or []
        source = str(yt.get("source") or "")
    pauses = pauses_du_son(moi)
    plans = plan_montage(words, duree, inserts, ouv, pauses, pauses_du_son(video) if video else [])
    if not plans:
        raise RuntimeError("aucune parole dans ta vidéo")
    mots = mots_de_sortie(plans, words, mots_video)
    docs = []
    if doc_mode and pages_dir:
        from . import document as D
        from .util import probe as _p
        evs = D.evenements(data, [{"w": m["w"], "t0": m["t0"], "t1": m["t1"]} for m in mots],
                           plans[-1]["t"] + plans[-1]["n"] / FPS)
        pages = {p["n"]: pages_dir / p["image"] for p in data.get("pages") or []}
        sc = D.Scene(W, H)
        # Short : rien d'important dans les 15 % du haut, les 25 % du bas ni sous les boutons de droite
        # la page remplit la largeur ; toi en train de la lire en dessous (écran partagé), sauf objectif caché
        i_m = _p(moi)
        seul = ecran_noir(moi, duree, i_m["w"], i_m["h"])
        sc.tete, sc.entete_max, sc.plein, hd = (54, 292), 860, True, 0 if seul else 1040
        if seul:
            sc.vue, sc.bande, sc.fs = (0, 200, W, 940), (120, 1185, 840, 250), 66
        else:
            sc.vue, sc.bande, sc.fs = (0, 200, W, 740), (120, 830, 840, 210), 62
        et = D.ETIQUETTES.get((data.get("langue") or "fr")[:2], D.ETIQUETTES["fr"])
        for k, e in enumerate(evs):
            img = pages.get(e["page"])
            if not img or not img.exists():
                continue
            clip = work / f"short-doc-{k:02d}.mp4"
            try:
                D.rendre_evenement(e, D.Page(img, sc), sc, data.get("document") or {}, clip, k, et)
                docs.append((e["debut"], e["fin"], clip, hd))
            except Exception as x:  # noqa: BLE001
                log.warning("affichage du document %d non rendu : %s", k, str(x)[:160])
    from .util import probe as _p2
    m = _p2(moi)
    noir = ecran_noir(moi, duree, m["w"], m["h"])
    pages_noir = []
    if noir and doc_mode and pages_dir:
        pages_noir = [pages_dir / p["image"] for p in data.get("pages") or [] if (pages_dir / p["image"]).exists()]
    if noir and not (video or pages_noir):
        raise RuntimeError("écran noir et rien à montrer (ni vidéo commentée, ni page du document)")
    codes = []
    langue = str(data.get("langue") or lang or "fr")[:2]
    if langue == "ar":                                             # Short arabe : drapeau du pays traité
        from .drapeaux import pays_de
        codes = pays_de(titre, str(yt.get("titre") or ""), str(yt.get("description") or ""),
                        " ".join(str(t) for t in yt.get("tags") or []), " ".join(w["w"] for w in words))
    muette = work / "short-muet.mp4"
    impacts = rendre(plans, mots, moi, video, wh, titre, source, muette, docs, langue, noir, pages_noir, codes, pauses)
    son = work / "short-son.wav"
    bande_son(plans, moi, video, son, impacts)
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(muette), "-i", str(son), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest", str(out)], check=True)
    from .son_short import normaliser
    log.info(normaliser(out))
    return {"noir": noir, "duree": plans[-1]["t"] + plans[-1]["n"] / FPS, "plans": len(plans), "docs": len(docs),
            "extraits": sum(1 for p in plans if p.get("role") == "extrait")}


# ------------------------------------------------------------------ branché dans le montage
def monter(data: dict, src: Path, info: dict, words: list, sents: list, att_dir: Path, lang: str, outd: Path, work: Path,
           pages_dir: Path) -> int:
    """Appelé par montage.__main__ quand la liste demande un Short : produit montage-final.mp4, miniature, PLAN.md."""
    from .assets import list_attachments
    from .commentaire import attribuer, video_commentee
    # bruits sans parole (chaise, souris, porte, moto…) : les mots étirés par-dessus sont recalés, le bruit saute
    from .parole import caler_mots, fiables, zones_vides
    caler_mots(words, fiables(words, zones_vides(src)))
    from .keywords import find_occurrences, instant_annonce, vraies_annonces
    video, inserts, oublies = None, [], []
    if str(data.get("mode") or "") != "document":
        from .util import probe
        att = list_attachments(att_dir)
        for x in att:
            if x["kind"] == "video":
                x["duration"] = probe(x["path"])["duration"]
        x = video_commentee(att, data)
        if not x:
            raise SystemExit(f"Short : la vidéo commentée « {data.get('video')} » est introuvable (montage-joints).")
        video = Path(x["path"])
        passages = sorted(data.get("passages") or [], key=lambda p: float(p["start"]))
        for o, p, _ in attribuer(vraies_annonces(find_occurrences(words), words, [], len(passages)), words, passages):
            if p is not None:
                t = float(words[o["w1"]]["t1"]) + 0.15 if o["short"] else instant_annonce(words, [], o)[0]
                inserts.append((t, float(p["start"]), float(p["end"])))
        oublies = len(passages) - len(inserts)
    outd.mkdir(parents=True, exist_ok=True)
    final = outd / "montage-final.mp4"
    r = assembler(src, words, float(info["duration"]), data, video, inserts, final, work / "short", pages_dir, lang)
    (outd / "short.rendu").write_text("1")             # le document y est déjà affiché : pas de 2e passage
    yt = data.get("youtube") or {}
    titre = str(yt.get("titre") or yt.get("accroche") or "Le NON").strip()[:95]
    tags = ", ".join(str(t) for t in (yt.get("tags") or [])[:25])
    ok = r["duree"] <= MAX_S and (r["docs"] > 0 if str(data.get("mode") or "") == "document" else not oublies)
    if r["duree"] <= MAX_S:
        (outd / "short.flag").write_text("1")
    notes = []
    if r["duree"] > MAX_S:
        notes.append(f"⚠ {r['duree']:.0f} s : trop long pour un Short (3 min au plus) — publié comme une vidéo verticale")
    if 55 < r["duree"] <= MAX_S:
        notes.append(f"⚠ {r['duree']:.0f} s : au-delà des 55 s visées (publié quand même)")
    if oublies:
        notes.append(f"⚠ {oublies} extrait(s) non placé(s) : dis bien « écoutez ça » à chaque fois")
    if str(data.get("mode") or "") == "document" and not r["docs"]:
        notes.append("⚠ aucune citation du document retrouvée dans ta voix : le document n'est pas affiché")
    try:
        if r["noir"]:                  # sans visage : image tirée du Short lui-même (jamais un écran noir)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", str(final), "-frames:v", "1", "-q:v", "2",
                            str(outd / "miniature.jpg")], check=True)
            raise StopIteration
        from . import miniature as MI
        MI.make(outd / "miniature.jpg", work / "short" / "mini", lang, str(yt.get("accroche") or titre), src,
                [w["t1"] + 0.05 for w in words[:: max(1, len(words) // 12)]], None, None)
    except StopIteration:
        pass
    except Exception as e:  # noqa: BLE001
        log.warning("miniature du Short non faite : %s", e)
    plan = [f"# {'✅ PRÊT À PUBLIER' if ok else '⚠ À VÉRIFIER AVANT DE PUBLIER'}", "",
            f"## Short commentaire — {r['duree']:.0f} s · {r['plans']} plans · {r['extraits']} extrait(s) · {r['docs']} affichage(s) du document",
            *[f"- {n}" for n in notes], "", "## Pour YouTube", f"**Titre conseillé** : {titre}", f"**Langue** : {lang}",
            f"**Mots-clés YouTube** : {tags}", "", str(yt.get("description") or titre).strip(), ""]
    (outd / "PLAN.md").write_text("\n".join(plan), encoding="utf-8")
    (outd / "plan.json").write_text(json.dumps({"title": titre, "format": "short", "duration": r["duree"], "tags": yt.get("tags") or [],
                                               "description": yt.get("description") or ""}, ensure_ascii=False), encoding="utf-8")
    log.info("Short : %.0f s, %d plans, %d extrait(s), %d affichage(s) du document", r["duree"], r["plans"], r["extraits"], r["docs"])
    return 0
