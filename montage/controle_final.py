"""CONTRÔLE FINAL AVANT PUBLICATION (30/12/2026) — l'IA regarde la vidéo TERMINÉE, une image toutes les 10 s.

Même fichier dans Push-overlay (scripts/lib/controle_final.py) et Montage-LV-final (montage/controle_final.py).
BLOQUE la publication automatique seulement si c'est sûr :
  • écran vide (noir ou uni) pendant 3 s ou plus — mesuré, sans IA ;
  • page d'erreur, cookies, « vidéo indisponible », captcha affichés à l'écran ;
  • photo légendée d'un nom qui montre manifestement QUELQU'UN D'AUTRE (homme / femme, autre métier, visage absent) ;
  • image d'un AUTRE pays ou d'une AUTRE affaire que ce qui est dit (texte, logo ou drapeau lisible qui le prouve).
Deux regards : un 1er passage sur des planches de 9 images, puis chaque image suspecte est revue seule, en grand, par une
2e question indépendante. Doute = la vidéo part. IA indisponible = la vidéo part aussi (c'est écrit dans le plan).
Les moments où la vidéo commentée est jouée (extraits) ne sont pas jugés sur le sujet : on y voit forcément autre chose."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

PAS, MAX_IMAGES, VIDE_S, SUR = 10.0, 126, 3, 85

PLANCHE = """Tu contrôles une vidéo d'actualité juste avant sa publication sur YouTube. Tu vois une planche de {n} images de la vidéo,
de gauche à droite puis de haut en bas. Sujet de la vidéo : « {sujet} ».
Ce que dit la voix au moment de chaque image :
{dits}

Signale UNIQUEMENT les images où il y a un vrai problème, visible et prouvé :
- "autre_sujet" : un texte, un logo, un bandeau ou un drapeau lisible montre un AUTRE pays, d'autres responsables ou une autre
  affaire que ce qui est dit (ex. : la voix parle d'Oman, l'image montre une conférence de presse du ministère indien) ;
- "erreur" : page d'erreur, bannière de cookies, « vidéo indisponible », captcha, page qui n'a pas chargé ;
- "mauvaise_personne" : une photo LÉGENDÉE d'un nom et d'une fonction montre manifestement quelqu'un d'autre : une femme pour un homme (ou
  l'inverse), un métier ou une époque incompatibles, ou aucun visage visible (tête coupée) ;
  ATTENTION : l'homme filmé dans son cadre (ou plein écran) devant son décor, présent sur presque toutes les images, est LE PRÉSENTATEUR :
  une carte de TEXTE à côté de lui (nom + fonction, sans photo) parle de quelqu'un d'autre et n'est PAS une légende de son visage. Le titre
  au-dessus d'une vidéo commentée dit de QUI vient cette vidéo, pas qui y apparaît. Vers le début, un COLLAGE voulu : photo du présentateur en noir et
  blanc, papier déchiré, et SES mots en gros (parfois incomplets, ils arrivent un par un, même un nom) : ce n'est pas une légende. Tout cela est normal ;
- "texte_coupe" : un titre, un nom ou un chiffre de l'habillage est coupé au bord (lettres manquantes) — pas les textes dans la vidéo commentée.
Ce n'est PAS un problème : un pays cité par la voix, une carte ou un titre animé, une image d'ambiance sans texte, le présentateur,
une personne que tu ne connais pas, la vidéo commentée qui passe dans un cadre, une image sombre ou une transition. Dans le doute,
ne signale rien. Aucun problème = liste vide.
Réponds en JSON : {{"problemes": [{{"image": numéro, "type": "autre_sujet"|"erreur"|"mauvaise_personne"|"texte_coupe", "lu": "texte lu dans l'image", "pourquoi": "une phrase"}}]}}"""

SEULE = """Regarde cette image, tirée d'une vidéo d'actualité dont le sujet est « {sujet} ». À ce moment la voix dit : « {dit} ».
Réponds sans chercher à trouver un défaut :
1) "lu" : recopie les textes, noms de médias et logos lisibles ; 2) "pays_montres" : pays que l'image montre ou nomme clairement ;
3) "erreur" : est-ce une page d'erreur, une bannière de cookies, un captcha ou une vidéo indisponible ?
4) "hors_sujet" : l'image illustre-t-elle clairement un AUTRE pays ou une AUTRE affaire que ce que dit la voix, preuve lisible à
l'appui ? Un pays ou une personne cités par la voix, une carte animée, une image d'ambiance = false. Doute = false.
5) "mauvaise_personne" : une photo légendée d'un nom et d'une fonction montre-t-elle à coup sûr quelqu'un d'autre (sexe, métier ou époque
incompatibles avec la légende et la voix) ou une personne sans visage visible ? Tu ne reconnais simplement pas la personne = false.
D'abord "photo_legendee" : y a-t-il une vraie PHOTO placée DANS la même carte que le nom ? Le présentateur filmé à côté d'une carte de
texte, ou une vidéo sous un titre, ce n'est pas une photo légendée : "photo_legendee" = false et "mauvaise_personne" = false.
6) "texte_coupe" : un titre, nom ou chiffre de l'habillage a-t-il des lettres coupées au bord ? (pas les textes de la vidéo commentée)
JSON : {{"lu": "", "pays_montres": [], "erreur": true|false, "hors_sujet": true|false, "photo_legendee": true|false, "mauvaise_personne": true|false, "texte_coupe": true|false, "certitude": 0-100, "pourquoi": "une phrase"}}"""


def _hms(t: float) -> str:
    return f"{int(t) // 60}:{int(t) % 60:02d}"


def _duree(v) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(v)],
                       capture_output=True, text=True, timeout=60)
    return float(r.stdout.strip() or 0)


def ecrans_vides(video, exclus=()) -> list:
    """[(début, fin)] des écrans noirs ou unis d'au moins VIDE_S secondes (une mesure par seconde)."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-an", "-vf", "fps=1,scale=64:64,format=gray",
                        "-f", "rawvideo", "-"], capture_output=True, timeout=3600)
    out, deb, n = [], None, len(r.stdout) // 4096
    for k in range(n + 1):
        vide = False
        if k < n:
            f = r.stdout[k * 4096:(k + 1) * 4096]
            m = sum(f) / 4096
            vide = sum(abs(x - m) for x in f) / 4096 < 1.2 and not any(a - 0.5 <= k <= b + 0.5 for a, b in exclus)
        if vide and deb is None:
            deb = k
        elif not vide and deb is not None:
            if k - deb >= VIDE_S:
                out.append((deb, k))
            deb = None
    return out


def controler(demander, video, sujet: str, paroles=(), exclus=(), travail=None) -> dict:
    """demander(consigne, image_jpeg) → dict | None. paroles : [(t0, t1, texte)] sur la vidéo finale. exclus : [(t0, t1)]
    des extraits de la vidéo commentée. Renvoie {"bloquants": [...], "vues": n, "notes": [...]}."""
    res = {"bloquants": [], "notes": [], "vues": 0}
    D = _duree(video)
    if D < 3:
        res["bloquants"].append("vidéo illisible ou presque vide")
        return res
    for a, b in ecrans_vides(video, exclus):
        res["bloquants"].append(f"écran vide de {_hms(a)} à {_hms(b)}")

    def dit(t, marge=8.0):
        return " ".join(x for a, b, x in paroles if b > t - marge and a < t + marge)[:400]
    pas = max(PAS, D / MAX_IMAGES)
    T = [t for t in (pas / 2 + k * pas for k in range(int(D / pas) + 1)) if t < D - 1
         and not any(a - 0.3 <= t <= b + 0.3 for a, b in exclus)]
    with tempfile.TemporaryDirectory(dir=travail) as d:
        d = Path(d)

        def image(t, dest, larg):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", "-vf",
                            f"scale={larg}:-2", "-q:v", "3", str(dest)], capture_output=True, timeout=120)
            return dest.exists()
        T = [t for k, t in enumerate(T) if image(t, d / f"i{k:04d}.jpg", 480)]
        fichiers = sorted(d.glob("i*.jpg"))
        suspects, muettes = [], 0
        for p in range(0, len(T), 9):
            lot, tt = fichiers[p:p + 9], T[p:p + 9]
            for k, f in enumerate(lot):
                (d / f"p{k}.jpg").write_bytes(f.read_bytes())
            pl = d / "planche.jpg"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-framerate", "1", "-start_number", "0", "-i", str(d / "p%d.jpg"),
                            "-frames:v", "1", "-vf", f"tile=3x{-(-len(lot) // 3)}:padding=6:color=white", "-q:v", "3", str(pl)],
                           capture_output=True, timeout=120)
            for k in range(len(lot)):
                (d / f"p{k}.jpg").unlink()
            dits = "\n".join(f"image {k + 1} ({_hms(t)}) : « {dit(t) or '(pas de parole connue)'} »" for k, t in enumerate(tt))
            j = demander(PLANCHE.format(n=len(lot), sujet=sujet[:500], dits=dits), pl.read_bytes()) if pl.exists() else None
            pl.unlink(missing_ok=True)
            if not isinstance(j, dict):
                muettes += len(lot)
                continue
            res["vues"] += len(lot)
            for x in j.get("problemes") or []:
                try:
                    k = int(x.get("image")) - 1
                except (TypeError, ValueError, AttributeError):
                    continue
                if 0 <= k < len(tt) and x.get("type") in ("autre_sujet", "erreur", "mauvaise_personne", "texte_coupe"):
                    suspects.append((tt[k], x))
        if muettes:
            res["notes"].append(f"{muettes} image(s) non contrôlée(s) : IA indisponible")
        for t, x in suspects[:10]:
            g = d / "seule.jpg"
            j = demander(SEULE.format(sujet=sujet[:500], dit=dit(t, 15) or "(pas de parole connue)"), g.read_bytes()) if image(t, g, 1280) else None
            g.unlink(missing_ok=True)
            j = j if isinstance(j, dict) else {}
            try:
                c = float(j.get("certitude") or 0)
            except (TypeError, ValueError):
                c = 0
            quoi = str(j.get("pourquoi") or x.get("pourquoi") or "")[:160]
            defaut = next((n for k, n in (("erreur", "page d’erreur à l’écran"), ("mauvaise_personne", "photo de la mauvaise personne"),
                                          ("hors_sujet", "image hors sujet")) if j.get(k) is True), "")
            if defaut == "photo de la mauvaise personne" and j.get("photo_legendee") is not True:
                defaut = ""                                       # carte de texte à côté du présentateur : normal
            if c >= SUR and not defaut and j.get("texte_coupe") is True:   # signalé, ne bloque pas (carte en train de glisser)
                res["notes"].append(f"{_hms(t)} — texte coupé au bord : {quoi}")
            elif c >= SUR and defaut:
                res["bloquants"].append(f"{_hms(t)} — {defaut} : {quoi}")
            else:
                res["notes"].append(f"{_hms(t)} — à regarder si tu veux : {str(x.get('pourquoi') or '')[:160]} (pas confirmé, ne bloque pas)")
    return res


def texte(res: dict) -> list:
    """Lignes à écrire dans le plan / le résumé."""
    if res["bloquants"]:
        L = ["## 🛑 PUBLICATION AUTOMATIQUE BLOQUÉE par le contrôle final"] + [f"- {x}" for x in res["bloquants"]]
    elif not res["vues"]:
        L = ["## ⚠ Contrôle final : images NON regardées (IA indisponible) — aucun écran vide trouvé, publication normale"]
    else:
        L = [f"## 👁 Contrôle final : rien d'anormal ({res['vues']} images regardées par l'IA)"]
    return L + [f"- ℹ {x}" for x in res["notes"]]


def _faceless() -> int:
    """Push-overlay (Faceless) : contrôle output/explainer-*.mp4 → output/controle.md + output/bloque.flag."""
    racine = Path(__file__).resolve().parents[2]
    out = Path("output")

    def demander(consigne, img):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "q.txt").write_text(consigne, encoding="utf-8")
            (Path(d) / "i.jpg").write_bytes(img)
            r = subprocess.run(["node", str(racine / "scripts/lib/demander-image.mjs"), f"{d}/q.txt", f"{d}/i.jpg"],
                               capture_output=True, text=True, timeout=300)
            try:
                return json.loads(r.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                print("  contrôle : IA sans réponse —", (r.stderr or r.stdout).strip()[-160:])
                return None
    fmt = next((f for f in ("horizontal", "vertical") if (out / f"explainer-{f}.mp4").exists()), None)
    if not fmt:
        return 0
    plan = json.loads(Path(f"content/explainer-{fmt}.json").read_text(encoding="utf-8"))
    mots = json.loads(Path("content/transcript.json").read_text(encoding="utf-8")).get("words") or []
    cuts = plan.get("cuts") or []
    par = []
    for w in mots:
        t0, t1 = float(w.get("t0") or 0), float(w.get("t1") or 0)
        s = sum(c["dur"] for c in cuts if c["voiceAt"] <= t0 + 0.05)
        par.append((t0 + s, t1 + s, str(w.get("w") or w.get("word") or "")))
    exclus = [(c["at"], c["at"] + c["dur"]) for c in cuts]
    try:
        yt = json.loads((out / "youtube.json").read_text(encoding="utf-8"))
        sujet = f"{yt.get('title') or ''} — {str(yt.get('description') or '')[:300]}"
    except (OSError, ValueError):
        sujet = " ".join(x for _, _, x in par[:60])
    res = controler(demander, out / f"explainer-{fmt}.mp4", " ".join(sujet.split()), par, exclus)
    autre = out / "explainer-vertical.mp4"
    if fmt == "horizontal" and autre.exists():          # l'autre format a les mêmes images : seuls les écrans vides y sont cherchés
        res["bloquants"] += [f"version verticale : écran vide de {_hms(a)} à {_hms(b)}" for a, b in ecrans_vides(autre, exclus)]
    L = "\n".join(texte(res))
    (out / "controle.md").write_text(L + "\n", encoding="utf-8")
    if res["bloquants"]:
        (out / "bloque.flag").write_text("; ".join(res["bloquants"]), encoding="utf-8")
    print(L)
    return 0


if __name__ == "__main__":
    sys.exit(_faceless())
