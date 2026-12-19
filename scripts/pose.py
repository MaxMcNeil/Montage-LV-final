#!/usr/bin/env python3
"""LE BON MOMENT POUR TA MINIATURE : toi « posé comme en photo » — bouche FERMÉE et immobile, yeux ouverts, regard
dans la caméra, tête de face, image nette — choisi en MESURANT la vidéo image par image (MediaPipe), pas en devinant.

  python pose.py <vidéo> <sortie.json> [début_s] [fin_s]

Comment (infaillible, sans dépendre du minutage du script ni de la transcription) :
  1. toute la vidéo (ou le passage début→fin) est mesurée ~4 images/seconde : écart des lèvres, ouverture de la
     mâchoire, clignement, direction du regard, rotation de la tête, netteté du visage ;
  2. une image n'est candidate que si la bouche est fermée sur TOUTE une fenêtre de ±0,5 s (tu es posé, pas entre deux
     mots) et la tête immobile ;
  3. bonus si l'image tombe dans un vrai SILENCE de l'audio (tes pauses) ;
  4. classement : de face > regard caméra > yeux bien ouverts > net > visage grand.
Écrit {"choix": [{"t": s, "score": x, "box": [x, y, w, h]}, …]} (meilleur d'abord, moments espacés d'au moins 3 s).
Lancé dans l'environnement Python qui a MediaPipe (MP_PYTHON). Code 0 = au moins un moment trouvé ; 5 = aucun
moment bouche fermée fiable ; autre = mesure impossible (l'appelant garde alors sa méthode de secours)."""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL = next((p for p in (ROOT.parent / "models" / "face_landmarker.task", ROOT / "face_landmarker.task",
                          Path(os.environ.get("FACE_MODEL", "/nonexistent"))) if p.exists()), None)
FPS = float(os.environ.get("POSE_FPS", "4"))
MAX_IMAGES = int(os.environ.get("POSE_MAX_IMAGES", "1800"))
LEVRES_FERMEES = float(os.environ.get("POSE_LEVRES", "0.012"))     # écart des lèvres / hauteur du visage
MACHOIRE_MAX = 0.12


def silences(src, t0, t1):
    """Pauses réelles de l'audio (enveloppe RMS 50 ms, seuil adapté à TA voix) → liste (début, fin)."""
    import numpy as np
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t0:.2f}", "-t", f"{t1 - t0:.2f}", "-i", src, "-vn", "-ac", "1",
                        "-ar", "8000", "-f", "s16le", "-"], capture_output=True, timeout=600)
    a = np.frombuffer(r.stdout, np.int16).astype(np.float32)
    if a.size < 8000:
        return []
    n = 400                                         # 50 ms
    e = np.sqrt((a[: a.size // n * n].reshape(-1, n) ** 2).mean(1)) + 1.0
    db = 20 * np.log10(e)
    voix = np.percentile(db, 80)
    seuil = min(voix - 18, np.percentile(db, 15) + 6)
    calme = db < seuil
    out, d = [], None
    for i, c in enumerate(list(calme) + [False]):
        if c and d is None:
            d = i
        elif not c and d is not None:
            if (i - d) * 0.05 >= 0.35:
                out.append((t0 + d * 0.05, t0 + i * 0.05))
            d = None
    return out


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    src, out = sys.argv[1], Path(sys.argv[2])
    try:
        import numpy as np
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision
    except Exception as e:  # noqa: BLE001
        print(f"MediaPipe absent : {e}")
        return 3
    if MODEL is None:
        print("modèle face_landmarker.task absent")
        return 3
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                        "-of", "json", src], capture_output=True, text=True)
    try:
        j = json.loads(r.stdout)
        w0, h0 = int(j["streams"][0]["width"]), int(j["streams"][0]["height"])
        duree = float(j["format"]["duration"])
    except (ValueError, KeyError, IndexError):
        print("vidéo illisible")
        return 4
    t0 = max(0.0, float(sys.argv[3])) if len(sys.argv) > 3 else 0.0
    t1 = min(duree, float(sys.argv[4])) if len(sys.argv) > 4 else duree
    if t1 - t0 < 2:
        t0, t1 = 0.0, duree
    sil = silences(src, t0, t1)
    s = 720.0 / max(w0, h0)
    W, H = int(w0 * s) // 2 * 2, int(h0 * s) // 2 * 2
    lm = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(MODEL)), running_mode=vision.RunningMode.IMAGE, num_faces=1,
        output_face_blendshapes=True, output_facial_transformation_matrixes=True))
    import cv2
    # passages à mesurer : la vidéo entière si elle est courte ; sinon SEULEMENT tes pauses (les plus longues d'abord)
    # → même une vidéo de 2 h est mesurée finement (4 images/s) là où tu es posé, en ~1 min de calcul.
    if (t1 - t0) * FPS <= MAX_IMAGES:
        passages = [(t0, t1)]
    else:
        passages, total = [], 0.0
        for a, b in sorted(sil, key=lambda x: x[0] - x[1]):
            if total + (b - a) * FPS > MAX_IMAGES:
                continue
            passages.append((max(t0, a - 0.3), min(t1, b + 0.3)))
            total += (b - a + 0.6) * FPS
        passages.sort()
        if not passages:
            passages = [(t0, min(t1, t0 + MAX_IMAGES / FPS))]
    M = []          # mesures par image (None = pas de visage ; « coupure » entre deux passages)
    n = W * H * 3
    for seg, (a, b) in enumerate(passages):
        p = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{a:.2f}", "-t", f"{b - a:.2f}", "-i", src, "-vf",
                              f"fps={FPS},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
        k = 0
        while True:
            buf = p.stdout.read(n)
            if len(buf) < n:
                break
            t = a + k / FPS
            k += 1
            img = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
            res = lm.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=img))
            if not res.face_landmarks:
                M.append(None)
                continue
            L = res.face_landmarks[0]
            P = np.array([[q.x * W, q.y * H] for q in L])
            fh = float(np.linalg.norm(P[10] - P[152])) or 1.0
            gap = max(np.linalg.norm(P[13] - P[14]), np.linalg.norm(P[82] - P[87]), np.linalg.norm(P[312] - P[317])) / fh
            bs = {c.category_name: c.score for c in res.face_blendshapes[0]} if res.face_blendshapes else {}
            regard = max([bs.get(f"eyeLook{d}{c}", 0.0) for d in ("In", "Out", "Up", "Down") for c in ("Left", "Right")] or [0.0])
            cligne = max(bs.get("eyeBlinkLeft", 0.0), bs.get("eyeBlinkRight", 0.0))
            yaw = pitch = roll = 0.0
            if res.facial_transformation_matrixes:
                R = np.array(res.facial_transformation_matrixes[0])[:3, :3]
                yaw = math.degrees(math.atan2(-R[2, 0], math.hypot(R[2, 1], R[2, 2])))
                pitch = math.degrees(math.atan2(R[2, 1], R[2, 2]))
                roll = math.degrees(math.atan2(R[1, 0], R[0, 0]))
            x0, y0 = P.min(0)
            x1, y1 = P.max(0)
            g = cv2.cvtColor(img[max(0, int(y0)):int(y1), max(0, int(x0)):int(x1)], cv2.COLOR_RGB2GRAY)
            net = float(cv2.Laplacian(cv2.resize(g, (160, 200)), cv2.CV_64F).var()) if g.size > 400 else 0.0
            M.append({"t": t, "seg": seg, "gap": float(gap), "jaw": bs.get("jawOpen", 0.0), "regard": regard,
                      "cligne": cligne, "yaw": yaw, "pitch": pitch, "roll": roll, "net": net, "fw": float(x1 - x0) / W,
                      "centre": P[[1, 33, 263, 152]].mean(0) / [W, H] * 100,
                      "box": [int(x0 / s), int(y0 / s), int((x1 - x0) / s), int((y1 - y0) / s)]})
        p.wait()
        M.append(None)                               # coupure entre deux passages
    fps = FPS
    mesurees = [m for m in M if m]
    if len(mesurees) < 3:
        print(f"pose : visage trouvé sur {len(mesurees)} image(s) seulement")
        out.write_text(json.dumps({"choix": []}), encoding="utf-8")
        sys.stdout.flush()
        os._exit(5)
    dans_silence = lambda t: any(a + 0.1 <= t <= b - 0.1 for a, b in sil)   # noqa: E731
    seuil_net = sorted(m["net"] for m in mesurees)[len(mesurees) // 2] or 1.0
    def chercher(v, tol):
        res = []
        for i, m in enumerate(M):
            if not m:
                continue
            fen = M[max(0, i - v): i + v + 1]
            if any(x is None for x in fen):
                continue
            # BOUCHE FERMÉE ET IMMOBILE sur toute la fenêtre : tu es posé, pas en train d'articuler
            if m["gap"] > LEVRES_FERMEES or m["jaw"] > MACHOIRE_MAX or \
                    any(x["gap"] > LEVRES_FERMEES * tol or x["jaw"] > MACHOIRE_MAX * tol for x in fen):
                continue
            bouge = max(float(np.linalg.norm(np.array(x["centre"]) - np.array(m["centre"]))) for x in fen)
            if bouge > 3.0 * tol:                        # tête qui bouge (en % de l'image)
                continue
            if m["cligne"] > 0.45:                       # yeux fermés / mi-clos
                continue
            face = max(0.0, 1 - (abs(m["yaw"]) / 18 + abs(m["pitch"]) / 22 + abs(m["roll"]) / 25))
            cam = max(0.0, 1 - m["regard"] / 0.55)
            yeux = max(0.0, 1 - m["cligne"] / 0.45)
            net = min(1.5, m["net"] / seuil_net)
            sc = 4 * face + 4 * cam + 2 * yeux + 1.5 * net + 3 * m["fw"] + (2.0 if dans_silence(m["t"]) else 0.0) \
                + 1.0 * max(0.0, 1 - m["gap"] / LEVRES_FERMEES)
            res.append((sc, m))
        return res

    # 1) posé : bouche fermée sur ±0,5 s ; 2) à défaut (vidéo montée sans pauses) : bouche fermée sur l'image et ses
    # voisines immédiates, légèrement entrouverte au plus — JAMAIS une image bouche ouverte
    cands = chercher(max(1, round(0.5 * fps)), 1.0) or chercher(1, 1.6) or chercher(0, 1.0)
    cands.sort(key=lambda c: -c[0])
    choix = []
    for sc, m in cands:
        if all(abs(m["t"] - c["t"]) >= 3.0 for c in choix):
            choix.append({"t": round(m["t"], 2), "score": round(sc, 2), "box": m["box"],
                          "silence": dans_silence(m["t"]), "yaw": round(m["yaw"], 1), "regard": round(m["regard"], 2)})
        if len(choix) >= 12:
            break
    out.write_text(json.dumps({"choix": choix, "mesurees": len(mesurees), "silences": len(sil)}), encoding="utf-8")
    print(f"pose : {len(mesurees)} images mesurées, {len(sil)} silences, {len(cands)} images « posé bouche fermée »"
          + (f", meilleure à {choix[0]['t']} s (note {choix[0]['score']})" if choix else ""))
    sys.stdout.flush()
    os._exit(0 if choix else 5)


if __name__ == "__main__":
    sys.exit(main())
