"""📄 DOCUMENT COMMENTÉ (27/12/2026) — le document s'affiche en grand quand tu le cites, surligné AU FIL DE TA VOIX.

Le prompteur (OSINT-teleprompter, mode « document à commenter ») a choisi les citations (vérifiées mot pour mot dans le
document), leur position exacte sur la page et les RENVOIS (« quand tu parles de 117 %, le 117 % du document s'affiche »).
Ici, une fois la vidéo montée (horizontale et/ou verticale) :
  1. ta voix est transcrite (mots horodatés) ; chaque citation que tu lis y est retrouvée (même si tu hésites ou répètes),
     chaque renvoi aussi ;
  2. pendant que tu lis une citation : la page apparaît (entrée animée, chaque fois différente), la caméra plonge sur le
     passage, le reste de la page s'assombrit, le surligneur jaune avance MOT À MOT avec ta voix ; en bas, le texte lu en
     très gros (karaoké, mot en cours en jaune) — lisible sur téléphone et par les malvoyants ; document étranger :
     original surligné + traduction en sous-titres ;
  3. renvoi : 3 à 4 s, la page zoome sur l'élément cité, entouré au feutre rouge, et l'élément s'affiche en grand ;
  4. ta voix n'est JAMAIS coupée ni décalée (seule l'image change) ; un souffle de papier très discret à chaque entrée.
Jamais bloquant : une citation introuvable dans ta voix (sautée) est simplement pas affichée ; en cas d'erreur, la vidéo
d'origine est gardée telle quelle.

Usage : python -m montage.document --json input/document/commentaire-document.json --pages input/document/pages \
          --work work output/montage-final.mp4 [output/montage-shorts-vertical.mp4]"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import config as C

log = logging.getLogger("montage.document")
FPS = 30
JAUNE = (255, 222, 61)            # surligneur (multiplié sur le papier : rendu « vrai feutre »)
ROUGE = (214, 30, 36)
BLANC = (255, 255, 255)
OR = C.GOLD_HI


# ------------------------------------------------------------------ texte
def norm_tokens(t: str) -> list[str]:
    t = unicodedata.normalize("NFKD", str(t or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c)).replace("œ", "oe").replace("æ", "ae")
    return re.findall(r"[a-z0-9\u0600-\u06ff]+", t)


_NOMBRES = {"zero": "0", "un": "1", "une": "1", "deux": "2", "trois": "3", "quatre": "4", "cinq": "5", "six": "6", "sept": "7",
            "huit": "8", "neuf": "9", "dix": "10", "cent": "100", "mille": "1000"}


def _rtl(s: str) -> bool:
    return bool(re.search(r"[\u0590-\u08ff\ufb1d-\ufefc]", s or ""))


def _font(size: int, bold: bool = True, text: str = ""):
    try:
        from .panels import _font as pf
        return pf("sans", size, bold, text)
    except Exception:  # noqa: BLE001
        p = C.font_file("sans", bold) or "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        return ImageFont.truetype(p, size)


def _shape(s: str) -> str:
    try:
        from .panels import _shape as ps
        return ps(s)
    except Exception:  # noqa: BLE001
        return s


def _kw(s: str) -> dict:
    try:
        from .panels import _kw as pk
        return pk(s)
    except Exception:  # noqa: BLE001
        return {}


# ------------------------------------------------------------------ alignement sur ta voix
def _jetons_voix(words: list) -> list:
    """[(jeton normalisé, t0, t1)] — un mot transcrit peut donner plusieurs jetons (« l'État » → l, etat)."""
    out = []
    for w in words:
        for t in norm_tokens(w.get("w", "")):
            out.append((_NOMBRES.get(t, t), float(w["t0"]), float(w["t1"])))
    return out


def aligner(cible_txt: str, voix: list, depuis: float = 0.0, seuil: float = 0.55, interdit=()) -> dict | None:
    """Retrouve dans ta voix le passage lu (le meilleur, à partir de « depuis »). Retourne {"t0", "t1", "temps": [t par
    jeton de la cible], "score"} ou None. Tolère hésitations, mots répétés ou sautés, erreurs de transcription."""
    cible = [_NOMBRES.get(t, t) for t in norm_tokens(cible_txt)]
    n = len(cible)
    if n < 2 or not voix:
        return None
    toks = [v[0] for v in voix]
    i0 = next((i for i, v in enumerate(voix) if v[1] >= depuis - 0.05), len(voix))
    tete = set(cible[:4])
    best = None
    L = max(n + 3, int(n * 1.35) + 2)            # fenêtre : un peu plus longue que la citation (hésitations, répétitions)
    for j in range(i0, len(toks)):
        if toks[j] not in tete:
            continue
        if any(a <= voix[j][1] <= b for a, b in interdit):
            continue
        sm = SequenceMatcher(None, cible, toks[j:j + L], autojunk=False)
        r = sm.ratio() * (n + min(L, len(toks) - j)) / (2 * n)       # rapporté à la longueur de la citation
        if best is None or r > best[0]:
            best = (r, j, sm)
        if r > 0.92:
            break
    if not best or best[0] < seuil:
        return None
    r, j, sm = best
    temps = [None] * n
    fin = None
    for a, b, size in sm.get_matching_blocks():
        for k in range(size):
            temps[a + k] = voix[j + b + k][1]
            fin = voix[j + b + k][2]
    connus = [(k, t) for k, t in enumerate(temps) if t is not None]
    if len(connus) < max(2, n * 0.3):
        return None
    t0, t1 = connus[0][1], fin
    for k in range(n):                     # interpolation des mots non reconnus
        if temps[k] is None:
            av = max(((a, t) for a, t in connus if a < k), default=None)
            ap = min(((a, t) for a, t in connus if a > k), default=None)
            if av and ap:
                temps[k] = av[1] + (ap[1] - av[1]) * (k - av[0]) / (ap[0] - av[0])
            elif av:
                temps[k] = min(t1, av[1] + 0.3 * (k - av[0]))
            else:
                temps[k] = t0
    return {"t0": t0, "t1": max(t1, temps[-1] + 0.2), "temps": temps, "score": round(r, 3)}


# ------------------------------------------------------------------ dessin
def _ease(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def _ease_out(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return 1 - (1 - x) ** 3


class Scene:
    """Mise en page selon l'orientation (h = 16:9, v = 9:16)."""

    def __init__(self, W: int, H: int):
        self.W, self.H = W, H
        self.v = H > W
        if self.v:
            self.vue = (int(W * 0.04), int(H * 0.12), int(W * 0.92), int(H * 0.50))       # zone de la page
            self.bande = (0, int(H * 0.635), W, int(H * 0.205))                               # sous-titres
            self.fs = int(W * 0.066)                                                          # ≈ 71 px en 1080
            self.tete = (int(W * 0.05), int(H * 0.055))
        else:
            self.vue = (int(W * 0.05), int(H * 0.115), int(W * 0.90), int(H * 0.60))
            self.bande = (0, int(H * 0.745), W, int(H * 0.255))
            self.fs = int(H * 0.058)                                                          # ≈ 63 px en 1080p
            self.tete = (int(W * 0.035), int(H * 0.035))


class Page:
    def __init__(self, path: Path, sc: Scene):
        im = cv2.cvtColor(cv2.imread(str(path)), cv2.COLOR_BGR2RGB)
        self.img = im
        self.h, self.w = im.shape[:2]
        # fond : la page floutée, assombrie, teintée bleu nuit (calculé une fois, à petite taille)
        W, H = sc.W, sc.H
        k = max(W / self.w, H / self.h)
        sm = cv2.resize(im, (max(1, int(self.w * k / 6)), max(1, int(self.h * k / 6))), interpolation=cv2.INTER_AREA)
        sm = cv2.GaussianBlur(sm, (0, 0), 9)
        bg = cv2.resize(sm, (int(self.w * k), int(self.h * k)), interpolation=cv2.INTER_LINEAR)
        y0, x0 = (bg.shape[0] - H) // 2, (bg.shape[1] - W) // 2
        bg = bg[y0:y0 + H, x0:x0 + W].astype(np.float32)
        nuit = np.array(C.NAVY_DEEP, np.float32)
        bg = bg * 0.28 + nuit * 0.72
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        vig = 1 - 0.45 * (((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2) / 2
        self.fond = np.clip(bg * vig[..., None], 0, 255).astype(np.uint8)

    def px(self, b):
        x0, y0, x1, y1 = b
        return x0 * self.w, y0 * self.h, x1 * self.w, y1 * self.h


def _matrice(cx, cy, s, ang, ox, oy):
    """Page (px) → écran : le point (cx, cy) de la page va en (ox, oy), échelle s, rotation ang (degrés)."""
    a = math.radians(ang)
    c, si = math.cos(a) * s, math.sin(a) * s
    return np.array([[c, -si, ox - (c * cx - si * cy)], [si, c, oy - (si * cx + c * cy)]], np.float32)


def _pts(M, pts):
    p = np.hstack([np.array(pts, np.float32), np.ones((len(pts), 1), np.float32)])
    return (p @ M.T).astype(np.float32)


def _mul(frame, k8):
    """frame *= k8/255 (k8 : masque gris uint8 plein format) — en uint8 (rapide)."""
    cv2.multiply(frame, cv2.merge([k8, k8, k8]), dst=frame, scale=1 / 255.0)


def _ombre(frame, quad, sc):
    """Ombre portée douce sous la page (calculée au quart de la taille)."""
    q = 4
    small = np.zeros((sc.H // q, sc.W // q), np.uint8)
    cv2.fillConvexPoly(small, ((quad + np.array([10, 22])) / q).astype(np.int32), 166, lineType=cv2.LINE_AA)
    small = cv2.GaussianBlur(small, (0, 0), 7)
    _mul(frame, 255 - cv2.resize(small, (sc.W, sc.H), interpolation=cv2.INTER_LINEAR))


def _surligner(frame, M, page, lignes, avance):
    """Surligneur jaune (multiplié sur le papier) : chaque ligne se remplit de gauche à droite (de droite à gauche en
    arabe) selon l'avancée de ta lecture (0 → 1, répartie sur la longueur des lignes)."""
    if avance <= 0:
        return
    long = [max(1e-6, (l["b"][2] - l["b"][0])) for l in lignes]
    tot = sum(long)
    reste = avance * tot
    for l, lg in zip(lignes, long):
        if reste <= 0:
            break
        f = min(1.0, reste / lg)
        reste -= lg
        x0, y0, x1, y1 = page.px(l["b"])
        hy = (y1 - y0)
        y0 -= hy * 0.10
        y1 += hy * 0.08
        if l.get("rtl"):
            xa, xb = x1 - (x1 - x0) * f, x1
        else:
            xa, xb = x0, x0 + (x1 - x0) * f
        quad = _pts(M, [(xa, y0), (xb, y0), (xb, y1), (xa, y1)])
        x_, y_, w_, h_ = cv2.boundingRect(quad.astype(np.int32))
        x_, y_ = max(0, x_), max(0, y_)
        w_, h_ = min(frame.shape[1] - x_, w_ + 1), min(frame.shape[0] - y_, h_ + 1)
        if w_ <= 1 or h_ <= 1:
            continue
        m = np.zeros((h_, w_), np.uint8)
        cv2.fillConvexPoly(m, (quad - [x_, y_]).astype(np.int32), 255, lineType=cv2.LINE_AA)
        roi = frame[y_:y_ + h_, x_:x_ + w_].astype(np.float32)
        mul = roi * (np.array(JAUNE, np.float32) / 255.0)
        a = (m.astype(np.float32) / 255.0)[..., None] * 0.92
        frame[y_:y_ + h_, x_:x_ + w_] = (roi * (1 - a) + mul * a).astype(np.uint8)


def _assombrir_hors(frame, M, page, lignes, force):
    """Projecteur : tout l'écran s'assombrit sauf le passage cité (force 0 → 1) — masque calculé au quart de la taille."""
    if force <= 0:
        return
    q = 4
    H, W = frame.shape[:2]
    m = np.zeros((H // q, W // q), np.uint8)
    for l in lignes:
        x0, y0, x1, y1 = page.px(l["b"])
        hy = y1 - y0
        pt = _pts(M, [(x0 - hy * 0.4, y0 - hy * 0.35), (x1 + hy * 0.4, y0 - hy * 0.35), (x1 + hy * 0.4, y1 + hy * 0.35),
                      (x0 - hy * 0.4, y1 + hy * 0.35)])
        cv2.fillConvexPoly(m, (pt / q).astype(np.int32), 255, lineType=cv2.LINE_AA)
    m = cv2.GaussianBlur(m, (0, 0), 2.5)
    k = (255 - (0.55 * force) * (255 - m.astype(np.float32))).astype(np.uint8)
    _mul(frame, cv2.resize(k, (W, H), interpolation=cv2.INTER_LINEAR))


def _entourer(frame, M, page, lignes, prog):
    """Cercle rouge « au feutre » autour de l'élément (tracé progressif)."""
    if prog <= 0:
        return
    xs, ys = [], []
    for l in lignes:
        x0, y0, x1, y1 = page.px(l["b"])
        xs += [x0, x1]
        ys += [y0, y1]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    c = _pts(M, [((x0 + x1) / 2, (y0 + y1) / 2)])[0]
    s = float(np.hypot(M[0, 0], M[1, 0]))
    ax, ay = (x1 - x0) * s * 0.58 + 34, (y1 - y0) * s * 1.05 + 22
    ang = math.degrees(math.atan2(M[1, 0], M[0, 0]))
    ep = max(5, int(min(frame.shape[:2]) * 0.007))
    cv2.ellipse(frame, (int(c[0]), int(c[1])), (int(ax), int(ay)), ang - 2, -100, -100 + 375 * min(1.0, prog),
                ROUGE, ep, lineType=cv2.LINE_AA)


def _coller(frame, rgba, x, y, alpha=1.0):
    h, w = rgba.shape[:2]
    H, W = frame.shape[:2]
    if x >= W or y >= H or x + w <= 0 or y + h <= 0 or alpha <= 0:
        return
    xa, ya, xb, yb = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
    src = rgba[ya - y:yb - y, xa - x:xb - x]
    a8 = src[..., 3] if alpha >= 0.999 else (src[..., 3].astype(np.float32) * alpha).astype(np.uint8)
    a3 = cv2.merge([a8, a8, a8])
    roi = frame[ya:yb, xa:xb]
    fg = cv2.multiply(np.ascontiguousarray(src[..., :3]), a3, scale=1 / 255.0)
    bg = cv2.multiply(roi, 255 - a3, scale=1 / 255.0)
    frame[ya:yb, xa:xb] = cv2.add(fg, bg)


def _entete(sc: Scene, doc: dict, page_n: int, etiquette: str) -> np.ndarray:
    """Pastille du haut : « DOCUMENT » (rouge) + nature, source et page — gros, contrasté."""
    fs = int(sc.fs * 0.52)
    f1, f2 = _font(fs, True, etiquette), None
    info = " · ".join(x for x in [doc.get("source") or doc.get("type") or "", (doc.get("titre") or "")[:60], f"p. {page_n}"] if x)
    f2 = _font(fs, True, info)
    d0 = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    w1 = d0.textlength(_shape(etiquette), font=f1, **_kw(etiquette))
    w2 = min(getattr(sc, "entete_max", sc.W * 0.88) - w1 - fs * 3, d0.textlength(_shape(info), font=f2, **_kw(info)))
    while w2 < d0.textlength(_shape(info), font=f2, **_kw(info)) and len(info) > 12:
        info = info[:-4].rstrip() + "…"
    h = int(fs * 1.9)
    W = int(w1 + w2 + fs * 3.2)
    im = Image.new("RGBA", (W, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, W - 1, h - 1], radius=h // 2, fill=(10, 14, 28, 225))
    d.rounded_rectangle([0, 0, int(w1 + fs * 1.6), h - 1], radius=h // 2, fill=ROUGE + (255,))
    d.text((fs * 0.8, h / 2), _shape(etiquette), font=f1, fill=BLANC, anchor="lm", **_kw(etiquette))
    d.text((w1 + fs * 2.2, h / 2), _shape(info), font=f2, fill=BLANC, anchor="lm", **_kw(info))
    return np.array(im)


class Karaoke:
    """Texte lu, en très gros, par « pages » de 2 lignes ; mots déjà lus en blanc, mot en cours en or, à venir en gris clair.
    Arabe : la ligne en cours en or (ordre droite → gauche respecté)."""

    def __init__(self, sc: Scene, texte: str, etiquette: str = ""):
        self.sc = sc
        self.mots = texte.split()
        self.rtl = _rtl(texte)
        bx, by, bw, bh = sc.bande
        self.f = _font(sc.fs, True, texte)
        self.etq = etiquette
        d = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        maxw = bw * 0.9
        self.lignes = []            # [(index du 1er mot, nb de mots)]
        i = 0
        while i < len(self.mots):
            j = i + 1
            while j < len(self.mots) and d.textlength(_shape(" ".join(self.mots[i:j + 1])), font=self.f,
                                                       **_kw(" ".join(self.mots[i:j + 1]))) <= maxw:
                j += 1
            self.lignes.append((i, j - i))
            i = j
        self.cache = {}

    def image(self, k: int) -> np.ndarray:
        """Bandeau pour le mot en cours k (-1 = rien encore lu)."""
        li = 0
        for n, (a, c) in enumerate(self.lignes):
            if a <= max(0, k):
                li = n
        pg = li // 2
        cle = (pg, k if not self.rtl else li)
        if cle in self.cache:
            return self.cache[cle]
        bx, by, bw, bh = self.sc.bande
        im = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, bw, bh], fill=(6, 9, 20, 214))
        d.rectangle([0, 0, bw, max(4, bh // 40)], fill=OR + (255,))
        fs = self.sc.fs
        lh = int(fs * 1.28)
        lignes = self.lignes[pg * 2: pg * 2 + 2]
        y = (bh - lh * len(lignes)) / 2 + (fs * 0.18 if self.etq else 0)
        if self.etq:
            fe = _font(int(fs * 0.40), True, self.etq)
            d.text((bw / 2, fs * 0.42), _shape(self.etq), font=fe, fill=(200, 205, 220, 255), anchor="mm", **_kw(self.etq))
        for (a, c) in lignes:
            mots = self.mots[a:a + c]
            phrase = " ".join(mots)
            wtot = d.textlength(_shape(phrase), font=self.f, **_kw(phrase))
            x = (bw - wtot) / 2
            if self.rtl:
                encours = a <= k < a + c
                col = OR if encours else (BLANC if a + c <= k else (175, 180, 195))
                d.text((x, y + lh / 2), _shape(phrase), font=self.f, fill=col + (255,), anchor="lm", stroke_width=max(2, fs // 22),
                       stroke_fill=(0, 0, 0, 255), **_kw(phrase))
            else:
                for m, w in enumerate(mots):
                    idx = a + m
                    col = OR if idx == k else (BLANC if idx < k else (175, 180, 195))
                    d.text((x, y + lh / 2), w, font=self.f, fill=col + (255,), anchor="lm", stroke_width=max(2, fs // 22),
                           stroke_fill=(0, 0, 0, 255))
                    x += d.textlength(w + " ", font=self.f)
            y += lh
        arr = np.array(im)
        self.cache[cle] = arr
        return arr


# ------------------------------------------------------------------ un événement (citation ou renvoi) → clip vidéo
def rendre_evenement(ev: dict, page: Page, sc: Scene, doc: dict, out: Path, idx: int, etiquettes: dict):
    W, H = sc.W, sc.H
    D = ev["fin"] - ev["debut"]
    N = max(2, int(round(D * FPS)))
    vx, vy, vw, vh = sc.vue
    ox, oy = vx + vw / 2, vy + vh / 2
    lignes = ev["lignes"]
    xs = [page.px(l["b"]) for l in lignes]
    bx0, by0 = min(x[0] for x in xs), min(x[1] for x in xs)
    bx1, by1 = max(x[2] for x in xs), max(x[3] for x in xs)
    s_page = min(vw / page.w, vh / page.h) * 0.94                  # page entière
    plein = bool(getattr(sc, "plein", False))                      # Short : la page remplit tout de suite la largeur
    if plein:
        s_page = max(vw / page.w, min(vh / page.h, 1.35 * vw / page.w))
    bw_, bh_ = (bx1 - bx0) * 1.16, (by1 - by0) * 1.5 + page.h * 0.02
    s_zoom = min(vw / max(1, bw_), vh / max(1, bh_))
    s_zoom = max(s_page * 1.15, min(s_zoom, s_page * 5.0))
    cz = ((bx0 + bx1) / 2, (by0 + by1) / 2)
    cp = (page.w / 2, page.h / 2)
    if plein:                                                       # commence sur la partie de la page où est le passage
        demi_h = vh / (2 * s_page)
        cp = (page.w / 2, min(max(cz[1], demi_h), page.h - demi_h) if page.h > 2 * demi_h else page.h / 2)
    # LISIBILITÉ (téléphone, malvoyants) : le texte du document doit être GROS à l'écran. Si le passage entier ne tient pas
    # à cette taille (lignes longues, surtout en vertical), la caméra zoome quand même et SUIT le feutre, comme l'œil qui lit.
    lh = float(np.median([page.px(l["b"])[3] - page.px(l["b"])[1] for l in lignes])) or page.h * 0.015
    s_lis = (H * (0.030 if sc.v else 0.040)) / max(1.0, lh)
    suivre = s_lis > s_zoom * 1.08
    if suivre:
        s_zoom = min(s_lis, s_page * 9.0)
    long_l = [max(1e-6, l["b"][2] - l["b"][0]) for l in lignes]

    def tete_feutre(av):
        """Point de la page où se trouve le feutre (avancée 0 → 1)."""
        reste = min(0.999, max(0.0, av)) * sum(long_l)
        for l, lg in zip(lignes, long_l):
            if reste <= lg or l is lignes[-1]:
                f = min(1.0, reste / lg)
                x0, y0, x1, y1 = page.px(l["b"])
                return (x1 - (x1 - x0) * f if l.get("rtl") else x0 + (x1 - x0) * f), (y0 + y1) / 2, (x0, x1)
            reste -= lg
        x0, y0, x1, y1 = page.px(lignes[-1]["b"])
        return x1, (y0 + y1) / 2, (x0, x1)
    suivi = [None]
    style = idx % 3                                                  # entrée différente à chaque fois
    citation = ev["type"] == "citation"
    t_in = 0.55 if citation else 0.35
    t_zoom = (ev["lecture0"] - ev["debut"]) if citation else 0.25
    t_zoom = max(t_in, min(t_zoom, 1.6))
    entete = _entete(sc, doc, ev["page"], etiquettes["citation" if citation else "renvoi"])
    kar = Karaoke(sc, ev["lu"], etiquettes.get("trad", "") if (citation and ev.get("traduit")) else "") if citation else None
    gros = Karaoke(sc, ev["extrait"]) if not citation else None
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
           "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    temps = ev.get("temps") or []
    try:
        for f in range(N):
            t = f / FPS
            # caméra : entrée → page entière → plongée sur le passage → légère dérive ; sortie : petit recul
            e_in = _ease_out(t / t_in)
            z = _ease((t - t_zoom * 0.55) / max(0.3, t_zoom * 0.9)) if citation else _ease((t - 0.1) / 0.45)
            s = s_page + (s_zoom - s_page) * z
            s *= 1 + 0.035 * max(0.0, t - t_zoom) / max(1.0, D)        # dérive lente (jamais figé)
            s *= 1 - 0.04 * _ease((t - (D - 0.35)) / 0.35)              # petit recul final
            cible = cz
            if suivre:
                if citation:
                    tt0 = ev["debut"] + t
                    k0 = sum(1 for x in temps if x <= tt0)
                    hx, hy, (lx0, lx1) = tete_feutre(k0 / max(1, len(temps)))
                else:
                    hx, hy, (lx0, lx1) = cz[0], cz[1], (bx0, bx1)
                demi = vw / (2 * s_zoom)
                hx = min(max(hx + demi * 0.25, lx0 + demi * 0.92), lx1 - demi * 0.92) if lx1 - lx0 > 2 * demi * 0.92 else (lx0 + lx1) / 2
                if suivi[0] is None:
                    suivi[0] = [hx, hy]
                suivi[0][0] += (hx - suivi[0][0]) * 0.07           # caméra fluide (jamais de saut)
                suivi[0][1] += (hy - suivi[0][1]) * 0.09
                cible = tuple(suivi[0])
            cx = cp[0] + (cible[0] - cp[0]) * z
            cy = cp[1] + (cible[1] - cp[1]) * z
            if plein:                                               # jamais de vide au-dessus ni au-dessous de la page
                h_, b_ = oy / s, (sc.bande[1] + sc.bande[3] - oy) / s
                cy = min(max(cy, h_), page.h - b_) if page.h > h_ + b_ else page.h / 2
            ang = 0.0
            dx = dy = 0.0
            if style == 0:          # feuille posée : légère rotation qui se pose
                ang = 4.0 * (1 - e_in)
                s *= 0.9 + 0.1 * e_in
            elif style == 1:        # glisse depuis la droite (la gauche en arabe)
                dx = (W * 0.6) * (1 - e_in) * (-1 if kar and kar.rtl else 1)
            else:                   # arrive de loin (zoom avant)
                s *= 0.6 + 0.4 * e_in
            M = _matrice(cx, cy, s, ang, ox + dx, oy + dy)
            frame = page.fond.copy()
            quad = _pts(M, [(0, 0), (page.w, 0), (page.w, page.h), (0, page.h)])
            if not all(cv2.pointPolygonTest(quad.reshape(-1, 1, 2), (float(x), float(y)), False) >= 0
                       for x, y in ((0, 0), (W - 1, 0), (0, H - 1), (W - 1, H - 1))):
                _ombre(frame, quad, sc)            # (page qui couvre tout l'écran : pas d'ombre à dessiner)
            cv2.warpAffine(page.img, M, (W, H), dst=frame, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_TRANSPARENT)
            yb = sc.bande[1] + sc.bande[3]
            if yb < H:
                frame[yb:] = page.fond[yb:]
            if citation:
                # avancée de ta lecture : d'après l'heure de chaque mot (alignement sur ta voix)
                tt = ev["debut"] + t
                k = sum(1 for x in temps if x <= tt) - 1
                av = (k + 1) / max(1, len(temps)) if k >= 0 else 0.0
                if k >= 0 and k + 1 < len(temps):          # entre deux mots : avancée continue (le feutre glisse)
                    a_, b_ = temps[k], temps[k + 1]
                    if b_ > a_:
                        av = (k + 1 + min(1.0, (tt - a_) / (b_ - a_)) * 0.999) / len(temps)
                _assombrir_hors(frame, M, page, lignes, z)
                _surligner(frame, M, page, lignes, min(1.0, av))
                n_mots = len(kar.mots)
                km = min(n_mots - 1, int(av * n_mots)) if av > 0 else -1
                band = kar.image(km)
            else:
                _assombrir_hors(frame, M, page, lignes, z * 0.8)
                _surligner(frame, M, page, lignes, 1.0 if t > 0.5 else 0.0)
                _entourer(frame, M, page, lignes, (t - 0.45) / 0.6)
                band = gros.image(len(gros.mots))
            ea = _ease(t / 0.3)
            _coller(frame, band, sc.bande[0], sc.bande[1] + int((1 - ea) * sc.bande[3] * 0.3), ea)
            _coller(frame, entete, sc.tete[0] - int((1 - ea) * 40), sc.tete[1], ea)
            p.stdin.write(frame.tobytes())
    finally:
        p.stdin.close()
        p.wait()
    if p.returncode != 0 or not out.exists():
        raise RuntimeError("encodage du clip document impossible")


# ------------------------------------------------------------------ assemblage
ETIQUETTES = {"fr": {"citation": "DOCUMENT", "renvoi": "DANS LE DOCUMENT", "trad": "TRADUCTION — l'original est surligné"},
              "ar": {"citation": "وثيقة", "renvoi": "في الوثيقة", "trad": "ترجمة — النص الأصلي مظلَّل"},
              "en": {"citation": "DOCUMENT", "renvoi": "IN THE DOCUMENT", "trad": "TRANSLATION — original highlighted"},
              "it": {"citation": "DOCUMENTO", "renvoi": "NEL DOCUMENTO", "trad": "TRADUZIONE — l'originale è evidenziato"}}


def _probe(path: Path) -> tuple[int, int, float]:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True)
    j = json.loads(r.stdout or "{}")
    s = (j.get("streams") or [{}])[0]
    return int(s.get("width") or 0), int(s.get("height") or 0), float((j.get("format") or {}).get("duration") or 0)


def _transcrire(video: Path, work: Path, lang: str) -> list:
    from .transcribe import transcribe
    tr = transcribe(video, work, lang=lang or None, tag=f"document-{video.stem}")
    return tr.get("words") or []


def evenements(data: dict, words: list, duree: float) -> list:
    voix = _jetons_voix(words)
    evs, cur = [], 0.0
    for kind, it in [("ouverture", x) for x in data.get("ouvertures") or []] + [("passage", x) for x in data.get("passages") or []]:
        a = aligner(it["lu"], voix, cur)
        if not a and cur > 0:                       # relu plus tôt / montage réordonné : cherché partout
            a = aligner(it["lu"], voix, 0.0, seuil=0.62)
        if not a:
            log.warning("citation non retrouvée dans ta voix (sautée ?) : « %s… »", it["lu"][:60])
            continue
        cur = a["t1"]
        rtl = _rtl(it["citation"])
        evs.append({"type": "citation", "page": it["page"], "lignes": [dict(l, rtl=rtl) for l in it["lignes"]], "lu": it["lu"],
                    "traduit": it["lu"].strip() != it["citation"].strip(), "temps": a["temps"],
                    "lecture0": a["t0"], "debut": max(0.0, a["t0"] - 0.6), "fin": min(duree, a["t1"] + 0.55)})
    pris = [(e["debut"] - 0.4, e["fin"] + 0.4) for e in evs]
    for r in data.get("renvois") or []:
        a = aligner(r["dit"], voix, 0.0, seuil=0.8, interdit=pris)
        if not a:
            continue
        d0 = max(0.0, a["t0"] - 0.25)
        d1 = min(duree, d0 + 3.6)
        if any(x0 <= d0 <= x1 for x0, x1 in pris):
            continue
        d1 = min([d1] + [x0 for x0, _ in pris if x0 > d0])          # raccourci s'il tient avant l'affichage suivant
        if d1 - d0 < 2.0:
            continue
        rtl = _rtl(r["extrait"])
        evs.append({"type": "renvoi", "page": r["page"], "lignes": [dict(l, rtl=rtl) for l in r["lignes"]], "extrait": r["extrait"],
                    "lu": r["extrait"], "debut": d0, "fin": d1, "lecture0": d0})
        pris.append((d0 - 0.4, d1 + 0.4))
    # 🎭 SCÈNES ARTISTIQUES (01/01/2027, facultatif) : petits films originaux livrés avec le script, posés plein écran pile sur tes mots.
    # Jamais sur une citation ; un renvoi au document qui gêne cède sa place. Pas de « scenes » dans le json → rien ne change.
    cits = [(e["debut"] - 0.3, e["fin"] - 0.5) for e in evs if e["type"] == "citation"]      # jusqu'à ton dernier mot lu
    for s in data.get("scenes") or []:
        a = aligner(s["dit"], voix, 0.0, seuil=0.8, interdit=cits)
        if not a:
            continue
        d0 = max([0.0, a["t0"] - 0.2] + [x1 + 0.52 for x0, x1 in cits if x0 <= a["t0"] - 0.2 <= x1 + 0.5])   # juste après une citation : elle finit d'abord
        d1 = min([duree, d0 + float(s.get("duree") or 4)] + [x0 for x0, _ in cits if x0 > d0])
        if d1 - d0 < 2.0 or any(x0 <= d0 <= x1 for x0, x1 in cits) or any(e["type"] == "scene" and d0 < e["fin"] and e["debut"] < d1 for e in evs):
            continue
        evs = [e for e in evs if e["type"] != "renvoi" or e["fin"] <= d0 or e["debut"] >= d1]
        evs.append({"type": "scene", "fichier": s["fichier"], "lu": s["dit"], "debut": d0, "fin": d1, "lecture0": d0})
    evs.sort(key=lambda e: e["debut"])
    for a, b in zip(evs, evs[1:]):                  # jamais deux affichages l'un sur l'autre
        if a["fin"] > b["debut"] - 0.05:
            a["fin"] = max(a["debut"] + 0.8, b["debut"] - 0.05)
    return [e for e in evs if e["fin"] - e["debut"] >= 0.8]


def _souffle(n: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(n).astype(np.float32)
    sp = np.fft.rfft(x)
    f = np.fft.rfftfreq(n, 1 / 48000)
    sp *= np.exp(-((np.log(f + 1) - np.log(2600)) ** 2) / 1.1)       # froissement de papier, doux
    s = np.fft.irfft(sp, n).astype(np.float32)
    t = np.linspace(0, 1, n, dtype=np.float32)
    s *= np.sin(np.pi * t ** 0.6) ** 2
    return s / (np.abs(s).max() + 1e-9) * 0.05


def _rendre_tache(t) -> bool:
    e, img, W, H, doc, out, i, et = t
    try:
        sc = Scene(W, H)
        rendre_evenement(e, Page(Path(img), sc), sc, doc, Path(out), i, et)
        return True
    except Exception as x:  # noqa: BLE001
        print(f"::warning::clip document {i} : {str(x)[:160]}")
        return False


def prolonger(evs: list, duree: float, premiere: float, ensuite: float) -> None:
    """▶ Le document RESTE à l'écran pendant que tu le commentes (30/12/2026) : plus longtemps après la 1re citation."""
    k = 0
    for e, s in zip(evs, evs[1:] + [None]):
        if e["type"] == "citation":
            e["fin"] = max(e["fin"], min(e["fin"] + (ensuite if k else premiere), duree, s["debut"] - 0.05 if s else duree))
            k += 1


def appliquer(video: Path, data: dict, pages_dir: Path, work: Path, suite: str = "") -> bool:
    W, H, duree = _probe(video)
    if not W or not duree:
        log.warning("vidéo illisible : %s", video)
        return False
    work.mkdir(parents=True, exist_ok=True)
    words = _transcrire(video, work, data.get("langue") or "")
    evs = evenements(data, words, duree)
    try:      # 💥 collage choc déjà dans la vidéo : le document ne se pose jamais par-dessus
        c0, c1 = json.loads((work / "collage-place.json").read_text(encoding="utf-8"))
        evs = [e for e in evs if not c0 - 0.1 <= e["debut"] < c1]
        for e in evs:
            if e["debut"] < c0 < e["fin"]:
                e["fin"] = c0
    except (OSError, ValueError):
        pass
    if suite:
        prolonger(evs, duree, *(float(x) for x in suite.split(",")))
    nb_c = sum(1 for e in evs if e["type"] == "citation")
    nb_s = sum(1 for e in evs if e["type"] == "scene")
    nb_r = len(evs) - nb_c - nb_s
    print(f"📄 {video.name} : {nb_c} citation(s) et {nb_r} renvoi(s) retrouvés dans ta voix "
          f"(sur {len(data.get('ouvertures') or []) + len(data.get('passages') or [])} citations, {len(data.get('renvois') or [])} renvois)"
          + (f" · 🎭 {nb_s} scène(s) artistique(s) sur {len(data['scenes'])}" if data.get("scenes") else ""))
    if not evs:
        return False
    pages = {p["n"]: pages_dir / p["image"] for p in data.get("pages") or []}
    et = ETIQUETTES.get((data.get("langue") or "fr")[:2], ETIQUETTES["fr"])
    doc = data.get("document") or {}
    taches = []
    clips = []
    for i, e in enumerate(evs):
        if e["type"] == "scene":             # version debout ou couchée selon la vidéo ; illisible → scène sautée
            f = pages_dir / Path(f"{e['fichier']}-{'v' if H > W else 'h'}.mp4").name
            c = work / f"doc-{video.stem}-{i:02d}.mp4"
            r_ = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(f), "-an", "-vf",
                                 f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={FPS}", "-c:v", "libx264",
                                 "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", str(c)], capture_output=True) if f.exists() else None
            if r_ and r_.returncode == 0 and c.exists():
                clips.append((e, c))
            else:
                log.warning("scène « %s » absente ou illisible : sautée", e["fichier"])
            continue
        img = pages.get(e["page"])
        if not img or not img.exists():
            log.warning("page %s absente : affichage sauté", e["page"])
            continue
        taches.append((e, str(img), W, H, doc, str(work / f"doc-{video.stem}-{i:02d}.mp4"), i, et))
    # rendu en parallèle (un clip par processus : la machine GitHub a plusieurs cœurs)
    from concurrent.futures import ProcessPoolExecutor
    nw = max(1, min(max(1, len(taches)), (os.cpu_count() or 2) - 1, 4))
    with ProcessPoolExecutor(max_workers=nw) as ex:
        for t, ok in zip(taches, ex.map(_rendre_tache, taches)):
            if ok:
                clips.append((t[0], Path(t[5])))
            else:
                log.warning("clip document %d non rendu : sauté", t[6])
    clips.sort(key=lambda x: x[0]["debut"])
    if not clips:
        return False
    # son : ta voix intacte + un souffle de papier très discret à chaque entrée
    wav = work / f"doc-{video.stem}-son.wav"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-vn", "-ac", "2", "-ar", "48000",
                    "-f", "f32le", str(wav)], check=True)
    a = np.fromfile(wav, dtype=np.float32).reshape(-1, 2).copy()
    for k, (e, _) in enumerate(clips):
        n0 = int(e["debut"] * 48000)
        s = _souffle(int(0.45 * 48000), k)
        n1 = min(len(a), n0 + len(s))
        if n1 > n0:
            a[n0:n1] += s[: n1 - n0, None]
    np.clip(a, -1, 1, out=a)
    a.tofile(wav)
    # image : chaque clip posé sur la vidéo à son heure (fondu d'entrée / sortie)
    tmp = video.with_name(video.stem + ".doc-tmp.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-f", "f32le", "-ar", "48000", "-ac", "2", "-i", str(wav)]
    fg, last = [], "0:v"
    for k, (e, clip) in enumerate(clips):
        cmd += ["-i", str(clip)]
        d = e["fin"] - e["debut"]
        fi = 0.22 if e["debut"] > 0.05 else 0.0
        fg.append(f"[{k + 2}:v]format=yuva420p,{'fade=t=in:st=0:d=%.2f:alpha=1,' % fi if fi else ''}fade=t=out:st={max(0, d - 0.25):.3f}:d=0.25:alpha=1,"
                  f"setpts=PTS-STARTPTS+{e['debut']:.3f}/TB[c{k}]")
        fg.append(f"[{last}][c{k}]overlay=eof_action=pass:enable='between(t,{e['debut']:.3f},{e['fin']:.3f})'[v{k}]")
        last = f"v{k}"
    cmd += ["-filter_complex", ";".join(fg), "-map", f"[{last}]", "-map", "1:a", "-map_metadata", "0", "-c:v", "libx264", "-preset",
            os.environ.get("X264_PRESET", "veryfast"), "-crf", os.environ.get("X264_CRF", "20"), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not tmp.exists() or _probe(tmp)[2] < duree - 1.0:
        log.warning("assemblage impossible : %s", (r.stderr or "")[-400:])
        tmp.unlink(missing_ok=True)
        return False
    shutil.move(str(tmp), str(video))
    for _, c in clips:
        c.unlink(missing_ok=True)
    wav.unlink(missing_ok=True)
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", required=True)
    ap.add_argument("--pages", required=True)
    ap.add_argument("--work", default="work")
    ap.add_argument("--suite", default="", help="sans visage : secondes de document gardées sous ta voix, « 1re,suivantes » (ex. 6,4)")
    ap.add_argument("videos", nargs="+")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        data = json.loads(Path(a.json).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"::warning::document commenté : liste des citations illisible ({e}) — vidéo gardée telle quelle")
        return 0
    faits = []
    for v in a.videos:
        p = Path(v)
        if not p.exists():
            continue
        try:
            if appliquer(p, data, Path(a.pages), Path(a.work), a.suite):
                faits.append(p.name)
        except Exception as e:  # noqa: BLE001 — jamais bloquant : la vidéo d'origine reste
            print(f"::warning::document commenté : affichage du document impossible sur {p.name} ({str(e)[:200]}) — vidéo gardée telle quelle")
    msg = (f"📄 Document affiché aux moments où tu le cites : {', '.join(faits)}" if faits
           else "📄 Document commenté : aucun passage retrouvé dans ta voix — vidéo gardée telle quelle")
    print(msg)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(f"### {msg}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
