"""Miniatures YouTube fabriquées avec le montage — AUCUNE demande d'IA en plus.
  - HORIZONTALE 1280 x 720 : vidéo / première horizontale (toujours) ;
  - DIRECT 1280 x 720 : dès qu'une version verticale existe (elle part en direct vertical) — une miniature YouTube est
    TOUJOURS en 16:9, même pour un direct vertical. Différente de celle de la première : autre image de toi (2e meilleur
    moment), mise en page inversée (toi à gauche, texte à droite) et bandeau rouge « EN DIRECT » (« مباشر » en arabe).

Le texte (2 à 4 mots) et le moment où tu es le plus expressif viennent de la MÊME réponse de l'IA que le titre et la
description (plan éditorial) : zéro requête supplémentaire, tes quotas ne bougent pas.

  - fr / it / en : TOI, image tirée de ta propre vidéo quand tu es POSÉ (bouche fermée et immobile MESURÉE image par image
    par MediaPipe, scripts/pose.py — jamais la bouche ouverte), PENDANT UN SILENCE, de face et regard dans la
    caméra (yeux ouverts, net), de préférence juste après ton moment le plus fort, à droite,
    telle quelle (pas de contour, pas de retouche de forme) + à gauche l'image du sujet (passage choc de la vidéo
    jointe / commentée, sinon ta photo jointe, sinon une photo de la vidéo) assombrie + texte choc.
  - ar (Gulf think-tank) : JAMAIS ta photo — image du sujet en plein cadre + texte arabe.
  - logo : seulement celui de la chaîne de la langue de la vidéo (jamais celui d'une autre langue).
Jamais bloquant : au moindre souci, pas de miniature (le montage n'est pas touché)."""
from __future__ import annotations

import re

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


def _regard(eye) -> tuple[float, float]:
    """Position de la pupille dans l'œil (-1..1 en x et y ; 0,0 = regard droit dans la caméra)."""
    import numpy as np
    e = eye[eye.shape[0] // 4: eye.shape[0] * 3 // 4 + 1, :]          # sans sourcil ni cernes
    if e.size < 20:
        return 1.0, 1.0
    seuil = np.percentile(e, 12)
    ys, xs = np.nonzero(e <= seuil)
    if len(xs) < 3:
        return 1.0, 1.0
    return (float(xs.mean()) / max(1, e.shape[1] - 1)) * 2 - 1, (float(ys.mean()) / max(1, e.shape[0] - 1)) * 2 - 1


def _face_score(path: Path):
    """(score, boîte du visage). Priorité : visage DE FACE (tête droite) + REGARD dans la caméra + 2 yeux ouverts,
    puis netteté et taille. Sans les 2 yeux visibles, la note reste très basse (image prise seulement en dernier recours)."""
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
    sharp = min(float(cv2.Laplacian(roi, cv2.CV_64F).var()), 400.0) / 400.0
    eyes = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_eye.xml").detectMultiScale(
        roi[: h * 6 // 10], 1.1, 5, minSize=(w // 10, w // 10))
    base = sharp + 0.3 * (w / g.shape[1])
    gauche = [e for e in eyes if e[0] + e[2] / 2 < w / 2]
    droit = [e for e in eyes if e[0] + e[2] / 2 >= w / 2]
    if not gauche or not droit:
        return base, (int(x), int(y), int(w), int(h))
    eg, ed = max(gauche, key=lambda e: e[2]), max(droit, key=lambda e: e[2])
    # tête de face : les 2 yeux à égale distance du centre du visage et à la même hauteur
    cg, cd = eg[0] + eg[2] / 2, ed[0] + ed[2] / 2
    sym = 1 - min(1.0, abs((w / 2 - cg) - (cd - w / 2)) / (0.25 * w) + abs(eg[1] - ed[1]) / (0.15 * h))
    # regard dans la caméra : pupilles au centre des 2 yeux, et dans le même sens (pas de faux positif)
    rg = _regard(roi[eg[1]:eg[1] + eg[3], eg[0]:eg[0] + eg[2]])
    rd = _regard(roi[ed[1]:ed[1] + ed[3], ed[0]:ed[0] + ed[2]])
    ecart = (abs(rg[0]) + abs(rd[0])) / 2 + 0.5 * (abs(rg[1]) + abs(rd[1])) / 2
    face_cam = max(0.0, 1 - ecart / 0.6)
    return base + 2.0 + 2.0 * max(0.0, sym) + 3.0 * face_cam, (int(x), int(y), int(w), int(h))


_ME_CACHE: dict = {}


def _best_me(src: Path, times: list, work: Path, rank: int = 0):
    """Le meilleur moment de toi (rank 0), ou le suivant (rank 1, pour la miniature du direct) — sinon le meilleur."""
    key = (str(src), tuple(round(float(t), 2) for t in times[:30]))
    if key not in _ME_CACHE:
        _ME_CACHE[key] = _best_me_calc(src, times, work)
    ranked = _ME_CACHE[key]
    if not ranked:
        return None, None
    return ranked[min(rank, len(ranked) - 1)]


def _poses(src: Path, work: Path) -> list:
    """Moments où tu es POSÉ (bouche fermée et immobile, yeux ouverts, de face, regard caméra), MESURÉS image par
    image dans toute la vidéo par scripts/pose.py (MediaPipe) — indépendant du minutage du script. [] si impossible."""
    import json
    import subprocess
    from .ecoute import _python
    cache = work / f"pose-{abs(hash(str(src))) % 10**8}.json"
    if not cache.exists():
        py = _python()
        if not py:
            log.info("miniature : MediaPipe indisponible → choix par silences (méthode de secours)")
            return []
        try:
            r = subprocess.run([py, str(Path(__file__).resolve().parents[1] / "scripts" / "pose.py"), str(src), str(cache)],
                               capture_output=True, text=True, timeout=900)
            log.info("miniature : %s", (r.stdout.strip().splitlines() or ["pose : pas de sortie"])[-1])
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("miniature : mesure de pose impossible (%s)", e)
            return []
    try:
        return json.loads(cache.read_text(encoding="utf-8")).get("choix", [])
    except (OSError, ValueError):
        return []


def _best_me_calc(src: Path, times: list, work: Path) -> list:
    # 1) MESURÉ : tes vrais moments « posé bouche fermée » (meilleur d'abord). L'image reste cadrée par le détecteur
    #    habituel ; s'il ne trouve pas le visage, le cadre mesuré par MediaPipe sert.
    pos = _poses(src, work)
    if pos:
        res = []
        for k, c in enumerate(pos[:8]):
            f = _frame(src, float(c["t"]), work / f"pose_{k}.jpg")
            if not f:
                continue
            sc, box = _face_score(f)
            if box is None:
                x, y, w, h = c["box"]
                box = (int(x), int(y), int(w), int(w))
            res.append((float(c["score"]) * 10 + max(0.0, sc), f, box))
        if res:
            res.sort(key=lambda r: -r[0])
            return [(f, box) for _, f, box in res]
    # 2) secours (sans MediaPipe) : silences de la transcription, image la plus de face / regard caméra
    res = []
    for k, t in enumerate(times[:30]):
        f = _frame(src, t, work / f"moi_{k}.jpg")
        if not f:
            continue
        sc, box = _face_score(f)
        if box is not None:
            res.append((sc, f, box))
    # (26/12/2026) aucune image « de face, 2 yeux ouverts, regard caméra » parmi les silences (note < 5) : on cherche
    # dans TOUTE la vidéo (60 images réparties) au lieu de garder une image tête baissée / main sur le menton
    if not res or max(r[0] for r in res) < 5.0:
        try:
            dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                        str(src)], capture_output=True, text=True, timeout=60).stdout.strip() or 0)
        except (subprocess.SubprocessError, OSError, ValueError):
            dur = 0.0
        for k in range(60 if dur > 20 else 0):
            f = _frame(src, dur * (k + 0.5) / 60, work / f"moi_g{k}.jpg")
            if not f:
                continue
            sc, box = _face_score(f)
            if box is not None:
                res.append((sc, f, box))
        log.info("miniature : image de face cherchée dans toute la vidéo (meilleure note %.1f)", max((r[0] for r in res), default=-1))
    res.sort(key=lambda r: -r[0])
    if res and res[0][0] < 5.0:
        log.warning("miniature : aucune image de toi de face regard caméra → miniature sans ton visage (jamais une image ratée)")
        return []
    good = [r for r in res if r[0] >= res[0][0] - abs(res[0][0]) * 0.2] if res else []   # 2e choix seulement s'il est presque aussi bon
    return [(f, box) for _, f, box in good]


def _cover(im: Image.Image, w: int, h: int) -> Image.Image:
    return ImageOps.fit(im.convert("RGB"), (w, h), Image.LANCZOS, centering=(0.5, 0.4))


# Mots bannis de TOUTES les miniatures (toutes chaînes, toutes langues) : « LIVE MAINTENANT », « EN DIRECT », « مباشر »…
SANS_LIVE = re.compile(r"(?i)\b(?:live|lives|maintenant|now|en\s+direct|direct|in\s+diretta|diretta)\b|(?:مباشرة?|الآن|لايف)|[●🔴]")


def _text(d: ImageDraw.ImageDraw, text: str, box, rtl_ok: bool, center: bool = False, max_lines: int = 3, taille: int = 160) -> None:
    x0, y0, bw, bh = box
    text = text if has_rtl(text) else text.upper()
    for size in range(taille, 34, -4):
        f = _font("sans", size, True, text)
        lines = wrap(d, text, f, bw)
        large = max((d.textlength(_shape(ln), font=f, **_kw(ln)) for ln in lines), default=0)   # un mot seul peut déborder
        if len(lines) <= max_lines and len(lines) * size * 1.08 <= bh and large + 16 <= bw:
            break
    y = y0 + (bh - len(lines) * size * 1.08) / 2
    for i, ln in enumerate(lines):
        lw = d.textlength(_shape(ln), font=f, **_kw(ln))
        x = x0 + (bw - lw) / 2 if center else (x0 + bw - lw if (has_rtl(ln) and rtl_ok) else x0)
        col = C.GOLD_HI if i == len(lines) - 1 and len(lines) > 1 else (255, 255, 255)
        d.text((x + 6, y + 8), _shape(ln), font=f, fill=(0, 0, 0), **_kw(ln))          # ombre
        d.text((x, y), _shape(ln), font=f, fill=col, stroke_width=max(4, size // 18), stroke_fill=(0, 0, 0), **_kw(ln))
        y += size * 1.08


def visage_sujet(video, plages: list, work: Path, rang: int = 0, n: int = 40):
    """La PERSONNE de la vidéo commentée (30/12/2026 : « remplacer ma photo par le visage de la dame ») : la meilleure
    image où l'on voit son visage — entier, grand, net, de face, yeux ouverts. Une vraie image de la vidéo, jamais
    retouchée ni redessinée. Renvoie (image, (x, y, l, h) du visage) ou None s'il n'y a pas de visage fiable."""
    try:
        import cv2
        from .cadrage import _detecteur
        voir, cap = _detecteur(), cv2.VideoCapture(str(video))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30
        duree = (cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / fps
        plages = [(max(0.0, a), min(duree, b)) for a, b in plages if b - a > 0.3 and a < duree] or [(0.0, duree)]
        total, vus = sum(b - a for a, b in plages), []
        for a, b in plages:
            for k in range(max(3, int(n * (b - a) / total))):
                t = a + (b - a) * (k + 0.5) / max(3, int(n * (b - a) / total))
                cap.set(cv2.CAP_PROP_POS_MSEC, 1000 * t)
                ok, im = cap.read()
                if not ok:
                    continue
                H_, W_ = im.shape[:2]
                f = voir(im)
                if not f:
                    continue
                x, y, l, h = max(f, key=lambda v: v[2] * v[3])[:4]
                if l < 0.12 * W_ or l < 90 or x < 0.01 * W_ or x + l > 0.99 * W_ or y + h > 1.02 * H_:
                    continue                                    # trop petit, ou visage coupé par le bord
                g = cv2.cvtColor(im[int(max(0, y)):int(y + h), int(max(0, x)):int(x + l)], cv2.COLOR_BGR2GRAY)
                g = cv2.resize(g, (200, max(8, int(200 * g.shape[0] / max(1, g.shape[1])))))
                net = float(cv2.Laplacian(g, cv2.CV_64F).var())
                yeux = _yeux_ouverts(im)
                if yeux is not None and yeux < 0.25:
                    continue                                    # yeux fermés
                centre = 1.0 - abs((x + l / 2) / W_ - 0.5) * 2
                vus.append((min(net, 400) / 400 + 1.2 * (yeux if yeux is not None else 0.5) + 0.8 * centre + 1.2 * min(1.0, l / (0.45 * W_)), t, im, (x, y, l, h)))
        cap.release()
        if len(vus) < 2:
            return None
        vus.sort(key=lambda v: -v[0])
        pris = [vus[0]] + [v for v in vus[1:] if abs(v[1] - vus[0][1]) > 1.5]      # direct : une autre image
        _, t, im, box = pris[min(rang, len(pris) - 1)]
        log.info("miniature : visage de la vidéo commentée à %.1f s", t)
        return Image.fromarray(im[:, :, ::-1].copy()), box
    except Exception as e:  # noqa: BLE001 - jamais bloquant
        log.warning("miniature : visage de la vidéo commentée non trouvé (%s)", str(e)[:120])
        return None


_LM = [None]


def _yeux_ouverts(im) -> float | None:
    """1 = yeux grands ouverts et regard droit, 0 = fermés (MediaPipe) ; None si la mesure est indisponible."""
    try:
        import mediapipe as mp
        from mediapipe.tasks import python as P
        from mediapipe.tasks.python import vision as V
        if _LM[0] is None:
            m = Path(__file__).resolve().parent.parent / "models" / "face_landmarker.task"
            _LM[0] = V.FaceLandmarker.create_from_options(V.FaceLandmarkerOptions(
                base_options=P.BaseOptions(model_asset_path=str(m)), output_face_blendshapes=True, num_faces=1))
        r = _LM[0].detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=im[:, :, ::-1].copy()))
        if not r.face_blendshapes:
            return None
        b = {c.category_name: c.score for c in r.face_blendshapes[0]}
        cote = max(b.get(f"eyeLook{d}{c}", 0) for d in ("In", "Out", "Up", "Down") for c in ("Left", "Right"))
        return 1.0 - max(b.get("eyeBlinkLeft", 0), b.get("eyeBlinkRight", 0)) - 0.6 * cote      # regard caméra d'abord
    except Exception:  # noqa: BLE001
        return None


def make(out_path: Path, work: Path, lang: str, text: str, src: Path | None, me_times: list,
         subject: Image.Image | None, logo: Image.Image | None, fmt: str = "h", pays_txt: str = "",
         vedette: tuple | None = None) -> str:
    """Fabrique la miniature 1280×720 : fmt « h » (première / vidéo) ou « direct » (direct vertical : autre image de toi,
    toi à gauche, bandeau EN DIRECT). Renvoie une phrase pour PLAN.md (⚠ si rien fait)."""
    live = fmt == "direct"
    work.mkdir(parents=True, exist_ok=True)
    text = " ".join(SANS_LIVE.sub(" ", text or "").split()).strip(" :–—-|·,")   # jamais « LIVE MAINTENANT », « EN DIRECT », « مباشر »… sur une miniature
    if not text:
        return "⚠ miniature non faite : pas de texte (l'IA n'a pas répondu)"
    canvas = Image.new("RGB", (W, H), C.NAVY_DEEP)
    if subject is not None:
        canvas.paste(_cover(subject, W, H).filter(ImageFilter.GaussianBlur(1.2)), (0, 0))
    me = None
    if vedette is not None:                                     # la personne de la vidéo commentée, à la place de ta photo
        im, (x, y, w, h) = vedette
        canvas.paste(_cover(im.crop((int(max(0, x - 0.3 * w)), int(max(0, y - 0.2 * h)), int(min(im.width, x + 1.3 * w)),
                                     int(min(im.height, y + 1.2 * h)))), W, H).filter(ImageFilter.GaussianBlur(26)), (0, 0))
        ch = min(im.height, int(h * 1.42))
        cw = min(im.width, int(ch * 0.94))
        if cw * H / ch < 0.47 * W:                                # vidéo étroite (téléphone) : plus près du visage, jamais une bande
            ch = int(min(im.height, max(1.18 * h, cw * H / (0.47 * W))))
        l_ = int(max(0, min(im.width - cw, x + w / 2 - cw / 2)))
        t_ = int(max(0, min(im.height - ch, y + h * 0.47 - ch / 2)))
        me = im.crop((l_, t_, l_ + cw, t_ + ch))
        me = me.resize((int(me.width * H / me.height), H), Image.LANCZOS)
        me = me.filter(ImageFilter.UnsharpMask(radius=2.2, percent=70, threshold=2))
        subject = im
    elif lang != "ar" and src is not None:
        f, box = _best_me(src, me_times, work, rank=1 if live else 0)
        if f is not None:
            im = Image.open(f).convert("RGB")
            x, y, w, h = box
            ch = min(im.height, int(h * 1.75))                      # PORTRAIT : visage + cou (ni thorax ni ventre)
            cw = min(im.width, int(ch * 0.82))
            cx, cy = x + w // 2, y + int(h * 0.58)
            l = max(0, min(im.width - cw, cx - cw // 2))
            t = max(0, min(im.height - ch, cy - ch // 2))
            me = im.crop((l, t, l + cw, t + ch))
            me = me.resize((int(me.width * H / me.height), H), Image.LANCZOS)
    rtl = lang == "ar"
    left_me = live and me is not None                                # direct : toi à gauche, texte à droite
    # assombrir côté texte : lisible sur n'importe quelle image
    shade = Image.new("L", (W, H), 0)
    sd = ImageDraw.Draw(shade)
    for xx in range(W):
        k = xx / W if not (rtl or left_me) else 1 - xx / W
        sd.line([(xx, 0), (xx, H)], fill=int((235 - 175 * k) if vedette is not None else (215 - 120 * k)) if subject is not None else 0)
    canvas = Image.composite(Image.new("RGB", (W, H), (5, 8, 18)), canvas, shade)
    text_box = (60, 70, W - 120, H - 140)
    if me is not None:
        mw = min(me.width, int(W * (0.56 if vedette is not None else 0.5)))
        me = me.crop(((me.width - mw) // 2, 0, (me.width - mw) // 2 + mw, H))
        m = Image.new("L", (mw, H), 255)
        md = ImageDraw.Draw(m)
        for xx in range(min(90, mw)):                               # fondu doux côté texte (aucun contour tracé)
            v = int(255 * xx / 90)
            md.line([(mw - 1 - xx, 0), (mw - 1 - xx, H)] if left_me else [(xx, 0), (xx, H)], fill=v)
        canvas.paste(me, (0, 0) if left_me else (W - mw, 0), m)
        text_box = (mw + 50, 60, W - mw - 90, H - 120) if left_me else (50, 60, W - mw - 70, H - 120)
    x0 = text_box[0]
    top = 24
    if logo is not None:   # en haut, côté texte (en bas à droite, YouTube affiche la durée / « EN DIRECT »)
        lg = logo.convert("RGBA")
        lg.thumbnail((104, 104), Image.LANCZOS)
        canvas.paste(lg, (x0 - 22 if left_me else 28, 24), lg)
        top = 24 + lg.height + 16
    drap = []
    if rtl:   # chaîne arabe : le drapeau du pays dont parle la vidéo, toujours (règle du 20/12/2026), en haut côté texte
        from .drapeaux import coller, pays_de
        drap = pays_de(text, pays_txt)
        hd = coller(canvas, drap, W - 28, 24) if drap else 0
        if hd:
            top = max(top, 24 + hd + 18)
        else:
            log.warning("Miniature arabe : aucun pays reconnu, pas de drapeau")
    d = ImageDraw.Draw(canvas)
    if live and False:     # bandeau « EN DIRECT » / « مباشر » BANNI des miniatures (consigne du 15/12/2026)
        lab = "مباشر" if rtl else "EN DIRECT"
        fb = _font("sans", 46, True, lab)
        tw = d.textlength(_shape(lab), font=fb, **_kw(lab))
        bw_ = tw + 44 + 36                                     # place pour le point blanc (dessiné, pas un caractère)
        bx = (W - 40 - bw_) if (rtl and me is None) else (x0 - 22 if left_me else 28)
        d.rounded_rectangle((bx, top, bx + bw_, top + 70), radius=12, fill=(214, 20, 32))
        d.ellipse((bx + 20, top + 25, bx + 40, top + 45), fill=(255, 255, 255))
        tb = d.textbbox((0, 0), _shape(lab), font=fb, **_kw(lab))
        d.text((bx + 56, top + 35 - (tb[1] + tb[3]) / 2), _shape(lab), font=fb, fill=(255, 255, 255), **_kw(lab))
        top += 70 + 18
    if top > 24:
        x0_, y0, bw, bh = text_box
        text_box = (x0_, max(y0, top), bw, y0 + bh - max(y0, top))
    _text(d, text, text_box, rtl, taille=212 if vedette is not None else 160)
    canvas.save(out_path, "JPEG", quality=92)
    if out_path.stat().st_size > 1_900_000:                    # YouTube refuse les miniatures de plus de 2 Mo
        canvas.save(out_path, "JPEG", quality=82)
    if vedette is not None:
        return f"miniature {'du DIRECT ' if live else ''}1280×720 (visage de la vidéo commentée, à la place de ta photo) — texte « {text} »"
    who = ("toi + " if me is not None else "") + (f"drapeau {'+'.join(drap)} + " if drap else "")
    what = "image du sujet" if subject is not None else "fond uni"
    note = f"miniature {'du DIRECT ' if live else ''}1280×720 ({who}{what}) — texte « {text} »"
    if lang != "ar" and me is None:
        note += " — ⚠ ton visage n'a pas été trouvé net dans la vidéo"
    return note

