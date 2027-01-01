"""Rendu ffmpeg, segment par segment (mémoire faible, robuste), puis assemblage sans ré-encodage.

- plein cadre : toi, avec des zooms de relance qui changent à chaque coupe (les coupes deviennent invisibles) ;
- partage d'écran : fond = toi flouté teinté bleu nuit, toi dans un cadre arrondi avec ombre, média qui glisse
  à côté (photo animée en lent travelling) ; fondu enchaîné depuis et vers le plein cadre ;
- extrait inséré : tu disparais, transition glissée depuis ton image, l'extrait joue avec son propre son, retour.
Le son est monté à part, à l'échantillon près (numpy) : pas de décalage son/image, pas de clic aux coupes."""
from __future__ import annotations

import logging
import math
import os
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import config as C
from .config import FPS, GEOM, SAMPLE_RATE, SIZE
from .panels import card_layers
from .util import clamp, frames, run

log = logging.getLogger("montage.render")
SPF = SAMPLE_RATE // FPS  # échantillons par image (1600)
X264 = ["-c:v", "libx264", "-preset", os.environ.get("X264_PRESET", "veryfast"), "-crf", os.environ.get("X264_CRF", "20"),
        "-pix_fmt", "yuv420p", "-r", str(FPS), "-g", str(FPS * 2), "-video_track_timescale", "15360", "-an"]


def _even(x: float) -> int:
    v = int(math.ceil(x))
    return v + (v % 2)


def face_in_output(face: dict, info: dict, orient: str, zmax: float = 1.2) -> dict:
    """Où est ton visage dans l'IMAGE MONTÉE (et non dans ta vidéo d'origine) : même calcul de cadrage que le rendu
    (recadrage, ou vidéo verticale au centre d'une image horizontale), au zoom le plus fort utilisé. Sert à placer les
    titres et bandeaux pour qu'ils ne couvrent JAMAIS ta bouche ni ton visage."""
    W, H = SIZE[orient]
    sw, sh = float(info.get("w") or W), float(info.get("h") or H)
    cy, fh = float(face.get("cy", 0.38)), float(face.get("fh", 0.3))
    pillar = orient == "h" and sh > sw * 1.05
    if pillar:
        fhp = H * zmax
        y = clamp(cy * fhp - H * 0.42, 0, fhp - H)
        return dict(face, cy=(cy * fhp - y) / H, fh=fh * fhp / sh * sh / H)
    s_ = max(W / sw, H / sh) * zmax
    SH = sh * s_
    y1 = clamp(cy * SH - H * 0.42, 0, SH - H)
    return dict(face, cy=(cy * SH - y1) / H, fh=fh * SH / H)


class Ctx:
    def __init__(self, src: Path, info: dict, face: dict, orient: str, work: Path, ass_path: Path, fonts: Path | None):
        self.src, self.info, self.face, self.o, self.work = src, info, face, orient, work
        self.W, self.H = SIZE[orient]
        self.ass = ass_path
        self.fonts = fonts
        self.sw, self.sh = info["w"], info["h"]
        # vidéo VERTICALE montée en HORIZONTAL (format forcé) : toi en entier au centre, sur ton fond flouté teinté
        # (jamais de gros plan recadré et flou sur la tête)
        self.pillar = orient == "h" and self.sh > self.sw * 1.05
        # vidéo HORIZONTALE montée en VERTICAL : ton cadre est pris directement dans TA vidéo (tête entière + épaules), plus
        # jamais dans l'image déjà agrandie 1,8 × (visage géant coupé, flou, yeux « vampire » — 30/12/2026)
        self.large = orient == "v" and self.sw > self.sh * 1.2
        self._n = 0
        self.decor = None   # chaîne fond vert : {"bg", "decor", "period"} → logo qui tourne derrière toi (plans pleins)

    def decor_inputs(self, g, t: float, dur: float) -> tuple[int, int]:
        """Ajoute au graphe ta silhouette et le décor, calés EXACTEMENT sur le temps t de ta vidéo."""
        d = self.decor
        mi = g.inp("-ss", f"{max(0.0, t):.4f}", "-t", f"{dur:.4f}", "-i", d["matte"])
        di = g.inp("-stream_loop", "-1", "-ss", f"{max(0.0, t) % d['period']:.4f}", "-t", f"{dur:.4f}", "-i", d["decor"])
        return mi, di

    def _decor_pre(self, mi: int, di: int) -> str:
        """Début de chaîne (à la taille de ta vidéo) : toi (silhouette suivie) posé sur le décor (même fond + logo qui
        tourne). Se termine par une virgule : la suite (cadrage, zoom) s'enchaîne."""
        self._n += 1
        n = self._n
        return (f"format=yuva420p[dq{n}];"
                f"[{mi}:v]fps={FPS},setpts=N/{FPS}/TB,scale={self.sw}:{self.sh}:flags=bicubic,boxblur=2:1,"
                f"format=gray[dm{n}];"
                f"[dq{n}][dm{n}]alphamerge[df{n}];"
                f"[{di}:v]fps={FPS},setpts=N/{FPS}/TB[dd{n}];"
                f"[dd{n}][df{n}]overlay=shortest=1:format=auto,setsar=1,")

    def _pillar_geom(self, z: float = 1.0) -> tuple[int, int, int]:
        """Taille (largeur, hauteur) de ta vidéo au centre et son décalage x, pour le mode « vertical en horizontal »."""
        fh = _even(self.H * z)
        fw = _even(self.sw * fh / self.sh)
        return fw, fh, (self.W - fw) // 2

    def full_chain(self, z: float = 1.0, decor_in: tuple | None = None) -> str:
        pre = self._decor_pre(*decor_in) if (self.decor and decor_in) else ""
        return pre + self._frame_chain(z)

    def _frame_chain(self, z: float = 1.0) -> str:
        W, H = self.W, self.H
        if self.pillar:
            self._n += 1
            n = self._n
            fw, fh, x0 = self._pillar_geom(z)
            y = int(clamp(self.face["cy"] * fh - H * 0.42, 0, fh - H))
            bw, bh = W // 8, H // 8
            return (f"split[pa{n}][pb{n}];"
                    f"[pa{n}]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},boxblur=4:2,"
                    f"scale={W}:{H},eq=brightness=-0.08:saturation=0.45,colorchannelmixer=rr=0.82:gg=0.88:bb=1.0,"
                    f"setsar=1[pg{n}];"
                    f"[pb{n}]scale={fw}:{fh}:flags=bicubic,crop={fw}:{H}:0:{y},setsar=1[pf{n}];"
                    f"[pg{n}][pf{n}]overlay=x={x0}:y=0")
        s = max(W / self.sw, H / self.sh) * z
        SW, SH = _even(self.sw * s), _even(self.sh * s)
        x = int(clamp(self.face["cx"] * SW - W / 2, 0, SW - W))
        y = int(clamp(self.face["cy"] * SH - H * 0.42, 0, SH - H))
        return f"scale={SW}:{SH}:flags=bicubic,crop={W}:{H}:{x}:{y},setsar=1"

    def carte_chain(self) -> str:
        """Image de travail d'un plan qui te montre dans un cadre : ta vidéo entière si elle est horizontale en montage
        vertical, sinon le plein cadre habituel."""
        return f"scale={self.sw}:{self.sh}:flags=bicubic,setsar=1" if self.large else self.full_chain(1.0)

    def _carte_large(self, cw: int, ch: int) -> tuple[int, int, int, int]:
        """Fenêtre (l, h, x, y) dans ta vidéo : tête entière (front, barbe) sur ~60 % de la hauteur, jamais agrandie de
        plus de 1,25 × quand la vidéo le permet."""
        r = cw / ch
        tete = float(self.face.get("fh") or 0.3) * 1.5 * self.sh
        hh = clamp(max(tete / 0.60, ch / 1.25), 0.3 * self.sh, self.sh)
        ww = hh * r
        if ww > self.sw:
            ww, hh = float(self.sw), self.sw / r
        ww, hh = int(ww) // 2 * 2, int(hh) // 2 * 2
        return (ww, hh, int(clamp(self.face["cx"] * self.sw - ww / 2, 0, self.sw - ww)),
                int(clamp(self.face["cy"] * self.sh - hh * 0.44, 0, self.sh - hh)))

    def card_crop(self, cw: int, ch: int) -> str:
        """Recadrage (dans l'image plein cadre) pour le cadre arrondi : visage centré, proportions du cadre."""
        if self.large:
            ww, hh, x, y = self._carte_large(cw, ch)
            return f"crop={ww}:{hh}:{x}:{y},scale={cw}:{ch}:flags=lanczos,setsar=1"
        W, H = self.W, self.H
        lo, span = 0.0, float(W)          # zone de l'image où se trouve ta vidéo
        if self.pillar:                   # vertical en horizontal : le cadre ne prend que ta vidéo (pas le fond flou)
            fw, _, x0 = self._pillar_geom(1.0)
            fx, fy = x0 + self.face["cx"] * fw, self.face["cy"] * H
            lo, span = float(x0), float(fw)
        else:
            s = max(W / self.sw, H / self.sh)
            SW, SH = _even(self.sw * s), _even(self.sh * s)
            x1 = clamp(self.face["cx"] * SW - W / 2, 0, SW - W)
            y1 = clamp(self.face["cy"] * SH - H * 0.42, 0, SH - H)
            fx, fy = self.face["cx"] * SW - x1, self.face["cy"] * SH - y1
            if self.o == "h" and (os.environ.get("MONTAGE_PLATEAU") or "").strip().lower() == "oui":
                # PLATEAU (live vertical posé au centre du décor) : le cadre ne montre QUE l'image filmée, jamais ses bords
                # (épaules coupées net). Ta vidéo verticale (9:16) occupe la bande centrale ; on reste à 5 % de ses bords
                # fondus → tes épaules sortent du cadre arrondi comme sur un plan rapproché filmé en horizontal.
                fw = H * 9.0 / 16.0
                lo, span = (W - fw) / 2.0 + fw * 0.05, fw * 0.90
        r = cw / ch
        hh = H * 0.97
        ww = hh * r
        if ww > span * 0.98:
            ww = span * 0.98
            hh = ww / r
        ww, hh = int(ww) // 2 * 2, int(hh) // 2 * 2
        x = int(clamp(fx - ww / 2, lo, lo + span - ww))
        y = int(clamp(fy - hh * (0.32 if span < W * 0.5 else 0.40), H * 0.05 if span < W * 0.5 else 0, H - hh))
        return f"crop={ww}:{hh}:{x}:{y},scale={cw}:{ch}:flags=bicubic,setsar=1"

    def ass_tail(self, off: float) -> str:
        # habillage vertical : posé SOUS les textes (sous-titres, crédits, accroche) — voir Graph.run
        th = f"§HV{off:.4f}§" if (THEME is not None and self.o == "v" and not getattr(_TL, "notheme", False)) else ""
        if not self.ass or not Path(self.ass).exists():
            return th + "format=yuv420p"
        if th:
            fd = f":fontsdir='{self.fonts}'" if self.fonts and Path(self.fonts).is_dir() else ""
            return (f"{th}setpts=PTS+{off:.4f}/TB,ass=filename='{self.ass}'{fd},setpts=PTS-STARTPTS,"
                    "format=yuv420p")
        fd = f":fontsdir='{self.fonts}'" if self.fonts and Path(self.fonts).is_dir() else ""
        return f"setpts=PTS+{off:.4f}/TB,ass=filename='{self.ass}'{fd},setpts=PTS-STARTPTS,format=yuv420p"


# Habillage VERTICAL (montage/habillage_v.py) : newsroom / war room / story — None = rendu habituel
THEME = None
THEME_FAILS: list = []          # passages rendus SANS habillage après un échec (signalés dans PLAN.md)
# Habillage de chaîne (montage/chaine.py) : {"bug", "bug_xy", "end", "end_xy", "end_t0"} — None = aucun logo.
BRAND: dict | None = None
BRAND_FAILS: list = []          # segments rendus SANS logo après un échec (signalés dans PLAN.md)
FOND: str | None = None         # fond de plateau de la chaîne (chaines/<code>/fond-plateau.jpg), vidéo horizontale


def _fond(g: "Graph", ctx: "Ctx", source: str, sortie: str, fin: str = "") -> None:
    """Derrière toi et la carte : le plateau de la chaîne ; sans lui, ton image floutée teintée bleu nuit (comme avant)."""
    W, H = ctx.W, ctx.H
    if FOND and ctx.o == "h" and Path(FOND).exists():
        i = g.inp("-loop", "1", "-framerate", FPS, "-i", FOND)
        g.add(f"[{source}]scale=16:16,format=yuv420p[{sortie}_v]")
        g.add(f"[{i}:v]scale={W}:{H},setsar=1,format=yuv420p[{sortie}_f]")
        g.add(f"[{sortie}_v]scale={W}:{H}[{sortie}_s];[{sortie}_s][{sortie}_f]overlay=shortest=1{fin}[{sortie}]")
        return
    g.add(f"[{source}]scale={W // 6}:{H // 6},boxblur=6:2,scale={W}:{H},eq=brightness=-0.06:saturation=0.5{fin}[{sortie}_b]")
    g.add(f"color=c={C.ff_color(C.NAVY, 0.50)}:s={W}x{H}:r={FPS}[{sortie}_t]")
    g.add(f"[{sortie}_b][{sortie}_t]overlay=shortest=1,format=yuv420p[{sortie}]")

_TL = threading.local()         # par fil de rendu : t0 = début du segment dans la vidéo finale, off = logo désactivé


class Graph:
    def __init__(self):
        self.inputs: list[list[str]] = []
        self.lines: list[str] = []

    def inp(self, *args) -> int:
        self.inputs.append([str(a) for a in args])
        return len(self.inputs) - 1

    def add(self, s: str):
        self.lines.append(s)

    def _brand(self, label: str, n: int) -> str:
        """Ajoute le petit logo permanent (et le grand logo de fin) par-dessus l'image finale du segment."""
        b = BRAND
        if not b or getattr(_TL, "off", False) or not (b.get("bug") or b.get("end")):
            return label
        t0 = getattr(_TL, "t0", None)
        d = n / FPS
        cur = label
        end_rel = (b["end_t0"] - t0) if (b.get("end") and t0 is not None and b.get("end_t0") is not None) else None
        if end_rel is not None and end_rel >= d:
            end_rel = None                       # la carte de fin n'est pas dans ce segment
        if b.get("bug"):
            i = self.inp("-loop", "1", "-framerate", FPS, "-t", f"{d + 1:.3f}", "-i", b["bug"])
            x, y = b["bug_xy"]
            en = f":enable='lt(t,{max(0.0, end_rel):.3f})'" if end_rel is not None else ""
            self.add(f"[{cur}][{i}:v]overlay=x={x}:y={y}:format=auto{en},format=yuv420p[brand1]")
            cur = "brand1"
        if end_rel is not None:
            i = self.inp("-loop", "1", "-framerate", FPS, "-t", f"{d + 1:.3f}", "-i", b["end"])
            x, y = b["end_xy"]
            st = max(0.0, end_rel)
            self.add(f"[{i}:v]format=rgba,fade=t=in:st={st:.3f}:d=0.5:alpha=1[brandl]")
            self.add(f"[{cur}][brandl]overlay=x={x}:y={y}:format=auto:enable='gte(t,{st:.3f})',format=yuv420p[brand2]")
            cur = "brand2"
        return cur

    def _theme(self, n: int):
        """Remplace le repère §HV…§ (posé par ass_tail) par l'habillage vertical, sous les textes."""
        import re as _re
        for k, ln in enumerate(self.lines):
            m = _re.search(r"§HV([0-9.]+)§", ln)
            if not m:
                continue
            off = float(m.group(1))
            cur = THEME.graph(self, "hvin", off, n / FPS, getattr(_TL, "state", "solo"), FPS)
            self.lines[k] = ln.replace(m.group(0), f"format=yuv420p[hvin];[{cur}]format=yuv420p,")
        return

    def run(self, out: Path, n: int, label: str, script: Path):
        if THEME is not None and any("§HV" in ln for ln in self.lines):
            self._theme(n)
        label = self._brand(label, n)
        script.write_text(";\n".join(self.lines), encoding="utf-8")
        cmd = ["ffmpeg", "-y"]
        for i in self.inputs:
            cmd += i
        cmd += ["-filter_complex_script", str(script), "-map", f"[{label}]", "-frames:v", str(n)] + X264 + [str(out)]
        run(cmd, timeout=3600)


def _talk(g: Graph, ctx: Ctx, atoms, chain_for, decor: bool = False) -> str:
    """Concatène les morceaux de ta vidéo (chacun avec son propre traitement) → étiquette [cat].
    decor=True (plans pleins, chaîne fond vert) : chain_for(at, dec) reçoit ta silhouette et le décor calés sur at."""
    labels = []
    use_d = decor and ctx.decor is not None

    def chain(at, t0, dur):
        return chain_for(at, ctx.decor_inputs(g, t0, dur)) if use_d else chain_for(at)
    for k, at in enumerate(atoms):
        n = frames(at.b - at.a)
        i = g.inp("-ss", f"{at.a:.4f}", "-t", f"{at.b - at.a + 0.6:.4f}", "-i", ctx.src)
        g.add(f"[{i}:v]fps={FPS},tpad=stop_mode=clone:stop_duration=1,trim=end_frame={n},setpts=N/{FPS}/TB,"
              f"{chain(at, at.a, at.b - at.a + 0.6)},settb=1/{FPS},format=yuv420p[t{k}]")
        nx = min(frames(getattr(at, "xin", 0.0) or 0.0), n - 1)
        if k > 0 and nx >= 3 and getattr(at, "xfrom", None) is not None:
            # fondu doux : les images du silence supprimé (juste après le morceau précédent) se fondent dans celui-ci —
            # la durée ne change pas, le son reste parfaitement synchro
            p = at.xfrom
            j = g.inp("-ss", f"{p.b:.4f}", "-t", f"{nx / FPS + 0.6:.4f}", "-i", ctx.src)
            g.add(f"[{j}:v]fps={FPS},tpad=stop_mode=clone:stop_duration=1,trim=end_frame={nx + 2},setpts=N/{FPS}/TB,"
                  f"{chain(p, p.b, nx / FPS + 0.6)},settb=1/{FPS},format=yuv420p[xa{k}]")
            g.add(f"[xa{k}][t{k}]xfade=transition=fade:duration={nx / FPS:.4f}:offset=0,"
                  f"trim=end_frame={n},setpts=N/{FPS}/TB[tx{k}]")
            labels.append(f"[tx{k}]")
            continue
        labels.append(f"[t{k}]")
    if len(labels) == 1:
        g.add(f"{labels[0]}null[cat]")
    else:
        g.add(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0[cat]")
    return "cat"


def render_full(seg, ctx: Ctx, out: Path):
    if THEME is not None and ctx.o == "v" and not THEME.lay["full"] and not getattr(_TL, "notheme", False):
        return _render_full_cam(seg, ctx, out)
    g = Graph()
    _talk(g, ctx, seg.atoms, lambda at, dec=None: ctx.full_chain(at.zoom, decor_in=dec), decor=True)
    g.add(f"[cat]tpad=stop_mode=clone:stop_duration=1,{ctx.ass_tail(seg.out0)}[out]")
    g.run(out, seg.n, "out", out.with_suffix(".txt"))


def _render_full_cam(seg, ctx: Ctx, out: Path):
    """Habillage vertical (newsroom, war room) : toi seul = toi dans ton cadre, à sa place (le reste de l'image est
    couvert par l'habillage : sommaire, titres)."""
    W, H, N = ctx.W, ctx.H, seg.n
    cx, cy, cw, ch = GEOM[ctx.o]["left"]["card"]
    P = C.SHADOW_PAD
    lay = card_layers(cw, ch, ctx.work / "layers")
    g = Graph()
    _talk(g, ctx, seg.atoms, lambda at: ctx.carte_chain())
    tdur = seg.dur + 1
    im_mask = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", lay["mask"])
    im_under = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", lay["under"])
    im_over = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", lay["over"])
    g.add(f"color=c={C.ff_color(C.NAVY_DEEP)}:s={W}x{H}:r={FPS},format=yuv420p[bg]")
    g.add(f"[cat]{ctx.card_crop(cw, ch)},format=yuva420p[cv]")
    g.add(f"[{im_mask}:v]format=gray,scale={cw}:{ch}[mk]")
    g.add("[cv][mk]alphamerge[card]")
    g.add(f"[bg][{im_under}:v]overlay=x={cx - P}:y={cy - P}:shortest=1[b1]")
    g.add(f"[b1][card]overlay=x={cx}:y={cy}:shortest=1[b2]")
    g.add(f"[b2][{im_over}:v]overlay=x={cx}:y={cy}:shortest=1,fps={FPS},settb=1/{FPS},format=yuv420p[b3]")
    g.add(f"[b3]tpad=stop_mode=clone:stop_duration=1,{ctx.ass_tail(seg.out0)}[out]")
    g.run(out, N, "out", out.with_suffix(".txt"))


def render_split(seg, ctx: Ctx, out: Path):
    W, H, D, N = ctx.W, ctx.H, seg.dur, seg.n
    geo = GEOM[ctx.o][seg.side]
    cx, cy, cw, ch = geo["card"]
    px, py, pw, ph = geo["panel"]
    P = C.SHADOW_PAD
    lay = card_layers(cw, ch, ctx.work / "layers")
    panel = seg.panel["v"]["asset"]
    g = Graph()
    _talk(g, ctx, seg.atoms, lambda at: ctx.carte_chain())
    tdur = D + 1
    im_mask = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", lay["mask"])
    im_under = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", lay["under"])
    im_over = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", lay["over"])
    fa_n = min(int(0.5 * FPS), N // 3)
    fb_n = min(int(0.42 * FPS), N // 3)
    # ⚠ MÉMOIRE : jamais de branche « fin du plan » (trim=start_frame) sur un split : ffmpeg y garderait TOUTES les images
    # du plan en mémoire jusqu'à la fin (≈ 3 Mo par image en 1080p → plusieurs Go pour un plan d'une minute, la machine
    # GitHub est tuée). Les fondus d'entrée / sortie se font donc par transparence du composé POSÉ SUR ton plan plein
    # cadre, les deux branches avançant au même rythme (mémoire constante, quelle que soit la durée du plan).
    g.add("[cat]split=3[cbg][ccard][cplain]")
    _fond(g, ctx, "cbg", "bg")
    g.add(f"[ccard]{ctx.card_crop(cw, ch)},format=yuva420p[cv]")
    g.add(f"[{im_mask}:v]format=gray,scale={cw}:{ch}[mk]")
    if (cw, ch) == (W, H):   # habillage « story » : toi en plein écran (ni coins arrondis, ni filet, ni ombre)
        g.add("[mk]nullsink")
        g.add(f"[{im_under}:v]nullsink")
        g.add("[cv]format=yuv420p[card]")
        g.add("[bg][card]overlay=x=0:y=0:shortest=1[b2]")
        g.add(f"[b2][{im_over}:v]overlay=x=0:y=0:shortest=1:enable='lt(t,0)'[b3]")
    else:
        g.add("[cv][mk]alphamerge[card]")
        g.add(f"[bg][{im_under}:v]overlay=x={cx - P}:y={cy - P}:shortest=1[b1]")
        g.add(f"[b1][card]overlay=x={cx}:y={cy}[b2]")
        g.add(f"[b2][{im_over}:v]overlay=x={cx}:y={cy}:shortest=1[b3]")
    # carte média (avec photo animée derrière le trou du cadre)
    panel, ox, oy = _fit_panel(panel, px, py, pw, ph, ctx.work)
    fw, fh = panel["size"]
    im_frame = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", panel["frame"])
    if panel.get("photo") and panel.get("hole"):
        hx, hy, hw, hh = panel["hole"]
        if panel.get("video"):      # la vidéo commentée CONTINUE (sans son) à côté de toi ; trop courte : dernière image gardée
            im_photo = g.inp("-ss", f"{panel['vdeb']:.3f}", "-t", f"{tdur:.3f}", "-i", panel["video"])
            g.add(f"[{im_photo}:v]setpts=PTS-STARTPTS,fps={FPS},{panel['vf']},scale={hw}:{hh},setsar=1,format=yuv420p,"
                  f"tpad=stop_mode=clone:stop_duration={tdur:.3f},trim=duration={tdur:.3f},setpts=PTS-STARTPTS[kb]")
        else:
            im_photo = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", panel["photo"])
            tf = max(1, N)
            zx = "iw/2-(iw/zoom/2)" if seg.side == "left" else "(iw-iw/zoom)*0.35"
            g.add(f"[{im_photo}:v]zoompan=z='1.0+0.085*on/{tf}':x='{zx}':y='ih/2-(ih/zoom/2)':d=1:s={hw}x{hh}:fps={FPS},"
                  f"setsar=1[kb]")
        g.add(f"color=c=black@0.0:s={fw}x{fh}:r={FPS},format=rgba[pc]")
        g.add(f"[pc][kb]overlay=x={hx}:y={hy}:format=rgb:shortest=1[pk]")
        g.add(f"[pk][{im_frame}:v]overlay=format=rgb:shortest=1[pn]")
    else:
        g.add(f"[{im_frame}:v]format=rgba[pn]")
    t_in, d_in, d_out = 0.18, 0.62, 0.45
    t_out = max(t_in + d_in + 0.2, D - d_out - 0.12)
    # mode commentaire : la vidéo commentée reste à l'écran d'un plan à l'autre (ni glissement, ni fondu de la carte
    # quand le plan voisin la montre déjà, ou quand on sort / entre dans un passage joué au même endroit)
    sp = seg.panel or {}
    still_in = bool(sp.get("persistent") and (sp.get("cont_in") or sp.get("after_insert")))
    still_out = bool(sp.get("persistent") and (sp.get("cont_out") or sp.get("before_insert")))
    if still_in:
        t_in, d_in = -10.0, 0.001
    if still_out:
        t_out = D + 10
    fades = ([] if still_in else [f"fade=t=in:st={t_in}:d={d_in * 0.7:.3f}:alpha=1"]) + \
        ([] if still_out else [f"fade=t=out:st={t_out:.3f}:d={d_out}:alpha=1"])
    g.add(f"[pn]{','.join(fades) or 'null'}[pf]")
    x1 = ox
    if ctx.o == "h":
        x0 = W + 40 if seg.side == "left" else -fw - 40
        x2 = x0
        xe = (f"if(lt(t,{t_in}),{x0},if(lt(t,{t_in + d_in}),{x0}+({x1}-({x0}))*(1-pow(1-(t-{t_in})/{d_in},3)),"
              f"if(lt(t,{t_out:.3f}),{x1},{x1}+({x2}-({x1}))*pow((t-{t_out:.3f})/{d_out},3))))")
        ye = f"{oy}"
    else:
        y1 = oy
        y0 = H + 40
        xe = f"{x1}"
        ye = (f"if(lt(t,{t_in}),{y0},if(lt(t,{t_in + d_in}),{y0}+({y1}-({y0}))*(1-pow(1-(t-{t_in})/{d_in},3)),"
              f"if(lt(t,{t_out:.3f}),{y1},{y1}+({y0}-({y1}))*pow((t-{t_out:.3f})/{d_out},3))))")
    g.add(f"[b3][pf]overlay=x='{xe}':y='{ye}':eval=frame:shortest=1[b4]")
    norm = f"fps={FPS},settb=1/{FPS},format=yuv420p"
    g.add(f"[b4]{norm}[comp]")
    # fondu depuis / vers ton plan plein cadre (même rendu qu'avant : mélange linéaire), sans tampon d'images
    fx = [] if still_in else [f"fade=t=in:st=0:d={fa_n / FPS:.4f}:alpha=1"]
    fx += [] if still_out else [f"fade=t=out:st={(N - fb_n) / FPS:.4f}:d={fb_n / FPS:.4f}:alpha=1"]
    if ctx.o == "h" and (os.environ.get("MONTAGE_PLATEAU") or "").strip().lower() == "oui":
        fx = []    # plateau : jamais de fondu par ton plan plein cadre (on y voyait les bords de ta vidéo verticale)
    if not fx:       # (mode commentaire) plan entre deux plans de même mise en page : ni fondu d'entrée ni de sortie
        g.add("[cplain]nullsink")
        g.add("[comp]null[x2]")
    else:
        g.add(f"[cplain]{ctx._frame_chain(1.0) + ',' if ctx.large else ''}{norm}[pl]")
        g.add(f"[comp]format=yuva420p,{','.join(fx)}[ca]")
        g.add(f"[pl][ca]overlay=x=0:y=0:shortest=1,{norm}[x2]")
    g.add(f"[x2]tpad=stop_mode=clone:stop_duration=1,{ctx.ass_tail(seg.out0)}[out]")
    g.run(out, N, "out", out.with_suffix(".txt"))


def _fit_panel(panel: dict, px: int, py: int, pw: int, ph: int, work: Path):
    """Carte faite pour un autre format (ex. version verticale d'un montage horizontal) : réduite à l'identique (texte,
    photo, ombre) pour tenir dans la zone média, centrée. Retourne (carte, x, y du coin de l'image avec son ombre)."""
    P = C.SHADOW_PAD
    fw, fh = panel["size"]
    if abs(fw - (pw + 2 * P)) <= 2 and abs(fh - (ph + 2 * P)) <= 2:
        return panel, px - P, py - P
    from PIL import Image
    k = min(pw / max(1, fw - 2 * P), ph / max(1, fh - 2 * P))
    nw, nh = max(2, int(fw * k)), max(2, int(fh * k))
    d = work / "panels_fit"
    d.mkdir(parents=True, exist_ok=True)
    stem = Path(panel["frame"]).stem
    fr = d / f"{stem}_{pw}x{ph}.png"
    if not fr.exists():
        Image.open(panel["frame"]).resize((nw, nh), Image.LANCZOS).save(fr)
    out = dict(panel, frame=str(fr), size=(nw, nh))
    if panel.get("photo") and panel.get("hole"):
        hx, hy, hw, hh = panel["hole"]
        out["hole"] = (int(hx * k), int(hy * k), max(2, int(hw * k)) // 2 * 2, max(2, int(hh * k)) // 2 * 2)
    pk = int(P * k)
    return out, px + (pw - (nw - 2 * pk)) // 2 - pk, py + (ph - (nh - 2 * pk)) // 2 - pk


def freeze(ctx: Ctx, t: float, out: Path, carte: bool = False) -> Path:
    """Image fixe de toi à l'instant t (carte=True : pour ton cadre, voir Ctx.carte_chain)."""
    t = max(0.0, min(t, ctx.info["duration"] - 0.05))
    if ctx.decor and not (carte and ctx.large):   # même image que le plan plein (logo derrière toi), pour un fondu sans saut
        try:
            d = ctx.decor
            run(["ffmpeg", "-y", "-ss", f"{t:.4f}", "-i", ctx.src, "-ss", f"{t:.4f}", "-i", d["matte"],
                 "-ss", f"{t % d['period']:.4f}", "-i", d["decor"], "-filter_complex",
                 f"[0:v]{ctx.full_chain(1.0, decor_in=(1, 2))}[o]", "-map", "[o]", "-frames:v", "1", out])
            return out
        except Exception as e:  # noqa: BLE001
            log.warning("image fixe avec décor impossible (%s) : sans décor", str(e)[-200:])
    run(["ffmpeg", "-y", "-ss", f"{t:.4f}", "-i", ctx.src, "-frames:v", "1", "-vf", ctx.carte_chain() if carte else ctx.full_chain(1.0), out])
    return out


_ECOUTE_LOCK = __import__("threading").Lock()


def _ecoute(ctx: Ctx):
    with _ECOUTE_LOCK:
        if getattr(ctx, "_ecoute", None) is None:
            from .ecoute import Ecoute
            ctx._ecoute = Ecoute(ctx.src, ctx.work)
        return ctx._ecoute


def listen_clip(ctx: Ctx, t: float, out: Path, dur: float = 0.0) -> Path | None:
    """Toi qui ÉCOUTES pendant un extrait (voir ecoute.py) : plusieurs vrais moments où ta bouche est FERMÉE (mesurée),
    toujours en avant, légèrement ralentis, reliés par des fondus — jamais d'aller-retour, jamais une bouche qui bat.
    None → image fixe de toi bouche fermée (listen_still)."""
    if dur <= 0:
        return None
    try:
        from .ecoute import build
        e = _ecoute(ctx)
        return build(ctx, e.pick(dur, t), dur, out, chaine=ctx.carte_chain)
    except Exception as e:  # noqa: BLE001
        log.warning("toi qui écoutes impossible (%s) → image fixe bouche fermée", str(e)[-200:])
        return None


def listen_still(ctx: Ctx, t: float, out: Path) -> Path | None:
    """Image de toi BOUCHE FERMÉE (mesurée) la plus proche de ce moment ; None si la mesure n'est pas disponible."""
    try:
        from .ecoute import best_frame
        tb = best_frame(_ecoute(ctx).data(), t)
        return freeze(ctx, tb, out, carte=True) if tb is not None else None
    except Exception as e:  # noqa: BLE001
        log.warning("image bouche fermée impossible (%s)", str(e)[-200:])
        return None


def _dims(asset: dict) -> tuple[int, int]:
    """Largeur, hauteur de la vidéo d'un extrait (mémorisées dans l'extrait)."""
    if not asset.get("_wh"):
        try:
            from .util import probe
            i = probe(asset["video"])
            asset["_wh"] = (int(i["w"] or 0), int(i["h"] or 0))
        except Exception:  # noqa: BLE001
            asset["_wh"] = (0, 1)
    return asset["_wh"]


def cadre_v() -> dict:
    """Cadrage de la vidéo commentée dans la version verticale ({} = mise en page habituelle)."""
    from .commentaire import CADRE_V
    return CADRE_V


OPENER_NOTES: list = []   # comment l'ouverture choc a été habillée (PLAN.md)
INSERT_NOTES: list = []   # extraits du milieu qui n'ont pas pu être encadrés (PLAN.md)


def _opener_framed(seg, ctx: Ctx, out: Path, pa: Path, pb: Path, mode: str, opener: bool = True,
                   listen: Path | None = None, still: Path | None = None):
    """Ouverture choc JAMAIS en plein écran (règle YouTube contenu réutilisé / monétisation) :
      cadre : toi (image de ta 1re prise, très lent zoom) dans ton cadre arrondi + l'extrait dans un cadre arrondi à
              côté (horizontal) ou dessous (vertical), sur ton fond flouté teinté bleu nuit — sobre, pas « bling » ;
      simple : l'extrait réduit à 80 %, centré, sur ce même fond (repli si le cadre échoue).
    Le petit logo de la chaîne s'ajoute par-dessus comme partout (Graph.run). Fin : fondu vers ta 1re prise."""
    ins = seg.insert["asset"]
    N = seg.n
    W, H = ctx.W, ctx.H
    P = C.SHADOW_PAD
    tdur = N / FPS + 1
    g = Graph()
    i_clip = g.inp("-i", ins["video"])
    lc = listen if mode == "cadre" else None
    if lc:   # toi qui écoutes : vrais moments bouche fermée, en avant, aussi longs que l'extrait (aucune boucle)
        i_a = g.inp("-t", f"{tdur:.3f}", "-i", lc)
    else:    # image de toi bouche fermée (mesurée), sinon ta dernière image
        i_a = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", still or pa)
    i_b = g.inp("-loop", "1", "-framerate", FPS, "-t", "1", "-i", pb)
    norm = f"fps={FPS},settb=1/{FPS},format=yuv420p"
    dout = min(0.45, N / FPS / 4)
    g.add(f"[{i_clip}:v]{norm},setpts=N/{FPS}/TB,tpad=stop_mode=clone:stop_duration=1,trim=end_frame={N}[cl]")
    g.add(f"[{i_a}:v]fps={FPS},setsar=1,split=2[abg][acard]")
    _fond(g, ctx, "abg", "bg", f",trim=end_frame={N + 2}")
    if mode == "cadre":
        geo = GEOM[ctx.o]["left"]
        cx, cy, cw, ch = geo["card"]
        px, py, pw, ph = geo["panel"]
        lay = card_layers(cw, ch, ctx.work / "layers")
        if ctx.o == "h" and _dims(ins)[1] > _dims(ins)[0] * 1.15:
            # vidéo commentée VERTICALE (mode commentaire) : la plus grande possible dans sa fenêtre, entière
            from .commentaire import contenir
            vw, vh = contenir(pw, ph, *_dims(ins))
        elif ctx.o == "h":   # extrait entier visible (aucune partie coupée), centré dans la zone média
            vw, vh = pw // 2 * 2, int(pw * H / W) // 2 * 2
        elif ins.get("_com") and cadre_v():
            vw, vh = cadre_v()["vw"], cadre_v()["vh"]
        elif ins.get("_com") and _dims(ins)[1] > _dims(ins)[0] * 1.15:
            # vertical, vidéo COMMENTÉE verticale : entière (jamais recadrée), comme son cadre « en pause »
            from .commentaire import contenir
            vw, vh = contenir(pw, ph, *_dims(ins))
        elif _dims(ins)[0] > _dims(ins)[1] * 1.2:
            # vertical, extrait préparé en horizontal (version verticale d'un montage horizontal) : en entier
            vw, vh = pw // 2 * 2, min(ph, int(pw * _dims(ins)[1] / _dims(ins)[0])) // 2 * 2
        else:              # vertical : la zone sous toi est remplie (centre de l'extrait)
            vw, vh = pw // 2 * 2, ph // 2 * 2
        vx, vy = px + (pw - vw) // 2, py + (ph - vh) // 2
        lv = card_layers(vw, vh, ctx.work / "layers")
        ims = {n_: g.inp("-loop", "1", "-framerate", FPS, "-t", f"{tdur:.3f}", "-i", f_)
               for n_, f_ in (("m", lay["mask"]), ("u", lay["under"]), ("o", lay["over"]),
                              ("vm", lv["mask"]), ("vu", lv["under"]), ("vo", lv["over"]))}
        g.add(f"[acard]{ctx.card_crop(cw, ch)},zoompan=z='1.0+0.04*on/{max(1, N)}':x='iw/2-(iw/zoom/2)':"
              f"y='ih/2-(ih/zoom/2)':d=1:s={cw}x{ch}:fps={FPS},setsar=1,format=yuva420p[cv]")
        g.add(f"[{ims['m']}:v]format=gray,scale={cw}:{ch}[mk]")
        if (cw, ch) == (W, H):   # habillage « story » : toi (qui écoutes) en plein écran
            g.add("[mk]nullsink")
            g.add(f"[{ims['u']}:v]nullsink")
            g.add("[cv]format=yuv420p[card]")
            g.add("[bg][card]overlay=x=0:y=0:shortest=1[b2]")
            g.add(f"[b2][{ims['o']}:v]overlay=x=0:y=0:shortest=1:enable='lt(t,0)'[b3]")
        else:
            g.add("[cv][mk]alphamerge[card]")
            g.add(f"[bg][{ims['u']}:v]overlay=x={cx - P}:y={cy - P}:shortest=1[b1]")
            g.add(f"[b1][card]overlay=x={cx}:y={cy}:shortest=1[b2]")
            g.add(f"[b2][{ims['o']}:v]overlay=x={cx}:y={cy}:shortest=1[b3]")
        cv_ = cadre_v() if (ctx.o == "v" and ins.get("_com")) else None
        r_ = cv_["r"] if cv_ else 1        # l'extrait préparé peut avoir un fond flouté autour : on ne garde que la vidéo
        coupe = (f"crop='trunc(min(iw,ih*{r_:.5f})/2)*2':'trunc(min(ih,iw/{r_:.5f})/2)*2',scale={cv_['nw']}:{cv_['nh']}:flags=bicubic,crop={vw}:{vh}:{cv_['x']}:{cv_['y']}" if cv_ else
                 f"scale={vw}:{vh}:force_original_aspect_ratio=increase:flags=bicubic,crop={vw}:{vh}")
        g.add(f"[cl]{coupe},setsar=1,format=yuva420p[clv]")
        g.add(f"[{ims['vm']}:v]format=gray,scale={vw}:{vh}[vmk]")
        g.add("[clv][vmk]alphamerge[clr]")
        g.add(f"[b3][{ims['vu']}:v]overlay=x={vx - P}:y={vy - P}:shortest=1[b4]")
        g.add(f"[b4][clr]overlay=x={vx}:y={vy}:shortest=1[b5]")
        g.add(f"[b5][{ims['vo']}:v]overlay=x={vx}:y={vy}:shortest=1,{norm}[x1]")
    else:
        vw, vh = int(W * 0.8) // 2 * 2, int(H * 0.8) // 2 * 2
        g.add("[acard]nullsink")
        g.add(f"[cl]scale={vw}:{vh}:force_original_aspect_ratio=decrease:flags=bicubic,setsar=1[clv]")
        g.add(f"[bg][clv]overlay=x=(W-w)/2:y=(H-h)/2:shortest=1,{norm}[x1]")
    g.add(f"[{i_b}:v]{norm}[fb]")
    com = bool(ins.get("_com"))   # mode commentaire : la vidéo « repart » / « se met en pause » sur place (coupe nette)
    if not opener and not com:   # extrait au milieu : fondu doux depuis ton plan (pas de coupe sèche)
        din = min(0.5, N / FPS / 4)
        i_a2 = g.inp("-loop", "1", "-framerate", FPS, "-t", "1", "-i", pa)
        g.add(f"[{i_a2}:v]{norm}[fa]")
        g.add(f"[fa][x1]xfade=transition=fade:duration={din:.3f}:offset=0[x1b]")
        g.add(f"[x1b]trim=end_frame={N},setpts=PTS-STARTPTS[x1c]")
        x1 = "x1c"
    else:
        x1 = "x1"
    if com:
        g.add("[fb]nullsink")
        g.add(f"[{x1}]null[x2]")
    else:
        g.add(f"[{x1}][fb]xfade=transition=fade:duration={dout:.3f}:offset={N / FPS - dout:.4f}[x2]")
    g.add(f"[x2]tpad=stop_mode=clone:stop_duration=1,{ctx.ass_tail(seg.out0)}[out]")
    g.run(out, N, "out", out.with_suffix(".txt"))


def render_insert(seg, ctx: Ctx, out: Path, prev_t: float, next_t: float, k: int):
    ins = seg.insert["asset"]
    N = seg.n
    if seg.insert.get("collage"):      # 💥 collage choc : déjà dessiné plein cadre, au format demandé
        g = Graph()
        i_ = g.inp("-i", ins["collage"].video(ctx.W, ctx.H))
        g.add(f"[{i_}:v]fps={FPS},setsar=1,setpts=N/{FPS}/TB,tpad=stop_mode=clone:stop_duration=1,trim=end_frame={N},format=yuv420p,"
              f"{ctx.ass_tail(seg.out0)}[out]")
        g.run(out, N, "out", out.with_suffix(".txt"))
        return
    opener = bool(seg.insert.get("opener"))
    pa = freeze(ctx, prev_t, ctx.work / f"freeze_{k}_a.png")
    pb = freeze(ctx, next_t, ctx.work / f"freeze_{k}_b.png")
    listen = listen_clip(ctx, prev_t, ctx.work / f"listen_{k}.mp4", N / FPS + 1)
    still = None if listen else listen_still(ctx, prev_t, ctx.work / f"freeze_{k}_ecoute.png")
    if ctx.large and still is None:      # ton cadre est pris dans ta vidéo entière : même image de repli
        still = freeze(ctx, prev_t, ctx.work / f"freeze_{k}_carte.png", carte=True)
    if opener:   # ouverture choc : jamais en plein écran — toi visible à côté, sinon extrait réduit sur ton fond
        for mode in ("cadre", "simple"):
            try:
                try:
                    _opener_framed(seg, ctx, out, pa, pb, mode, listen=listen, still=still)
                except Exception:  # noqa: BLE001 - toi qui écoutes en échec : même habillage, image fixe
                    if not listen:
                        raise
                    _opener_framed(seg, ctx, out, pa, pb, mode, still=still)
                OPENER_NOTES.append("ouverture choc habillée : " + (
                    "toi dans ton cadre + l'extrait dans un cadre à côté (jamais en plein écran)" if mode == "cadre"
                    else "extrait réduit à 80 % sur ton fond (le cadre n'a pas pu être fait)"))
                return
            except Exception as e:  # noqa: BLE001
                log.warning("ouverture choc (%s) en échec : %s", mode, str(e)[-400:])
        OPENER_NOTES.append("⚠ ouverture choc : habillage impossible → image fixe de toi à la place de l'extrait")
        raise RuntimeError("ouverture choc : habillage impossible")
    # extrait au milieu de la vidéo : lui aussi JAMAIS en plein écran (contenu réutilisé) — toi visible à côté
    for mode in ("cadre", "simple"):
        try:
            try:
                _opener_framed(seg, ctx, out, pa, pb, mode, opener=False, listen=listen, still=still)
            except Exception:  # noqa: BLE001 - toi qui écoutes en échec : même habillage, image fixe
                if not listen:
                    raise
                _opener_framed(seg, ctx, out, pa, pb, mode, opener=False, still=still)
            if mode == "simple":
                INSERT_NOTES.append(f"extrait à {seg.out0:.0f} s : réduit à 80 % (le cadre n'a pas pu être fait)")
            return
        except Exception as e:  # noqa: BLE001
            log.warning("extrait %d (%s) en échec : %s", k, mode, str(e)[-400:])
    INSERT_NOTES.append(f"⚠ extrait à {seg.out0:.0f} s : habillage impossible → affiché en plein écran")
    g = Graph()
    i_clip = g.inp("-i", ins["video"])
    i_a = g.inp("-loop", "1", "-framerate", FPS, "-t", "1", "-i", pa)
    i_b = g.inp("-loop", "1", "-framerate", FPS, "-t", "1", "-i", pb)
    norm = f"fps={FPS},settb=1/{FPS},format=yuv420p"
    din, dout = min(0.55, N / FPS / 4), min(0.45, N / FPS / 4)
    g.add(f"[{i_clip}:v]scale={ctx.W}:{ctx.H}:force_original_aspect_ratio=decrease,pad={ctx.W}:{ctx.H}:(ow-iw)/2:(oh-ih)/2,"
          f"setsar=1,{norm},setpts=N/{FPS}/TB,tpad=stop_mode=clone:stop_duration=1,trim=end_frame={N}[cl]")
    g.add(f"[{i_a}:v]{norm}[fa]")
    g.add(f"[{i_b}:v]{norm}[fb]")
    if opener:  # ouverture : l'extrait démarre sur la toute première image (aucun noir, aucune transition)
        g.add("[fa]nullsink")
        g.add("[cl]null[x1]")
    else:
        g.add(f"[fa][cl]xfade=transition=smoothleft:duration={din:.3f}:offset=0[x1]")
    g.add(f"[x1][fb]xfade=transition=smoothright:duration={dout:.3f}:offset={N / FPS - dout:.4f}[x2]")
    g.add(f"[x2]tpad=stop_mode=clone:stop_duration=1,{ctx.ass_tail(seg.out0)}[out]")
    g.run(out, N, "out", out.with_suffix(".txt"))


def render_video(segs, ctx: Ctx, out: Path, workers: int = 2) -> Path:
    d = ctx.work / "segments"
    d.mkdir(parents=True, exist_ok=True)
    jobs = []
    for k, s in enumerate(segs):
        f = d / f"seg{k:04d}.mp4"
        if s.kind == "insert":
            prev = next((x for x in reversed(segs[:k]) if x.kind != "insert"), None)
            nxt = next((x for x in segs[k + 1:] if x.kind != "insert"), None)
            pt = prev.atoms[-1].b - 1 / FPS if prev else (nxt.atoms[0].a if nxt else 0)
            nt = nxt.atoms[0].a if nxt else pt
            jobs.append((render_insert, (s, ctx, f, pt, nt, k), f))
        elif s.kind == "split":
            jobs.append((render_split, (s, ctx, f), f))
        else:
            jobs.append((render_full, (s, ctx, f), f))

    def go(job):
        fn, args, f = job
        _TL.t0, _TL.off = args[0].out0, False
        _TL.state, _TL.notheme = ("solo" if args[0].kind == "full" else "media"), False
        try:
            if THEME is not None and ctx.o == "v":
                try:
                    fn(*args)
                    return f
                except Exception as e:  # noqa: BLE001 - l'habillage ne doit jamais coûter un passage
                    log.warning("segment %s : échec avec l'habillage vertical → nouvel essai sans : %s", f.name,
                                str(e)[-300:])
                    _TL.notheme = True
                    THEME_FAILS.append(f.name)
            try:
                fn(*args)
            except Exception as e:  # noqa: BLE001
                if not BRAND:
                    raise
                # le logo ne doit jamais coûter un segment : nouvel essai sans logo (signalé dans PLAN.md)
                log.warning("segment %s : échec avec le logo → nouvel essai sans logo : %s", f.name, str(e)[-300:])
                _TL.off = True
                fn(*args)
                BRAND_FAILS.append(f.name)   # réussi sans logo : c'était bien le logo
        except Exception as e:  # noqa: BLE001
            s = args[0]
            if s.kind == "full":
                raise
            # un effet en échec ne doit pas faire perdre la vidéo : repli en plein cadre (ou plan figé pour un extrait)
            log.warning("segment %s (%s) en échec → version simple : %s", f.name, s.kind, str(e)[-400:])
            if s.kind == "split":
                render_full(s, ctx, f)
            else:
                g = Graph()
                i = g.inp("-loop", "1", "-framerate", FPS, "-t", f"{s.dur + 1:.3f}", "-i",
                          ctx.work / f"freeze_{args[-1]}_a.png")
                g.add(f"[{i}:v]fps={FPS},format=yuv420p,{ctx.ass_tail(s.out0)}[out]")
                g.run(f, s.n, "out", f.with_suffix(".txt"))
        return f
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        files = list(ex.map(go, jobs))
        for k, _ in enumerate(files):
            if (k + 1) % 10 == 0 or k + 1 == len(files):
                log.info("rendu : %d/%d segments", k + 1, len(files))
    lst = d / "list.txt"
    lst.write_text("".join(f"file '{f.resolve()}'\n" for f in files), encoding="utf-8")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", out], timeout=1800)
    return out


# ------------------------------------------------------------------ son
def _read(path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        ch, n = w.getnchannels(), w.getnframes()
        a = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    a = a.reshape(-1, ch)
    if ch == 1:
        a = np.repeat(a, 2, axis=1)
    return a[:, :2]


def _wav_map(path) -> np.ndarray:
    """Son PCM 16 bits lu SANS le charger en mémoire (np.memmap) : une vidéo d'une heure ne sature jamais la machine."""
    import struct
    ch = bits = None
    with open(path, "rb") as f:
        head = f.read(12)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError("WAV illisible")
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                raise ValueError("WAV sans données")
            cid, size = hdr[:4], struct.unpack("<I", hdr[4:])[0]
            if cid == b"data":
                pos = f.tell()
                break
            body = f.read(size + (size & 1))
            if cid == b"fmt ":
                ch, bits = struct.unpack("<H", body[2:4])[0], struct.unpack("<H", body[14:16])[0]
    if ch is None or bits != 16:
        raise ValueError("WAV non 16 bits")
    total = (Path(path).stat().st_size - pos) // (2 * ch)
    if 0 < size < 0xFFFFFFF0:
        total = min(total, size // (2 * ch))
    return np.memmap(path, dtype=np.int16, mode="r", offset=pos, shape=(total, ch))


class _Main:
    """Accès par morceaux au son principal (float32 stéréo à la demande)."""

    def __init__(self, path):
        self.m = None
        try:
            self.m = _wav_map(path) if path and Path(path).exists() else None
        except (ValueError, OSError) as e:
            log.warning("son principal en lecture directe impossible (%s) : lecture complète", e)
            self.full = _read(path)

    def __len__(self):
        return len(self.m) if self.m is not None else len(self.full)

    def get(self, s0: int, n: int) -> np.ndarray:
        if self.m is None:
            return self.full[s0:s0 + n]
        x = np.asarray(self.m[s0:s0 + n], dtype=np.float32) / 32768.0
        if x.ndim == 1:
            x = x[:, None]
        if x.shape[1] == 1:
            x = np.repeat(x, 2, axis=1)
        return x[:, :2]


def _fade(x: np.ndarray, n_in: int, n_out: int) -> np.ndarray:
    x = x.copy()
    if n_in and len(x) > n_in:
        x[:n_in] *= np.linspace(0, 1, n_in, dtype=np.float32)[:, None]
    if n_out and len(x) > n_out:
        x[-n_out:] *= np.linspace(1, 0, n_out, dtype=np.float32)[:, None]
    return x


def sfx_whoosh(seed: int = 0) -> np.ndarray:
    """Souffle discret synthétisé (bruit filtré, enveloppe douce) — pas de musique."""
    rng = np.random.default_rng(seed)
    n = int(0.55 * SAMPLE_RATE)
    noise = rng.standard_normal(n).astype(np.float32)
    spec = np.fft.rfft(noise)
    f = np.fft.rfftfreq(n, 1 / SAMPLE_RATE)
    spec *= np.exp(-((np.log(f + 1) - np.log(1400)) ** 2) / 0.9)
    s = np.fft.irfft(spec, n).astype(np.float32)
    t = np.linspace(0, 1, n, dtype=np.float32)
    env = np.sin(np.pi * t ** 0.7) ** 2
    s = s * env
    s /= (np.abs(s).max() + 1e-9)
    pan = np.stack([s * (1 - 0.3 * t), s * (0.7 + 0.3 * t)], axis=1)
    return pan * 0.075


def sfx_chapter() -> np.ndarray:
    """Petit générique de chapitre façon journal télévisé, entièrement synthétisé (aucun droit d'auteur) :
    souffle montant 0,3 s → impact grave feutré + deux notes de cloche (mi puis si-mi à l'octave), qui s'éteignent
    en 1,5 s. Volume discret : présent sans couvrir ta voix. L'impact tombe 0,3 s après le début du son."""
    sr = SAMPLE_RATE
    n = int(1.9 * sr)
    t = np.arange(n, dtype=np.float32) / sr
    out = np.zeros(n, dtype=np.float32)
    # 1) souffle montant (bruit filtré passe-bande qui monte, 0 → 0,3 s)
    rng = np.random.default_rng(7)
    m = int(0.32 * sr)
    noise = rng.standard_normal(m).astype(np.float32)
    spec = np.fft.rfft(noise)
    f = np.fft.rfftfreq(m, 1 / sr)
    spec *= np.exp(-((np.log(f + 1) - np.log(2400)) ** 2) / 0.6)
    r = np.fft.irfft(spec, m).astype(np.float32)
    r /= np.abs(r).max() + 1e-9
    out[:m] += r * np.linspace(0, 1, m, dtype=np.float32) ** 2.2 * 0.35
    hit = int(0.30 * sr)
    th = t[:n - hit]
    # 2) impact grave feutré (sinus qui descend de 70 à 48 Hz)
    fr = 48 + 22 * np.exp(-th * 9)
    ph = 2 * np.pi * np.cumsum(fr) / sr
    out[hit:] += np.sin(ph) * np.exp(-th * 7) * 0.55 * np.minimum(1, th / 0.004)
    # 3) cloches (partiels inharmoniques d'une cloche tubulaire, attaque douce de 3 ms)

    def bell(f0, start, amp, decay=2.6):
        k0 = hit + int(start * sr)
        tt = t[:n - k0]
        env = np.exp(-tt * decay) * np.minimum(1, tt / 0.003)
        w = (np.sin(2 * np.pi * f0 * tt) + 0.42 * np.sin(2 * np.pi * f0 * 2.76 * tt) * np.exp(-tt * 3)
             + 0.18 * np.sin(2 * np.pi * f0 * 5.40 * tt) * np.exp(-tt * 6))
        out[k0:] += (w * env * amp).astype(np.float32)
    bell(659.3, 0.0, 0.42)      # mi
    bell(987.8, 0.0, 0.22)      # si (quinte)
    bell(1318.5, 0.13, 0.36)    # mi aigu : petite montée, signature « info »
    out[-int(0.08 * sr):] *= np.linspace(1, 0, int(0.08 * sr), dtype=np.float32)
    out /= np.abs(out).max() + 1e-9
    st = np.stack([out * 0.96, out], axis=1)
    return (st * 0.16).astype(np.float32)


BED_LEVEL = 0.04    # nappe sous les cartes : ≈ -40 dB efficaces, ~20 dB sous ta voix (≈ -20 dB) — discrète


def sfx_bed(dur: float, seed: int = 0) -> np.ndarray:
    """Nappe discrète façon journal d'information (BBC / Al Jazeera), entièrement synthétisée (aucun droit d'auteur) :
    accord feutré (la – mi – la) qui respire lentement + léger « tic » de rédaction toutes les 0,6 s.
    Montée douce 0,7 s, extinction 0,9 s. Pas de mélodie, pas de basse qui couvrirait ta voix."""
    sr = SAMPLE_RATE
    n = max(1, int(dur * sr))
    t = np.arange(n, dtype=np.float32) / sr
    rng = np.random.default_rng(1000 + seed)
    ph = rng.uniform(0, 2 * np.pi, 6)
    pad = np.zeros(n, dtype=np.float32)
    for k, (f0, a) in enumerate(((220.0, 1.0), (329.6, 0.55), (440.0, 0.35))):
        det = 1 + 0.0025 * (k + 1)       # deux voix légèrement désaccordées : son chaud, pas électronique
        pad += a * (np.sin(2 * np.pi * f0 * t + ph[k]) + np.sin(2 * np.pi * f0 * det * t + ph[k + 3])) / 2
    pad *= 0.75 + 0.25 * np.sin(2 * np.pi * 0.18 * t + ph[0])      # respiration lente
    pad /= np.abs(pad).max() + 1e-9
    tick = np.zeros(n, dtype=np.float32)
    m = int(0.025 * sr)
    tt = np.arange(m, dtype=np.float32) / sr
    click = (np.sin(2 * np.pi * 2600 * tt) * np.exp(-tt * 260)).astype(np.float32)
    step = int(0.6 * sr)
    for k0 in range(int(0.3 * sr), n - m, step):
        tick[k0:k0 + m] += click * (1.0 if (k0 // step) % 2 == 0 else 0.6)
    x = 0.8 * pad + 0.35 * tick
    env = np.ones(n, dtype=np.float32)
    a_, b_ = min(n // 2, int(0.7 * sr)), min(n // 2, int(0.9 * sr))
    if a_:
        env[:a_] = np.linspace(0, 1, a_, dtype=np.float32) ** 2
    if b_:
        env[-b_:] = np.linspace(1, 0, b_, dtype=np.float32) ** 2
    x = x * env / (np.abs(x).max() + 1e-9)
    return (np.stack([x, x * 0.97], axis=1) * BED_LEVEL).astype(np.float32)


def card_spans(segs) -> list[tuple[float, float]]:
    """(début, fin) dans la vidéo finale de chaque carte affichée à côté de toi (segments consécutifs regroupés)."""
    out, prev = [], None
    for s in segs:
        if s.kind == "split" and s.panel is not None and not (isinstance(s.panel, dict) and s.panel.get("ambient")):
            if prev is s.panel and out:
                out[-1] = (out[-1][0], s.out0 + s.dur)
            else:
                out.append((s.out0, s.out0 + s.dur))
            prev = s.panel
        else:
            prev = None
    return [(a, b) for a, b in out if b - a >= 1.0]


def sfx_tick() -> np.ndarray:   # (gardé pour compatibilité)
    return sfx_chapter()


def build_audio(segs, main_wav: Path, out: Path, sfx: bool, chapter_times: list) -> Path:
    total = sum(s.n for s in segs) * SPF
    buf = np.zeros((total, 2), dtype=np.float32)
    main = _Main(main_wav)
    pos, prev_end = 0, None
    cut_fade = int(0.008 * SAMPLE_RATE)
    for s in segs:
        if s.kind == "insert":
            n = s.n * SPF
            clip = _read(s.insert["asset"]["audio"])[:n]
            if len(clip) < n:
                clip = np.concatenate([clip, np.zeros((n - len(clip), 2), np.float32)])
            buf[pos:pos + n] = _fade(clip, int(0.05 * SAMPLE_RATE), int(0.25 * SAMPLE_RATE))
            pos += n
            prev_end = None
            continue
        for at in s.atoms:
            n = frames(at.b - at.a) * SPF
            s0 = int(round(at.a * SAMPLE_RATE))
            piece = main.get(s0, n)
            if len(piece) < n:
                piece = np.concatenate([piece, np.zeros((n - len(piece), 2), np.float32)])
            jump = prev_end is None or abs(at.a - prev_end) > 1e-3
            if jump:  # vraie coupe : micro-fondu pour éviter le clic
                if pos > cut_fade:
                    buf[pos - cut_fade:pos] *= np.linspace(1, 0, cut_fade, dtype=np.float32)[:, None]
                piece = _fade(piece, cut_fade, 0)
            buf[pos:pos + n] = piece
            pos += n
            prev_end = at.b
    if sfx:
        marks = []
        for k, s in enumerate(segs):
            if s.kind == "split" and isinstance(s.panel, dict) and s.panel.get("ambient"):
                continue   # carte d'habillage (ta phrase / chiffre) : en silence, jamais de « whoosh » à répétition
            if s.kind == "insert" and s.insert.get("collage"):
                continue   # le collage a déjà ses propres sons (sourds, très bas)
            if s.kind in ("split", "insert"):
                marks.append((s.out0 + (0.12 if s.kind == "split" else 0.0), k))
                marks.append((s.out0 + s.dur - 0.45, k + 1000))
        for t, k in marks:
            w = sfx_whoosh(k)
            p = int(max(0.0, t) * SAMPLE_RATE)
            e = min(total, p + len(w))
            buf[p:e] += w[:e - p]
        try:   # nappe très discrète sous chaque carte (article, presse, photo) — un bonus, jamais bloquant
            for k, (a, b) in enumerate(card_spans(segs)):
                bed = sfx_bed(b - a, k)
                p = int(max(0.0, a) * SAMPLE_RATE)
                e = min(total, p + len(bed))
                buf[p:e] += bed[:e - p]
        except Exception as e_:  # noqa: BLE001
            log.warning("nappe sous les cartes sautée : %s", e_)
        tk = sfx_chapter()
        for t in chapter_times:
            p = int(max(0.0, t - 0.25) * SAMPLE_RATE)   # l'impact tombe pile quand le bandeau arrive
            e = min(total, p + len(tk))
            buf[p:e] += tk[:e - p]
    peak = float(np.abs(buf).max()) if len(buf) else 0
    if peak > 0.99:
        buf *= 0.99 / peak
    with wave.open(str(out), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes((np.clip(buf, -1, 1) * 32767).astype(np.int16).tobytes())
    return out


def extract_main_audio(src: Path, info: dict, out: Path) -> Path:
    if info.get("audio"):
        run(["ffmpeg", "-y", "-i", src, "-vn", "-af", "highpass=f=60,loudnorm=I=-16:TP=-1.5:LRA=11", "-ac", "2",
             "-ar", SAMPLE_RATE, "-c:a", "pcm_s16le", out], timeout=3600)
    else:
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo", "-t", f"{info['duration']:.3f}",
             "-c:a", "pcm_s16le", out])
    return out


def mux(video: Path, audio: Path, out: Path, comment: str = "") -> Path:
    meta = ["-metadata", f"comment={comment}"] if comment else []
    run(["ffmpeg", "-y", "-i", video, "-i", audio, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
         "-b:a", "192k", "-movflags", "+faststart", "-shortest"] + meta + [out], timeout=1800)
    return out
