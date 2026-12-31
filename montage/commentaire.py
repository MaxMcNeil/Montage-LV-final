"""MODE « COMMENTAIRE D'UNE VIDÉO » : tu commentes une vidéo (déposée dans Drive montage-joints) ; le prompteur
(OSINT-teleprompter, même mode) a choisi l'ouverture choc et les passages, et a écrit ton script avec un
« 🎬 ÉCOUTEZ ÇA » par passage. Sa liste exacte arrive ici : input/commentaire-passages.json.

Montage :
  1. OUVERTURE CHOC : le passage le plus fort de la vidéo commentée, avant que tu apparaisses ;
  2. la vidéo commentée reste À L'ÉCRAN EN PERMANENCE (la moitié de l'écran) : en PAUSE sur l'image du passage qui va
     suivre, avec ⏸ et le titre de ce passage (lent zoom : jamais figée) ;
  3. à chaque « écoutez ça » que tu dis, le passage repart (ta vidéo attend, toi qui écoutes à côté), puis se remet en
     pause sur le passage suivant ;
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

    def clip(a, b, nom, src_txt, source=None):
        a, b = max(0.0, float(a)), min(float(x.get("duration") or b), float(b))
        a, b = bornes_parole(Path(x["path"]), a, b)
        asset = prepare_insert(Path(x["path"]), a, b, fmt, work, nom, lang, ai, x.get("sentences") or None,
                               x.get("lang"))
        if asset:
            asset["credit"] = {"label": source or label}      # deux vidéos croisées : chaque extrait porte SA source
            asset["source"] = f"{src_txt} — « {x['name']} » ({tc(a)} → {tc(b)})"
            asset["attachment"], asset["clip"] = x["id"], (a, b)
            asset["_com"] = True
        return asset
    info["plages"] = [(float(p["start"]), float(p["end"])) for p in list(data.get("ouvertures") or []) + list(data["passages"])
                      if p.get("start") is not None and p.get("end") is not None]      # miniature : la personne qui parle
    # 1 à 3 ouvertures choc (du plus fort au moins fort, choisies par le prompteur selon le contenu), enchaînées au
    # tout début, dans cet ordre ; ancienne liste (une seule « ouverture ») acceptée
    ouvs = ouvertures_sans_doublon(ai, data)
    parts = [c for c in (clip(o["start"], o["end"], f"insert_opener{k}", f"OUVERTURE CHOC {k + 1} (commentaire)", o.get("source"))
                         for k, o in enumerate(ouvs)) if c]
    opener = enchainer(parts, work) if len(parts) > 1 else (parts[0] if parts else None)
    if opener:
        info["ouvertures"] = len(parts)
    # « écoutez ça » : toutes les occurrences, y compris sans vrai silence (le script te fait marquer une pause)
    occ = find_occurrences(words)
    sil = merge(tr.get("silences") or [], quiet)
    occ = vraies_annonces(occ, words, sil, len(data["passages"]))
    inserts = []
    for o, p, why in attribuer(occ, words, data["passages"]):
        item = {"phrase": o["phrase"], "t0": o["t0"], "why": why, "inserted": False}
        info["items"].append(item)
        if p is None:
            continue
        a = clip(p["start"], p["end"], f"insert_com{len(inserts)}", f"ÉCOUTEZ ÇA n°{p.get('n', '?')}", p.get("source"))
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


def panneau_pause(x_path: str, passage: dict, video_label: str, orient: str, work: Path, n: int,
                  clip_wh: tuple = (16, 9), titre: str | None = None) -> dict:
    """Vidéo commentée EN PAUSE, exactement à la place (et à la taille) où le passage va jouer : l'image du passage qui
    suit (lent zoom, jamais figée), assombrie, et en bas un bandeau « EN PAUSE · À SUIVRE » + titre.
    Même format que les cartes (render_panel) : {"frame", "photo", "hole", "size"}."""
    import subprocess
    from PIL import Image, ImageDraw, ImageEnhance
    from . import config as C
    from .panels import _font, fit, draw_lines, shadow
    d = work / "commentaire"
    d.mkdir(parents=True, exist_ok=True)
    P = C.SHADOW_PAD
    pw, ph = C.GEOM[orient]["left"]["panel"][2:]
    hx, hy, vw, vh = zone_video(orient, clip_wh)
    # image du passage (0,6 s après son début : jamais un fondu au noir ni une image de transition)
    img_p = d / f"pause_src_{n}.jpg"
    t = float(passage.get("start") or 0) + 0.6
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", x_path, "-frames:v", "1", str(img_p)],
                   check=True, timeout=120)
    from .panels import _cover
    if orient == "v" and CADRE_V:
        c = CADRE_V
        ph_img = Image.open(img_p).convert("RGB").resize((c["nw"], c["nh"]), Image.LANCZOS).crop((c["x"], c["y"], c["x"] + vw, c["y"] + vh))
    else:
        ph_img = _cover(Image.open(img_p), vw, vh, 0.5)
    ph_img = ImageEnhance.Brightness(ph_img).enhance(0.78)
    photo = d / f"pause_photo_{n}.png"
    ph_img.save(photo)
    # cadre : ombre + filet crème autour de la vidéo, fenêtre transparente, ⏸ et bandeau du titre par-dessus
    fr = Image.new("RGBA", (pw + 2 * P, ph + 2 * P), (0, 0, 0, 0))
    fr.alpha_composite(shadow(vw, vh, C.CARD_RADIUS, strength=170), (hx, hy))
    a = fr.getchannel("A")
    ImageDraw.Draw(a).rounded_rectangle((P + hx, P + hy, P + hx + vw - 1, P + hy + vh - 1), C.CARD_RADIUS, fill=0)
    fr.putalpha(a)
    ov = Image.new("RGBA", (vw, vh), (0, 0, 0, 0))
    dr = ImageDraw.Draw(ov)
    # bandeau du bas (dégradé bleu nuit) : « EN PAUSE · À SUIVRE » + titre du passage
    band = int(vh * 0.30)
    for k in range(band):
        al = int(235 * min(1.0, (k / band) * 1.6))
        dr.line((0, vh - band + k, vw, vh - band + k), fill=C.NAVY_DEEP + (al,))
    tit = (titre if titre is not None else str(passage.get("titre") or "")).strip()
    m = int(vw * 0.05)
    fk = _font("sans", max(18, int(vh * 0.045)), True)
    ky = vh - band + int(band * 0.22)
    # ⏸ en petit devant le mot (dessiné : aucune police n'a besoin d'avoir le symbole)
    bh_k = int(fk.size * 0.8)
    for dx in (0, int(bh_k * 0.55)):
        dr.rectangle((m + dx, ky + 3, m + dx + max(3, bh_k // 4), ky + 3 + bh_k), fill=C.GOLD_HI + (255,))
    kick = "EN PAUSE · À SUIVRE" if tit else "EN PAUSE"
    dr.text((m + int(bh_k * 1.35), ky), kick, font=fk, fill=C.GOLD_HI + (255,))
    if tit:
        f, lines, size = fit(dr, tit, "serif", vw - 2 * m, int(band * 0.50), int(vh * 0.085), int(vh * 0.05), 2, 1.08)
        draw_lines(dr, lines, f, size, (m, ky + int(fk.size * 1.45), vw - 2 * m, int(band * 0.52)), C.CREAM,
                   spacing=1.08)
    # (pas de grand ⏸ au centre : il cacherait le visage de la personne à l'écran)
    mk = Image.new("L", (vw, vh), 0)
    ImageDraw.Draw(mk).rounded_rectangle((0, 0, vw - 1, vh - 1), C.CARD_RADIUS, fill=255)
    ov.putalpha(Image.composite(ov.getchannel("A"), Image.new("L", (vw, vh), 0), mk))
    ImageDraw.Draw(ov).rounded_rectangle((1, 1, vw - 2, vh - 2), C.CARD_RADIUS, outline=C.CREAM + (235,), width=4)
    fr.alpha_composite(ov, (P + hx, P + hy))
    frame = d / f"pause_frame_{n}.png"
    fr.save(frame)
    return {"frame": str(frame), "photo": str(photo), "hole": (P + hx, P + hy, vw, vh), "size": fr.size,
            "label": tit}


def permanent(segs: list, panels: list) -> int:
    """Chaque plan où tu parles seul devient « toi + la vidéo commentée en pause » (le passage qui va suivre).
    panels : [(instant de sortie de l'extrait, carte)] dans l'ordre. Renvoie le nombre de plans convertis."""
    if not panels:
        return 0
    n = 0
    for k, s in enumerate(segs):
        if s.kind != "full":
            continue
        nxt = next((x for x in segs[k + 1:] if x.kind == "insert" and x.insert.get("commentaire")), None)
        asset = (nxt.insert["asset"].get("_pause_panel") if nxt else None) or panels[-1]
        s.kind, s.side = "split", "left"
        tit = (nxt.insert["asset"].get("pause_titre") if nxt else "") or ""
        s.panel = {"v": {"asset": asset, "kind": "commentaire", "label": tit}, "side": "left", "persistent": True}
        n += 1
    # continuité : entre deux plans « en pause » qui se suivent, ni glissement de la carte ni fondu de ton cadre
    for k, s in enumerate(segs):
        if s.kind == "split" and s.panel and s.panel.get("persistent"):
            p = segs[k - 1] if k else None
            q = segs[k + 1] if k + 1 < len(segs) else None
            s.panel["cont_in"] = bool(p and p.kind == "split" and p.panel and p.panel.get("persistent")
                                      and p.panel["v"]["asset"] is s.panel["v"]["asset"])
            s.panel["cont_out"] = bool(q and q.kind == "split" and q.panel and q.panel.get("persistent")
                                       and q.panel["v"]["asset"] is s.panel["v"]["asset"])
            s.panel["after_insert"] = bool(p and p.kind == "insert")
            s.panel["before_insert"] = bool(q and q.kind == "insert")
    return n


def vers_vertical(segs: list, x_c: dict, work: Path):
    """Version VERTICALE d'un montage commentaire horizontal : la vidéo commentée en pause (cadres précalculés à la
    taille de la mise en page horizontale) est refaite à la taille de la zone verticale, au même endroit du montage.
    Renvoie une fonction qui remet les cadres horizontaux (le montage horizontal reste exactement le même)."""
    from . import config as C
    from .render import _dims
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
    vl = x_c.get("label") or Path(str(x_c.get("name") or "")).stem.replace("_", " ")
    wv = work / "vertical_commentaire"
    com = [s for s in segs if s.kind == "insert" and s.insert.get("commentaire")]
    nouveau, avant = {}, []
    for k, s in enumerate(com):
        a = s.insert["asset"]
        old = a.get("_pause_panel")
        new = panneau_pause(x_c["path"], s.insert["passage"], vl, "v", wv, k, _dims(a))
        if old is not None:
            nouveau[id(old)] = new
        avant.append((a, old))
        a["_pause_panel"] = new
    # cadre « après le dernier passage » (dernière image, sans « à suivre ») : celui des plans en pause sans passage après
    fin = {id(s.panel["v"]["asset"]): s.panel["v"]["asset"] for s in segs
           if s.kind == "split" and s.panel and s.panel.get("persistent") and id(s.panel["v"]["asset"]) not in nouveau}
    if com and fin:
        p_ = dict(com[-1].insert["passage"])
        p_["start"] = max(float(p_["start"]), float(p_["end"]) - 1.2)
        last = panneau_pause(x_c["path"], p_, vl, "v", wv, len(com), _dims(com[-1].insert["asset"]), titre="")
        for i_ in fin:
            nouveau[i_] = last
    remis = []
    for s in segs:
        if s.kind == "split" and s.panel and s.panel.get("persistent"):
            o_ = s.panel["v"]["asset"]
            if id(o_) in nouveau:
                remis.append((s, o_))
                s.panel["v"]["asset"] = nouveau[id(o_)]

    def restore():
        C.GEOM["v"].update(geom0)
        CADRE_V.clear()
        for a, old in avant:
            a["_pause_panel"] = old
        for s, o_ in remis:
            s.panel["v"]["asset"] = o_
    log.info("Commentaire : %d cadre(s) de la vidéo en pause refait(s) pour la version verticale", len(set(map(id, nouveau.values()))))
    return restore
