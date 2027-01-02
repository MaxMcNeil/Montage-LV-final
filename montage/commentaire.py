"""MODE « COMMENTAIRE D'UNE VIDÉO » : tu commentes une vidéo (déposée dans Drive montage-joints) ; le prompteur
(OSINT-teleprompter, même mode) a choisi l'ouverture choc et les passages, et a écrit ton script avec un
« 🎬 ÉCOUTEZ ÇA » par passage. Sa liste exacte arrive ici : input/commentaire-passages.json.

Montage :
  1. OUVERTURE CHOC : le passage le plus fort de la vidéo commentée, avant que tu apparaisses ;
  2. à chaque « écoutez ça » que tu dis, le passage joue (ta vidéo attend, toi qui écoutes à côté) ;
  3. ENTRE LES PASSAGES (31/12/2026) : l'écran montre CE QUE TU DIS, jamais une image arrêtée pendant une minute —
       · juste après un extrait, la vidéo commentée CONTINUE quelques secondes, sans son, pendant que tu parles ;
       · ensuite tes photos / cartes du sujet (personne nommée, affaire citée, chiffre, phrase forte), sinon toi seul ;
       · juste avant le passage suivant (tu l'annonces) : son image, seulement si on y voit la personne qui va parler ;
  4. ATTRIBUTION BLINDÉE : le n-ième « écoutez ça » = le n-ième passage, en suivant l'ordre du script ; si tu en sautes
     un ou en ajoutes un, ta phrase d'annonce (comparée à l'annonce du script) recale la suite ; un « écoutez ça » en
     trop, quand tous les passages sont passés, ne lance rien (écrit dans PLAN.md).
Jamais bloquant : sans la liste du prompteur, le montage se fait comme d'habitude (et PLAN.md le dit)."""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from pathlib import Path

log = logging.getLogger("montage.commentaire")


def actif(opts: dict) -> bool:
    return str(opts.get("mode") or "").strip().lower().startswith("comment")


def charger(path: Path) -> dict | None:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ps = [p for p in (d.get("passages") or []) if isinstance(p, dict) and float(p.get("end", 0)) > float(p.get("start", 0))]
    if not ps:
        return None
    d["passages"] = sorted(ps, key=lambda p: float(p["start"]))
    return d


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", t)


# noms de fichiers sans aucun sens pour le public : jamais affichés
_TECHNIQUE = re.compile(
    r"(?i)^(?:(?:\d+_)?(?:tiktok|ssstik|snaptik|snapsave|savefrom|facebook|fb|instagram|insta|reel|twitter|x|video|vid|img|image|whatsapp|telegram|"
    r"youtube|yt|download|input|clip|movie|screen ?record(?:ing|er)?|screenshot|record|mvi|pxl|dsc)(?:\.?(?:io|com|video|dl))?"
    r"[\s._:-]*\d[\d\s._:-]*\w{0,14}|[\d\s._:-]+|[0-9a-f]{12,}|(?:\d+[_ ])?croise[_ ].*|input|video|clip)$")
COMMENTEE = {"fr": "Vidéo commentée", "ar": "الفيديو الذي نعلّق عليه", "it": "Video commentato", "en": "The video in question",
             "es": "Vídeo comentado", "de": "Das kommentierte Video", "pt": "Vídeo comentado"}


def nom_lisible(t: str, lang: str = "fr") -> str:
    """Étiquette montrable au public : jamais « tiktok-174515 » ni un titre coupé au milieu d'un mot."""
    t = re.sub(r"\s+", " ", str(t or "")).strip(" -–—·_")
    if not t or _TECHNIQUE.match(t):
        return COMMENTEE.get(lang, COMMENTEE["en"])
    if len(t) > 48:                     # « Alex Jones - TITRE EN MAJUSCULES COUPÉ AU MIL » → l'auteur seulement
        a = re.split(r"\s+[-–—|]\s+", t)[0].strip()
        if 2 <= len(a) <= 34 and a != t and not _TECHNIQUE.match(a):
            return a
    return t if len(t) <= 48 else t[:48].rsplit(" ", 1)[0].rstrip(" -–—,;:") + "…"


def identites(ai, data: dict, lang: str) -> None:
    """QUI parle dans chaque extrait (« Anthony Fauci, devant le Sénat ») → p["qui"], affiché à la place du nom de fichier.
    Un nom seulement s'il est écrit dans les textes fournis ; sinon le rôle (« L'avocat, devant le Sénat »)."""
    ps = [p for p in list(data.get("ouvertures") or []) + list(data.get("passages") or []) if isinstance(p, dict)]
    if not ps:
        return
    rep = {}
    try:
        L = "\n".join(f"[{k}] fichier : {p.get('source') or data.get('video') or ''} | titre : {p.get('titre') or ''} | annonce du commentateur : "
                      f"{str(p.get('annonce') or '')[-260:]} | on entend : {str(p.get('citation') or '')[:320]}" for k, p in enumerate(ps))
        j = ai.json(f"Extraits d'une ou deux vidéos montrés dans une émission. Pour chacun, écris l'étiquette affichée à l'écran en langue « {lang} » : "
                    "QUI parle, et où ou à quel titre, en 2 à 7 mots (« Anthony Fauci, devant le Sénat américain », « L'avocat des familles, au Sénat »). Un "
                    "nom propre SEULEMENT s'il est écrit ci-dessous et si c'est bien cette personne qui parle dans l'extrait ; sinon son rôle, sans nom. "
                    "Neutre : aucun jugement, aucune accusation, jamais le nom du fichier. Doute → \"\". Un fichier peut contenir plusieurs personnes.\n"
                    "JSON : {\"qui\": [{\"n\": 0, \"etiquette\": \"\"}]}\n" + L)
        for x in (j or {}).get("qui") or []:
            rep[int(x["n"])] = str(x.get("etiquette") or "").strip()
    except Exception as e:  # noqa: BLE001 - jamais bloquant
        log.warning("étiquettes des extraits : IA indisponible (%s)", str(e)[:80])
    tout = _norm(L if ps else "")
    for k, p in enumerate(ps):
        e = rep.get(k, "")
        noms = re.findall(r"\b[A-ZÀ-Ý][\w'’-]+\s+[A-ZÀ-Ý][\w'’-]+", e)
        if len(e) > 60 or (noms and not all(_norm(n) in tout for n in noms)) or (e and _TECHNIQUE.match(e)):
            e = ""                                         # nom que rien ne prouve : jamais affiché
        p["qui"] = e or nom_lisible(p.get("source") or "", lang)
        p["_video"] = {"ar": "فيديو", "en": "Video", "it": "Video", "es": "Vídeo", "de": "Video"}.get(lang, "Vidéo")


def video_commentee(att: list, data: dict):
    """La pièce jointe qui est la vidéo commentée : même nom que dans la liste du prompteur, sinon la plus longue."""
    vids = [x for x in att if x.get("kind") == "video"]
    if not vids:
        return None
    nom = _norm(Path(str(data.get("video") or "")).stem)
    for x in vids:
        # la chaîne numérote les pièces jointes (« 01_nom.mp4 ») : même nom, au préfixe près
        st = _norm(Path(x["name"]).stem)
        if nom and (st == nom or (st.endswith(nom) and st[:-len(nom)].isdigit())):
            return x
    if nom:   # la liste du prompteur a été faite pour UNE AUTRE vidéo (ancienne liste) : jamais appliquée à celle-ci
        return None
    return max(vids, key=lambda x: float(x.get("duration") or 0))


def _toks(t: str) -> set:
    from .pertinence import toks
    return toks(t, 4)


def attribuer(occ: list, words: list, passages: list) -> list:
    """[(occurrence, passage | None, pourquoi)] dans l'ordre. Le passage suivant du script par défaut ; un passage un peu
    plus loin seulement si ton annonce lui correspond nettement mieux (tu en as sauté un)."""
    out, nxt = [], 0
    for o in occ:
        if nxt >= len(passages):
            out.append((o, None, "tous les passages ont déjà été joués (« écoutez ça » en trop)"))
            continue
        avant = " ".join(w["w"] for w in words[max(0, o["w0"] - 70):o["w0"]])
        mine = _toks(avant)

        def score(p):
            ref = _toks(" ".join(str(p.get(k) or "") for k in ("annonce", "titre")))
            return len(mine & ref) / max(4, len(ref)) if ref else 0.0
        cands = list(range(nxt, min(len(passages), nxt + 3)))
        sc = {j: score(passages[j]) for j in cands}
        best = max(cands, key=lambda j: sc[j] - 0.12 * (j - nxt))
        why = "passage suivant du script"
        if best != nxt and sc[best] >= 0.25 and sc[best] >= sc[nxt] + 0.15:
            why = f"ton annonce correspond au passage {best + 1} (tu as sauté {best - nxt} passage(s))"
        else:
            best = nxt
        out.append((o, passages[best], why))
        nxt = best + 1
    return out


_ECOUTE = re.compile(r"^🎬")


def lire_script(txt: str) -> tuple:
    """(mots du script à lire, [(position, n° du passage)]) — les lignes « [ ne pas lire … ] » et les repères sont retirés"""
    from .document import norm_tokens
    mots, rep, bloc = [], [], False
    for ligne in str(txt or "").splitlines():
        x = ligne.strip()
        if not x:
            continue
        if bloc or x.startswith("["):
            bloc = "]" not in x
            continue
        if _ECOUTE.match(x):
            rep.append((len(mots), len(rep) + 1))
            continue
        if x[0] in "▶📊📼#=":
            continue
        mots += norm_tokens(x)
    return mots, rep


def caler_script(words: list, script: str) -> list:
    """[(n° du passage, mot d'avant, mot d'après)] : la place de chaque 🎬 du script dans ta voix (indices de words)"""
    from difflib import SequenceMatcher
    from .document import norm_tokens
    mots, rep = lire_script(script)
    voix = [(t, k) for k, w in enumerate(words) for t in norm_tokens(w.get("w", ""))]
    if not mots or not rep or not voix:
        return []
    lien = {}
    for a, b, n in SequenceMatcher(None, mots, [v[0] for v in voix], autojunk=False).get_matching_blocks():
        lien.update({a + q: b + q for q in range(n)})
    out, N = [], 18
    for p, n in rep:
        av = [lien[i] for i in range(p - 1, max(-1, p - 1 - N), -1) if i in lien]
        ap = [lien[i] for i in range(p, min(len(mots), p + N)) if i in lien]
        av = [x for x in av if av[0] - x < 2 * N]
        ap = [x for x in ap if x - ap[0] < 2 * N]
        # la phrase COLLÉE au repère a été lue (pas seulement le paragraphe d'avant ou d'après)
        ok_a = len(av) >= 3 and sum(1 for i in range(max(0, p - 7), p) if i in lien) >= 2
        ok_b = len(ap) >= 4 and sum(1 for i in range(p, min(len(mots), p + 8)) if i in lien) >= 2
        if not ok_a and not ok_b:
            continue                                   # passage pas lu : rien n'est inventé
        a = av[0] if ok_a else ap[0] - 1
        b = ap[0] if ok_b else av[0] + 1
        if ok_a and ok_b and b - a > 40:               # longue improvisation entre les deux
            a, b = (a, a + 1) if len(av) >= len(ap) else (b - 1, b)
        out.append((n, voix[max(0, a)][1], voix[min(len(voix) - 1, b)][1], ok_a, ok_b))
    return out


def script_du_commentaire(data: dict) -> str:
    """Le texte lu : joint à la liste du prompteur (« script »), sinon repris dans le dépôt du prompteur — celui dont les
    passages sont EXACTEMENT ceux de cette liste. Introuvable → "" (attribution à l'oreille, comme avant)."""
    if data.get("script"):
        return str(data["script"])
    import os
    import urllib.parse
    import urllib.request
    api = "https://api.github.com/repos/" + os.environ.get("DEPOT_PROMPTEUR", "MaxMcNeil/OSINT-teleprompter-")
    cle = [(round(float(p["start"]), 1), round(float(p["end"]), 1)) for p in data.get("passages") or []]

    def lire(chemin: str, brut: bool = False):
        for jeton in (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"), None):
            h = {"User-Agent": "montage", "Accept": "application/vnd.github.raw" if brut else "application/vnd.github+json"}
            if jeton:
                h["Authorization"] = f"Bearer {jeton}"
            try:
                with urllib.request.urlopen(urllib.request.Request(api + chemin, headers=h), timeout=25) as r:
                    t = r.read().decode("utf-8")
                return t if brut else json.loads(t)
            except Exception:  # noqa: BLE001 - jeton d'un autre dépôt : réessai sans jeton (dépôt public)
                continue
        return None
    arbre = (lire("/git/trees/main:prompter") or {}).get("tree") or []
    dossiers = sorted((x["path"] for x in arbre if x.get("type") == "tree" and "_commentaire" in x["path"]), reverse=True)[:15]
    for d in dossiers:
        q = "/contents/prompter/" + urllib.parse.quote(d)
        try:
            ps = json.loads(lire(q + "/passages.json", True) or "{}").get("passages") or []
            if cle and cle == [(round(float(p["start"]), 1), round(float(p["end"]), 1)) for p in ps]:
                return lire(q + "/script_teleprompter.txt", True) or ""
        except Exception:  # noqa: BLE001
            continue
    return ""


def ancrer(occ: list, words: list, passages: list, script: str) -> list:
    """AUCUN passage oublié (02/01/2027) : chaque 🎬 du script est retrouvé dans ta voix, mot à mot. L'annonce « écoutez ça /
    اسمعوا هذا » entendue là lui appartient ; mal entendue par la transcription, dite autrement ou oubliée, l'extrait part quand
    même à cet endroit. Moins de la moitié des places retrouvées (script pas suivi) → attribution d'avant, à l'oreille."""
    num = {int(p.get("n") or k + 1): k for k, p in enumerate(passages)}
    C = [c for c in caler_script(words, script) if c[0] in num]
    if len(C) < max(1, len(passages) / 2):
        return attribuer(occ, words, passages)
    out, libres, avant = [], list(occ), -1.0
    for n, a, b, ok_a, ok_b in C:
        t0 = float(words[a]["t1"]) - 2.5
        t1 = float(words[b]["t0"]) + (1.5 if ok_a and ok_b else 6)
        ref = float(words[a]["t1"]) if ok_a else float(words[b]["t0"])
        # « écoutez ça » franc d'abord, puis le plus proche
        o = min((o for o in libres if t0 <= float(o["t1"]) <= t1 and float(o["t1"]) > avant),
                key=lambda o: (not o.get("short"), abs(float(o["t1"]) - ref)), default=None)
        why = "place exacte du script"
        if o is None or not o.get("short"):
            # mots mal entendus entre les deux phrases : l'extrait part dans le plus grand blanc
            k = max(range(a, max(a + 1, b)), key=lambda i: float(words[min(i + 1, len(words) - 1)]["t0"]) - float(words[i]["t1"]))
            if o is None or float(o["t1"]) < float(words[k]["t0"]) - 0.5:
                o = {"phrase": "(annonce mal entendue)", "w0": k, "w1": k, "t0": float(words[k]["t0"]), "t1": float(words[k]["t1"]), "short": True}
                why = "annonce mal entendue : placé d'après ton script"
        if o in libres:
            libres.remove(o)
        avant = float(o["t1"])
        out.append((o, num[n], why))
    places = [float(o["t1"]) for o, _, _ in out]
    libres = [o for o in libres if all(not -40 < float(o["t1"]) - t < 1 for t in places) or o.get("short")]   # « écoutez bien… » juste avant la vraie annonce
    pris = {k for _, k, _ in out}
    for o in libres:                                    # annonce improvisée : un passage encore libre au même endroit, sinon rien
        av = max((k for q, k, _ in out if q["t0"] < o["t0"] and k is not None), default=-1)
        ap = min((k for q, k, _ in out if q["t0"] > o["t0"] and k is not None), default=len(passages))
        k = next((k for k in range(av + 1, ap) if k not in pris), None)
        if k is not None:
            pris.add(k)
        out.append((o, k, "passage suivant du script" if k is not None else "tous les passages ont déjà été joués (« écoutez ça » en trop)"))
    return [(o, passages[k] if k is not None else None, why) for o, k, why in sorted(out, key=lambda x: float(x[0]["t0"]))]


def bornes_parole(path, a: float, b: float) -> tuple:
    """EXTRAIT rogné au début et à la fin de la PAROLE (25/12/2026, toutes langues) : plus de « trou » entre la fin de
    l'extrait et ta voix qui reprend. 0,15 s gardé avant le premier son de parole, 0,30 s après le dernier. Mesure par
    tranches de 50 ms sur la bande de la voix (vent, musique grave ignorés). Rien ne change si moins de 0,4 s à gagner,
    si plus de la moitié devait sauter, ou au moindre souci."""
    import subprocess
    import numpy as np
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{a:.3f}", "-to", f"{b:.3f}",
                            "-i", str(path), "-vn", "-af", "highpass=f=200,highpass=f=200,lowpass=f=4500", "-ac", "1",
                            "-ar", "16000", "-f", "s16le", "-"], capture_output=True, timeout=120)
        z = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        H = 800
        n = len(z) // H
        if n < 10:
            return a, b
        db = 20 * np.log10(np.sqrt(np.mean(z[:n * H].reshape(n, H) ** 2, axis=1)) + 1e-9)
        th = max(float(np.percentile(db, 70)) - 22, float(np.percentile(db, 5)) + 6)
        loud = np.where(db >= th)[0]
        if not len(loud):
            return a, b
        a2 = max(a, a + loud[0] * 0.05 - 0.15)
        b2 = min(b, a + (loud[-1] + 1) * 0.05 + 0.30)
        if (a2 - a) + (b - b2) >= 0.4 and (b2 - a2) >= (b - a) * 0.5:
            log.info("Commentaire : extrait %.1f→%.1f s rogné à %.1f→%.1f s (silences de début / fin retirés)", a, b, a2, b2)
            return a2, b2
    except Exception as e:  # noqa: BLE001
        log.info("Commentaire : extrait non rogné (%s)", str(e)[:80])
    return a, b


def enchainer(parts: list, work) -> dict | None:
    """Plusieurs ouvertures choc → UN seul extrait d'ouverture (vidéo + son + sous-titres recalés), joué au début comme
    avant. Les morceaux sortent tous de prepare_insert (même format, même cadence) : collage sans réencodage de l'image."""
    import subprocess
    work = Path(work)
    lv, la = work / "insert_opener_liste_v.txt", work / "insert_opener_liste_a.txt"
    lv.write_text("".join(f"file '{Path(p['video']).resolve()}'\n" for p in parts))
    la.write_text("".join(f"file '{Path(p['audio']).resolve()}'\n" for p in parts))
    vout, aout = work / "insert_opener.mp4", work / "insert_opener.wav"
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lv), "-c", "copy", str(vout)],
                       check=True, timeout=600)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(la), "-c", "copy", str(aout)],
                       check=True, timeout=600)
    except Exception as e:  # noqa: BLE001
        log.warning("ouvertures choc : collage impossible (%s) → seule la plus forte est jouée", e)
        return parts[0]
    subs, t = [], 0.0
    for p in parts:
        subs += [dict(x, t0=x["t0"] + t, t1=x["t1"] + t) for x in p.get("subs") or []]
        t += p["duration"]
    out = dict(parts[0])
    out.update(video=str(vout), audio=str(aout), duration=round(t, 3), frames=sum(int(p["frames"]) for p in parts), subs=subs,
               source=" + ".join(p.get("source", "") for p in parts), ouvertures=len(parts))
    log.info("Ouvertures choc : %d extraits enchaînés au début (%.1f s)", len(parts), t)
    return out


def _chevauche(a: float, b: float, autres: list) -> bool:
    return any(min(b, float(y["end"])) - max(a, float(y["start"])) > 0.5 for y in autres)


def _phrases(words: list) -> list:
    out, cur = [], []
    for k, w in enumerate(words):
        cur.append(w)
        suivant = words[k + 1] if k + 1 < len(words) else None
        if suivant is None or str(w["w"]).strip().endswith((".", "?", "!", "…", "؟")) \
                or suivant["t0"] - w["t1"] > 0.8 or w["t1"] - cur[0]["t0"] > 8:
            out.append({"start": float(cur[0]["t0"]), "end": float(w["t1"]), "text": " ".join(str(x["w"]) for x in cur)})
            cur = []
    return out


def ouvertures_sans_doublon(ai, data: dict) -> list:
    """RÈGLE (29/12/2026) : un extrait du Hook n'est JAMAIS rejoué dans la vidéo. Les ouvertures de la liste qui reprennent
    un passage sont écartées ; s'il n'en reste aucune, on prend le moment le plus choc parmi ceux que la vidéo ne joue
    pas (1 à 3, 30 s au plus). Rien de libre → pas de Hook (mieux qu'un doublon)."""
    passages = data.get("passages") or []
    ouvs = [o for o in (data.get("ouvertures") or [data.get("ouverture") or {}]) if o.get("end", 0) > o.get("start", 0)][:3]
    propres = [o for o in ouvs if not _chevauche(float(o["start"]), float(o["end"]), passages)]
    if len(propres) == len(ouvs) or propres:
        return propres
    ph = [p for p in _phrases(data.get("transcription") or []) if not _chevauche(p["start"], p["end"], passages)]
    cands = []                                   # suites de phrases libres de 4 à 15 s
    for i in range(len(ph)):
        for j in range(i, len(ph)):
            a, b = ph[i]["start"], ph[j]["end"]
            if b - a > 15 or _chevauche(a, b, passages):
                break
            if b - a >= 4:
                cands.append({"i": i, "j": j, "start": a, "end": b, "citation": " ".join(p["text"] for p in ph[i:j + 1])})
    if not cands:
        return []
    choisis = []
    try:
        lignes = "\n".join(f"[{k}] {p['text']}" for k, p in enumerate(ph))
        j = ai.json("Phrases (numérotées) d'une vidéo. Donne les moments les PLUS CHOQUANTS (injustice, chiffre terrible, "
                    "aveu, accusation, détresse) pour ouvrir une vidéo : 1 à 3 suites de phrases, le plus fort d'abord, "
                    "idées différentes. JSON : {\"moments\": [{\"start\": n, \"end\": n}]}\n" + lignes)
        for m in (j.get("moments") or [])[:3]:
            s, e = int(m["start"]), int(m["end"])
            c = max((c for c in cands if c["i"] == s and c["j"] <= max(s, e)), key=lambda c: c["end"], default=None) \
                or next((c for c in cands if c["i"] <= s <= c["j"]), None)
            if c and not _chevauche(c["start"], c["end"], choisis) \
                    and sum(x["end"] - x["start"] for x in choisis) + c["end"] - c["start"] <= 30:
                choisis.append(c)
    except Exception as ex:  # noqa: BLE001
        log.warning("choix du Hook : IA indisponible (%s)", ex)
    if not choisis:                              # sans IA : la suite libre la plus dense en paroles
        choisis = [max(cands, key=lambda c: len(c["citation"]))]
    log.info("Hook : la liste reprenait un passage de la vidéo → remplacé par %s",
             ", ".join(f"{c['start']:.0f}-{c['end']:.0f} s" for c in choisis))
    return choisis


def preparer(ai, words, sents, att, tr, quiet, orient, work, lang, data, label_for=None):
    """(ouverture, extraits « écoutez ça », informations pour PLAN.md)."""
    from .assets import prepare_insert
    from .keywords import find_occurrences, instant_annonce, vraies_annonces
    from .pauses import merge
    from .util import tc
    info = {"items": [], "passages": len(data["passages"]), "video": data.get("video")}
    x = video_commentee(att, data)
    if not x:
        info["erreur"] = (f"la liste du prompteur est pour « {data.get('video')} », introuvable dans montage-joints "
                          "(ancienne liste ? relance le prompteur en mode commentaire) : montage fait comme d'habitude")
        return None, [], info
    info["video"] = x["name"]
    # vidéo commentée verticale dans un montage horizontal : gardée VERTICALE et entière, dans une grande fenêtre
    fmt = orient
    if orient == "h" and est_verticale(x["path"]):
        mise_en_page("h", True)
        fmt = "v"
        info["verticale"] = True
        log.info("Commentaire : vidéo commentée verticale → grande fenêtre verticale, vidéo entière (rien de coupé)")
    label = (label_for(x, 0, 0) if label_for else None) or x.get("label") or Path(x["name"]).stem.replace("_", " ")

    identites(ai, data, lang)

    def clip(a, b, nom, src_txt, source=None):
        a, b = max(0.0, float(a)), min(float(x.get("duration") or b), float(b))
        a, b = bornes_parole(Path(x["path"]), a, b)
        asset = prepare_insert(Path(x["path"]), a, b, fmt, work, nom, lang, ai, x.get("sentences") or None,
                               x.get("lang"))
        if asset:
            asset["credit"] = {"label": nom_lisible(source or label, lang)}      # deux vidéos croisées : chaque extrait porte SA source
            asset["source"] = f"{src_txt} — « {x['name']} » ({tc(a)} → {tc(b)})"
            asset["attachment"], asset["clip"] = x["id"], (a, b)
            asset["_com"] = True
        return asset
    info["plages"] = [(float(p["start"]), float(p["end"])) for p in list(data.get("ouvertures") or []) + list(data["passages"])
                      if p.get("start") is not None and p.get("end") is not None]      # miniature : la personne qui parle
    # 1 à 3 ouvertures choc (du plus fort au moins fort, choisies par le prompteur selon le contenu), enchaînées au
    # tout début, dans cet ordre ; ancienne liste (une seule « ouverture ») acceptée
    ouvs = ouvertures_sans_doublon(ai, data)
    parts = [c for c in (clip(o["start"], o["end"], f"insert_opener{k}", f"OUVERTURE CHOC {k + 1} (commentaire)", o.get("qui") or o.get("source"))
                         for k, o in enumerate(ouvs)) if c]
    opener = enchainer(parts, work) if len(parts) > 1 else (parts[0] if parts else None)
    if opener:
        info["ouvertures"] = len(parts)
    # « écoutez ça » : toutes les occurrences, y compris sans vrai silence (le script te fait marquer une pause)
    occ = find_occurrences(words)
    sil = merge(tr.get("silences") or [], quiet)
    toutes, occ = occ, vraies_annonces(occ, words, sil, len(data["passages"]))
    inserts = []
    suite = attribuer(occ, words, data["passages"])
    try:
        script = script_du_commentaire(data)
        if script:
            suite = ancrer(toutes, words, data["passages"], script)
    except Exception as e:  # noqa: BLE001 - jamais bloquant
        log.warning("Commentaire : calage sur le script impossible (%s) → à l'oreille", str(e)[:80])
    for o, p, why in suite:
        item = {"phrase": o["phrase"], "t0": o["t0"], "why": why, "inserted": False}
        info["items"].append(item)
        if p is None:
            continue
        a = clip(p["start"], p["end"], f"insert_com{len(inserts)}", f"ÉCOUTEZ ÇA n°{p.get('n', '?')}", p.get("qui") or p.get("source"))
        if not a:
            item["why"] = "passage illisible dans la vidéo commentée"
            continue
        a["pause_titre"] = str(p.get("titre") or "")
        t = instant_annonce(words, sil, o)[0]
        s_i = next((s["i"] for s in sents if s["w0"] <= o["w1"] <= s["w1"]), 0)
        ins = {"after": s_i, "asset": a, "attachment": x["id"], "clip": a["clip"], "kw": len(inserts),
               "passage": p, "commentaire": True, "forced_t": t, "exact": True}
        inserts.append(ins)
        item.update(inserted=True, n=p.get("n"), titre=p.get("titre"), at=t)
    info["bornes"] = sorted(float(p["start"]) for p in list(data.get("ouvertures") or []) + list(data["passages"]) if p.get("start") is not None)
    joues = {i["passage"].get("n") for i in inserts}
    info["oublies"] = [p for p in data["passages"] if p.get("n") not in joues]
    log.info("Commentaire : %d « écoutez ça » entendu(s), %d passage(s) placé(s) sur %d, ouverture(s) choc : %s",
             len(occ), len(inserts), len(data["passages"]), info.get("ouvertures", 0) if opener else "non")
    return opener, inserts, info


# Mode commentaire, horizontal : la vidéo commentée prend PLUS de la moitié de l'écran (1080 px sur 1920), toi à côté
GEOM_H = {"left": {"card": (80, 140, 620, 800), "panel": (760, 140, 1080, 800)},
          "right": {"card": (1220, 140, 620, 800), "panel": (80, 140, 1080, 800)}}


# Vidéo commentée VERTICALE dans un montage horizontal : une grande fenêtre verticale (576 × 1024, presque toute la
# hauteur), vidéo ENTIÈRE (rien de coupé : visages, sous-titres incrustés en haut ou en bas), toi à côté
GEOM_HV = {"left": {"card": (250, 96, 760, 888), "panel": (1094, 28, 576, 1024)},
           "right": {"card": (910, 96, 760, 888), "panel": (250, 28, 576, 1024)}}


def est_verticale(path) -> bool:
    """Vidéo plus haute que large (téléphone, TikTok, Shorts), rotation du téléphone comprise."""
    try:
        from .util import probe
        i = probe(path)
        return bool(i["w"] and i["h"] and i["h"] > i["w"] * 1.15)
    except Exception:  # noqa: BLE001
        return False


def mise_en_page(orient: str, verticale: bool = False) -> None:
    """Agrandit la zone de la vidéo commentée (horizontal) pour tout le montage : pause, passages et ouverture au même
    endroit, à la même taille. Vidéo commentée verticale : grande fenêtre verticale (GEOM_HV)."""
    from . import config as C
    if orient == "h":
        C.GEOM["h"].update({k: dict(v) for k, v in (GEOM_HV if verticale else GEOM_H).items()})


# Version VERTICALE : bord à bord (toi en haut, la vidéo commentée en bas), comme un écran partagé TikTok
GEOM_V = {"left": {"card": (12, 12, 1056, 940), "panel": (12, 964, 1056, 944)},
          "right": {"card": (12, 12, 1056, 940), "panel": (12, 964, 1056, 944)}}
CADRE_V: dict = {}          # cadrage choisi pour la vidéo commentée dans la version verticale (rempli par vers_vertical)


def contenir(pw: int, ph: int, cw_: int, ch_: int) -> tuple:
    """Vidéo VERTICALE dans un montage horizontal : la plus grande taille qui tient dans la zone, sans rien couper."""
    vh = ph
    vw = int(ph * cw_ / ch_)
    if vw > pw:
        vw, vh = pw, int(pw * ch_ / cw_)
    return vw // 2 * 2, vh // 2 * 2


def zone_video(orient: str, clip_wh: tuple, side: str = "left") -> tuple:
    """(x, y, w, h) de la vidéo DANS la zone média — exactement le calcul du rendu d'un passage joué (render.py)."""
    from . import config as C
    W, H = (1920, 1080) if orient == "h" else (1080, 1920)
    pw, ph = C.GEOM[orient][side]["panel"][2:]
    cw_, ch_ = clip_wh if clip_wh and clip_wh[0] and clip_wh[1] else (16, 9)
    if orient == "v" and CADRE_V:
        vw, vh = CADRE_V["vw"], CADRE_V["vh"]
    elif ch_ > cw_ * 1.15:      # vidéo commentée VERTICALE : entière, la plus grande possible (montage h OU v)
        vw, vh = contenir(pw, ph, cw_, ch_)
    elif orient == "h":
        vw, vh = pw // 2 * 2, int(pw * H / W) // 2 * 2
    elif cw_ > ch_ * 1.2:
        vw, vh = pw // 2 * 2, min(ph, int(pw * ch_ / cw_)) // 2 * 2
    else:
        vw, vh = pw // 2 * 2, ph // 2 * 2
    return (pw - vw) // 2, (ph - vh) // 2, vw, vh


SUITE, SUITE_MIN = 8.0, 2.5       # après un extrait : la vidéo commentée continue, sans son, sous ta voix (s)
AVANT, AVANT_MIN = 5.0, 2.0       # avant le passage suivant : son image, pendant que tu l'annonces (s)


def _image(path, t: float):
    """Image (PIL, RVB) de la vidéo à l'instant t."""
    import io
    import subprocess
    from PIL import Image
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(path), "-frames:v", "1", "-f", "image2pipe",
                        "-c:v", "png", "-"], capture_output=True, timeout=120)
    if not r.stdout:
        raise ValueError(f"pas d'image à {t:.1f} s")
    return Image.open(io.BytesIO(r.stdout)).convert("RGB")


def bande_titres(path, ts: list) -> float:
    """Vidéo traduite par le prompteur : bandeau noir de sous-titres en haut, fermé par un filet doré. Rend sa hauteur (part de
    l'image), 0 s'il n'y en a pas : une phrase traduite arrêtée à l'écran n'a aucun sens pendant que tu parles d'autre chose."""
    import numpy as np
    vus = []
    for t in ts:
        try:
            z = np.asarray(_image(path, t).resize((320, 360))).astype(int)
        except Exception:  # noqa: BLE001
            continue
        r_, g_, b_ = z[..., 0], z[..., 1], z[..., 2]
        dore = ((r_ > 95) & (r_ - b_ > 45) & (r_ >= g_) & (g_ > b_)).mean(axis=1)
        y = next((y for y in range(int(360 * 0.12), int(360 * 0.45)) if dore[y] > 0.9), None)
        if y and (z[:max(4, y - 6)].max(axis=2) < 40).mean() > 0.70:
            vus.append((y + 2) / 360)
    return max(vus) if vus and len(vus) >= max(1, len(ts) // 2) else 0.0


def visage_dans(path, a: float, b: float) -> float | None:
    """Instant du passage où une personne est bien visible (le plus grand visage) ; None : aucun (article, graphique, texte)."""
    try:
        import cv2
        from .cadrage import _detecteur
        cap, voir, best = cv2.VideoCapture(str(path)), _detecteur(), None
        n = max(6, min(16, int(b - a)))
        for k in range(n):
            t = a + 0.3 + (b - a - 0.6) * k / max(1, n - 1)
            cap.set(cv2.CAP_PROP_POS_MSEC, 1000 * t)
            ok, im = cap.read()
            if not ok:
                continue
            f = voir(im)
            if len(f):
                g = max(float(x[2]) for x in f) / im.shape[1]
                if g >= 0.045 and (best is None or g > best[0] * 1.1):
                    best = (g, t)
        cap.release()
        return best[1] if best else None
    except Exception as e:  # noqa: BLE001
        log.warning("visage du passage non cherché (%s)", str(e)[:80])
        return None


def panneau(x_path: str, spec: dict, orient: str, work: Path, n: int, clip_wh: tuple = (16, 9)) -> dict:
    """La vidéo commentée à côté de toi, exactement à la place (et à la taille) où un passage joue.
    spec : {"type": "suite" | "avant", "t": instant, "qui": étiquette, "titre", "bande": part de l'image prise par les sous-titres}.
      suite : la vidéo CONTINUE à partir de t, sans son ; avant : image du passage que tu annonces (lent zoom) + son titre.
    Même format que les cartes : {"frame", "photo", "hole", "size"} (+ "video", "vdeb", "vf" quand elle bouge)."""
    from PIL import Image, ImageDraw
    from . import config as C
    from .panels import fit, draw_lines, shadow, _cover
    d = work / "commentaire"
    d.mkdir(parents=True, exist_ok=True)
    P = C.SHADOW_PAD
    pw, ph = C.GEOM[orient]["left"]["panel"][2:]
    hx, hy, vw, vh = zone_video(orient, clip_wh)
    suite = spec["type"] == "suite"
    photo = d / f"{spec['type']}_photo_{orient}_{n}.png"
    src = _image(x_path, spec["t"])
    c = CADRE_V if orient == "v" and CADRE_V else None
    if c:
        img = src.resize((c["nw"], c["nh"]), Image.LANCZOS).crop((c["x"], c["y"], c["x"] + vw, c["y"] + vh))
        vf = f"scale={c['nw']}:{c['nh']},crop={vw}:{vh}:{c['x']}:{c['y']}"
    else:
        img = _cover(src, vw, vh, 0.5)
        vf = f"scale={vw}:{vh}:force_original_aspect_ratio=increase,crop={vw}:{vh}"
    img.save(photo)
    fr = Image.new("RGBA", (pw + 2 * P, ph + 2 * P), (0, 0, 0, 0))
    fr.alpha_composite(shadow(vw, vh, C.CARD_RADIUS, strength=170), (hx, hy))
    a = fr.getchannel("A")
    ImageDraw.Draw(a).rounded_rectangle((P + hx, P + hy, P + hx + vw - 1, P + hy + vh - 1), C.CARD_RADIUS, fill=0)
    fr.putalpha(a)
    ov = Image.new("RGBA", (vw, vh), (0, 0, 0, 0))
    dr = ImageDraw.Draw(ov)
    m, qui = int(vw * 0.05), str(spec.get("qui") or "").strip()
    bande = int(vh * float(spec.get("bande") or 0)) if not c else 0
    if bande:      # le bandeau des sous-titres traduits (vide, ou une phrase arrêtée) dit maintenant QUI on voit
        dr.rectangle((0, 0, vw, max(0, bande - 4)), fill=(0, 0, 0, 255))
        if qui:
            f, lines, size = fit(dr, qui, "sans", vw - 2 * m, int(bande * 0.72), int(vh * 0.075), int(vh * 0.045), 2, 1.12)
            draw_lines(dr, lines, f, size, (m, int(bande * 0.12), vw - 2 * m, int(bande * 0.72)), C.CREAM, align="center", spacing=1.12,
                       valign="middle")
    tit = "" if suite else str(spec.get("titre") or "").strip()
    if tit:
        band = int(vh * 0.30)
        for k in range(band):
            dr.line((0, vh - band + k, vw, vh - band + k), fill=C.NAVY_DEEP + (int(235 * min(1.0, (k / band) * 1.6)),))
        f, lines, size = fit(dr, tit, "serif", vw - 2 * m, int(band * 0.62), int(vh * 0.085), int(vh * 0.05), 2, 1.08)
        draw_lines(dr, lines, f, size, (m, vh - band + int(band * 0.26), vw - 2 * m, int(band * 0.62)), C.CREAM, spacing=1.08)
    mk = Image.new("L", (vw, vh), 0)
    ImageDraw.Draw(mk).rounded_rectangle((0, 0, vw - 1, vh - 1), C.CARD_RADIUS, fill=255)
    ov.putalpha(Image.composite(ov.getchannel("A"), Image.new("L", (vw, vh), 0), mk))
    ImageDraw.Draw(ov).rounded_rectangle((1, 1, vw - 2, vh - 2), C.CARD_RADIUS, outline=C.CREAM + (235,), width=4)
    fr.alpha_composite(ov, (P + hx, P + hy))
    frame = d / f"{spec['type']}_frame_{orient}_{n}.png"
    fr.save(frame)
    out = {"frame": str(frame), "photo": str(photo), "hole": (P + hx, P + hy, vw, vh), "size": fr.size, "label": tit or qui,
           "_spec": (spec, n, clip_wh)}
    if suite:
        out.update(video=str(x_path), vdeb=float(spec["t"]), vf=vf)
    return out


def couper(s, n0: int):
    """Coupe un plan « toi seul » en deux à l'image n0 : (début, fin). La parole et le son ne bougent pas d'une image."""
    from copy import copy
    from .config import FPS
    from .util import frames
    a, b, reste = [], [], n0
    for at in s.atoms:
        k = frames(at.b - at.a)
        if reste >= k:
            a.append(at)
        elif reste <= 0:
            b.append(at)
        else:
            x, y = copy(at), copy(at)
            x.b = y.a = at.a + reste / FPS
            y.xin, y.xfrom = 0.0, None
            a.append(x)
            b.append(y)
        reste -= k
    p, q = copy(s), copy(s)
    p.atoms, q.atoms = a, b
    p.n, q.n = n0, s.n - n0
    q.out0 = s.out0 + n0 / FPS
    return p, q


def suite_possible(fin: float, bornes: list, duree: float) -> float:
    """Secondes de vidéo disponibles après un extrait, sans jamais entrer dans un extrait qui joue ailleurs (jamais montré deux fois)."""
    lim = min([b for b in bornes if b > fin + 0.05] + [duree + 2.0])
    return max(0.0, min(SUITE, lim - 2.1 - fin))


def animer(segs: list, x: dict, orient: str, work: Path, bornes: list) -> tuple:
    """Entre les passages : la vidéo continue sous ta voix juste après l'extrait ; juste avant le suivant, l'image de la personne qui
    va parler. Le reste (cartes, photos, toi seul) n'est pas touché. Rend (plans, {"suite": n, "avant": n, "secondes": s})."""
    from .config import FPS
    from .render import _dims
    st = {"suite": 0, "avant": 0, "secondes": 0.0}
    com = [s for s in segs if s.kind == "insert" and s.insert.get("commentaire")]
    if not com:
        return segs, st
    path = x["path"]
    bande = bande_titres(path, [(s.insert["asset"]["clip"][0] + s.insert["asset"]["clip"][1]) / 2 for s in com[:5]])
    out, n = [], 0

    def plan(s, spec, wh, av):
        nonlocal n
        try:
            if spec["type"] == "suite":      # l'image existe-t-elle vraiment jusque-là ? (bande-son plus longue que l'image)
                _image(path, spec["t"] + SUITE_MIN)
            a = panneau(path, spec, orient, work, n, wh)
        except Exception as e:  # noqa: BLE001 - ce plan reste « toi seul », les autres continuent
            log.warning("Commentaire : %s à %.1f s impossible (%s) → toi seul à cet endroit", spec["type"], spec["t"], str(e)[:80])
            return s
        n += 1
        st[spec["type"]] += 1
        if spec["type"] == "suite":
            st["secondes"] += s.n / FPS
        s.kind, s.side = "split", "left"
        s.panel = {"v": {"asset": a, "kind": "commentaire", "label": a["label"], "type": spec["type"]}, "side": "left", "persistent": True,
                   "after_insert": av == "apres", "before_insert": av == "avant", "cont_in": False, "cont_out": False}
        return s
    for k, s in enumerate(segs):
        if s.kind != "full":
            out.append(s)
            continue
        prec = segs[k - 1] if k else None
        suiv = segs[k + 1] if k + 1 < len(segs) else None
        fin_s = None
        # juste avant un passage : son image (seulement si on y voit quelqu'un : jamais un article ou un graphique hors contexte)
        if suiv is not None and suiv.kind == "insert" and suiv.insert.get("commentaire"):
            a_ = suiv.insert["asset"]
            t = visage_dans(path, *a_["clip"])
            nb = min(int(AVANT * FPS), s.n)
            if s.n - nb < int(1.5 * FPS):
                nb = s.n if not (prec is not None and prec.kind == "insert" and prec.insert.get("commentaire")) else 0
            if t is not None and nb >= int(AVANT_MIN * FPS):
                p_ = suiv.insert.get("passage") or {}
                spec = {"type": "avant", "t": t, "qui": p_.get("qui") or "", "titre": p_.get("titre") or "", "bande": bande}
                if nb < s.n:
                    s, fin_s = couper(s, s.n - nb)
                    fin_s = plan(fin_s, spec, _dims(a_), "avant")
                else:
                    s = plan(s, spec, _dims(a_), "avant")
        # juste après un passage : la vidéo continue, sans son
        if s.kind == "full" and prec is not None and prec.kind == "insert" and prec.insert.get("commentaire"):
            a_ = prec.insert["asset"]
            nb = int(suite_possible(a_["clip"][1], bornes, float(x.get("duration") or 0)) * FPS)
            if s.n - nb < int(1.5 * FPS) and nb >= int(s.n * 0.6):
                nb = s.n                                   # pas de miette de plan derrière
            nb = min(nb, s.n)
            # (31/12) jamais un article ou un graphique qui défile sous ta voix : la suite seulement si on y voit quelqu'un
            if nb >= int(SUITE_MIN * FPS) and visage_dans(path, a_["clip"][1], a_["clip"][1] + nb / FPS) is not None:
                p_ = prec.insert.get("passage") or {}
                spec = {"type": "suite", "t": a_["clip"][1], "bande": bande,      # « Vidéo : Alex Jones » : de qui elle vient, pas qui on y voit
                        "qui": f"{p_.get('_video') or 'Vidéo'} : {p_['qui']}" if p_.get("qui") else ""}
                reste = None
                if nb < s.n:
                    s, reste = couper(s, nb)
                out.append(plan(s, spec, _dims(a_), "apres"))
                s = reste
        if s is not None:
            out.append(s)
        if fin_s is not None:
            out.append(fin_s)
    return out, st


def vers_vertical(segs: list, x_c: dict, work: Path):
    """Version VERTICALE d'un montage commentaire horizontal : la vidéo commentée à côté de toi (cadres précalculés à la taille de la
    mise en page horizontale) est refaite à la taille de la zone verticale, au même endroit du montage.
    Renvoie une fonction qui remet les cadres horizontaux (le montage horizontal reste exactement le même)."""
    from . import config as C
    from .util import probe
    geom0 = {k: dict(v) for k, v in C.GEOM["v"].items()}
    CADRE_V.clear()
    try:
        from . import cadrage
        from .short_com import deja_sous_titree
        i_ = probe(x_c["path"])
        C.GEOM["v"].update({k: dict(v) for k, v in GEOM_V.items()})
        if i_["w"] and i_["h"] and not deja_sous_titree(x_c["path"]):      # sous-titres incrustés par le prompteur : rien de coupé
            vis = cadrage.visages(x_c["path"], n=24)
            if vis or i_["w"] > i_["h"] * 1.15:                              # vidéo verticale sans visage : entière, comme avant
                CADRE_V.update(cadrage.fenetre(i_["w"], i_["h"], *GEOM_V["left"]["panel"][2:], vis, 800), r=i_["w"] / i_["h"])
                # aucun vide : la hauteur que la vidéo ne prend pas te revient
                h_ = CADRE_V["vh"]
                for k in ("left", "right"):
                    C.GEOM["v"][k] = {"card": (12, 12, 1056, 1884 - h_), "panel": (12, 1908 - h_, 1056, h_)}
    except Exception as e:  # noqa: BLE001 - jamais bloquant : ancienne mise en page
        log.warning("cadrage vertical : ancienne mise en page (%s)", str(e)[:120])
        CADRE_V.clear()
    wv = work / "vertical_commentaire"
    remis = []

    def restore():
        C.GEOM["v"].update(geom0)
        CADRE_V.clear()
        for s, o_ in remis:
            s.panel["v"]["asset"] = o_
    try:
        for s in segs:
            if s.kind == "split" and s.panel and s.panel.get("persistent"):
                o_ = s.panel["v"]["asset"]
                spec, n, wh = o_["_spec"]
                nv = panneau(x_c["path"], spec, "v", wv, n, wh)
                remis.append((s, o_))
                s.panel["v"]["asset"] = nv
    except Exception:
        restore()
        raise
    log.info("Commentaire : %d cadre(s) de la vidéo commentée refait(s) pour la version verticale", len(remis))
    return restore


# ── garde-fou (02/01/2027) : la liste des extraits est-elle bien celle de CETTE vidéo ? ──
SEUIL_SUJET = 0.10      # mesuré sur 20 vrais scripts : autre sujet ≤ 0,08 (0,15 même sujet réécrit) ; lu à 40 % seulement : 0,37


def part_lue(script: str, words: list) -> float:
    """Part des suites de 3 mots du script retrouvées dans ta voix (0 = rien à voir, 0,7 = script suivi)."""
    from .document import norm_tokens
    tri = lambda t: {tuple(t[i:i + 3]) for i in range(len(t) - 2)}   # noqa: E731
    s = tri(lire_script(script)[0])
    v = tri([t for w in words for t in norm_tokens(w.get("w", ""))])
    return len(s & v) / len(s) if s else 0.0


def verifier_sujet(data: dict, words: list, pieces: list, lister=None) -> tuple:
    """(liste à utiliser, message, arrêt). Liste d'un AUTRE sujet (restée dans Drive) → la bonne est cherchée parmi les derniers
    scripts du prompteur ; introuvable → arrêt avant toute dépense, rien n'est publié. Aucun avis possible (pas de script,
    voix trop courte, dépôt injoignable) → on continue comme avant."""
    if not data or len(words) < 120:
        return data, "", False
    script = script_du_commentaire(data)
    if len(lire_script(script)[0]) < 60:
        return data, "", False
    p = part_lue(script, words)
    if p >= SEUIL_SUJET:
        return data, f"liste des extraits conforme à ta voix ({p:.0%} du script reconnu)", False
    noms = {_norm(re.sub(r"^\d+_", "", Path(str(n)).stem)) for n in pieces}
    for d in (lister or derniers_commentaires)():
        if part_lue(str(d.get("script") or ""), words) >= 0.25 and _norm(Path(str(d.get("video") or "")).stem) in noms:
            return d, f"la liste des extraits était celle d'une autre vidéo (« {data.get('video')} ») : remplacée par la bonne (« {d.get('video')} »)", False
    return data, (f"La liste des extraits est celle d'une AUTRE vidéo : « {data.get('video')} » ({p:.0%} de son script reconnu dans ta "
                  "voix). Arrêt AVANT toute dépense Gemini, rien n'est publié. Relance le prompteur (OSINT, commentaire d'une vidéo) "
                  "pour ce sujet, ou relance le Montage en mode « normal » (sans extraits)."), True


def derniers_commentaires(n: int = 8) -> list:
    """Les derniers commentaires écrits par le prompteur (passages + script). Jamais bloquant : [] si injoignable."""
    import os
    import urllib.parse
    import urllib.request
    api = "https://api.github.com/repos/" + os.environ.get("DEPOT_PROMPTEUR", "MaxMcNeil/OSINT-teleprompter-")

    def lire(chemin: str, brut: bool):
        for jeton in (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"), None):
            h = {"User-Agent": "montage", "Accept": "application/vnd.github.raw" if brut else "application/vnd.github+json"}
            if jeton:
                h["Authorization"] = f"Bearer {jeton}"
            try:
                with urllib.request.urlopen(urllib.request.Request(api + chemin, headers=h), timeout=25) as r:
                    return r.read().decode("utf-8")
            except Exception:  # noqa: BLE001
                continue
        return ""
    out = []
    try:
        arbre = json.loads(lire("/git/trees/main:prompter", False) or "{}").get("tree") or []
        for d in sorted((x["path"] for x in arbre if x.get("type") == "tree" and "_commentaire" in x["path"]), reverse=True)[:n]:
            q = "/contents/prompter/" + urllib.parse.quote(d)
            try:
                j = json.loads(lire(q + "/passages.json", True) or "{}")
            except ValueError:
                continue
            if j.get("passages"):
                j["script"] = j.get("script") or lire(q + "/script_teleprompter.txt", True)
                out.append(j)
    except Exception:  # noqa: BLE001
        pass
    return out
