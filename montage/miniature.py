"""Miniature YouTube (1280 x 720) fabriquée avec le montage — AUCUNE demande d'IA en plus.

Le texte (2 à 4 mots) et le moment où tu es le plus expressif viennent de la MÊME réponse de l'IA que le titre et la
description (plan éditorial) : zéro requête supplémentaire, tes quotas ne bougent pas.

  - fr / it / en : TOI, image tirée de ta propre vidéo (visage net, yeux ouverts, au moment le plus fort), à droite,
    telle quelle (pas de contour, pas de retouche de forme) + à gauche l'image du sujet (passage choc de la vidéo
    jointe / commentée, sinon ta photo jointe, sinon une photo de la vidéo) assombrie + texte choc.
  - ar (Gulf think-tank) : JAMAIS ta photo — image du sujet en plein cadre + texte arabe.
  - logo : seulement celui de la chaîne de la langue de la vidéo (jamais celui d'une autre langue).
Jamais bloquant : au moindre souci, pas de miniature (le montage n'est pas touché)."""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from . import config as C
from .panels import _font, _kw, _shape, has_rtl, wrap

log = logging.getLogger("montage.miniature")
W, H = 1280, 720


def _frame(video: Path, t: float, dest: Path) -> Path | None:
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, t):.2f}", "-i", str(video), "-frames:v", "1",
                        "-q:v", "2", str(dest)], capture_output=True, timeout=60)
    except (subprocess.SubprocessError, OSError):
        return None
    return dest if dest.exists() and dest.stat().st_size > 2000 else None


def _face_score(path: Path):
    """(score, boîte du visage) — visage le plus grand, net, avec les 2 yeux ouverts de préférence."""
    import cv2
    img = cv2.imread(str(path))
    if img is None:
        return -1.0, None
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    cas = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    faces = cas.detectMultiScale(g, 1.1, 6, minSize=(max(60, g.shape[0] // 10),) * 2)
    if len(faces) == 0:
        return -1.0, None
    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
    roi = g[y:y + h, x:x + w]
    sharp = float(cv2.Laplacian(roi, cv2.CV_64F).var())
    eyes = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_eye.xml").detectMultiScale(
        roi[: h * 6 // 10], 1.1, 5, minSize=(w // 10, w // 10))
    score = min(sharp, 400.0) / 400.0 + (1.0 if len(eyes) >= 2 else 0.0) + 0.3 * (w / g.shape[1])
    return score, (int(x), int(y), int(w), int(h))


def _best_me(src: Path, times: list, work: Path):
    best = (-1.0, None, None)
    for k, t in enumerate(times[:18]):
        f = _frame(src, t, work / f"moi_{k}.jpg")
        if not f:
            continue
        sc, box = _face_score(f)
        if sc > best[0]:
            best = (sc, f, box)
    return best[1], best[2]


def _cover(im: Image.Image, w: int, h: int) -> Image.Image:
    return ImageOps.fit(im.convert("RGB"), (w, h), Image.LANCZOS, centering=(0.5, 0.4))


def _text(d: ImageDraw.ImageDraw, text: str, box, rtl_ok: bool) -> None:
    x0, y0, bw, bh = box
    text = text if has_rtl(text) else text.upper()
    for size in range(160, 54, -4):
        f = _font("sans", size, True, text)
        lines = wrap(d, text, f, bw)
        if len(lines) <= 3 and len(lines) * size * 1.08 <= bh:
            break
    y = y0 + (bh - len(lines) * size * 1.08) / 2
    for i, ln in enumerate(lines):
        lw = d.textlength(_shape(ln), font=f, **_kw(ln))
        x = x0 + bw - lw if (has_rtl(ln) and rtl_ok) else x0
        col = C.GOLD_HI if i == len(lines) - 1 and len(lines) > 1 else (255, 255, 255)
        d.text((x + 6, y + 8), _shape(ln), font=f, fill=(0, 0, 0), **_kw(ln))          # ombre
        d.text((x, y), _shape(ln), font=f, fill=col, stroke_width=max(4, size // 18), stroke_fill=(0, 0, 0), **_kw(ln))
        y += size * 1.08


def make(out_path: Path, work: Path, lang: str, text: str, src: Path | None, me_times: list,
         subject: Image.Image | None, logo: Image.Image | None) -> str:
    """Fabrique la miniature. Renvoie une phrase pour PLAN.md (commence par ⚠ si rien n'a été fait)."""
    work.mkdir(parents=True, exist_ok=True)
    text = " ".join((text or "").split())
    if not text:
        return "⚠ miniature non faite : pas de texte (l'IA n'a pas répondu)"
    canvas = Image.new("RGB", (W, H), C.NAVY_DEEP)
    if subject is not None:
        canvas.paste(_cover(subject, W, H).filter(ImageFilter.GaussianBlur(1.2)), (0, 0))
    me = None
    if lang != "ar" and src is not None:
        f, box = _best_me(src, me_times, work)
        if f is not None:
            im = Image.open(f).convert("RGB")
            x, y, w, h = box
            ch = min(im.height, int(h * 2.7))                       # tête + haut des épaules (visage bien grand)
            cw = min(im.width, int(ch * 0.82))
            cx, cy = x + w // 2, y + int(h * 1.0)
            l = max(0, min(im.width - cw, cx - cw // 2))
            t = max(0, min(im.height - ch, cy - ch // 2))
            me = im.crop((l, t, l + cw, t + ch))
            me = me.resize((int(me.width * H / me.height), H), Image.LANCZOS)
    rtl = lang == "ar"
    # assombrir côté texte : lisible sur n'importe quelle image
    shade = Image.new("L", (W, H), 0)
    sd = ImageDraw.Draw(shade)
    for xx in range(W):
        k = xx / W if not rtl else 1 - xx / W
        sd.line([(xx, 0), (xx, H)], fill=int(215 - 120 * k) if subject is not None else 0)
    canvas = Image.composite(Image.new("RGB", (W, H), (5, 8, 18)), canvas, shade)
    text_box = (60, 70, W - 120, H - 140)
    if me is not None:
        mw = min(me.width, int(W * 0.5))
        me = me.crop(((me.width - mw) // 2, 0, (me.width - mw) // 2 + mw, H))
        m = Image.new("L", (mw, H), 255)
        md = ImageDraw.Draw(m)
        for xx in range(min(90, mw)):                               # fondu doux à gauche (aucun contour tracé)
            md.line([(xx, 0), (xx, H)], fill=int(255 * xx / 90))
        canvas.paste(me, (W - mw, 0), m)
        text_box = (50, 60, W - mw - 70, H - 120)
    if logo is not None:   # en haut à gauche (en bas à droite, YouTube affiche la durée)
        lg = logo.convert("RGBA")
        lg.thumbnail((104, 104), Image.LANCZOS)
        canvas.paste(lg, (28, 24), lg)
        x0, y0, bw, bh = text_box
        text_box = (x0, max(y0, 24 + lg.height + 16), bw, y0 + bh - max(y0, 24 + lg.height + 16))
    d = ImageDraw.Draw(canvas)
    _text(d, text, text_box, rtl)
    canvas.save(out_path, "JPEG", quality=92)
    who = "toi + " if me is not None else ""
    what = "image du sujet" if subject is not None else "fond uni"
    note = f"miniature 1280×720 ({who}{what}) — texte « {text} »"
    if lang != "ar" and me is None:
        note += " — ⚠ ton visage n'a pas été trouvé net dans la vidéo"
    return note
