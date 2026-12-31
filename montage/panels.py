"""Dessin des éléments graphiques (Pillow) : cadre arrondi de l'auteur, ombres, cartes photo / article / chiffre /
citation. Style « magazine » sobre : papier crème, bleu nuit, filet or. L'arabe est écrit de droite à gauche."""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, features

from . import config as C

log = logging.getLogger("montage.panels")
RAQM = features.check("raqm")
AR_RE = re.compile(r"[֐-ࣿיִ-ﻼ]")


def has_rtl(s: str) -> bool:
    return bool(AR_RE.search(s or ""))


_CMAP: dict = {}


def _manque(path: str, text: str) -> int:
    """Nombre de caractères du texte ABSENTS de la police (ils s'afficheraient en carrés « □ »)."""
    if not text or not path:
        return 0
    try:
        if path not in _CMAP:
            from fontTools.ttLib import TTFont
            _CMAP[path] = set(TTFont(path, lazy=True, fontNumber=0).getBestCmap())
        cm = _CMAP[path]
    except Exception:  # noqa: BLE001 — fontTools absent ou police illisible : on garde la police
        return 0
    return sum(1 for ch in set(text) if not ch.isspace() and ord(ch) >= 0x20 and not (0x200B <= ord(ch) <= 0x200F or 0x202A <= ord(ch) <= 0x202E or 0x2060 <= ord(ch) <= 0x206F) and ord(ch) not in cm)


def _font(kind: str, size: int, bold: bool = True, text: str = "") -> ImageFont.FreeTypeFont:
    if has_rtl(text):
        kind = {"serif": "serif_ar", "sans": "sans_ar"}.get(kind, kind)
    p = C.font_file(kind, bold) or C.font_file("sans", True)
    if text and _manque(p, text):
        # texte MIXTE (arabe + latin : « صورة : aa.com.tr », « … », un nom de site) : les polices arabes n'ont pas les
        # lettres latines → carrés. On prend la première police qui a TOUS les caractères (DejaVu : arabe + latin).
        cands = [C.font_file("sans_ar" if kind.endswith("_ar") else "sans_ar", bold), C.font_file("sans", bold),
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"]
        for q in cands:
            if q and os.path.exists(q) and not _manque(q, text):
                p = q
                break
    try:
        return ImageFont.truetype(p, size, layout_engine=ImageFont.Layout.RAQM if RAQM else ImageFont.Layout.BASIC)
    except (OSError, TypeError):
        return ImageFont.load_default()


def _shape(s: str) -> str:
    """Sans moteur RAQM, l'arabe doit être « reformé » à la main (lettres liées, ordre visuel)."""
    if RAQM or not has_rtl(s):
        return s
    try:
        import arabic_reshaper
        try:
            from bidi import get_display
        except ImportError:
            from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(s))
    except ImportError:
        return s


def _kw(s: str) -> dict:
    return {"direction": "rtl"} if (RAQM and has_rtl(s)) else {}


def tw(d: ImageDraw.ImageDraw, s: str, f) -> float:
    return d.textlength(_shape(s), font=f, **_kw(s))


def wrap(d, text: str, f, maxw: int) -> list[str]:
    # un nombre et son unité ne sont jamais coupés en deux lignes (01/01/2027 : « +1 000 / 000 $ »)
    text = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))", "\u00a0", text)
    text = re.sub(r"(?<=\d)[ \u202f](?=(?:[$€£%]|°C?|k€|M€|Md€)(?!\w))", "\u00a0", text)
    words, lines, cur = [w for w in re.split(r"[ \t\r\n\u202f]+", text) if w], [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if tw(d, t, f) <= maxw or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def fit(d, text: str, kind: str, maxw: int, maxh: int, start: int, minimum: int, max_lines: int, spacing=1.18):
    """Plus grande taille de police pour que le texte tienne dans la boîte."""
    for size in range(start, minimum - 1, -2):
        f = _font(kind, size, True, text)
        lines = wrap(d, text, f, maxw)
        # un mot plus large que la carte ne se coupe pas : police plus petite (31/12/2026 : « Montesquieu » coupé des deux côtés)
        if len(lines) <= max_lines and len(lines) * size * spacing <= maxh and all(tw(d, x, f) <= maxw for x in lines):
            return f, lines, size
    size = minimum
    while size > 18 and any(tw(d, w, _font(kind, size, True, text)) > maxw for w in wrap(d, text, _font(kind, size, True, text), 1)):
        size -= 2                                              # mot interminable : encore plus petit, jamais coupé
    minimum = size
    f = _font(kind, minimum, True, text)
    toutes = wrap(d, text, f, maxw)
    lines = toutes[:max_lines]
    if lines and len(toutes) > max_lines:
        el = "…" if not _manque(getattr(f, "path", ""), "…") else "..."   # polices arabes : pas de « … » → carré
        lines[-1] = lines[-1].rstrip(" ,.;:") + el
    return f, lines, minimum


def draw_lines(d, lines, f, size, box, fill, align="left", spacing=1.18, valign="top"):
    x0, y0, w, h = box
    total = len(lines) * size * spacing
    y = y0 if valign == "top" else (y0 + (h - total) / 2 if valign == "middle" else y0 + h - total)
    f0 = f
    for ln in lines:
        lw, f = tw(d, ln, f0), f0
        if lw > w + 1 and hasattr(f0, "font_variant"):       # dernier garde-fou, pour TOUTES les cartes : la ligne est réduite, jamais coupée
            f = f0.font_variant(size=max(12, int(f0.size * w / lw)))
            lw = tw(d, ln, f)
        rtl = has_rtl(ln)
        al = "right" if (rtl and align == "left") else align
        x = x0 if al == "left" else (x0 + w - lw if al == "right" else x0 + (w - lw) / 2)
        d.text((x, y), _shape(ln), font=f, fill=fill, **_kw(ln))
        y += size * spacing
    return y


def rounded_mask(w: int, h: int, r: int) -> Image.Image:
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w - 1, h - 1), r, fill=255)
    return m


def shadow(w: int, h: int, r: int, pad: int = C.SHADOW_PAD, strength: int = 150, dy: int = 14) -> Image.Image:
    im = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    a = Image.new("L", im.size, 0)
    ImageDraw.Draw(a).rounded_rectangle((pad, pad + dy, pad + w, pad + h + dy), r, fill=strength)
    a = a.filter(ImageFilter.GaussianBlur(pad / 2.4))
    im.putalpha(a)
    return im


# ---------------- cadre de l'auteur (masque arrondi + ombre + filet) ----------------
def card_layers(w: int, h: int, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    p = {"mask": out / f"card_mask_{w}x{h}.png", "under": out / f"card_under_{w}x{h}.png",
         "over": out / f"card_over_{w}x{h}.png"}
    if not p["mask"].exists():
        rounded_mask(w, h, C.CARD_RADIUS).save(p["mask"])
        shadow(w, h, C.CARD_RADIUS, strength=170).save(p["under"])
        ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(ov).rounded_rectangle((1, 1, w - 2, h - 2), C.CARD_RADIUS, outline=C.CREAM + (235,), width=4)
        ov.save(p["over"])
    return p


# ---------------- cartes « média » à côté de l'auteur ----------------
def _cover(img: Image.Image, w: int, h: int, anchor_y: float = 0.35) -> Image.Image:
    img = ImageOps.exif_transpose(img).convert("RGB")
    sc = max(w / img.width, h / img.height)
    nw, nh = max(w, int(img.width * sc + 0.5)), max(h, int(img.height * sc + 0.5))
    img = img.resize((nw, nh), Image.LANCZOS)
    x = (nw - w) // 2
    y = int((nh - h) * anchor_y)
    return img.crop((x, y, x + w, y + h))


def cadrer_visage(img: Image.Image, w: int, h: int) -> Image.Image:
    """Photo d'une PERSONNE : le visage entier, en haut au milieu du cadre (31/12/2026 : tête coupée, on ne voyait qu'une robe).
    Photo en pied → on se rapproche ; deux personnes → les deux visages. Aucun visage mesuré → cadrage habituel, sans couper le haut."""
    img = ImageOps.exif_transpose(img).convert("RGB")
    try:
        import numpy as np
        from .cadrage import _detecteur
        f = [tuple(float(v) for v in x[:4]) for x in _detecteur()(np.asarray(img)[:, :, ::-1].copy())]
    except Exception:  # noqa: BLE001
        f = []
    if not f:
        return _cover(img, w, h, 0.0 if img.height > img.width else 0.15)
    g = max(x[2] for x in f)
    f = [x for x in f if x[2] >= 0.6 * g]
    if len(f) > 2:                                             # foule : la personne au premier plan
        f = [max(f, key=lambda x: x[2])]
    x0, y0 = min(x[0] for x in f), min(x[1] for x in f)
    x1, y1 = max(x[0] + x[2] for x in f), max(x[1] + x[3] for x in f)
    r, W, H = w / h, img.width, img.height
    # fenêtre : tête + épaules ; assez large pour rester nette, jamais plus grande que la photo
    cw = max((x1 - x0) + 1.9 * g, ((y1 - y0) + 1.5 * g) * r, min(W, 0.36 * w))
    cw = min(cw, W, H * r)
    ch = cw / r
    cx, haut = (x0 + x1) / 2, y0 - max(0.45 * g, 0.16 * ch)
    if haut + ch < y1 + 0.2 * g:
        haut = y1 + 0.2 * g - ch
    x, y = min(max(0, cx - cw / 2), W - cw), min(max(0, haut), H - ch)
    return img.crop((int(x), int(y), int(x + cw), int(y + ch))).resize((w, h), Image.LANCZOS)


def utile(img: Image.Image, zone=None) -> Image.Image:
    """Capture d'écran → seulement le contenu dont on parle. zone = [g, h, d, b] en % (vue par l'IA : tweet, article,
    chiffre… sans barre d'état, navigation, barre d'adresse, menus, pubs). Sans zone, une capture de TÉLÉPHONE (très
    haute) perd au moins sa barre d'état (haut) et sa barre de navigation (bas). Jamais rogné à moins de 15 % de l'image."""
    try:
        img = ImageOps.exif_transpose(img)
        W, H = img.size
        if zone:
            g, h, d, b = zone
            m = 1.5                                            # petite marge : jamais une lettre coupée
            box = (int(W * max(0, g - m) / 100), int(H * max(0, h - m) / 100),
                   int(W * min(100, d + m) / 100), int(H * min(100, b + m) / 100))
            if box[2] - box[0] > W * 0.25 and box[3] - box[1] > H * 0.15:
                return img.crop(box)
        if H / max(1, W) >= 1.85 and W >= 600:                  # capture de téléphone en entier
            return img.crop((0, int(H * 0.045), W, int(H * 0.955)))
    except Exception:  # noqa: BLE001
        pass
    return img


def _contain_on_blur(img: Image.Image, w: int, h: int) -> Image.Image:
    """Image entière (sans la rogner) posée sur une version floutée d'elle-même (logos, captures d'écran, documents)."""
    img = ImageOps.exif_transpose(img).convert("RGB")
    bg = _cover(img, w, h, 0.5).filter(ImageFilter.GaussianBlur(28))
    bg = Image.blend(bg, Image.new("RGB", bg.size, C.NAVY), 0.35)
    sc = min(w / img.width, h / img.height)
    im = img.resize((max(1, int(img.width * sc)), max(1, int(img.height * sc))), Image.LANCZOS)
    bg.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
    return bg


def _base(pw: int, ph: int, color, hole=None, hole_r: int = 18) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    P = C.SHADOW_PAD
    im = shadow(pw, ph, C.PANEL_RADIUS, strength=160)
    card = Image.new("RGBA", (pw, ph), color + (255,))
    m = rounded_mask(pw, ph, C.PANEL_RADIUS)
    if hole:
        hx, hy, hw, hh = hole
        hm = Image.new("L", (pw, ph), 255)
        ImageDraw.Draw(hm).rounded_rectangle((hx, hy, hx + hw - 1, hy + hh - 1), hole_r, fill=0)
        m = Image.composite(m, Image.new("L", (pw, ph), 0), hm)
    card.putalpha(m)
    im.alpha_composite(card, (P, P))
    if hole:   # la fenêtre de la photo est VRAIMENT transparente : l'ombre de la carte ne l'assombrit plus
        hx, hy, hw, hh = hole
        a = im.getchannel("A")
        ImageDraw.Draw(a).rounded_rectangle((P + hx, P + hy, P + hx + hw - 1, P + hy + hh - 1), hole_r, fill=0)
        im.putalpha(a)
    return im, ImageDraw.Draw(im)


def render_panel(kind: str, pw: int, ph: int, data: dict, out: Path, name: str) -> dict:
    """Retourne {"frame": png (carte + ombre, trou transparent), "photo": png ou None, "hole": (x,y,w,h) dans le png,
    "size": (w,h) du png}. La photo est animée (lent travelling) par ffmpeg derrière le trou du cadre."""
    out.mkdir(parents=True, exist_ok=True)
    P = C.SHADOW_PAD
    if kind == "article":      # langue de la vidéo, sur le sujet, récent — sinon la carte n'existe pas
        from .presse_carte import controle
        controle(data)
    img = data.get("image")
    label, sub, credit = data.get("label", ""), data.get("sublabel", ""), data.get("credit", "")
    photo = None
    hole = None
    if kind == "outro":   # carte de fin : logo animé + UNE phrase forte sur le sujet + bouton « S'ABONNER », sur bleu nuit
        logo = data.get("logo")
        m = 56
        if logo is not None:
            ls = int(min(pw * 0.30, ph * 0.30))
            hole = ((pw - ls) // 2, int(ph * 0.05), ls, ls)
            im, d = _base(pw, ph, C.NAVY, hole=hole, hole_r=ls // 2)   # fenêtre ronde : aucun carré visible
            ty = hole[1] + ls + 30
            lg = logo.convert("RGBA").copy()
            lg.thumbnail((ls * 2 - 8, ls * 2 - 8), Image.LANCZOS)
            photo = Image.new("RGB", (ls * 2, ls * 2), C.NAVY)
            photo.paste(lg, ((ls * 2 - lg.width) // 2, (ls * 2 - lg.height) // 2), lg)
        else:
            im, d = _base(pw, ph, C.NAVY)
            ty = int(ph * 0.18)
        bh = int(ph * 0.125)                                     # bouton rouge, comme sur YouTube : compris sans être lu
        by = ph - int(ph * 0.07) - bh
        avail = by - ty - int(ph * 0.05)
        f, lines, size = fit(d, data.get("text", ""), "serif", pw - 2 * m, avail, 100, 44, 4, 1.12)
        draw_lines(d, lines, f, size, (P + m, P + ty, pw - 2 * m, avail), C.CREAM, align="center", spacing=1.12, valign="middle")
        if sub:
            fb, lb, sb = fit(d, sub, "sans", int(pw * 0.62), int(bh * 0.62), int(bh * 0.5), 24, 1)
            lw, cl = tw(d, lb[0], fb), int(bh * 0.42)
            bw = int(lw + cl + bh * 1.05)
            bx = P + (pw - bw) // 2
            d.rounded_rectangle((bx, P + by, bx + bw, P + by + bh), bh // 2, fill=(214, 20, 24))
            rtl = has_rtl(sub)
            tx = bx + int(bh * 0.38) + (0 if rtl else cl + int(bh * 0.2))
            draw_lines(d, lb, fb, sb, (tx, P + by + (bh - sb * 1.18) / 2 - sb * (0.24 if rtl else 0.05), lw + 4, sb * 1.2), (255, 255, 255))
            kx, ky = (bx + bw - int(bh * 0.4) - cl if rtl else bx + int(bh * 0.4)), P + by + (bh - cl) / 2       # cloche dessinée
            b_ = (255, 255, 255)
            d.pieslice((kx + cl * .14, ky, kx + cl * .86, ky + cl * .8), 180, 360, fill=b_)
            d.rectangle((kx + cl * .14, ky + cl * .38, kx + cl * .86, ky + cl * .74), fill=b_)
            d.rounded_rectangle((kx, ky + cl * .70, kx + cl, ky + cl * .82), 3, fill=b_)
            d.ellipse((kx + cl * .38, ky + cl * .80, kx + cl * .62, ky + cl * 1.02), fill=b_)
    elif kind == "figure":
        im, d = _base(pw, ph, C.NAVY)
        m = 64
        f, lines, size = fit(d, data.get("text", ""), "serif", pw - 2 * m, int(ph * 0.48), 190, 60, 3, 1.08)
        y_end = draw_lines(d, lines, f, size, (P + m, P + int(ph * 0.16), pw - 2 * m, int(ph * 0.48)), C.GOLD,
                           align="center", spacing=1.08, valign="middle")
        y_end += int(size * (0.45 if has_rtl(data.get("text", "")) else 0.22))   # le filet passe SOUS les chiffres (jamais à travers)
        d.rectangle((P + pw / 2 - 60, y_end + 26, P + pw / 2 + 60, y_end + 31), fill=C.GOLD)
        if label:
            f2, l2, s2 = fit(d, label, "sans", pw - 2 * m, int(ph * 0.2), 52, 36, 2)
            yy = draw_lines(d, l2, f2, s2, (P + m, y_end + 60, pw - 2 * m, int(ph * 0.2)), C.CREAM, align="center")
        else:
            yy = y_end + 60
        if sub:
            f3, l3, s3 = fit(d, sub, "sans", pw - 2 * m, int(ph * 0.14), 38, 30, 2)
            draw_lines(d, l3, f3, s3, (P + m, yy + 10, pw - 2 * m, int(ph * 0.12)), (222, 226, 236), align="center")
    elif kind == "quote":
        im, d = _base(pw, ph, C.PAPER)
        m = 70
        text = data.get("text", "")
        fq = _font("serif", 220, True, "«")
        rtl = has_rtl(text)
        d.text((P + (pw - m - 110 if rtl else m - 20), P + 10), "”" if rtl else "“", font=fq, fill=C.GOLD)
        f, lines, size = fit(d, text, "serif", pw - 2 * m, int(ph * 0.62), 84, 44, 6, 1.2)
        draw_lines(d, lines, f, size, (P + m, P + int(ph * 0.2), pw - 2 * m, int(ph * 0.62)), C.INK, align="left",
                   spacing=1.2, valign="middle")
        d.rectangle((P + m, P + ph - 92, P + m + 90, P + ph - 87), fill=C.GOLD)
        if label:
            f2, l2, s2 = fit(d, label, "sans", pw - 2 * m, 46, 36, 28, 1)
            draw_lines(d, l2, f2, s2, (P + m, P + ph - 78, pw - 2 * m, 46), C.NAVY)
    elif kind == "statement":  # déclaration (extrait vidéo non téléchargeable) : vignette + citation + qui + où
        has_img = img is not None
        hole = (22, 22, pw - 44, int(ph * 0.42)) if has_img else None
        im, d = _base(pw, ph, C.PAPER, hole)
        m = 40
        top = (hole[1] + hole[3] + 22) if hole else 40
        quote = data.get("text", "")
        rtl = has_rtl(quote)
        fq = _font("serif", 120, True, "«")
        d.text((P + (pw - m - 70 if rtl else m - 8), P + top - 34), "”" if rtl else "“", font=fq, fill=C.GOLD)
        avail = ph - top - 150
        f, lines, size = fit(d, quote, "serif", pw - 2 * m - 30, avail, 56, 34, 7, 1.18)
        draw_lines(d, lines, f, size, (P + m + (0 if rtl else 30), P + top + 34, pw - 2 * m - 30, avail), C.INK, spacing=1.18)
        y = P + ph - 108
        if label:
            d.rectangle((P + pw - m - 8 if has_rtl(label) else P + m, y + 6, P + pw - m if has_rtl(label) else P + m + 8,
                         y + 50), fill=C.GOLD)
            f2, l2, s2 = fit(d, label, "sans", pw - 2 * m - 26, 50, 40, 30, 1)
            draw_lines(d, l2, f2, s2, (P + m + (0 if has_rtl(label) else 26), y + 4, pw - 2 * m - 26, 50), C.NAVY)
        if sub:
            f3, l3, s3 = fit(d, sub, "sans", pw - 2 * m - 26, 40, 32, 26, 1)
            draw_lines(d, l3, f3, s3, (P + m + 26, y + 58, pw - 2 * m - 26, 40), (70, 70, 78))
        if has_img:
            photo = _cover(img, hole[2] * 2, hole[3] * 2, 0.4)
    elif kind == "article":
        hdr = 92
        has_img = img is not None
        hole = (22, hdr, pw - 44, int(ph * 0.40)) if has_img else None
        im, d = _base(pw, ph, C.PAPER, hole)
        m = 36
        src = (data.get("source") or "").upper()
        fs = _font("sans", 36, True, src)
        d.rounded_rectangle((P, P, P + pw - 1, P + hdr - 14), C.PANEL_RADIUS, fill=C.RED)
        d.rectangle((P, P + 40, P + pw - 1, P + hdr - 8), fill=C.RED)
        d.rectangle((P, P + hdr - 8, P + pw - 1, P + hdr - 2), fill=C.NAVY_DEEP)
        draw_lines(d, [src[:32]], fs, 36, (P + m, P + 20, pw * 0.6, 46), (255, 255, 255))
        if data.get("date"):
            fd = _font("sans", 32, True, data["date"])
            draw_lines(d, [data["date"]], fd, 32, (P + pw * 0.55, P + 24, pw * 0.45 - m, 44), (255, 255, 255), align="right")
        top = hdr + (hole[3] + 26 if hole else 10)
        d.rectangle((P + m, P + top - 12, P + pw - m, P + top - 10), fill=(200, 192, 178))
        avail = ph - top - 80
        f, lines, size = fit(d, data.get("headline", ""), "serif", pw - 2 * m, avail, 70 if not has_img else 58, 38, 6, 1.16)
        draw_lines(d, lines, f, size, (P + m, P + top + 6, pw - 2 * m, avail), C.INK, spacing=1.16)
        fdom = _font("sans", 30, True, "x")
        d.rectangle((P + m, P + ph - 58, P + m + 70, P + ph - 54), fill=C.GOLD)
        draw_lines(d, [(data.get("domain") or "")[:44]], fdom, 30, (P + m + 86, P + ph - 74, pw - 2 * m - 86, 38), (70, 70, 78))
        if has_img:
            photo = _cover(img, hole[2] * 2, hole[3] * 2, 0.3)
    else:  # photo : personne, lieu, chose, événement, image jointe
        band = 0
        if label or sub:
            band = 150 if sub else 112
        cband = 40 if credit else 0
        hole = (20, 20, pw - 40, ph - 40 - band - cband)
        im, d = _base(pw, ph, C.PAPER, hole)
        m = 34
        y = P + hole[1] + hole[3] + 18
        if label:
            rtl = has_rtl(label)
            d.rectangle((P + pw - m - 8 if rtl else P + m, y + 8, P + pw - m if rtl else P + m + 8, y + 58), fill=C.GOLD)
            f, l1, s1 = fit(d, label, "serif", pw - 2 * m - 30, 64, 50, 38, 1)
            draw_lines(d, l1, f, s1, (P + m + (0 if rtl else 26), y, pw - 2 * m - 26, 64), C.INK)
            y += 66
        if sub:
            f, l2, s2 = fit(d, sub, "sans", pw - 2 * m - 26, 44, 34, 28, 1)
            draw_lines(d, l2, f, s2, (P + m + (0 if has_rtl(sub) else 26), y, pw - 2 * m - 26, 44), (70, 70, 78))
        if credit:
            fc = _font("sans", 24, True, credit)
            draw_lines(d, [credit[:70]], fc, 24, (P + m, P + ph - 38, pw - 2 * m, 30), (88, 88, 96), align="right")
        if img is not None and kind in ("attachment", "photo"):
            img = utile(img, data.get("zone"))
        if img is not None:
            hw, hh = hole[2] * 2, hole[3] * 2
            portrait = kind == "person"
            ratio = img.width / max(1, img.height)
            hr = hole[2] / max(1, hole[3])
            # une image très différente du cadre (logo, document, capture) n'est pas rognée : posée sur fond flou
            if (not portrait) and (ratio > hr * 1.9 or ratio < hr / 1.9 or kind == "attachment" and data.get("contain")):
                photo = _contain_on_blur(img, hw, hh)
            else:
                photo = cadrer_visage(img, hw, hh) if portrait else _cover(img, hw, hh, 0.4)
    frame = out / f"{name}_frame.png"
    im.save(frame)
    ph_path = None
    if photo is not None and hole:
        ph_path = out / f"{name}_photo.jpg"
        photo.save(ph_path, quality=92)
    return {"frame": str(frame), "photo": str(ph_path) if ph_path else None,
            "hole": (P + hole[0], P + hole[1], hole[2], hole[3]) if (hole and ph_path) else None, "size": im.size}


def open_image(path) -> Image.Image | None:
    try:
        try:
            import pillow_heif  # photos d'iPhone (.heic)
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        im = Image.open(path)
        im.load()
        if getattr(im, "is_animated", False):
            im.seek(0)
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            im = im.convert("RGBA")
            bg.paste(im, mask=im.split()[-1])
            im = bg
        return im.convert("RGB")
    except Exception as e:  # noqa: BLE001
        log.warning("image illisible %s : %s", path, e)
        return None
