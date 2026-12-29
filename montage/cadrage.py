"""Dimensionnement intelligent : remplir l'écran SANS déformer, en gardant ce qui compte (les visages).
Une vidéo n'est jamais étirée : elle est agrandie à proportions égales, et on choisit quelle partie dépasse."""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

log = logging.getLogger("montage.cadrage")


def _pair(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


MODELE = Path(__file__).resolve().parents[1] / "models" / "visages_yunet.onnx"      # YuNet (OpenCV Zoo, licence MIT)


def _detecteur():
    """Fonction image BGR → [(x, y, l, h)] : YuNet (lunettes, gros plans, profils), sinon l'ancien détecteur d'OpenCV."""
    import cv2
    try:
        if MODELE.exists() and hasattr(cv2, "FaceDetectorYN"):
            d = cv2.FaceDetectorYN.create(str(MODELE), "", (320, 320), 0.7, 0.3, 50)

            def yn(im):
                h, w = im.shape[:2]
                s = 320 / max(h, w)                 # petit : les très gros plans restent dans la portée du modèle
                p = cv2.resize(im, (max(2, int(w * s)), max(2, int(h * s))))
                d.setInputSize((p.shape[1], p.shape[0]))
                _, f = d.detect(p)
                return [tuple(float(v) / s for v in x[:4]) for x in (f if f is not None else []) if x[2] >= 14]
            yn(np.zeros((64, 64, 3), np.uint8))
            return yn
    except Exception as e:  # noqa: BLE001
        log.warning("YuNet indisponible (%s) : ancien détecteur", str(e)[:100])
    cas = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")

    def haar(im):
        h, w = im.shape[:2]
        s = 640 / max(h, w)
        g = cv2.equalizeHist(cv2.cvtColor(cv2.resize(im, (int(w * s), int(h * s))), cv2.COLOR_BGR2GRAY))
        return [tuple(float(v) / s for v in x) for x in cas.detectMultiScale(g, 1.1, 6, minSize=(36, 36))]
    return haar


def visages(path, t0: float = 0.0, t1: float | None = None, n: int = 12) -> tuple | None:
    """Zone (x0, y0, x1, y1, largeur d'un visage), en fractions de l'image, qui contient le ou les visages PRINCIPAUX entre
    t0 et t1 ; None si rien de fiable (graphique, paysage, texte…)."""
    try:
        import cv2
        cap = cv2.VideoCapture(str(path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30
        fin = (cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / fps
        t1 = min(t1 if t1 is not None else fin, fin)
        voir, vus = _detecteur(), []
        for k in range(n):
            cap.set(cv2.CAP_PROP_POS_MSEC, 1000 * (t0 + (t1 - t0) * (k + 0.5) / n))
            ok, im = cap.read()
            if not ok:
                continue
            h, w = im.shape[:2]
            f = voir(im)
            if len(f):
                gros = max(x[2] for x in f)
                f = [x for x in f if x[2] >= 0.5 * gros]
                vus.append((min(x[0] for x in f) / w, min(x[1] for x in f) / h,
                            max(x[0] + x[2] for x in f) / w, max(x[1] + x[3] for x in f) / h, gros / w))
        cap.release()
        if len(vus) < max(2, n // 4):
            return None
        a = np.array(vus)
        return tuple(float(v) for v in np.median(a, axis=0))
    except Exception as e:  # noqa: BLE001 - jamais bloquant
        log.warning("visages non mesurés (%s) : cadrage au centre", str(e)[:100])
        return None


def fenetre(w: int, h: int, pw: int, ph: int, vis: tuple | None, hmin: int = 0) -> dict:
    """La plus grande fenêtre (vw = pw, vh ≤ ph) qui montre tout ce qui compte. Renvoie {"vw", "vh", "nw", "nh", "x", "y",
    "menton"} : vidéo agrandie à nw × nh (proportions exactes), découpée en (x, y) ; menton = bas des visages dans la fenêtre."""
    w, h = (w, h) if w and h else (16, 9)
    r = w / h
    # part de la LARGEUR à garder : visage(s) + épaules ; sans visage (texte, graphique, plan large) : 80 %
    besoin = min(1.0, max((vis[2] - vis[0]) + 0.9 * vis[4], 0.30)) if vis else 0.80
    # (jamais plus petit que hmin : une vidéo large ne redevient pas une petite bande au milieu de l'écran)
    vh = min(ph, pw / (besoin * r)) if r > pw / ph else ph
    vh = _pair(max(vh, hmin, min(ph, pw / r)))
    k = max(pw / w, vh / h)
    nw, nh = max(pw, _pair(w * k)), max(vh, _pair(h * k))
    cx = (vis[0] + vis[2]) / 2 if vis else 0.5
    cy = (vis[1] + vis[3]) / 2 if vis else 0.42
    x = int(min(max(0, cx * nw - pw / 2), nw - pw))
    y = int(min(max(0, cy * nh - vh * 0.46), nh - vh))
    menton = int(min(vh, (vis[3] + 0.12 * (vis[3] - vis[1])) * nh - y)) if vis else 0
    return {"vw": pw, "vh": vh, "nw": nw, "nh": nh, "x": x, "y": y, "menton": menton}


def filtre(f: dict) -> str:
    return f"scale={f['nw']}:{f['nh']}:flags=bicubic,crop={f['vw']}:{f['vh']}:{f['x']}:{f['y']},setsar=1"
