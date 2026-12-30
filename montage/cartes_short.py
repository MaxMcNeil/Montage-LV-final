"""CARTES ANIMÉES des Shorts SANS VISAGE (30/12/2026) : après l'accroche, la vidéo commentée (ou la page) continue quelques
secondes SOUS ta voix, puis ces cartes prennent le relais : ta phrase en très grand, mot par mot, sur un décor en mouvement
(étoile ornementale qui tourne). Jamais de texte posé sur un drapeau : certains portent un texte sacré. Aucune IA, aucune image d'autrui : rien à vérifier, aucun risque."""
from __future__ import annotations

import re

import numpy as np
from PIL import Image, ImageDraw

W, H, FPS = 1080, 1920, 30
SUITE_OUV, SUITE, CARTE, RETOUR, MINI = 5.5, 4.0, 6.0, 3.0, 1.8
ZONE = (330, 995)                   # sous l’interface YouTube, au-dessus du rappel du titre
PALETTES = (((12, 74, 58), (4, 18, 20)), ((96, 16, 34), (20, 5, 14)), ((18, 46, 104), (6, 12, 32)))


def programme(debut: float, fin: float, premiere: bool) -> list:
    """Entre deux extraits : [(t0, t1, "video" | "carte")] — la vidéo continue d'abord, puis cartes, avec de courts retours."""
    out, t, quoi, d = [], debut, "video", SUITE_OUV if premiere else SUITE
    while t < fin - 0.01:
        f = min(fin, t + d)
        if fin - f < MINI:
            f = fin
        out.append((t, f, quoi))
        t, quoi = f, ("carte" if quoi == "video" else "video")
        d = CARTE if quoi == "carte" else RETOUR
    return out


def repartir(plans: list, docs: list) -> list:
    """Coupe tes plans (« moi ») aux changements de fond ; les horaires de sortie et le son ne bougent pas."""
    total = plans[-1]["t"] + plans[-1]["n"] / FPS
    pris = sorted([(p["t"], p["t"] + p["n"] / FPS) for p in plans if p["type"] != "moi"] + [(d[0], d[1]) for d in docs])
    sections, t = [], 0.0
    for a, b in pris + [(total, total)]:
        if a - t > 0.05:
            sections += programme(t, a, not any(s[2] == "video" for s in sections))
        t = max(t, b)
    bords = sorted({int(round(s[0] * FPS)) for s in sections})
    out = []
    for p in plans:
        if p["type"] != "moi":
            out.append(p)
            continue
        i0, fin = int(round(p["t"] * FPS)), int(round(p["t"] * FPS)) + p["n"]
        cp = [i0] + [b for b in bords if i0 < b < fin] + [fin]
        for x, y in zip(cp, cp[1:]):
            m = (x + y) / 2 / FPS
            fond = next((s[2] for s in sections if s[0] <= m < s[1]), "video")
            a = p["a"] + (x - i0) / FPS
            out.append(dict(p, t=x / FPS, n=y - x, a=a, b=a + (y - x) / FPS, fond=fond))
    return out


def phrases(mots: list) -> list:
    """Tes mots groupés en morceaux de phrase lisibles d'un coup d'œil (9 mots au plus)."""
    out, g = [], []
    for w in (m for m in mots if m["src"] == "moi"):
        if g and (len(g) >= 9 or w["t0"] - g[-1]["t1"] > 0.8 or (len(g) >= 3 and re.search(r"[.!?…؟،,:;؛]$", g[-1]["w"]))):
            out.append(g)
            g = []
        g.append(w)
    return out + ([g] if g else [])


class Cartes:
    def __init__(self, mots: list):
        self.ph, self.cache, self.decors = phrases(mots), {}, {}
        g = np.random.default_rng(7)
        self.points = np.stack([g.uniform(0, W, 46), g.uniform(0, H, 46), g.uniform(14, 60, 46), g.uniform(2, 5, 46)], 1)

    def _decor(self, k: int) -> np.ndarray:
        k %= len(PALETTES)
        if k not in self.decors:
            haut, bas = (np.array(c, np.float32) for c in PALETTES[k])
            y = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
            im = np.repeat(haut * (1 - y) + bas * y, W, 1)
            self.decors[k] = np.clip(im, 0, 255).astype(np.uint8)
        return self.decors[k]

    def fond(self, t: float, k: int) -> np.ndarray:
        import cv2
        z = 1.06 + 0.05 * np.sin(t * 0.7)
        M = np.float32([[z, 0, W / 2 * (1 - z) + 22 * np.sin(t * 0.9)], [0, z, 640 * (1 - z) + 14 * np.cos(t * 0.6)]])
        im = cv2.warpAffine(self._decor(k), M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        petit = np.zeros((H // 8, W // 8, 3), np.uint8)            # deux faisceaux de lumière qui balaient
        for q, (v, larg) in enumerate(((0.16, 14), (0.11, 24))):
            x = int(((t * v + q * 0.5) % 1.0) * 260) - 60
            cv2.fillPoly(petit, [np.int32([[x, 0], [x + larg, 0], [x + larg - 60, H // 8], [x - 60, H // 8]])], (60, 50, 30))
        im = cv2.add(im, cv2.resize(cv2.blur(petit, (9, 9)), (W, H)))
        for ray, sens in ((520, 1), (400, -1), (270, 1)):          # étoile à 8 branches, traits dorés fins, rotation lente
            calque = im.copy()
            for q in range(2):
                a = sens * t * 0.12 + q * np.pi / 4 + np.arange(4) * np.pi / 2
                pts = np.int32(np.stack([W / 2 + ray * np.cos(a), 645 + ray * np.sin(a)], 1))
                cv2.polylines(calque, [pts], True, (214, 170, 80), 3, cv2.LINE_AA)
            im = cv2.addWeighted(calque, 0.45, im, 0.55, 0)
        for x, y, v, r in self.points:
            cv2.circle(im, (int(x + 18 * np.sin(t + y)), int((y - v * t) % H)), int(r), (190, 160, 90), -1, cv2.LINE_AA)
        return im

    def _texte(self, i: int, dits: int) -> np.ndarray:
        if (i, dits) in self.cache:
            return self.cache[(i, dits)]
        from .short_com import _lignes, _police
        mots = [m["w"] for m in self.ph[i]]
        rtl = any("\u0600" <= c <= "\u06ff" for m in mots for c in m)
        txt = [m if rtl else m.upper() for m in mots]
        haut = ZONE[1] - ZONE[0]
        im = Image.new("RGBA", (W, haut), (0, 0, 0, 0))
        d, taille = ImageDraw.Draw(im), 150
        while True:
            f = _police(taille, " ".join(txt))
            lg, pas = _lignes(d, txt, f, W - 250), int(taille * 1.36)
            if (len(lg) * pas <= haut - 20 and all(d.textlength(x, font=f) <= W - 250 for x in txt)) or taille <= 56:
                break
            taille -= 6
        # en or : le chiffre s'il y en a un, sinon le mot le plus long
        cle = {k for k, m in enumerate(txt) if re.search(r"\d", m)} or {max(range(len(txt)), key=lambda k: len(txt[k]))}
        y, esp = (haut - pas * len(lg)) // 2, d.textlength(" ", font=f) + 10
        for ligne in lg:
            ordre = list(reversed(ligne)) if rtl else ligne
            larg = [d.textlength(txt[k], font=f) for k in ordre]
            x = (W - sum(larg) - esp * (len(ordre) - 1)) / 2
            for k, lw in zip(ordre, larg):
                if k < dits:
                    d.text((x, y), txt[k], font=f, fill=(255, 208, 60, 255) if k in cle else (255, 255, 255, 255),
                           stroke_width=8, stroke_fill=(0, 0, 0, 235))
                x += lw + esp
            y += pas
        self.cache = {q: v for q, v in self.cache.items() if q[0] == i}
        self.cache[(i, dits)] = np.asarray(im)
        return self.cache[(i, dits)]

    def image(self, t: float, k: int) -> np.ndarray:
        from .short_com import poser
        im = self.fond(t, k)
        i = max((j for j, g in enumerate(self.ph) if g[0]["t0"] <= t + 0.05), default=None)
        if i is not None:
            g = self.ph[i]
            dits = sum(1 for m in g if m["t0"] <= t + 0.05)
            age = t - g[max(0, dits - 1)]["t0"]
            poser(im, self._texte(i, dits), ZONE[0], echelle=1.0 + 0.05 * max(0.0, 1 - age / 0.12))
        return im
