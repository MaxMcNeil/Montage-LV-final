"""Montage LV final — chaîne complète.

    python -m montage --video input/video.mp4 --attachments input/attachments --notes input/notes.txt --out output

Étapes : transcription → lecture des pièces jointes → plan éditorial (IA) → médias (photos libres, presse, extraits)
→ ligne de temps → textes à l'écran → rendu → PLAN.md (quoi / où / quand)."""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path

from . import config as C
from .ai import AI
from .ass import ASS
from .assets import (choose_bounds, clip_insert, is_youtube, quote_card_insert, describe_attachments, list_attachments, og_image, prepare_insert,
                     press_clip, press_search, thumbnail, wiki_image)
from .finder import load_lot, social_clips
from .finder import match as finder_match
from .media import face_center
from .panels import open_image, render_panel
from .plan import ask, video_lines
from .render import Ctx, build_audio, extract_main_audio, mux, render_video
from .timeline import CUT, keep_ranges, out_time, schedule
from .transcribe import sentences, transcribe
from .util import norm, probe, save_json, tc

log = logging.getLogger("montage")


def options(path: str | None) -> dict:
    o = dict(C.DEFAULTS)
    if path and Path(path).exists():
        try:
            o.update({k: str(v).strip().lower() for k, v in json.loads(Path(path).read_text(encoding="utf-8")).items()
                      if str(v).strip() and k in C.DEFAULTS})
        except ValueError:
            pass
    for k in C.DEFAULTS:  # variables d'environnement MONTAGE_<REGLAGE> (formulaire du workflow)
        v = os.environ.get(f"MONTAGE_{k.upper()}", "").strip().lower()
        if v and v not in ("défaut", "defaut", "default"):
            o[k] = v
    # valeurs écrites librement dans la description de la release
    yes = {"oui", "yes", "si", "sì", "true", "1", "on", "نعم"}
    no = {"non", "no", "false", "0", "off", "لا", "aucun", "aucuns", "sans", "désactivé", "desactive", "désactivés", "nessuno"}
    for k in ("sous_titres", "recherche_presse", "images_web", "effets_sonores", "fin", "ouverture_choc", "silences_longs",
              "mots_cles", "rythme", "logo", "mise_en_scene", "voix_studio", "habillage", "decor"):
        o[k] = "non" if o[k] in no else ("oui" if o[k] in yes else C.DEFAULTS[k])
    f = (o.get("finder") or "dernier").strip()
    o["finder"] = "non" if f.lower() in no else ("dernier" if f.lower() in yes | {"dernier", "last", "auto"} else f)
    if o["couper_silences"] not in ("doux", "dynamique", "non"):
        o["couper_silences"] = "non" if o["couper_silences"] in no else C.DEFAULTS["couper_silences"]
    m = re.search(r"\d+", o.get("affirmations") or "")
    o["affirmations"] = "0" if (o.get("affirmations") or "") in no else str(min(30, int(m.group(0)))) if m else "auto"
    o["chaine"] = (o.get("chaine") or "auto").strip() or "auto"
    fm = (o.get("format") or "auto").strip().lower()
    # « les deux » : la vidéo montée en HORIZONTAL (format forcé si tu t'es filmé en vertical) + la même en VERTICAL,
    # toutes deux à publier (mode normal ET mode commentaire, toutes langues)
    o["deux_formats"] = "oui" if re.sub(r"[^a-z0-9+]", "", fm) in ("lesdeux", "deux", "both", "hv", "h+v", "2", "lesdeuxformats",
                                                                     "entrambi", "tuttiedue") or "deux" in fm else "non"
    if o["deux_formats"] == "oui":
        fm = "horizontal"
    o["format"] = ("h" if fm in ("h", "horizontal", "horizontale", "paysage", "16:9", "16/9", "orizzontale", "landscape", "أفقي")
                   else "v" if fm in ("v", "vertical", "verticale", "portrait", "9:16", "9/16", "short", "shorts", "عمودي")
                   else "auto")
    m = re.search(r"\d+", o.get("max_inserts") or "")
    o["max_inserts"] = m.group(0) if m else "auto"          # auto = dimensionné selon la durée de ta vidéo
    for k in ("duree_max_insert",):
        m = re.search(r"\d+", o[k] or "")
        o[k] = m.group(0) if m else C.DEFAULTS[k]
    o["duree_max_insert"] = str(min(90, max(6, int(o["duree_max_insert"]))))
    names = {"français": "fr", "francais": "fr", "french": "fr", "arabe": "ar", "arabic": "ar", "عربي": "ar",
             "العربية": "ar", "italien": "it", "italiano": "it", "italian": "it", "anglais": "en", "english": "en",
             "espagnol": "es", "español": "es", "allemand": "de", "deutsch": "de"}
    lg = o["langue"]
    o["langue"] = names.get(lg, lg[:2] if re.fullmatch(r"[a-z]{2}(-[a-z]+)?", lg or "") else "auto")
    # 🔒 VERROU : en chaîne (depuis le fond vert, ou Montage lancé à la main avec « chaine_shorts = oui »), la vidéo
    # montée n'a JAMAIS de sous-titres, quel que soit le réglage reçu (les Shorts ont leur propre choix)
    if (os.environ.get("CHAINE_ID") or "").strip() or (os.environ.get("MONTAGE_CHAINE_SHORTS") or "").strip().lower() == "oui":
        if o.get("sous_titres") != "non":
            log.info("Chaîne : sous-titres de la vidéo montée forcés à « non » (verrou)")
        o["sous_titres"] = "non"
    # MODE COMMENTAIRE D'UNE VIDÉO : la vidéo commentée est le seul extrait (ouverture + « écoutez ça » du script) ;
    # pas de recherche, pas de cartes d'habillage ni de remplissage : elle reste en pause à côté de toi
    o["mode"] = "commentaire" if str(o.get("mode") or "").startswith("comment") else "normal"
    if o["mode"] == "commentaire":
        o.update(ouverture_choc="non", mots_cles="non", habillage="non", rythme="non", recherche_presse="non",
                 finder="non")
        # 📻 VOIX RADIO toujours dans les commentaires (toutes langues) : chaîne « studio chaude » (coupe-bas, corps, clarté,
        # dé-esseur, double compression, -16 LUFS) ; résultat contrôlé, au moindre doute ta voix normale (PLAN.md le dit)
        o["voix_studio"] = "oui"
    # 🔒 RECHERCHE LÉGÈRE (une seule clé Gemini) : presse / vidéos / Telegram / Reddit oui, mais économe — au plus
    # 4 affirmations, aucune vidéo regardée ni article lu par Gemini, plafond de demandes à l'IA par recherche.
    # Le lot Finder n'est plus repris. Recherche complète (ancienne) : variable de dépôt MONTAGE_RECHERCHE_AUTORISEE = oui.
    # Clé Gemini PAYANTE active → recherche COMPLÈTE automatiquement (plus de sujets, vidéos regardées et articles lus).
    # Forcer : variable de dépôt MONTAGE_RECHERCHE_AUTORISEE = oui (complète) ou non (légère, même avec la clé payante).
    from .ai import mode_payant
    autorise = (os.environ.get("MONTAGE_RECHERCHE_AUTORISEE") or "").strip().lower()
    complete = autorise == "oui" or (autorise != "non" and mode_payant())
    if complete and autorise != "oui" and o.get("finder") in ("dernier", "", None):
        # jamais le dernier lot Finder d'une AUTRE vidéo : seulement un lot sur LE MÊME SUJET (choisi par ce que tu dis)
        o["finder"] = "auto"
    if complete and o.get("recherche_presse") == "non":
        o["_sans_recherche"] = True
    if complete and o.get("recherche_presse") != "non":
        o["_recherche_complete"] = True
        log.info("Recherche COMPLÈTE%s : toutes les affirmations, vidéos regardées et articles lus par Gemini",
                 " (clé Gemini payante)" if autorise != "oui" else "")
    if not complete:
        o["finder"] = "non"
        if o.get("recherche_presse") != "non":
            o["_recherche_legere"] = True
            log.info("Recherche légère : au plus %d affirmations, %d demandes IA max chacune", C.LIGHT_CLAIMS, C.LIGHT_BUDGET)
        else:
            o["_sans_recherche"] = True
    return o


def _podcast(plan: dict, sents: list) -> None:
    """🎙️ Podcast (Push-overlay) : titre, description, mots-clés écrits avec l'épisode, et chapitres CALÉS SUR SA VOIX
    (temps de la vidéo reçue) → rattachés à la phrase qui commence là ; le montage les replace sur la vidéo finale
    (inserts, animations compris), en bandeaux et dans la description. Fiche absente ou illisible : rien ne change."""
    url = (os.environ.get("MONTAGE_PODCAST") or "").strip()
    if not url or not sents:
        return
    try:
        import urllib.request
        with urllib.request.urlopen(url, timeout=60) as r:
            f = json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        log.warning("fiche du podcast illisible (%s) : titre et chapitres du montage gardés", e)
        return
    from . import plan as plan_mod
    if f.get("titre"):
        plan["title"] = str(f["titre"])[:100]
    if f.get("description"):
        plan["description"] = str(f["description"])[:4500]
    if f.get("tags"):
        plan["tags"] = plan_mod._tags(f["tags"])
    if f.get("hashtags"):
        plan["hashtags"] = plan_mod._hashtags(f["hashtags"])
    ch = []
    for c in f.get("chapitres") or []:
        try:
            t = float(c["t"])
        except (KeyError, TypeError, ValueError):
            continue
        k = next((n for n, x in enumerate(sents) if x["t0"] >= t - 1.5), None)
        if k is not None and str(c.get("titre") or "").strip() and (not ch or k > ch[-1]["s"]):
            ch.append({"s": 0 if not ch else k, "title": str(c["titre"]).strip()[:48]})
    if len(ch) >= 3:
        plan["chapters"] = ch
    plan["_podcast"] = True      # → PLAN.md « **Podcast** : oui » → publication FR dans la playlist podcast (liveYOUTUBE-AUTO)
    log.info("🎙️ Podcast : titre « %s », %d chapitres repris de l'épisode", plan.get("title", "")[:60], len(ch))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="montage")
    ap.add_argument("--video", required=True)
    ap.add_argument("--attachments", default="input/attachments")
    ap.add_argument("--notes", default="input/notes.txt")
    ap.add_argument("--options", default="input/options.json")
    ap.add_argument("--cuts", default="input/cuts.json")
    ap.add_argument("--out", default="output")
    ap.add_argument("--work", default="work")
    ap.add_argument("--fonts", default="fonts")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    T0 = time.time()
    src, work, outd = Path(a.video), Path(a.work), Path(a.out)
    work.mkdir(parents=True, exist_ok=True)
    outd.mkdir(parents=True, exist_ok=True)
    opts = options(a.options)
    notes = Path(a.notes).read_text(encoding="utf-8").strip() if Path(a.notes).exists() else ""
    info = probe(src)
    if not info["video"] or info["duration"] < 1:
        raise SystemExit("La vidéo déposée est illisible.")
    orient_in = "v" if info["h"] > info["w"] * 1.05 else "h"
    # format de sortie : auto = identique à ta vidéo ; horizontal / vertical = forcé (cartes, animations, inserts : les
    # mêmes, simplement dans le format choisi). Vertical → horizontal : toi au centre, sur ton fond flouté sobre.
    orient = opts["format"] if opts.get("format") in ("h", "v") else orient_in
    info["out_orient"] = orient          # pour le rapport (PLAN.md) : format de la vidéo MONTÉE
    log.info("Vidéo : %dx%d, %.0f s, %s → montage %s%s", info["w"], info["h"], info["duration"],
             "verticale" if orient_in == "v" else "horizontale", "vertical" if orient == "v" else "horizontal",
             " (format forcé)" if orient != orient_in else "")
    # vidéo 4K / 60 i/s / HDR : copie de travail légère pour l'image (le son vient toujours de l'original)
    from .media import make_proxy
    vsrc, vinfo = make_proxy(src, info, work)

    # 1) transcription
    want_lang = opts["langue"] if opts["langue"] not in ("", "auto") else None
    tr = transcribe(src, work, want_lang, tag="main") if info["audio"] else {"lang": want_lang or "fr", "words": [],
                                                                               "silences": []}
    lang = (want_lang or tr.get("lang") or "fr")[:2]
    words = tr["words"]
    # silences : détection adaptative (bruit de fond réel de ta pièce) + réparation des mots « étirés »
    quiet = []
    if info["audio"] and words:
        from .pauses import drop_phantoms, quiet_intervals, repair_words
        quiet = quiet_intervals(src, work)
        drop_phantoms(words, quiet)       # mots inventés par la transcription pendant un silence
        nfix = repair_words(words, quiet)
        if nfix:
            log.info("Silences : %d mot(s) à l'horodatage étiré corrigé(s)", nfix)
    sents = sentences(words)
    log.info("Transcription : %d mots, %d phrases, langue %s", len(words), len(sents), lang)

    # 🛑 la liste des extraits (Drive) est-elle bien celle de CETTE vidéo ? Sinon la bonne, sinon arrêt avant toute dépense
    pj = Path(os.environ.get("COMMENTAIRE_PASSAGES", "input/commentaire-passages.json"))
    if opts.get("mode") == "commentaire" and pj.exists() and not (Path(a.cuts).parent / "document" / "commentaire-document.json").exists():
        from . import commentaire as COM0
        stop = False
        try:
            avant_ = COM0.charger(pj)
            d_, msg_, stop = COM0.verifier_sujet(avant_, words, [f.name for f in Path(a.attachments).rglob("*") if f.is_file()])
            if msg_ and not stop:
                log.info("Commentaire : %s", msg_)
            if d_ is not avant_:
                pj.write_text(json.dumps(d_, ensure_ascii=False), encoding="utf-8")
        except Exception as e:  # noqa: BLE001 - jamais bloquant
            log.warning("Commentaire : contrôle du sujet impossible (%s)", str(e)[:120])
        if stop:
            print(f"::error title=Mauvaise liste d'extraits::{msg_}")
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f_:
                    f_.write(f"### 🛑 Mauvaise liste d'extraits\n\n{msg_}\n")
            return 3

    # ⚡ commentaire en SHORT (28/12/2026) : le prompteur l'a marqué dans sa liste → montage 9:16 dédié
    from . import short_com as SC
    doc_json = Path(a.cuts).parent / "document" / "commentaire-document.json"
    liste = ([doc_json] if doc_json.exists() else []) + ([Path(a.cuts).parent / "commentaire-passages.json"]
                                                          if opts.get("mode") == "commentaire" else [])
    court = SC.est_short(liste[:1]) if opts.get("mode") == "commentaire" else None
    if court:
        rc = SC.monter(court, src, info, words, sents, Path(a.attachments), lang, outd, work, doc_json.parent / "pages")
        yt_ = court.get("youtube") or {}
        _controle_final(outd, f"{yt_.get('titre') or ''} — " + " ".join(s_["text"] for s_ in sents)[:400], [], [], None)
        return rc

    # 1b) chaîne : logo, nom, couleurs de l'habillage (dossier chaines/) — jamais bloquant
    brand = {"notes": []}
    chaine_why = ""
    try:
        from . import chaine as K
        prof, chaine_why = K.choose(opts.get("chaine", "auto"), lang)
        brand = K.prepare(prof, orient, work / "chaine") if opts.get("logo") != "non" else {"notes": [], "nom": ""}
        brand["notes"] += K.apply_palette(prof, brand)
        brand["profil"] = prof
        log.info("Chaîne : %s%s", chaine_why, " · " + " ; ".join(brand["notes"]) if brand["notes"] else "")
    except Exception as e:  # noqa: BLE001
        brand = {"notes": [f"⚠ habillage de chaîne abandonné ({type(e).__name__}: {e}) : montage sans logo"]}
        log.warning("%s", brand["notes"][0])

    # 1c) HABILLAGE VERTICAL (vidéo montée en vertical seulement ; l'horizontal ne change jamais) : choisi maintenant,
    #     car tes cadres et ceux des médias prennent ses places avant que les cartes soient fabriquées
    import copy as _copy
    from . import habillage_v as HV
    geom_v0 = _copy.deepcopy(C.GEOM["v"])
    hv_theme, hv_info = None, ""
    if orient == "v" and opts.get("mode") != "commentaire":
        try:
            hv_theme = HV.choisir(opts.get("habillage_vertical", "au hasard"), Path("state/habillage_v.json"),
                                  f"{src.name}-{time.time()}")
            if hv_theme:
                HV.mise_en_page(hv_theme, opts.get("sous_titres") == "oui")
                hv_info = f"{HV.NOMS[hv_theme]}" + (" (au hasard)" if "hasard" in str(opts.get("habillage_vertical"))
                                                     else "")
                log.info("Habillage vertical : %s", hv_info)
        except Exception as e:  # noqa: BLE001 - jamais bloquant
            log.warning("habillage vertical : choix impossible (%s) → habillage actuel", e)
            hv_theme = None
            C.GEOM["v"].update(_copy.deepcopy(geom_v0))
    elif orient == "v":
        hv_info = "actuel (mode commentaire : la vidéo commentée garde sa mise en page)"

    # 2) pièces jointes + plan éditorial
    ai = AI()
    from .presse_carte import preparer
    preparer(ai, lang, " ".join(s_["text"] for s_ in sents))
    from . import photo_presse as _pp
    _pp.SUJET = " ".join(s_["text"] for s_ in sents)[:600]
    _pp.TEXTE = [s_["text"] for s_ in sents]      # pour savoir de QUI tu parles (homonymes)
    _pp.VERIF = ai          # l'IA regarde chaque photo de personne avant qu'elle entre au montage
    att = list_attachments(Path(a.attachments))
    cuts = {}
    try:  # passages imposés : « discours.mp4 = 1:20-1:45 » dans la description
        cuts = {k.lower(): v for k, v in json.loads(Path(a.cuts).read_text(encoding="utf-8")).items()}
    except (OSError, ValueError):
        pass
    for x in att:
        nm = re.sub(r"^\d{2}_", "", x["name"]).lower()
        c = cuts.get(nm) or next((v for k, v in cuts.items() if Path(k).stem == Path(nm).stem), None)
        if c and x["kind"] == "video":
            x["cut"] = c
    describe_attachments(att, ai, work, lang)
    log.info("Pièces jointes : %d image(s), %d vidéo(s)", sum(x["kind"] == "image" for x in att),
             sum(x["kind"] == "video" for x in att))
    forced = os.environ.get("MONTAGE_PLAN_FILE")  # plan fourni à la main (tests, ou plan retouché)
    if forced and Path(forced).exists() and sents:
        from .plan import clean
        plan = clean(json.loads(Path(forced).read_text(encoding="utf-8")), sents, att)
    else:
        # limites dimensionnées sur la durée (règle du rythme), jamais un chiffre fixe
        from .cadence import rule_count
        speech_s = (sents[-1]["t1"] - sents[0]["t0"]) if sents else info["duration"]
        n_rule = rule_count(speech_s)
        n_vids = max(1, sum(1 for x in att if x["kind"] == "video"))
        opts["_n_rule"] = n_rule
        opts["_per_video"] = max(3, -(-n_rule // n_vids) + 2)    # passages possibles par vidéo jointe
        log.info("Rythme : %d élément(s) attendus pour %s de parole → jusqu'à %d passage(s) par vidéo jointe",
                 n_rule, tc(speech_s), opts["_per_video"])
        plan = ask(ai, lang, sents, att, notes, opts) if sents else {"visuals": [], "inserts": [], "press": [], "chapters": [],
                                                                     "emphasis": {}, "hook": "", "outro": ""}
    _podcast(plan, sents)
    save_json(work / "plan_ia.json", plan)
    log.info("Plan : %d visuel(s), %d vidéo(s) jointe(s), %d recherche(s) presse, %d chapitre(s)", len(plan["visuals"]),
             len(plan["inserts"]), len(plan["press"]), len(plan["chapters"]))

    # 3) médias
    pw, ph = C.GEOM[orient]["left"]["panel"][2:]
    pdir = work / "panels"
    by_id = {x["id"]: x for x in att}
    # PERTINENCE : tes photos et vidéos vont là où tu parles VRAIMENT de leur sujet (noms, mots du passage)
    try:
        from .pertinence import fix_inserts, fix_visuals
        p_notes: list = []
        from .pertinence import link_photos_to_videos
        n_mv = fix_visuals(plan["visuals"], by_id, sents, p_notes) + fix_inserts(plan["inserts"], by_id, sents, p_notes)
        n_mv += link_photos_to_videos(plan["visuals"], plan["inserts"], by_id, sents, p_notes)
        if n_mv:
            log.info("Pertinence : %d pièce(s) jointe(s) replacée(s) là où tu en parles", n_mv)
            brand.setdefault("notes", []).extend("🎯 " + x for x in p_notes)
    except Exception as e:  # noqa: BLE001 - bonus : jamais bloquant
        log.warning("pertinence abandonnée : %s", e)
    # personnes connues du plan (l'arabe n'a pas de majuscules : sert à reconnaître un nom de personne plus loin)
    from .util import norm as _nrm
    for v in plan["visuals"]:
        if v.get("kind") == "person":
            _pp.PERSONNES.update(_nrm(x) for x in (v.get("query"), v.get("label")) if x)
    for c in plan.get("press") or []:
        if c.get("type") == "person" and c.get("target"):
            _pp.PERSONNES.add(_nrm(c["target"]))
    for n, v in enumerate(plan["visuals"]):
        data = {"label": v.get("label", ""), "sublabel": v.get("sublabel", ""), "text": v.get("text", "")}
        kind = v["kind"]
        if kind == "person" and not nom_dit(v, sents, ai, lang):
            continue
        try:
            if kind == "attachment":
                x = by_id[v["attachment"]]
                data["image"] = open_image(x["path"])
                data["label"] = (x["label"] if x.get("label_sure") else data["label"]) or x.get("label", "") \
                    or _pretty(x["name"])
                v["label"] = data["label"]
                data["contain"] = x.get("contain")
                data["zone"] = x.get("zone")
                v["source"] = f"pièce jointe « {x['name']} »"
            elif kind in ("person", "place", "thing", "event"):
                if opts["images_web"] == "non":
                    continue
                wl = [v.get("wiki_lang") or lang, lang]
                img = wiki_image(_pp.nom_seul(v["query"], v.get("label") or "") if kind == "person" else v["query"], wl, work / "web" / f"wiki_{n}",
                                 role=(v.get("sublabel") or "") if kind == "person" else "",
                                 personne=True if kind == "person" else None)
                if not img and kind != "person" and v.get("label") and _nrm(v["label"]) != _nrm(v["query"]):
                    img = wiki_image(v["label"], wl, work / "web" / f"wiki_{n}b")      # le nom de l'affaire seul : plus d'articles trouvés
                if not img and kind == "person":
                    # AUCUNE photo vérifiée de cette personne (inconnue du grand public, doute, IA indisponible) :
                    # une carte nom + fonction à la place — jamais le visage de quelqu'un d'autre
                    nom_ = v.get("label") or v["query"]
                    data = {"text": nom_, "label": v.get("sublabel", ""), "sublabel": ""}
                    v["kind"] = kind = "figure"
                    v["source"] = "carte nom (pas de photo vérifiée de cette personne)"
                    log.info("  « %s » : pas de photo vérifiée → carte nom + fonction", nom_)
                elif not img and opts.get("mode") == "commentaire" and (v.get("label") or v.get("text")):
                    # commentaire : tu parles de cette affaire → sa carte (titre + précision), plutôt que rien
                    data = {"text": v.get("label") or v.get("text"), "label": v.get("sublabel", ""), "sublabel": ""}
                    v["kind"] = kind = "figure"
                    v["source"] = "carte du sujet (pas de photo vérifiée)"
                    log.info("  « %s » : pas de photo vérifiée → carte du sujet", data["text"])
                elif not img:
                    log.info("  pas de photo de presse pour « %s »", v["query"])
                    continue
                else:
                    data["image"] = open_image(img["path"])
                    data["credit"] = f"{C.ui(lang, 'photo')} : {img['credit']}"
                    v["source"] = f"photo de presse — {img['title']} ({img['credit']}) {img.get('url', '')}"
            if kind not in ("figure", "quote") and data.get("image") is None:
                continue
            v["asset"] = render_panel(kind, pw, ph, data, pdir, f"v{n:02d}")
        except Exception as e:  # noqa: BLE001
            log.warning("visuel %d (%s) abandonné : %s", n, kind, e)

    # 4) extraits vidéo insérés pendant tes silences
    maxd = float(opts["duree_max_insert"] or 25)
    from .cadence import rule_count as _rc
    n_rule = opts.get("_n_rule") or _rc((sents[-1]["t1"] - sents[0]["t0"]) if sents else info["duration"])
    max_ins = int(opts["max_inserts"]) if str(opts["max_inserts"]).isdigit() else n_rule
    cap_att = n_rule + 4          # passages de TES vidéos jointes (en plus : « écoutez ça », rythme)
    inserts = []
    from .cadence import clashes, passage_label
    used: dict = {}   # passages déjà pris par vidéo jointe : {id: [(début, fin), …]} — jamais deux fois le même

    def label_for(x, a0_, b0_):
        return passage_label(ai, x, a0_, b0_, lang, work, x.get("label") or _pretty(x["name"]))

    # 4·C) MODE COMMENTAIRE : ouverture + un passage par « écoutez ça », d'après la liste du prompteur
    opener = None
    com_info = None
    if opts.get("mode") == "commentaire":
        from . import commentaire as COM
        COM.mise_en_page(orient)   # la vidéo commentée : plus de la moitié de l'écran, toujours au même endroit
        com_data = COM.charger(Path(os.environ.get("COMMENTAIRE_PASSAGES", "input/commentaire-passages.json")))
        if not com_data:
            com_info = {"erreur": "liste des passages du prompteur absente (commentaire-passages.json dans "
                                  "montage-joints) : montage fait comme d'habitude, sans « écoutez ça » automatiques"}
            log.warning("Commentaire : %s", com_info["erreur"])
        else:
            try:
                opener, com_ins, com_info = COM.preparer(ai, words, sents, att, tr, quiet, orient, work, lang, com_data,
                                                         label_for)
                x_c = next((x for x in att if x["name"] == com_info.get("video")), None)
                if x_c:   # la vidéo commentée ne sert QU'aux passages du script (aucun autre extrait tiré d'elle)
                    plan["inserts"] = [i for i in plan["inserts"] if i.get("attachment") != x_c["id"]]
                    used.setdefault(x_c["id"], []).extend(i["clip"] for i in com_ins)
                inserts.extend(com_ins)
            except Exception as e:  # noqa: BLE001 - jamais bloquant
                log.warning("Commentaire : préparation impossible (%s) — montage comme d'habitude", e)
                com_info = {"erreur": f"préparation impossible ({type(e).__name__}) : montage fait comme d'habitude"}
    # 4·0) ouverture choc : choisie en premier, son passage n'est plus réutilisé ensuite
    if opts.get("ouverture_choc") == "oui":
        opener = pick_opener(ai, att, lang, orient, work, plan.get("hook", ""), label_for)
        if opener is None:
            log.info("Ouverture choc : aucune vidéo jointe → une vidéo trouvée par la recherche sera essayée")
        else:
            used.setdefault(opener["attachment"], []).append(opener["clip"])
    for k, ins in enumerate(plan["inserts"]):
        x = by_id.get(ins["attachment"])
        # dimensionné selon la durée (tes vidéos passent avant la presse) ; chaque vidéo jointe a TOUJOURS au moins
        # un passage, même au-delà de la limite
        if not x or (len(inserts) >= cap_att and x["id"] in used):
            continue
        s_ = x.get("sentences") or []
        want0 = max(ins.get("clip_start") or 0.0, x.get("head_skip") or 0.0)   # jamais le générique
        want1 = ins.get("clip_end") or 0.0
        if x.get("cut"):  # passage imposé par toi : appliqué à la lettre
            a0, b0 = max(0.0, x["cut"][0]), min(x["duration"], x["cut"][1])
            if b0 - a0 < 1:
                log.warning("passage imposé hors de la vidéo %s (%.0f s) : ignoré", x["name"], x["duration"])
                a0, b0 = choose_bounds(s_, want0, want1 if want1 > want0 else x["duration"], maxd, x["duration"])
        else:
            if want1 > want0 and want1 - want0 < 6:   # extrait trop court pour être compris : au moins ~6 s
                want1 = want0 + 12
            a0, b0 = choose_bounds(s_, want0, want1 if want1 > want0 else x["duration"], maxd, x["duration"])
        if clashes((a0, b0), used.get(x["id"], [])):
            # même passage que l'ouverture choc ou qu'un extrait précédent : on prend la suite de la vidéo, sinon rien
            nxt = max(u1 for u0, u1 in used[x["id"]] if min(u1, b0) - max(u0, a0) > 0)
            if x.get("cut") or nxt > x["duration"] - 4:
                log.info("extrait « %s » %.0f-%.0f s ignoré : passage déjà utilisé", x["name"], a0, b0)
                continue
            a0, b0 = choose_bounds(s_, nxt + 0.2, nxt + 0.2 + max(8.0, b0 - a0), maxd, x["duration"])
            if clashes((a0, b0), used.get(x["id"], [])):
                log.info("extrait « %s » ignoré : passage déjà utilisé", x["name"])
                continue
        asset = prepare_insert(Path(x["path"]), a0, b0, orient, work, f"insert_att{k}", lang, ai, s_ if s_ else None,
                               x.get("lang"))
        if asset:
            asset["credit"] = {"label": label_for(x, a0, b0)}
            asset["source"] = f"pièce jointe « {x['name']} » ({tc(a0)} → {tc(b0)})"
            inserts.append({"after": ins["after"], "asset": asset, "attachment": x["id"], "clip": (a0, b0)})
            used.setdefault(x["id"], []).append((a0, b0))
    # 4a) mots-clés « écoutez ça… » : un passage de ta vidéo jointe juste après chaque annonce
    kw_info = None
    if opts.get("mots_cles") == "oui" and words:
        kw_info = keyword_inserts(ai, words, sents, att, inserts, tr, quiet, orient, work, lang, maxd,
                                  avoid=[(opener["attachment"], *opener["clip"])] if opener else [],
                                  label_for=label_for)
        for i in inserts:
            if i.get("kw") is not None:
                used.setdefault(i["attachment"], []).append(i["clip"])
    # 4b) résultats de Vid-o-presse-finder (dernier lot) placés selon ce que tu dis
    lot_info = None
    finder_used = False
    spare_articles: list = []   # articles / messages trouvés mais pas encore affichés (réserve pour le rythme)
    pool_clips: list = []       # déclarations vidéo trouvées (lot Finder + recherches) : repli des « écoutez ça »
    if opts.get("finder", "dernier") != "non" and sents:
        try:
            quel = opts.get("finder", "dernier")
            if quel == "auto":       # lot du MÊME SUJET (lancé à la main ou par OSINT), retrouvé par ce que tu dis
                from .finder import choisir_lot
                quel = choisir_lot(Path(os.environ.get("VPF_DIR", "vpf")), sents)
            lot = load_lot(Path(os.environ.get("VPF_DIR", "vpf")), quel) if quel else None
        except Exception as e:  # noqa: BLE001
            log.warning("lecture des résultats Vid-o-presse-finder impossible : %s", e)
            lot = None
        if lot:
            m = finder_match(ai, sents, lot, lang, max_ins)
            lot_info = {"lot": lot["lot"], "age": lot["age_days"], "clips": len(lot["clips"]),
                        "articles": len(lot["articles"]), "placed": m, "video_ok": 0, "cards": 0,
                        "origine": lot.get("origine") or {}}
            used = set()
            uses = {}
            for x in m["inserts"]:
                uses[x["clip"]] = uses.get(x["clip"], 0) + 1
            seen_part = {}
            for k, x in enumerate(m["inserts"]):
                c = dict(lot["clips"][x["clip"]])
                n_parts = uses[x["clip"]]
                if n_parts > 1:  # déclaration utilisée en plusieurs morceaux : chacun sa portion, dans l'ordre
                    part = seen_part.get(x["clip"], 0)
                    seen_part[x["clip"]] = part + 1
                    a_, b_ = float(c.get("in", c.get("start", 0))), float(c.get("out", c.get("end", 0)))
                    step = (b_ - a_) / n_parts
                    c["in"] = c["start"] = a_ + part * step
                    c["out"] = c["end"] = a_ + (part + 1) * step
                asset = clip_insert([c], orient, work, f"finder{k}", lang, ai, maxd, used)
                if asset:
                    cr = asset["credit"]
                    asset["source"] = f"Vid-o-presse-finder ({lot['lot']}) — {cr.get('title')} — {cr.get('source')} ({cr.get('url')})"
                    inserts.append({"after": x["after"], "asset": asset})
                    lot_info["video_ok"] += 1
                    continue
                # vidéo indisponible : la déclaration apparaît quand même, en carte à côté de toi
                quote = x.get("quote") or c.get("quote") or ""
                ws = quote.split()
                quote = " ".join(ws[:32]) + ("…" if len(ws) > 32 else "")
                img = thumbnail(c, work / "web" / f"thumb_{k}")
                sub_ = " · ".join(z for z in (c.get("channel") or c.get("platform") or "", _fmt_date(c.get("uploaded", ""))) if z)
                v = {"kind": "statement", "s0": x["s0"], "s1": min(x["after"], x["s0"] + 2), "trigger": "", "priority": 1,
                     "label": c.get("speaker") or "", "text": quote,
                     "source": f"Vid-o-presse-finder ({lot['lot']}) — vidéo non téléchargeable, carte déclaration — "
                               f"{c.get('title')} ({c.get('source_url')})"}
                try:
                    v["asset"] = render_panel("statement", pw, ph, {"text": quote, "label": v["label"], "sublabel": sub_,
                                                                    "image": open_image(img) if img else None},
                                              pdir, f"stmt{k}")
                    plan["visuals"].append(v)
                    lot_info["cards"] += 1
                except Exception as e:  # noqa: BLE001
                    log.warning("carte déclaration abandonnée : %s", e)
            for k, x in enumerate(m["articles"]):
                art = lot["articles"][x["article"]]
                img = og_image(art.get("url", ""), work / "web" / f"ogf_{k}")
                data = {"source": art.get("source") or art.get("domaine", ""), "date": _fmt_date(art.get("date", "")),
                        "headline": x.get("headline") or art["titre"], "domain": art.get("domaine", ""),
                        "image": open_image(img) if img else None}
                v = {"kind": "article", "s0": x["s0"], "s1": x["s0"], "trigger": "", "priority": 1,
                     "label": data["headline"][:60], "source": f"Vid-o-presse-finder ({lot['lot']}) — {art.get('source')} — {art.get('url')}"}
                try:
                    v["asset"] = render_panel("article", pw, ph, data, pdir, f"artf{k}")
                    plan["visuals"].append(v)
                except Exception as e:  # noqa: BLE001
                    log.warning("carte article abandonnée : %s", e)
            finder_used = bool(m["inserts"] or m["articles"])
            lot_info["contre"] = lot.get("contre") or []
            pool_clips += list(lot.get("clips") or [])
            placed_a = {x["article"] for x in m["articles"]}
            spare_articles += [a_ for k_, a_ in enumerate(lot["articles"]) if k_ not in placed_a]
            log.info("Vid-o-presse-finder : %d extrait(s) vidéo inséré(s), %d carte(s) déclaration, %d article(s)",
                     lot_info["video_ok"], lot_info["cards"], len(m["articles"]))
    # 4c) recherche PAR AFFIRMATION : chaque affirmation vérifiable de ta vidéo est cherchée (vidéos, presse, Telegram,
    #     Reddit), en plus du lot Finder ; ce qui la contredit est listé à part dans PLAN.md (à anticiper)
    press_info = None
    if opts["recherche_presse"] != "non" and plan["press"]:
        press_info = claim_searches(plan, lot_info, inserts, orient, work, lang, ai, maxd, max_ins, pw, ph, pdir,
                                    # légère = économe en quota : 4 pour une vidéo courte, puis 1 de plus par 5 min (podcast
                                    # d'1 h 30 : ~18, pas 4) ; le temps reste borné par claim_searches
                                    min(len(plan["press"]), max(C.LIGHT_CLAIMS, round(info["duration"] / 300)))
                                    if opts.get("_recherche_legere")
                                    else len(plan["press"]), len(sents), info["duration"],
                                    light=bool(opts.get("_recherche_legere")))
        spare_articles += press_info.get("spare") or []
        pool_clips += press_info.get("clips_pool") or []
        ai.save_quota()
    # 4c-bis) « écoutez ça » sans passage de tes vidéos : extrait trouvé par le Finder / la presse, s'il correspond
    if kw_info and pool_clips:
        try:
            kw_press_fallback(ai, words, sents, kw_info, inserts, pool_clips, orient, work, lang, maxd)
        except Exception as e:  # noqa: BLE001 - un repli raté ne bloque jamais le montage
            log.warning("repli « écoutez ça » par la presse abandonné : %s", e)
    # 4c-bis2) « écoutez ça » TOUJOURS suivi de quelque chose : sans extrait vidéo → ta photo jointe qui correspond,
    #          sinon photo libre Wikimedia du sujet, sinon carte texte sur ce que tu annonces (jamais bloquant)
    if kw_info:
        try:
            kw_card_fallback(ai, words, sents, kw_info, inserts, att, plan, orient, work, lang,
                             wiki=opts.get("images_web") != "non")
        except Exception as e:  # noqa: BLE001
            log.warning("repli « écoutez ça » en carte abandonné : %s", e)
    # 4c-ter) ouverture choc SANS vidéo jointe : la déclaration la plus forte parmi les vidéos trouvées
    #         (dernier lot Finder + recherche selon ta vidéo). Rien de solide → la vidéo commence normalement.
    if opts.get("ouverture_choc") == "oui" and opener is None and opts.get("_sans_recherche"):
        plan["_opener_note"] = "pas d'ouverture choc : aucune vidéo jointe (la recherche automatique est désactivée)"
    elif opts.get("ouverture_choc") == "oui" and opener is None:
        try:
            opener, plan["_opener_note"] = pick_found_opener(ai, pool_clips, inserts, lang, orient, work,
                                                             plan.get("hook", "") or plan.get("title", ""))
        except Exception as e:  # noqa: BLE001 - jamais bloquant
            opener, plan["_opener_note"] = None, f"pas d'ouverture choc (erreur : {type(e).__name__})"
            log.warning("ouverture choc par une vidéo trouvée abandonnée : %s", e)
    elif opts.get("ouverture_choc") == "oui":
        plan["_opener_note"] = "ouverture choc : ta vidéo jointe"
    # limite : seulement les extraits de presse / Finder ; tes vidéos jointes et les mots-clés passent toujours
    mine_ins = [i for i in inserts if i.get("attachment") or i.get("kw") is not None]
    other = [i for i in inserts if not (i.get("attachment") or i.get("kw") is not None)]
    if len(other) > max_ins:
        log.info("Extraits de presse : %d trouvés, %d gardés (max_inserts)", len(other), max_ins)
    inserts = mine_ins + other[:max_ins]

    # 4d) rythme (rétention) : 5 premières minutes → un extrait au moins toutes les 60 s ; ensuite toutes les 2 min
    from .pauses import merge
    sil_all = merge(tr.get("silences") or [], quiet)
    rythme_info = None
    if opts.get("rythme") == "oui" and words:
        from .cadence import fill, fill_cards, thin, visual_time

        def _prep(x, a_, b_, name):
            hs = x.get("head_skip") or 0.0          # jamais le générique / jingle du début
            if a_ < hs:
                a_, b_ = hs, max(b_ - a_ + hs, hs + 6.0)
            s2 = x.get("sentences") or []
            asset_ = prepare_insert(Path(x["path"]), a_, b_, orient, work, name, lang, ai, s2 if s2 else None, x.get("lang"))
            if asset_:
                asset_["credit"] = {"label": label_for(x, a_, b_)}
            return asset_

        def _visual(kind_, src_, query_, s_):
            """Article / photo jointe / photo libre pour le rythme → visuel prêt (panneau rendu) ou None."""
            k_ = len(plan["visuals"])
            if kind_ == "article":
                img_ = og_image(src_.get("url", ""), work / "web" / f"og_r{k_}")
                data_ = {"source": src_.get("source") or src_.get("domaine", ""), "date": _fmt_date(src_.get("date", "")),
                         "headline": src_["titre"], "domain": src_.get("domaine", ""),
                         "image": open_image(img_) if img_ else None}
                try:
                    asset_ = render_panel("article", pw, ph, data_, pdir, f"artr{k_}")
                except Exception as e_:  # noqa: BLE001 - carte refusée (langue, sujet, date) : rien à l'écran
                    log.info("  carte écartée : %s", e_)
                    return None
                return {"kind": "article", "s0": s_, "s1": s_, "trigger": "", "priority": 2, "label": data_["headline"][:60],
                        "source": f"{src_.get('source')} — {src_.get('url')}", "asset": asset_}
            if kind_ == "photo":
                lab_ = src_.get("label") or _pretty(src_["name"])
                data_ = {"label": lab_, "sublabel": "", "text": "", "image": open_image(src_["path"]),
                         "contain": src_.get("contain"), "zone": src_.get("zone")}
                if data_["image"] is None:
                    return None
                return {"kind": "attachment", "attachment": src_["id"], "s0": s_, "s1": s_, "trigger": "", "priority": 1,
                        "label": lab_, "source": f"pièce jointe « {src_['name']} »",
                        "asset": render_panel("attachment", pw, ph, data_, pdir, f"attr{k_}")}
            img_ = wiki_image(query_, [lang, "en"], work / "web" / f"wiki_r{k_}")
            if not img_:
                return None
            if img_.get("personne"):   # photo d'une PERSONNE : légende = son nom (jamais le titre d'un article sur quelqu'un d'autre)
                data_ = {"label": query_, "sublabel": "", "text": "", "image": open_image(img_["path"]),
                         "credit": f"{C.ui(lang, 'photo')} : {img_['credit']}"}
                return {"kind": "person", "query": query_, "s0": s_, "s1": s_, "trigger": "", "priority": 2, "label": query_,
                        "source": f"photo de presse — {img_['title']} ({img_['credit']}) {img_.get('url', '')}",
                        "asset": render_panel("person", pw, ph, data_, pdir, f"wikir{k_}")}
            # légende = le titre de presse de la photo (jamais la recherche brute « logo TikTok », « impôt taxes »)
            lab_ = re.split(r"\s+[|–—-]\s+(?=[^|–—-]{2,40}$)", str(img_.get("title") or "").strip())[0].strip(" «»\"'")
            if not (12 <= len(lab_) <= 90) or lab_.lower() == query_.lower():
                lab_ = ""                       # titre trop court / trop long / identique à la recherche : pas de légende
            data_ = {"label": lab_, "sublabel": "", "text": "", "image": open_image(img_["path"]),
                     "credit": f"{C.ui(lang, 'photo')} : {img_['credit']}"}
            return {"kind": "thing", "query": query_, "s0": s_, "s1": s_, "trigger": "", "priority": 2, "label": lab_ or query_,
                    "source": f"photo de presse — {img_['title']} ({img_['credit']}) {img_.get('url', '')}",
                    "asset": render_panel("thing", pw, ph, data_, pdir, f"wikir{k_}")}
        others = [t_ for t_ in (visual_time(v_, sents) for v_ in plan["visuals"] if v_.get("asset")) if t_ is not None]
        try:   # 1) passages de tes vidéos jointes
            rythme_info = fill(ai, words, sents, att, inserts, used, sil_all, lang, orient, work, bool(opener), _prep,
                               others=others)
        except Exception as e:  # noqa: BLE001 - le rythme est un bonus : jamais bloquant
            log.warning("rythme (extraits) abandonné : %s", e)
            rythme_info = {"added": [], "holes": [], "cards": [], "thinned": [], "rule": "rythme",
                           "why": f"erreur interne ({type(e).__name__}) — montage fait sans"}
        used_ph = {v_.get("attachment") for v_ in plan["visuals"]} | set(plan.get("_kw_photos") or ())
        pool = {"articles": [x_ for x_ in spare_articles if x_.get("titre") and x_.get("url")],
                "photos": [x_ for x_ in att if x_["kind"] == "image" and x_["id"] not in used_ph]}
        try:   # 2) puis articles, 3) puis photos
            fill_cards(ai, words, sents, inserts, plan["visuals"], sil_all, lang, bool(opener), pool, _visual,
                       rythme_info, wiki=opts["images_web"] != "non")
        except Exception as e:  # noqa: BLE001
            log.warning("rythme (articles / photos) abandonné : %s", e)
        try:   # après 5 min : pas d'ajout automatique à moins de 1 min 30 du précédent
            thin(inserts, plan["visuals"], words, sents, sil_all, rythme_info)
        except Exception as e:  # noqa: BLE001
            log.warning("régularité du rythme non appliquée : %s", e)

    # fond de plateau de la chaîne (vidéo horizontale)
    from . import render as _R
    fond_ = Path(__file__).resolve().parents[1] / "chaines" / str((brand.get("profil") or {}).get("code") or "-") / "fond-plateau.jpg"
    _R.FOND = str(fond_) if fond_.exists() else None

    # 5) ligne de temps
    from .media import black_start
    b0 = black_start(vsrc)
    if b0 > 0:
        log.info("Images noires au début de ta vidéo (%.2f s) : retirées", b0)
    long_gap = 2.0 if opts.get("silences_longs") == "oui" else None
    voice_free = None
    if info["audio"] and words:
        try:
            from .pauses import voice_free_fn
            voice_free = voice_free_fn(src, work, words)
        except Exception as e:  # noqa: BLE001
            log.warning("mesure du niveau de ta voix impossible : %s", e)
    # vraie détection de la voix : tout passage sans parole (bruits compris) est coupé
    vides = []
    if info["audio"] and words and (opts["couper_silences"] in CUT or long_gap):
        from .parole import caler_mots, fiables, retirer, zones_vides
        vides = fiables(words, zones_vides(src))
        n_cales = caler_mots(words, vides)
        sil_all = merge(sil_all, vides)
        log.info("Voix : %d passage(s) sans parole à couper (%.0f s), %d mot(s) étiré(s) par un bruit recalé(s)",
                 len(vides), sum(b - a for a, b in vides), n_cales)
    keep = keep_ranges(words, sil_all, info["duration"], opts["couper_silences"], b0, long_gap=long_gap,
                       voice_free=voice_free)
    if vides:
        keep = retirer(keep, vides)
    env_son = None
    if info["audio"]:
        try:   # analyse fine du son : chaque coupe est vérifiée à l'oreille (aucun début de mot mangé)
            from .pauses import sound_env
            env_son = sound_env(src, work)
            from .parole import eteindre
            eteindre(env_son, vides)
        except Exception as e:  # noqa: BLE001
            log.warning("analyse fine du son impossible : %s (coupes comme avant)", e)
    energy, voice_info = None, None
    if opts.get("mise_en_scene") != "non" and info["audio"] and sents:
        from .voix import analyse
        energy, why = analyse(src, work, words, sents)
        voice_info = {"why": why, "on": energy is not None}
        log.info("Mise en scène : %s", why)
    zstats: dict = {}
    outro_v = None
    if opts["fin"] != "non" and sents:
        try:   # carte de fin à côté de toi (jamais sur ton visage) : logo animé + merci + abonnez-vous
            lg_ = None
            if brand.get("end_src"):   # transparence du logo gardée (sinon carré blanc autour)
                from PIL import Image as _Im
                lg_ = _Im.open(brand["end_src"]).convert("RGBA")
            l1_, l2_ = C.fin_forte(plan.get("outro"), lang), C.ui(lang, "sub")
            outro_v = {"kind": "outro", "s0": len(sents) - 1, "s1": len(sents) - 1, "trigger": "", "priority": 0,
                       "label": l1_, "source": "carte de fin",
                       "asset": render_panel("outro", pw, ph, {"text": l1_, "sublabel": l2_, "logo": lg_},
                                             pdir, "outro")}
        except Exception as e:  # noqa: BLE001 - repli : bandeau de fin texte
            log.warning("carte de fin (cadre) impossible : %s → bandeau texte", e)
            outro_v = None
    # HABILLAGE (horizontal) : là où rien n'est prévu, toi dans ton cadre + carte sobre tirée de ce que tu dis
    amb_fn = None
    if orient == "h" and opts.get("habillage") != "non" and sents:
        try:
            from .habillage import clean_quotes, make_ambient
            quotes_ = clean_quotes(ai, sents, lang)

            def _amb_render(kind_, data_, name_):
                try:
                    return render_panel(kind_, pw, ph, data_, pdir, name_)
                except Exception as e_:  # noqa: BLE001
                    log.warning("habillage %s : %s", name_, e_)
                    return None
            amb_fn = make_ambient(sents, quotes_, plan["chapters"], _amb_render, lang)
            log.info("Habillage : %d citation(s) possible(s) + chiffres clés de tes phrases", len(quotes_))
        except Exception as e:  # noqa: BLE001 - bonus : jamais bloquant
            log.warning("habillage abandonné : %s", e)
    vis_ = plan["visuals"]
    if com_info and not com_info.get("erreur"):
        # MODE COMMENTAIRE (31/12/2026) : entre les passages, l'écran montre CE QUE TU DIS (photos, cartes, chiffres, phrases fortes) —
        # plus jamais l'image arrêtée du passage suivant pendant une minute. Aucun AUTRE extrait vidéo que les passages du script
        from .commentaire import suite_possible
        x_c = next((x for x in att if x["name"] == com_info.get("video")), None)
        inserts = [i for i in inserts if i.get("commentaire")]
        for i in inserts:        # place gardée juste après l'extrait : la vidéo continue sous ta voix
            i["suite"] = suite_possible(i["clip"][1], com_info.get("bornes") or [], float((x_c or {}).get("duration") or 0))

    # titres en bas de l'écran : relus avec ce que tu dis à cet instant (jamais un titre de sommaire)
    if plan["chapters"] and not plan.get("_podcast"):
        from .titres import corriger as titres_justes
        try:
            n_ = titres_justes(ai, lang, sents, plan["chapters"], plan.get("title") or plan.get("hook") or "")
            if n_:
                brand.setdefault("notes", []).append("🏷 titres relus avec ta voix : " + " ; ".join(n_))
        except Exception as e:  # noqa: BLE001 - jamais bloquant
            log.warning("relecture des titres impossible : %s", e)
    # étiquette rouge des bandeaux : un mot propre au sujet (accroche + chaque chapitre)
    from .motcle import mots as mots_cles
    m_ = mots_cles(ai, lang, [plan.get("hook") or plan.get("title") or ""] + [c["title"] for c in plan["chapters"]])
    plan["mot"] = m_[0]
    for c, x in zip(plan["chapters"], m_[1:]):
        c["mot"] = x
    # 💥 COLLAGE CHOC : après les extraits d'ouverture, quelques secondes de TES paroles les plus dures (jamais pour un Short)
    collage_, doc_lu = None, None
    if (os.environ.get("COLLAGE_CHOC") or "oui").strip().lower() != "non" and words and sents and words[-1]["t1"] - words[0]["t0"] >= float(os.environ.get("COLLAGE_MIN_S", "100")):
        from . import collage_choc as CC
        decor_, lus_ = [], []
        doc_json_ = Path(os.environ.get("COMMENTAIRE_DOCUMENT", "input/document/commentaire-document.json"))
        if doc_json_.exists():     # PDF / photo commentés : le document en morceaux derrière tes mots ; placé après ta lecture du choc d'ouverture
            try:
                dd_ = json.loads(doc_json_.read_text(encoding="utf-8"))
                decor_, lus_ = CC.pages_document(dd_, doc_json_.parent / "pages")
                doc_lu = CC.fin_ouverture(dd_, words)
            except Exception as e:  # noqa: BLE001
                log.warning("collage : document non repris (%s)", e)
        com_, note_ = CC.preparer(lambda q: ai.json(q), vsrc, words, sents, lang, work / "collage", decor_, lus_, debut_s=(doc_lu - words[0]["t0"] + 15) if doc_lu else 20.0)
        brand.setdefault("notes", []).append(note_)
        if com_:
            collage_ = {"collage": com_, "duration": com_.duree, "audio": str(com_.son(src)), "source": "tes propres paroles"}
            if doc_lu:
                inserts = list(inserts) + [{"after": next((s_["i"] for s_ in sents if s_["t1"] >= doc_lu - 0.05), 0), "asset": collage_, "collage": True,
                                            "forced_t": CC.blanc_apres(words, doc_lu), "exact": True}]
    segs, chosen = schedule(words, sents, keep, vis_, inserts, plan["chapters"], info["duration"], opts, orient,
                            opener=opener, sil=sil_all, voice_free=voice_free, energy=energy, stats=zstats,
                            outro=outro_v, env=env_son, min_start=b0, ambient=amb_fn, collage=None if doc_lu else collage_)
    # MODE COMMENTAIRE : la vidéo commentée reste à l'écran, en pause sur le passage qui va suivre
    if com_info and not com_info.get("erreur"):
        try:
            from . import commentaire as COM
            for s_ in segs:                 # toi toujours à la même place, d'une carte à un passage
                if s_.kind == "split":
                    s_.side = "left"
            segs, st_ = COM.animer(segs, x_c, orient, work, com_info.get("bornes") or [])
            com_info["anime"] = st_
            com_info["cartes"] = len({id(s_.panel) for s_ in segs if s_.kind == "split" and not s_.panel.get("persistent")})
            log.info("Commentaire : la vidéo continue sous ta voix après %d passage(s) (%.0f s), image de la personne annoncée %d fois, "
                     "%d carte(s) sur ce que tu dis", st_["suite"], st_["secondes"], st_["avant"], com_info["cartes"])
        except Exception as e:  # noqa: BLE001 - jamais bloquant : plans normaux
            log.warning("Commentaire : vidéo qui continue impossible (%s) — plans normaux entre les passages", e)
            com_info["pause"] = f"la vidéo n'a pas pu continuer sous ta voix ({type(e).__name__})"
    if com_info is not None:   # PLAN.md : ce que chaque « écoutez ça » a lancé
        nb_ = brand.setdefault("notes", [])
        if com_info.get("erreur"):
            nb_.append("🎬 MODE COMMENTAIRE : " + com_info["erreur"])
        else:
            nb_.append(f"🎬 MODE COMMENTAIRE : « {com_info.get('video')} » — {sum(1 for i in com_info['items'] if i['inserted'])}"
                       f"/{com_info['passages']} passage(s) joué(s) ; la vidéo continue sans son sous ta voix "
                       f"{(com_info.get('anime') or {}).get('suite', 0)} fois, puis {com_info.get('cartes', 0)} carte(s) / photo(s) sur ce que tu dis" + (f" ⚠ {com_info['pause']}" if com_info.get("pause") else ""))
            for it in com_info["items"]:
                nb_.append(f"   · « {it['phrase']} » à {tc(it['t0'])} → " + (
                    f"passage {it.get('n')} « {it.get('titre') or ''} » ({it['why']})" if it["inserted"] else f"rien : {it['why']}"))
            for p_ in com_info.get("oublies") or []:
                nb_.append(f"   ⚠ passage {p_.get('n')} « {p_.get('titre') or ''} » jamais lancé (aucun « écoutez ça » pour lui)")
    n_amb = sum(1 for c in chosen if c.get("ambient"))
    if n_amb:
        log.info("Habillage : %d carte(s) (phrase forte / chiffre clé) là où rien n'était prévu", n_amb)
        brand.setdefault("notes", []).append(f"🗂 {n_amb} carte(s) d'habillage (ta phrase forte ou ton chiffre clé, à "
                                             "côté de toi) là où aucun média n'était prévu")
    if voice_info is not None:
        voice_info["stats"] = zstats
    if kw_info:  # mots-clés : extrait réellement placé ? (sinon la raison est notée)
        placed = {s.insert.get("kw"): s for s in segs if s.kind == "insert" and s.insert.get("kw") is not None}
        for it in kw_info["items"]:
            if it["inserted"] and it["n"] not in placed:
                it["inserted"] = False
                it["why"] = "point d'insertion refusé au montage (aucun silence sûr)"
            elif it["inserted"]:
                it["out"] = placed[it["n"]].out0
    pause_stats = None
    if long_gap:
        try:
            from .pauses import cut_effects
            pause_stats = cut_effects(segs, vsrc, keep)
        except Exception as e:  # noqa: BLE001 - un effet en échec ne doit jamais bloquer le montage (coupe nette)
            log.warning("effets de coupe abandonnés (coupes nettes) : %s", e)
    if not segs:
        raise SystemExit("Rien à monter (vidéo vide ?)")
    total = segs[-1].out0 + segs[-1].dur
    log.info("Ligne de temps : %d segments, %.0f s → %.0f s ; extraits prévus %d, insérés %d", len(segs), info["duration"],
             total, len(inserts), sum(1 for s in segs if s.kind == "insert" and not s.insert.get("opener")))

    for s_ in segs:
        if s_.kind == "insert" and s_.insert.get("collage"):
            (work / "collage-place.json").write_text(json.dumps([s_.out0, s_.out0 + s_.dur]), encoding="utf-8")
    # 6) textes à l'écran
    face = face_center(vsrc)
    log.info("Visage : %s (%.2f, %.2f)", "trouvé" if face["found"] else "non trouvé (cadrage centré)", face["cx"], face["cy"])
    def _textes(o_: str, main_: bool = True):
        """Textes à l'écran (accroche, chapitres, crédits des extraits, sous-titres, fin) pour un format donné."""
        from .render import face_in_output
        sub = ASS(o_, lang, face_in_output(face, vinfo, o_))   # ton visage tel qu'il est DANS l'image montée
        if main_ and o_ == "v" and hv_theme:
            sub.theme = hv_theme          # habillage vertical : textes à leurs places (jamais sous l'interface YouTube)
        sub.no_caps = opts["sous_titres"] == "non"
        h0 = sum(x.dur for x in segs[:2] if x.kind == "insert" and x.insert.get("opener")) + 0.25
        hook_end = h0 + 4.2 if plan.get("hook") else 0.0
        if plan.get("hook"):
            sub.hook(plan["hook"], h0, hook_end, plan.get("mot", ""))
        chap_times = []
        for i, c in enumerate(plan["chapters"]):
            t = out_time(segs, sents[c["s"]]["t0"]) if c["s"] < len(sents) else None
            # le 1er chapitre est couvert par l'accroche ; jamais deux textes en même temps
            if t is None or i == 0 or c.get("cache") or c["s"] <= (sents[0]["i"] if sents else 0) or t < h0 + 1.0 or t > total - 12:
                continue
            if t < hook_end + 0.4:
                t = hook_end + 0.4
            if chap_times and t < chap_times[-1] + 6.5:
                continue
            # la carte reste 5 s, mais s'efface avant l'extrait suivant (jamais deux bandeaux l'un sur l'autre)
            nxt = min([x.out0 for x in segs if x.kind == "insert" and x.out0 > t] + [t + 99])
            dur = min(5.0, nxt - t - 0.25)
            if dur < 2.6:
                continue
            if not (orient == "h" and (os.environ.get("MONTAGE_PLATEAU") or "").strip().lower() == "oui"):
                sub.chapter(t, c["title"], c.get("mot", ""), dur=dur)   # (plateau : le chapitre est dans la carte à côté de toi)
            chap_times.append(t)
        for s in segs:
            if s.kind == "insert" and not s.insert.get("collage"):
                sub.insert(s.out0, s.dur, s.insert["asset"], subtitles=opts["sous_titres"] != "non")
        if opts["sous_titres"] != "non":
            emph = {norm(w) for ws in plan.get("emphasis", {}).values() for w in ws for w in [w] if norm(w)}
            emph = {x for w in emph for x in w.split() if len(x) > 2}
            sub.captions(words, segs, emph)
        outro_t = [s_.out0 for s_ in segs if s_.kind == "split" and s_.panel and s_.panel["v"] is outro_v][:1] \
            if outro_v is not None and outro_v.get("placed") else []
        if opts["fin"] != "non" and not outro_t:   # repli : bandeau texte (la carte n'a pas pu être placée)
            sub.outro(total, C.fin_forte(plan.get("outro"), lang), C.ui(lang, "sub"),
                      logo=bool(brand.get("end_src")) and o_ == "h" and main_)
            if main_:
                try:
                    from .chaine import end_card
                    end_card(brand, getattr(sub, "outro_box", None), C.SIZE[orient][0], work / "chaine")
                except Exception as e:  # noqa: BLE001
                    brand["notes"].append(f"grand logo de fin omis ({e})")
        return sub, chap_times

    # habillage vertical : images par sujet (chapitres) préparées AVANT les textes (en cas d'échec : habillage actuel)
    hv = None
    if hv_theme:
        try:
            prof_ = brand.get("profil") or {}
            hv = HV.Habillage(hv_theme, HV.sujets(plan, segs, sents, total, out_time), total, lang,
                              prof_.get("nom") or "", str(prof_["logo"]) if prof_.get("logo") else None,
                              HV.lieux(plan), work).build()
            log.info("Habillage vertical %s : %d sujet(s)", HV.NOMS[hv_theme], hv.n)
        except Exception as e:  # noqa: BLE001 - jamais bloquant
            log.warning("habillage vertical impossible (%s) → habillage actuel", e)
            hv, hv_theme = None, None
            hv_info = f"⚠ habillage vertical impossible ({type(e).__name__}) : habillage actuel"
            C.GEOM["v"].update(_copy.deepcopy(geom_v0))
    sub, chap_times = _textes(orient)
    outro_t = [s_.out0 for s_ in segs if s_.kind == "split" and s_.panel and s_.panel["v"] is outro_v][:1] \
        if outro_v is not None and outro_v.get("placed") else []
    ass_path = (work / "textes.ass").resolve()
    ass_path.write_text(sub.text(), encoding="utf-8")

    # 7) rendu
    fonts = Path(a.fonts).resolve() if Path(a.fonts).is_dir() else None
    vinfo = dict(vinfo, quiet=list(quiet))   # tes silences : pendant un extrait, tu « écoutes » (jamais figé)
    ctx = Ctx(Path(vsrc).resolve(), vinfo, face, orient, work.resolve(), ass_path, fonts)
    # (logo qui tournait derrière toi : retiré à ta demande — ctx.decor reste vide)
    from . import render as R
    R.BRAND = brand_check(brand, work / "chaine")
    R.THEME, R.THEME_FAILS[:] = (hv if orient == "v" else None), []
    if R.THEME is not None:
        R.BRAND = None      # le logo de la chaîne est dans l'habillage (jamais deux logos)
    R.BRAND_FAILS.clear()
    R.OPENER_NOTES.clear()
    R.INSERT_NOTES.clear()
    T_RENDER0 = time.time()
    vid = render_video(segs, ctx, work / "video.mp4", workers=int(os.environ.get("MONTAGE_WORKERS", "2")))
    main_wav = extract_main_audio(src, info, work / "main.wav")
    audio_note = ""
    if opts.get("voix_studio") == "oui" and info["audio"]:
        from .voix_studio import apply as studio
        main_wav, audio_note = studio(src, main_wav, work)
        log.info("Voix : %s", audio_note)
    if collage_:           # même voix que le reste du montage (studio, niveau)
        try:
            collage_["audio"] = str(collage_["collage"].son(main_wav))
        except Exception as e:  # noqa: BLE001
            log.warning("collage : voix traitée indisponible (%s)", e)
    # carte de fin : le petit générique « info » à son arrivée (en plus du souffle et de la nappe des cartes)
    aud = build_audio(segs, main_wav, work / "mix.wav", opts["effets_sonores"] != "non", list(chap_times) + outro_t)
    # « logo incrusté » écrit dans le fichier : Push-overlay (Shorts) n'ajoute alors pas un 2e petit logo
    tagc = ""
    if R.THEME is not None and (brand.get("profil") or {}).get("logo"):
        tagc = f"montage-lv-final;logo=v-habillage;chaine={(brand.get('profil') or {}).get('code', '')};langue={lang}"
    if R.BRAND and R.BRAND.get("bug") and len(R.BRAND_FAILS) < len(segs):
        prof_ = brand.get("profil") or {}
        tagc = f"montage-lv-final;logo={orient}-haut-droite;chaine={prof_.get('code', '')};langue={lang}"
    final = mux(vid, aud, outd / "montage-final.mp4", comment=tagc)
    log.info("Vidéo finale : %s (%.0f s, rendu en %.0f min)", final, total, (time.time() - T0) / 60)
    if R.THEME is not None:
        HV.memoriser(hv_theme, Path("state/habillage_v.json"))
        if R.THEME_FAILS:
            hv_info += f" — ⚠ {len(R.THEME_FAILS)} passage(s) sans habillage (rendu refait sans, pour ne rien perdre)"
    # 7b) vidéo HORIZONTALE + Shorts enchaînés : une version VERTICALE propre pour les Shorts (mêmes coupes, mêmes
    #     cartes, même son), sinon Push-overlay découperait une bande au centre (cartes, cadres et titres coupés)
    vert_note = None
    want_v = (os.environ.get("MONTAGE_VERSION_VERTICALE") or "auto").strip().lower()
    deux = opts.get("deux_formats") == "oui"
    if deux:
        want_v = "oui"
    chained = bool((os.environ.get("CHAINE_ID") or "").strip()) or \
        (os.environ.get("MONTAGE_CHAINE_SHORTS") or "").strip().lower() == "oui"
    if (os.environ.get("CHAINE_SHORTS_APRES") or "oui").strip().lower() == "non":
        chained = False   # Première tirée d'un live : ses Shorts sont déjà faits → pas de version verticale pour eux
    if orient == "v" and R.THEME is not None and chained:
        # habillage vertical + Shorts enchaînés : les Shorts sont découpés dans une version SANS habillage (sinon
        # sommaire, titres et bandeaux se retrouveraient dans les Shorts, sous leurs propres textes)
        render_min = (time.time() - T_RENDER0) / 60
        left_min = float(os.environ.get("MONTAGE_BUDGET_MIN", "320")) - (time.time() - T0) / 60
        theme_keep = R.THEME
        if render_min * 1.3 + 5 > left_min:
            vert_note = (f"⚠ version sans habillage pour les Shorts non faite (temps restant {left_min:.0f} min) : "
                         "les Shorts seront découpés dans la vidéo habillée")
        else:
            R.THEME = None
            geom_th = _copy.deepcopy(C.GEOM["v"])
            C.GEOM["v"].update(_copy.deepcopy(geom_v0))
            try:
                vert_note = _vertical_version(segs, sub_fn=_textes, brand=brand, aud=aud, vsrc=vsrc, vinfo=vinfo,
                                              face=face, work=work, outd=outd, fonts=fonts, lang=lang)
                vert_note = vert_note.replace("version verticale pour les Shorts", "version SANS habillage pour les Shorts")
            except Exception as e:  # noqa: BLE001 - jamais bloquant
                log.warning("version sans habillage pour les Shorts impossible : %s", e)
                vert_note = (f"⚠ version sans habillage pour les Shorts impossible ({type(e).__name__}) : Shorts découpés "
                             "dans la vidéo habillée")
            finally:
                C.GEOM["v"].update(geom_th)
                R.THEME = theme_keep
        log.info("Shorts : %s", vert_note)
    # mode commentaire : pas de Shorts, donc pas de version verticale « auto » ; mais « oui » / « les deux » la font
    # (la vidéo commentée en pause est refaite au format vertical, rien de coupé)
    com_ok = bool(com_info and not com_info.get("erreur"))
    if orient == "h" and (want_v == "oui" or (want_v == "auto" and chained and opts.get("mode") != "commentaire")):
        render_min = (time.time() - T_RENDER0) / 60
        left_min = float(os.environ.get("MONTAGE_BUDGET_MIN", "320")) - (time.time() - T0) / 60
        if render_min * 1.3 + 5 > left_min:
            vert_note = (f"⚠ version verticale non faite (temps restant {left_min:.0f} min, il en faudrait "
                         f"~{render_min * 1.3 + 5:.0f}) : " + ("seule la version horizontale est publiée"
                                                               if (deux or opts.get("mode") == "commentaire")
                                                               else "les Shorts seront recadrés au centre"))
        else:
            restore_com = None
            try:
                if com_ok:      # vidéo commentée en pause : cadres refaits pour la mise en page verticale
                    from . import commentaire as COM
                    x_c = next((x for x in att if x["name"] == com_info.get("video")), None)
                    restore_com = COM.vers_vertical(segs, x_c, work) if x_c else None
                vert_note = _vertical_version(segs, sub_fn=_textes, brand=brand, aud=aud, vsrc=vsrc, vinfo=vinfo,
                                              face=face, work=work, outd=outd, fonts=fonts, lang=lang)
                if deux or opts.get("mode") == "commentaire":
                    (outd / "deux-formats.flag").write_text("oui\n", encoding="utf-8")   # 2e vidéo À PUBLIER
                    vert_note = vert_note.replace("version verticale pour les Shorts prête", "version VERTICALE prête")
            except Exception as e:  # noqa: BLE001 - jamais bloquant : le montage horizontal est déjà prêt
                log.warning("version verticale impossible : %s", e)
                vert_note = (f"⚠ version verticale impossible ({type(e).__name__}) : seule la version horizontale est publiée"
                             if (deux or opts.get("mode") == "commentaire")
                             else f"⚠ version verticale pour les Shorts impossible ({type(e).__name__}) : Shorts recadrés au centre")
            finally:
                if restore_com:
                    restore_com()
        log.info("Version verticale : %s", vert_note)
    # 💥 les Shorts enchaînés ne sont JAMAIS cherchés dans le collage : version pour les Shorts sans lui
    if collage_ and chained and not deux and opts.get("mode") != "commentaire":
        from .collage_choc import sans_collage
        place_ = next(((s_.out0, s_.out0 + s_.dur) for s_ in segs if s_.kind == "insert" and s_.insert.get("collage")), None)
        v_ = outd / "montage-shorts-vertical.mp4"
        if place_ and (v_.exists() or orient == "v"):
            try:
                ok_ = sans_collage(v_ if v_.exists() else final, v_, *place_)
                log.info("Shorts : version %s", "sans le collage prête" if ok_ else "avec le collage gardée")
            except Exception as e:  # noqa: BLE001 - jamais bloquant
                log.warning("Shorts : collage non retiré (%s)", e)
    log.info("%s", ai.usage_line())

    # 8) contrôle qualité automatique, puis rapport : quoi / où / quand
    try:
        from .qc import check
        qc = check(final, segs, words, ass_path, long_gap=long_gap, kw_info=kw_info,
                   subs_off=opts["sous_titres"] == "non")
    except Exception as e:  # noqa: BLE001
        qc = [(False, f"contrôle qualité impossible : {e}")]
    if opts.get("rythme") == "oui":
        try:
            from .cadence import qc_holes
            hs_ = qc_holes(segs, total, 5.5 if opts["fin"] != "non" else 0.0)
            qc.append((not hs_, "rythme : aucun trou de plus de 2 min 30 après 5 min" if not hs_ else
                       "rythme : " + ", ".join(f"rien entre {tc(a_)} et {tc(b_)}" for a_, b_ in hs_[:6])
                       + " (voir « Rythme » plus bas : pourquoi)"))
        except Exception as e:  # noqa: BLE001
            log.warning("contrôle du rythme impossible : %s", e)
    if R.OPENER_NOTES:
        plan["_opener_note"] = ((plan.get("_opener_note") or "ouverture choc") + " — " + R.OPENER_NOTES[-1])
        if R.OPENER_NOTES[-1].startswith("⚠"):
            qc.append((False, R.OPENER_NOTES[-1].lstrip("⚠ ")))
    from .assets import BLOCKED as _blocked
    for b_ in _blocked:   # capture d'article ratée (page d'erreur) : signalée en tête de PLAN.md, jamais montée
        qc.append((False, b_))
    for n_ in R.INSERT_NOTES:
        if n_.startswith("⚠"):
            qc.append((False, n_.lstrip("⚠ ")))
    if hv_info:
        brand.setdefault("notes", []).append("📱 Habillage vertical : " + hv_info)
        if R.THEME_FAILS:
            qc.append((False, f"habillage vertical absent sur {len(R.THEME_FAILS)} passage(s) (rendu refait sans)"))
    if vert_note:
        brand.setdefault("notes", []).append("📱 " + vert_note)
        if vert_note.startswith("⚠"):
            qc.append((False, vert_note.lstrip("⚠ ")))
    if R.BRAND_FAILS:
        brand["notes"].append(f"⚠ logo absent sur {len(R.BRAND_FAILS)} passage(s) (rendu refait sans logo pour ne rien perdre)")
    # 9) pack d'habillage de la chaîne (transitions, raccords, like / abonnement, écran de fin) : posé sur la vidéo
    #    horizontale déjà montée et déjà contrôlée. Seulement si la chaîne de la vidéo a son pack (chaines/<code>/
    #    habillage) ; jamais bloquant : au moindre souci, la vidéo normale est gardée telle quelle.
    if orient == "h" and opts.get("pack", "oui") != "non":
        try:
            from . import pack as PK
            pk_dir = PK.find((brand.get("profil") or {}).get("code", ""))
            if pk_dir:
                left_min = float(os.environ.get("MONTAGE_BUDGET_MIN", "320")) - (time.time() - T0) / 60
                need_min = total / 60 * 1.0 + 5
                if need_min > left_min:
                    brand["notes"].append(f"🎬 pack d'animations non posé (temps restant {left_min:.0f} min, il en "
                                          f"faudrait ~{need_min:.0f}) : vidéo normale gardée")
                else:
                    ev_ = PK.plan(segs, list(chap_times), words, total, Path(src).stem)
                    ok_, why_ = PK.apply(final, ev_, pk_dir, work)
                    if ok_:
                        brand["notes"].append("🎬 pack d'animations de la chaîne : " + (", ".join(
                            f"{e_['kind']} {e_.get('style', '')}".strip() + f" à {tc(e_['t'])}" for e_ in ev_) or
                            "aucune animation placée") + " ; écran de fin de 20 s ajouté après ta vidéo")
                    else:
                        brand["notes"].append(f"⚠ pack d'animations non posé ({why_}) : vidéo normale gardée")
                    log.info("Pack d'animations : %s", brand["notes"][-1])
        except Exception as e:  # noqa: BLE001 - jamais bloquant
            log.warning("pack d'animations impossible : %s", e)
            brand.setdefault("notes", []).append(f"⚠ pack d'animations impossible ({type(e).__name__}) : vidéo normale gardée")
    brand["why"] = chaine_why
    # 9b) contrôle final : l'IA regarde la vidéo terminée ; un défaut prouvé bloque la publication automatique
    from .timeline import out_time as _ot
    paroles_ = [(t_, t_ + w_["t1"] - w_["t0"], w_["w"]) for w_ in words for t_ in [_ot(segs, w_["t0"])] if t_ is not None]
    exclus_ = [(s_.out0, s_.out0 + s_.dur) for s_ in segs if s_.kind == "insert"]
    qc += _controle_final(outd, f"{plan.get('title') or ''} — " + " ".join(s_["text"] for s_ in sents)[:300], paroles_, exclus_, ai)
    # 10) miniature YouTube : texte et moment fort tirés du MÊME plan IA (aucune demande en plus) — jamais bloquant
    try:
        plan["_miniature_note"] = _prompt_miniature(outd, plan, sents, lang, ai)
    except Exception as e:  # noqa: BLE001
        log.warning("miniature impossible : %s", e)
        plan["_miniature_note"] = f"⚠ miniature non faite ({type(e).__name__})"
    write_report(outd, plan, segs, chosen, sents, info, total, lang, opts, att, chap_times, ai, lot_info, qc, pause_stats,
                 kw_info, rythme_info, brand=brand, press_info=press_info, voice_info=voice_info, audio_note=audio_note)
    return 0


def _controle_final(outd, sujet, paroles, exclus, ai) -> list:
    """Lignes de contrôle qualité ; écrit controle.md et, si un défaut est prouvé, bloque.flag. Jamais bloquant pour le montage."""
    if os.environ.get("CONTROLE_FINAL", "oui") == "non":
        return []
    try:
        from . import controle_final as CF
        ai = ai or AI()
        r = CF.controler(lambda q, img: ai.json(q, image=("image/jpeg", img)), outd / "montage-final.mp4", sujet, paroles, exclus)
        vv = outd / "montage-shorts-vertical.mp4"
        if vv.exists():
            r["bloquants"] += [f"version verticale : écran vide de {tc(a)} à {tc(b)}" for a, b in CF.ecrans_vides(vv, exclus)]
        txt = "\n".join(CF.texte(r))
        log.info("%s", txt)
        (outd / "controle.md").write_text(txt + "\n", encoding="utf-8")
        if r["bloquants"]:
            (outd / "bloque.flag").write_text("; ".join(r["bloquants"]), encoding="utf-8")
        return ([(False, "🛑 publication automatique bloquée : " + x) for x in r["bloquants"]]
                or ([] if not r["vues"] else [(True, f"contrôle final : {r['vues']} images regardées par l'IA, rien d'anormal")]))
    except Exception as e:  # noqa: BLE001
        log.warning("contrôle final impossible : %s", e)
        return []


def _prompt_miniature(outd, plan, sents, lang, ai) -> str:
    """Plus d'image créée ici (30/12/2026) : prompt-miniature.txt, à coller dans Gemini / ChatGPT / Grok."""
    from .prompt_miniature import fabriquer
    dit = " ".join(x["text"] for x in sents)
    titre = str(plan.get("title") or " ".join(dit.split()[:12]))
    r = fabriquer(lambda q: ai.json(q), titre, f"{plan.get('description') or plan.get('hook') or ''}\nCe qui est dit : {dit[:2800]}", lang == "ar")
    (outd / "prompt-miniature.txt").write_text(r["texte"], encoding="utf-8")
    return "à faire : copie le prompt de « prompt-miniature.txt » dans Gemini, puis pose l'image dans YouTube Studio"


def _search_detail(res: dict, soc_clips: list) -> str:
    """Ce que la recherche a vu, source par source (PLAN.md) : plus jamais « rien » sans explication."""
    clips = res.get("clips") or []
    yt = sum(1 for c in clips if is_youtube(c))
    parts = [f"vidéos : {len(clips)} (dont {yt} YouTube)"]
    soc = res.get("social") or {}
    parts.append(f"Telegram : {soc.get('telegram', '—')}")
    parts.append(f"Reddit : {soc.get('reddit', '—')}")
    if soc_clips:
        parts.append(f"{len(soc_clips)} vidéo(s) postée(s) sur Telegram/Reddit")
    parts.append(f"articles retenus : {len(res.get('articles') or [])}")
    if res.get("error"):
        parts.append(f"⚠ {res['error']}")
    return " · ".join(parts)


def claim_searches(plan, lot_info, inserts, orient, work, lang, ai, maxd, max_ins, pw, ph, pdir, n_max: int,
                   n_sents: int = 10 ** 6, src_dur: float = 0.0, light: bool = False) -> dict:
    """Une recherche Vid-o-presse-finder par affirmation (2 à la fois, budget total borné). Jamais bloquant :
    chaque affirmation finit avec un statut lisible (trouvé, rien, déjà couvert, temps écoulé, erreur)."""
    from concurrent.futures import ThreadPoolExecutor
    info = {"claims": [], "contre": [], "social": {}}
    placed = (lot_info or {}).get("placed") or {}
    covered = [x.get("after", -9) for x in placed.get("inserts", [])] + [x.get("s0", -9) for x in placed.get("articles", [])]
    todo = []
    for p in plan["press"][:max(0, n_max)]:
        it = {"p": p, "status": "", "video": False, "card": "", "found": (0, 0, 0)}
        info["claims"].append(it)
        if any(abs(p["after"] - c) <= 2 for c in covered):
            it["status"] = "déjà couvert par le lot Vid-o-presse-finder"
            continue
        todo.append(it)
    # budget proportionnel au nombre d'affirmations (3 recherches à la fois, ~12 min chacune), plafonné à 2 h 30
    budget_end = time.time() + min(150, 15 + 5.0 * len(todo)) * 60
    # garde-fou : le job GitHub est coupé net à 340 min (tout serait perdu). On garde toujours le temps du rendu
    # (~1,6 × la durée de la vidéo), du son, du contrôle et de l'envoi (25 min) : les recherches s'adaptent.
    try:
        t0_job = float(os.environ.get("JOB_T0") or 0)
    except ValueError:
        t0_job = 0.0
    if t0_job:
        job_end = t0_job + float(os.environ.get("MONTAGE_JOB_MINUTES", "340")) * 60
        reserve = (1.6 * src_dur / 60 + 25) * 60
        budget_end = min(budget_end, job_end - reserve)
    # téléchargements des extraits (après les recherches) : jamais sur le temps gardé pour finir le montage
    dl_end = (job_end - reserve) if t0_job else budget_end + 40 * 60
    left_min = (budget_end - time.time()) / 60
    if todo and left_min < 8:
        for it in todo:
            it["status"] = "⚠ sautée : vidéo longue, le temps restant est gardé pour finir le montage"
        info["time_note"] = f"recherches sautées ({left_min:.0f} min disponibles) pour que le montage finisse à temps"
        log.warning("Recherche par affirmation sautée : %s", info["time_note"])
        return info
    results = {}
    main_q = Path(os.environ.get("QF_QUOTA_FILE", "state/quota.json"))
    ai.save_quota()               # point de départ commun des recherches parallèles (refusionnées ensuite)
    qfiles = []

    def go(k_it):
        k, it = k_it
        if time.time() > budget_end - 4 * 60:
            return it, None
        left = (budget_end - time.time()) / 60
        qf = work / "press" / f"quota_{k}.json"
        try:
            qf.parent.mkdir(parents=True, exist_ok=True)
            if main_q.exists():
                qf.write_bytes(main_q.read_bytes())
            qfiles.append(qf)
        except OSError:
            qf = None
        return it, press_search(it["p"], lang, work, minutes=max(6.0, min(8.0 if light else 12.0, left - 3)),
                                quota_file=qf, light=light)
    with ThreadPoolExecutor(max_workers=3) as ex:
        for it, res in ex.map(go, enumerate(todo)):
            results[id(it)] = res
    try:   # quotas consommés par chaque recherche → état commun (les clés épuisées ne seront pas réessayées)
        from quote_finder import quota as Q
        merged = Q.merge(main_q, [f for f in qfiles if f.exists()])
        st = Q.state()
        st.data = merged.data
        st.save()
    except Exception as e:  # noqa: BLE001
        log.warning("état des quotas des recherches non fusionné : %s", e)
    used = set()
    _vus_cartes = set()        # une même carte (lien / titre) n'apparaît qu'une fois dans tout le montage
    for k, it in enumerate(todo):
        p, res = it["p"], results.get(id(it))
        if res is None:
            it["status"] = "⚠ non cherchée : temps gardé pour finir le montage (les plus importantes passent d'abord)"
            continue
        for key, v in (res.get("social") or {}).items():
            if key in ("telegram", "reddit") and (key not in info["social"] or str(v).startswith("⚠")):
                info["social"][key] = v
        arts = sorted(res.get("articles") or [], key=lambda r: -_num(r.get("autorite")))
        posts = res.get("posts") or []
        info["contre"] += [dict(a, claim=p) for a in arts if (a.get("position") or "") == "contre"]
        info["contre"] += [dict(x, claim=p) for x in posts if x.get("position") == "contre"]
        arts = [a for a in arts if (a.get("position") or "") != "contre" and a.get("titre")]
        posts = [x for x in posts if x.get("position") != "contre"]
        # 🧹 26/12/2026 : rien à l'écran qui ne soit ni dans la langue de la vidéo, ni sur le sujet, ni déjà montré
        from .filtre_presse import ok as _ok, mots_cles as _mc, cle_carte as _cle
        _cles = _mc(p.get("target", ""), p.get("claim", ""), p.get("text", ""), p.get("query", ""))
        def _garde(lst, quoi):
            out_ = []
            for x_ in lst:
                k_ = _cle(x_)
                if k_ and k_ in _vus_cartes:
                    continue
                g_, why_ = _ok(" ".join(str(x_.get(f) or "") for f in ("titre", "texte")), lang, _cles)
                if not g_:
                    log.info("  %s écarté (%s) : %s", quoi, why_, str(x_.get("titre") or "")[:80])
                    continue
                out_.append(x_)
            return out_
        arts, posts = _garde(arts, "article"), _garde(posts, "message")
        if res.get("clips"):   # extraits vidéo : sur le sujet (titre / phrase citée), la langue peut différer (sous-titrés)
            res["clips"] = [c_ for c_ in res["clips"] if _ok(" ".join(str(c_.get(f) or "") for f in ("title", "quote", "text")), "", _cles)[0]
                            or not _cles]
        info.setdefault("messages", []).extend(dict(x, claim=p) for x in posts if x.get("social") == "telegram")
        soc_clips = social_clips(posts)
        it["found"] = (len(res.get("clips") or []), len(arts), len(posts))
        it["detail"] = _search_detail(res, soc_clips)
        info.setdefault("clips_pool", []).extend((res.get("clips") or []) + soc_clips)
        if res.get("error") and not any(it["found"]):
            it["status"] = f"⚠ {res['error']}"
            continue
        n_other = sum(1 for i in inserts if not (i.get("attachment") or i.get("kw") is not None))
        if time.time() > dl_end and (res.get("clips") or soc_clips):
            it["detail"] += " ; extraits non téléchargés : temps gardé pour finir le montage"
        elif n_other < max_ins and (res.get("clips") or soc_clips):
            asset = press_clip(res, orient, work, k, lang, ai, maxd, used) if res.get("clips") else None
            if not asset and soc_clips:   # YouTube bloqué : vidéo postée sur Telegram / Reddit (téléchargeable)
                asset = clip_insert(soc_clips[:3], orient, work, f"soc{k}", lang, ai, maxd, used)
                if not asset:
                    it["detail"] += " ; vidéos Telegram/Reddit essayées mais non téléchargées"
            elif not asset:
                it["detail"] += " ; extraits vidéo trouvés mais aucun téléchargeable depuis GitHub (YouTube bloque)"
            if asset:
                cr = asset["credit"]
                asset["source"] = f"{cr.get('title')} — {cr.get('source')} ({cr.get('url')})"
                inserts.append({"after": p["after"], "asset": asset})
                it["video"] = True
        # cartes : tous les articles solides (presse d'abord, puis Telegram / Reddit), chacun sur sa propre phrase,
        # à partir du moment où tu en parles ; le placement final écarte ce qui se chevaucherait
        taken_s = {v_.get("s0") for v_ in plan["visuals"]}
        s_free = [x for x in range(max(0, min(p.get("s0", p["after"]), p["after"])), min(n_sents, p["after"] + 4))
                  if x not in taken_s]
        cards_ = (arts + posts)[:min(4, len(s_free))]
        info.setdefault("spare", []).extend((arts + posts)[len(cards_):])
        _vus_cartes.update(_cle(x_) for x_ in arts + posts)
        names = []
        for j_, card in enumerate(cards_):
            s0 = s_free[j_]
            img = og_image(card.get("url", ""), work / "web" / f"og_c{k}_{j_}")
            data = {"source": card.get("source") or card.get("domaine", ""), "date": _fmt_date(card.get("date", "")),
                    "headline": card["titre"], "domain": card.get("domaine", ""), "image": open_image(img) if img else None}
            v = {"kind": "article", "s0": s0, "s1": s0, "trigger": "", "priority": 1,
                 "label": card["titre"][:60], "source": f"{card.get('source')} — {card.get('url')}"}
            try:
                v["asset"] = render_panel("article", pw, ph, data, pdir, f"artc{k}_{j_}")
                plan["visuals"].append(v)
                names.append(card.get("source") or "")
            except Exception as e:  # noqa: BLE001
                log.warning("carte abandonnée : %s", e)
        it["card"] = ", ".join(n_ for n_ in names if n_)
        it["status"] = ("✅ " + " + ".join(x for x in (("extrait vidéo" if it["video"] else ""),
                                                         (f"{len(names)} carte(s) ({it['card']})" if names else "")) if x)
                        if (it["video"] or names) else "rien de solide trouvé")
    log.info("Recherche par affirmation : %d affirmation(s), %d avec un extrait ou une carte, %d élément(s) contraires",
             len(info["claims"]), sum(1 for i in info["claims"] if i["status"].startswith("✅")), len(info["contre"]))
    return info


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _vertical_version(segs, sub_fn, brand, aud, vsrc, vinfo, face, work, outd, fonts, lang, decor=None) -> str:
    """Même montage (coupes, cartes, extraits, son) rendu en 1080x1920 : output/montage-shorts-vertical.mp4."""
    from . import chaine as K
    from . import render as R
    t0 = time.time()
    # place disque : les morceaux du rendu horizontal (déjà assemblé dans le montage final) ne servent plus
    shutil.rmtree(work / "segments", ignore_errors=True)
    (work / "video.mp4").unlink(missing_ok=True)
    sub_v, _ = sub_fn("v", main_=False)
    ass_v = (work / "textes_v.ass").resolve()
    ass_v.write_text(sub_v.text(), encoding="utf-8")
    bv = None
    if brand.get("profil") and brand.get("bug"):
        try:
            b2 = K.prepare(brand["profil"], "v", work / "chaine_v")
            bv = brand_check(b2, work / "chaine_v")
        except Exception as e:  # noqa: BLE001
            log.warning("logo de la version verticale : %s", e)
    old_brand, old_fails = R.BRAND, list(R.BRAND_FAILS)
    old_op, old_ins = list(R.OPENER_NOTES), list(R.INSERT_NOTES)
    R.BRAND = bv
    R.BRAND_FAILS.clear()
    try:
        wv = (work / "vertical").resolve()
        wv.mkdir(parents=True, exist_ok=True)
        ctx_v = Ctx(Path(vsrc).resolve(), vinfo, face, "v", wv, ass_v, fonts)
        ctx_v.decor = None   # version verticale (Shorts) : le logo serait coupé au bord → sans décor
        vid_v = render_video(segs, ctx_v, wv / "video_v.mp4", workers=int(os.environ.get("MONTAGE_WORKERS", "2")))
        tag = ""
        if bv and bv.get("bug") and len(R.BRAND_FAILS) < len(segs):
            tag = f"montage-lv-final;logo=v-haut-droite;chaine={(brand.get('profil') or {}).get('code', '')};langue={lang}"
        out = mux(vid_v, aud, outd / "montage-shorts-vertical.mp4", comment=tag)
    finally:
        R.BRAND = old_brand
        R.BRAND_FAILS[:] = old_fails
        R.OPENER_NOTES[:], R.INSERT_NOTES[:] = old_op, old_ins
    shutil.rmtree(work / "vertical" / "segments", ignore_errors=True)
    return (f"version verticale pour les Shorts prête ({out.name}, rendue en {(time.time() - t0) / 60:.0f} min) : "
            "mêmes coupes, cartes sous toi, rien de coupé")


def brand_check(brand: dict, work: Path) -> dict | None:
    """Essai éclair du logo avec ffmpeg avant le vrai rendu : s'il échoue, montage sans logo (et c'est écrit)."""
    if not (brand.get("bug") or brand.get("end")):
        return None
    from .util import run
    try:
        work.mkdir(parents=True, exist_ok=True)
        for k in ("bug", "end"):
            if brand.get(k):
                run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=0.2", "-loop", "1", "-t", "0.2", "-i",
                     brand[k], "-filter_complex", "[0:v][1:v]overlay=10:10:format=auto,format=yuv420p[o]", "-map", "[o]",
                     "-frames:v", "2", str(work / f"essai_{k}.mp4")], timeout=60)
        return brand
    except Exception as e:  # noqa: BLE001
        brand["notes"].append(f"⚠ logo refusé par ffmpeg ({str(e)[-160:]}) : montage sans logo")
        return None


def keyword_inserts(ai, words, sents, att, inserts, tr, quiet, orient, work, lang, maxd, avoid=None,
                    label_for=None) -> dict:
    from .keywords import choose, find_occurrences, pause_after
    from .pauses import merge
    occ = find_occurrences(words)
    vids = [x for x in att if x["kind"] == "video"]
    by_id = {x["id"]: x for x in att}
    info = {"items": [], "videos": len(vids)}
    log.info("Mots-clés : %d annonce(s) « écoutez… » trouvée(s), %d vidéo(s) jointe(s)", len(occ), len(vids))
    if not occ:
        return info
    sil = merge(tr.get("silences") or [], quiet)
    # 1) instant d'insertion de chaque annonce (vrai silence juste après)
    real = []
    for o in occ:
        o["at"] = pause_after(words, sil, o["w1"], o.get("wait", 8.0))
        nxt = " ".join(w["w"] for w in words[o["w1"] + 1:o["w1"] + 6])
        if o["at"] is None and o.get("short", o["phrase"].endswith("ça")):
            # « écoutez ça va changer… » : tu continues ta phrase, ce n'est pas une annonce d'extrait
            info.setdefault("ignored", []).append({"t0": o["t0"], "text": f"{o['phrase']} {nxt}"})
            continue
        real.append(o)
    occ = real
    # 2) passage choisi (IA + vérification) uniquement pour les vraies annonces
    picks = {p["n"]: p for p in choose(ai, [o for o in occ if o["at"] is not None], words, vids, lang, maxd,
                                       avoid=avoid or [])} if vids else {}
    idx = [n for n, o in enumerate(occ) if o["at"] is not None]
    picks = {idx[k]: p for k, p in picks.items() if k < len(idx)}
    for n, o in enumerate(occ):
        item = {"n": n, "phrase": o["phrase"], "t0": o["t0"], "t1": o["t1"], "inserted": False}
        info["items"].append(item)
        t = o["at"]
        if t is not None:
            item["pending_t"], item["w1"] = t, o["w1"]      # repli possible : extrait trouvé par le Finder / la presse
        if not vids:
            item["why"] = "aucune vidéo jointe (release ou Drive)"
            continue
        if t is None:
            item["why"] = (f"tu enchaînes sans pause pendant {o.get('wait', 8.0):.0f} s après la phrase : pas d'insertion "
                           f"(pour ne pas te couper)")
            continue
        p = picks.get(n)
        if not p:
            item["why"] = ("aucun passage libre et cohérent dans les vidéos jointes (un passage n'est jamais montré deux "
                           "fois : ajoute plus de vidéos dans montage-joints)")
            continue
        x = by_id[p["video"]]
        asset = prepare_insert(Path(x["path"]), p["a"], p["b"], orient, work, f"insert_kw{n}", lang, ai,
                               x.get("sentences") or None, x.get("lang"))
        if not asset:
            item["why"] = "passage illisible"
            continue
        asset["credit"] = {"label": label_for(x, p["a"], p["b"]) if label_for else (x.get("label") or _pretty(x["name"]))}
        asset["source"] = f"MOT-CLÉ « {o['phrase']} » — pièce jointe « {x['name']} » ({tc(p['a'])} → {tc(p['b'])})"
        s_i = next((s["i"] for s in sents if s["w0"] <= o["w1"] <= s["w1"]), 0)
        inserts.append({"after": s_i, "asset": asset, "attachment": x["id"], "clip": (p["a"], p["b"]), "forced_t": t,
                        "kw": n})
        item.update(inserted=True, at=t, video=x["name"], a=p["a"], b=p["b"], why=p.get("why", ""),
                    check=p.get("check"), confidence=p.get("confidence"))
    # les autres insertions de tes vidéos qui reprendraient le même passage sont retirées (pas de doublon)
    kw = [i for i in inserts if i.get("kw") is not None]
    keep = []
    for i in inserts:
        if i.get("kw") is None and i.get("clip") and any(
                i.get("attachment") == k["attachment"] and
                min(i["clip"][1], k["clip"][1]) - max(i["clip"][0], k["clip"][0]) >
                0.3 * min(i["clip"][1] - i["clip"][0], k["clip"][1] - k["clip"][0]) for k in kw):
            log.info("insertion « %s » retirée : même passage qu'un mot-clé", i["asset"].get("source"))
            continue
        keep.append(i)
    inserts[:] = keep
    log.info("Mots-clés : %d extrait(s) prêt(s) sur %d annonce(s) (%d « écoutez ça… » ignoré(s) : phrase qui continue)",
             len(kw), len(occ), len(info.get("ignored") or []))
    return info


KW_PRESS = """Montage d'une vidéo face caméra (langue « {lang} »). À chaque ANNONCE ci-dessous, l'auteur dit « écoutez ça »
(ou équivalent) : juste après, on doit faire entendre la déclaration qu'il annonce. Ses vidéos jointes n'ont rien de
cohérent : choisis parmi les DÉCLARATIONS TROUVÉES (presse, chaînes officielles) celle qui correspond EXACTEMENT à ce
qu'il annonce (même personne, même propos, même sujet). Jamais une déclaration seulement « dans le thème ».

ANNONCES :
{items}

DÉCLARATIONS TROUVÉES :
{clips}

Une déclaration ne sert qu'une fois. Rien de vraiment cohérent → liste vide pour cette annonce.
Réponds en JSON : {{"picks": [{{"n": numéro d'annonce, "clips": [numéros par ordre de préférence, 3 au plus],
"why": "le lien, en une phrase"}}]}}"""

KW_PRESS_CHECK = """Vérification indépendante (langue « {lang} »). L'auteur annonce « {phrase} » ; on fait entendre la
déclaration ci-dessous. Est-ce bien CE QU'IL ANNONCE (même personne / même propos) ?
AVANT l'annonce : « {before} »
APRÈS : « {after} »
DÉCLARATION : {who} — « {quote} »
Réponds en JSON : {{"ok": true/false, "score": 0 à 10, "reason": "une phrase",
"quote": "la déclaration, FIDÈLE, traduite en « {lang} » si besoin, 12 à 40 mots"}}"""


def kw_press_fallback(ai, words, sents, kw_info, inserts, pool, orient, work, lang, maxd) -> None:
    """« écoutez ça » sans passage de tes vidéos jointes → déclaration trouvée par le Finder / la recherche par
    affirmation, choisie par l'IA PUIS vérifiée par une 2e lecture. Téléchargement impossible → candidat suivant.
    Rien de cohérent → l'annonce reste sans extrait (et PLAN.md / le contrôle qualité le disent)."""
    from .keywords import _ctx
    pend = [it for it in kw_info["items"] if not it["inserted"] and it.get("pending_t") is not None]
    if not pend or not ai or not getattr(ai, "ok", False):
        return
    seen, clips = set(), []
    taken = {str((i.get("asset") or {}).get("credit", {}).get("url") or "") for i in inserts}
    for c in pool:
        key = (c.get("source_url"), round(float(c.get("start") or 0)))
        if c.get("source_url") and c.get("verdict") != "denial" and key not in seen and c.get("source_url") not in taken:
            seen.add(key)
            clips.append(c)
    clips = clips[:40]
    if not clips:
        return
    items_txt = []
    for it in pend:
        bef, aft = _ctx(words, max(0, it["w1"] - 60), it["w1"], 90, 40)
        items_txt.append(f"[{it['n']}] AVANT : … {bef}\n    APRÈS : {aft} …")
    clips_txt = "\n".join(f"[{k}] {c.get('speaker') or '?'} — {c.get('channel') or c.get('platform') or ''} : "
                           f"« {(c.get('quote') or '')[:300]} »" for k, c in enumerate(clips))
    j = ai.json(KW_PRESS.format(lang=lang, items="\n".join(items_txt), clips=clips_txt))
    picks = (j or {}).get("picks") if isinstance(j, dict) else None
    if not isinstance(picks, list):
        return
    by_n = {it["n"]: it for it in pend}
    used: set = set()
    used_k: set = set()
    # garde-fou temps : au plus 20 min pour ce repli, et jamais sur le temps gardé pour finir le montage
    end_t = time.time() + 20 * 60
    try:
        t0_job = float(os.environ.get("JOB_T0") or 0)
    except ValueError:
        t0_job = 0.0
    if t0_job:
        end_t = min(end_t, t0_job + float(os.environ.get("MONTAGE_JOB_MINUTES", "340")) * 60 - 100 * 60)
    for p in picks:
        if not isinstance(p, dict):   # réponse IA mal formée : élément ignoré
            continue
        if time.time() > end_t:
            for it in pend:
                if not it["inserted"]:
                    it["why"] = (it.get("why") or "") + " ; repli par la presse non tenté : temps gardé pour finir le montage"
            log.warning("repli « écoutez ça » interrompu : temps gardé pour finir le montage")
            break
        try:
            it = by_n.get(int(p.get("n")))
        except (TypeError, ValueError):
            continue
        if not it or it["inserted"]:
            continue
        cands = []
        for k in p.get("clips") or []:
            try:
                k = int(k)
            except (TypeError, ValueError):
                continue
            if 0 <= k < len(clips) and k not in used_k:
                cands.append(k)
        cands = cands[:3]
        cands.sort(key=lambda k_: is_youtube(clips[k_]))   # à pertinence vérifiée égale : téléchargeables d'abord
        verified = []
        for k in cands:
            c = clips[k]
            bef, aft = _ctx(words, max(0, it["w1"] - 60), it["w1"], 90, 40)
            ck = ai.json(KW_PRESS_CHECK.format(lang=lang, phrase=it["phrase"], before=bef, after=aft,
                                               who=f"{c.get('speaker') or '?'} ({c.get('channel') or ''})",
                                               quote=(c.get("quote") or "")[:500]))
            if not (isinstance(ck, dict) and ck.get("ok")):
                it.setdefault("press_refused", []).append(str((ck or {}).get("reason") or "vérification négative")[:120]
                                                          if isinstance(ck, dict) else "vérification indisponible")
                continue
            verified.append((k, c, ck))
            asset = clip_insert([c], orient, work, f"kwp{it['n']}_{k}", lang, ai, maxd, used)
            if not asset:
                it.setdefault("press_refused", []).append("vidéo non téléchargeable")
                continue
            cr = asset.get("credit") or {}
            asset["source"] = (f"MOT-CLÉ « {it['phrase']} » — déclaration trouvée : {cr.get('title')} — "
                               f"{cr.get('source')} ({cr.get('url')})")
            s_i = next((x["i"] for x in sents if x["w0"] <= it["w1"] <= x["w1"]), 0)
            inserts.append({"after": s_i, "asset": asset, "forced_t": it["pending_t"], "kw": it["n"]})
            used_k.add(k)
            it.update(inserted=True, at=it["pending_t"], video=f"{c.get('speaker') or 'déclaration'} — "
                      f"{c.get('channel') or c.get('platform') or ''}", a=float(c.get("start") or 0),
                      b=float(c.get("end") or 0), why=str(p.get("why") or "")[:200],
                      check={"ok": True, "score": ck.get("score"), "reason": str(ck.get("reason") or "")[:200]},
                      press=True)
            log.info("Mot-clé « %s » : déclaration trouvée insérée (%s)", it["phrase"], it["video"])
            break
        if not it["inserted"] and verified and time.time() < end_t:
            # cas extrême : la bonne déclaration existe mais aucune vidéo ne se télécharge → la VRAIE citation en carte
            k, c, ck = verified[0]
            quote = str(ck.get("quote") or c.get("quote") or "").strip()
            ws = quote.split()
            quote = " ".join(ws[:45]) + ("…" if len(ws) > 45 else "")
            pw_, ph_ = C.GEOM[orient]["left"]["panel"][2:]
            asset = quote_card_insert(c, quote, orient, work, f"kwq{it['n']}", lang, pw_, ph_) if quote else None
            if asset:
                asset["source"] = (f"MOT-CLÉ « {it['phrase']} » — CARTE CITATION (vidéo non téléchargeable) : "
                                   f"{c.get('speaker') or '?'} — {c.get('channel') or ''} ({c.get('source_url')})")
                s_i = next((x["i"] for x in sents if x["w0"] <= it["w1"] <= x["w1"]), 0)
                inserts.append({"after": s_i, "asset": asset, "forced_t": it["pending_t"], "kw": it["n"]})
                used_k.add(k)
                it.update(inserted=True, at=it["pending_t"], video=f"carte citation : {c.get('speaker') or 'déclaration'}"
                          f" — {c.get('channel') or ''}", a=float(c.get("start") or 0), b=float(c.get("end") or 0),
                          why=str(p.get("why") or "")[:200] + " (vidéo non téléchargeable : citation réelle en carte)",
                          check={"ok": True, "score": ck.get("score"), "reason": str(ck.get("reason") or "")[:200]},
                          press=True)
                log.info("Mot-clé « %s » : vidéo bloquée → citation réelle en carte (%s)", it["phrase"], it["video"])
        if not it["inserted"] and it.get("press_refused"):
            it["why"] = (it.get("why") or "") + " ; déclarations trouvées essayées mais refusées (" + \
                "; ".join(it["press_refused"][:2]) + ")"


KW_CARD = """Montage d'une vidéo face caméra (langue « {lang} »). L'auteur dit « {phrase} » pour annoncer quelque chose,
mais aucun extrait vidéo n'est disponible : on montre une CARTE à la place. Contexte :
AVANT : … {before}
APRÈS : {after} …
Photos jointes par l'auteur (id — description) :
{photos}
Réponds en JSON : {{"photo": "id d'une photo jointe qui montre EXACTEMENT la personne / la chose annoncée, sinon vide",
"sujet": "la personne ou la chose annoncée, en titre d'article Wikipédia si possible (ex : Donald Trump), sinon vide",
"titre": "2 à 6 mots (qui parle / de quoi)",
"texte": "12 à 30 mots en « {lang} » : ce qui est annoncé, d'après les mots de l'auteur uniquement ; JAMAIS de citation
inventée, pas de guillemets si l'auteur ne cite pas mot pour mot"}}"""


def kw_card_fallback(ai, words, sents, kw_info, inserts, att, plan, orient, work, lang, wiki=True) -> None:
    """« écoutez ça » sans extrait vidéo (aucune vidéo jointe, rien de cohérent, presse indisponible) : une carte est
    insérée au même endroit, pendant ton silence. Ordre : ta photo jointe qui correspond → photo libre Wikimedia du
    sujet → carte texte seule. Le texte reprend ce que TU dis (aucune citation inventée)."""
    from .assets import card_insert
    from .keywords import _ctx
    pend = [it for it in kw_info["items"] if not it["inserted"] and it.get("pending_t") is not None]
    if not pend:
        return
    photos = [x for x in att if x["kind"] == "image"]
    by_id = {x["id"]: x for x in photos}
    taken = plan.setdefault("_kw_photos", [])
    pw_, ph_ = C.GEOM[orient]["left"]["panel"][2:]
    for it in pend:
        bef, aft = _ctx(words, max(0, it["w1"] - 60), it["w1"], 60, 45)
        j = None
        if ai and getattr(ai, "ok", False):
            ph_txt = "\n".join(f'- "{x["id"]}" — {x.get("label") or _pretty(x["name"])}'
                               for x in photos if x["id"] not in taken) or "(aucune)"
            try:
                j = ai.json(KW_CARD.format(lang=lang, phrase=it["phrase"], before=bef, after=aft, photos=ph_txt))
            except Exception as e:  # noqa: BLE001
                log.warning("carte « écoutez ça » : IA indisponible (%s)", e)
        j = j if isinstance(j, dict) else {}
        texte = " ".join(str(j.get("texte") or "").split()[:34])
        if not texte:   # sans IA : tes propres mots juste après l'annonce
            ws = aft.split()
            texte = " ".join(ws[:26]) + ("…" if len(ws) > 26 else "")
        if not texte:
            it["why"] = (it.get("why") or "") + " ; carte impossible : rien à écrire"
            continue
        titre = str(j.get("titre") or "").strip()[:60]
        img_p, how, pid = None, "carte texte", None
        x = by_id.get(str(j.get("photo") or "").strip())
        if x and x["id"] not in taken:
            img_p, pid, how = x["path"], x["id"], f"ta photo « {x['name']} »"
        elif wiki and str(j.get("sujet") or "").strip():
            w_ = wiki_image(str(j["sujet"]).strip(), [lang, "en"], work / "web" / f"kwcard_wiki{it['n']}")
            if w_:
                img_p, how = w_["path"], f"photo de presse « {w_['title']} » ({w_['credit']})"
                titre = titre or str(j["sujet"]).strip()
        asset = card_insert(texte, titre, "", img_p, orient, work, f"kwcard{it['n']}", pw_, ph_,
                            {"speaker": titre, "label": "", "url": "", "title": titre, "source": ""}, lang)
        if not asset:
            it["why"] = (it.get("why") or "") + " ; carte impossible (rendu)"
            continue
        asset["source"] = f"MOT-CLÉ « {it['phrase']} » — CARTE ({how}) : {texte[:80]}"
        s_i = next((s["i"] for s in sents if s["w0"] <= it["w1"] <= s["w1"]), 0)
        inserts.append({"after": s_i, "asset": asset, "forced_t": it["pending_t"], "kw": it["n"], "kw_card": True})
        if pid:
            taken.append(pid)   # ta photo est montée ici : pas une 2e fois par le rythme
        old = (it.get("why") or "").strip(" ;")
        it.update(inserted=True, at=it["pending_t"], video=f"carte ({how})", a=0.0, b=0.0, card_kw=True,
                  why=f"pas d'extrait vidéo ({old or 'aucun passage'}) → carte à la place")
        log.info("Mot-clé « %s » : carte insérée (%s)", it["phrase"], how)



NOM_DIT = """Passage d'une vidéo (langue « {lang} ») :
« {passage} »
Le montage veut afficher la photo de « {nom} »{role}. Est-ce EXACTEMENT la personne dont parle l'orateur ici ?
Attention aux homonymes : même nom de famille mais AUTRE prénom = autre personne (ex. on dit « أيمن مرسي », ce n'est PAS
« محمد مرسي »). Une personnalité appelée seulement par son nom connu (« السيسي », « Macron ») compte comme citée.
Réponds en JSON : {{"ok": true}} ou {{"ok": false, "nom_dit": "le nom complet tel que prononcé, ou vide"}}"""


def nom_dit(v: dict, sents: list, ai, lang: str) -> bool:
    """Visuel « personne » : la personne affichée doit être CELLE que tu nommes (jamais une célébrité au même nom de
    famille). Tous les mots du nom présents près du passage → OK. Sinon l'IA tranche ; si tu parlais d'un autre
    (ex. « أيمن مرسي » au lieu de « محمد مرسي »), le visuel cherche CE nom-là (souvent un particulier : pas de photo,
    rien d'affiché plutôt qu'un faux)."""
    from .util import norm as _nrm
    nom = str(v.get("query") or v.get("label") or "").strip()
    if not nom or not sents:
        return True
    s0, s1 = int(v.get("s0") or 0), int(v.get("s1") or v.get("s0") or 0)
    win = [s_ for s_ in sents if s0 - 2 <= s_["i"] <= s1 + 2] or sents
    passage = " ".join(s_["text"] for s_ in win)
    mots = set(_nrm(passage).split())
    sans_al = lambda w: w[2:] if w.startswith("ال") and len(w) > 4 else w
    mots |= {sans_al(w) for w in mots}
    for cand in (nom, str(v.get("label") or "")):
        toks = [t for t in _nrm(cand).split() if len(t) > 1]
        latin_c, latin_p = bool(re.search(r"[a-z]", " ".join(toks))), bool(re.search(r"[a-z]", " ".join(mots)))
        if toks and latin_c == latin_p:
            if all(t in mots or sans_al(t) in mots for t in toks):
                return True
            break
    else:
        return True        # nom écrit dans une autre écriture que ta parole : contrôle impossible, on garde
    if not (ai and getattr(ai, "ok", False)):
        return True
    try:
        j = ai.json(NOM_DIT.format(lang=lang, passage=passage[:1500], nom=nom,
                                   role=f" ({v['sublabel']})" if v.get("sublabel") else ""))
    except Exception:  # noqa: BLE001
        return True
    if not isinstance(j, dict) or j.get("ok") is not False:
        return True
    autre = str(j.get("nom_dit") or "").strip()
    if autre and _nrm(autre) != _nrm(nom):
        log.info("  visuel personne : « %s » → tu parles de « %s » (photo cherchée pour ce nom)", nom, autre)
        v["query"] = v["label"] = autre
        v["sublabel"] = v.get("sublabel") or ""
        return True
    log.info("  visuel personne « %s » retiré : ce n'est pas la personne dont tu parles", nom)
    return False

OPENER_PROMPT = """Une vidéo face caméra (langue « {lang} ») doit commencer par une OUVERTURE CHOC : le passage le plus
fort, le plus choquant ou le plus saisissant d'une des vidéos jointes ci-dessous (phrase qui choque, chiffre terrible,
aveu, accusation, moment d'émotion), compréhensible seul, qui donne envie de rester. Sujet de la vidéo : {hook}

{videos}

Choisis UN passage de 4 à 12 secondes, qui commence et finit sur une phrase complète.
Réponds en JSON : {{"video": "id", "start": secondes, "end": secondes, "why": "pourquoi c'est le plus fort"}}."""


FOUND_OPENER_PROMPT = """Une vidéo face caméra (langue « {lang} ») doit commencer par une OUVERTURE CHOC : la déclaration la
plus forte, la plus choquante ou la plus saisissante parmi les déclarations vidéo ci-dessous (trouvées par une recherche
sur le sujet), compréhensible seule, EN RAPPORT DIRECT avec le sujet, qui donne envie de rester.
Sujet de la vidéo : {hook}

{clips}

Classe au plus 4 déclarations, de la plus forte à la moins forte, en n'en gardant AUCUNE hors sujet (liste vide si rien
ne convient). Réponds en JSON : {{"order": [numéros], "why": "pourquoi la 1re est la plus forte"}}."""


def pick_found_opener(ai, pool: list, inserts: list, lang: str, orient: str, work: Path, hook: str):
    """Ouverture choc sans vidéo jointe : déclaration vidéo trouvée (lot Finder / recherche), réellement téléchargée.
    Renvoie (extrait prêt ou None, phrase pour PLAN.md). Jamais deux fois la même vidéo que les extraits déjà placés."""
    if not pool:
        return None, "pas d'ouverture choc : aucune vidéo jointe et aucune déclaration vidéo trouvée par la recherche"
    taken = {((i.get("asset") or {}).get("credit") or {}).get("url") for i in inserts}
    seen, cands = set(), []
    for c in pool:
        url, q = c.get("source_url"), (c.get("quote") or "").strip()
        try:
            ln = float(c.get("out", c.get("end", 0))) - float(c.get("in", c.get("start", 0)))
        except (TypeError, ValueError):
            continue
        if not url or not q or ln < 3 or url in taken or (url, round(float(c.get("start", 0) or 0))) in seen:
            continue
        seen.add((url, round(float(c.get("start", 0) or 0))))
        cands.append(c)
    if not cands:
        return None, "pas d'ouverture choc : aucune déclaration vidéo utilisable (déjà placées ou sans citation)"
    cands = cands[:40]
    order, why = [], ""
    if ai and getattr(ai, "ok", False):
        txt = "\n".join(f'{k}. {c.get("speaker") or "?"} ({c.get("channel") or c.get("platform") or "?"}) : '
                        f'« {" ".join((c.get("quote") or "").split()[:45])} »' for k, c in enumerate(cands))
        j = ai.json(FOUND_OPENER_PROMPT.format(lang=lang, hook=hook or "(voir les déclarations)", clips=txt))
        if isinstance(j, dict):
            for v in j.get("order") or []:
                try:
                    k = int(v)
                except (TypeError, ValueError):
                    continue
                if 0 <= k < len(cands) and k not in order:
                    order.append(k)
            why = str(j.get("why") or "")
        if not order:
            return None, "pas d'ouverture choc : aucune déclaration trouvée assez forte et en rapport avec ton sujet"
    else:
        order = [0]
    t_end = time.time() + 8 * 60                       # garde-fou : jamais plus de 8 min pour l'ouverture
    try:                                               # … ni sur le temps gardé pour finir le montage (rendu, envoi)
        t0_job = float(os.environ.get("JOB_T0") or 0)
    except ValueError:
        t0_job = 0.0
    if t0_job:
        t_end = min(t_end, t0_job + float(os.environ.get("MONTAGE_JOB_MINUTES", "340")) * 60 - 100 * 60)
        if time.time() > t_end:
            return None, "pas d'ouverture choc : temps gardé pour finir le montage"
    for n, k in enumerate(order[:4]):
        if time.time() > t_end:
            break
        c = cands[k]
        asset = clip_insert([c], orient, work, f"opener{n}", lang, ai, 12.0, set())
        if asset:
            cr = asset.get("credit") or {}
            asset["opener_found"] = True
            asset["source"] = (f"OUVERTURE CHOC — vidéo trouvée — {cr.get('title') or ''} — {cr.get('source') or ''} "
                               f"({cr.get('url') or ''})" + (f" — {why}" if why and n == 0 else ""))
            log.info("Ouverture choc : déclaration trouvée %s", cr.get("url"))
            who = c.get("speaker") or cr.get("source") or "vidéo trouvée"
            return asset, f"ouverture choc : déclaration de {who} trouvée par la recherche ({cr.get('url') or ''})"
    return None, ("pas d'ouverture choc : les déclarations choisies n'ont pas pu être téléchargées "
                  "(vidéo bloquée ou indisponible)")


def pick_opener(ai, att: list, lang: str, orient: str, work: Path, hook: str, label_for=None):
    """Passage le plus choquant (4 à 12 s) des vidéos jointes, préparé comme un extrait inséré."""
    vids = [x for x in att if x["kind"] == "video" and x.get("duration", 0) >= 3]
    if not vids:
        return None
    pick = None
    if ai and ai.ok and any(x.get("sentences") for x in vids):
        txt = "\n".join(f'- id "{x["id"]}" « {x["name"]} » ({x["duration"]:.0f} s) : ' +
                        video_lines(x.get("sentences") or [], budget=max(2500, 16000 // max(1, len(vids))))
                        for x in vids)
        j = ai.json(OPENER_PROMPT.format(lang=lang, hook=hook or "(voir les vidéos)", videos=txt))
        if isinstance(j, dict):
            x = next((v for v in vids if v["id"] == str(j.get("video"))), None)
            try:
                a0, b0 = float(j.get("start")), float(j.get("end"))
            except (TypeError, ValueError):
                a0 = b0 = 0.0
            if x and b0 > a0:
                pick = (x, a0, b0, str(j.get("why") or ""))
    if pick is None:  # sans IA : le début du passage imposé, sinon le début de la vidéo jointe
        x = vids[0]
        a0 = (x.get("cut") or [0.0])[0]
        pick = (x, a0, a0 + 8.0, "")
    x, a0, b0 = pick[0], pick[1], pick[2]
    if a0 < (x.get("head_skip") or 0.0):         # ouverture choc : jamais le générique du début
        a0, b0 = x["head_skip"], max(b0 - a0 + x["head_skip"], x["head_skip"] + 6.0)
    s_ = x.get("sentences") or []
    a, b = choose_bounds(s_, a0, b0, 12.0, x["duration"]) if s_ else (max(0.0, a0), min(x["duration"], b0))
    b = min(b, a + 15.0)
    asset = prepare_insert(Path(x["path"]), a, b, orient, work, "insert_opener", lang, ai, s_ if s_ else None, x.get("lang"))
    if asset:
        asset["credit"] = {"label": label_for(x, a, b) if label_for else (x.get("label") or _pretty(x["name"]))}
        asset["attachment"], asset["clip"] = x["id"], (a, b)
        asset["source"] = f"OUVERTURE CHOC — pièce jointe « {x['name']} » ({tc(a)} → {tc(b)})" + \
            (f" — {pick[3]}" if pick[3] else "")
        log.info("Ouverture choc : %s de %.1f s à %.1f s", x["name"], a, b)
    return asset


def _pretty(name: str) -> str:
    """Nom de fichier lisible (« ministre_economie.jpg » → « Ministre economie ») ; vide si nom d'appareil photo."""
    s = re.sub(r"[_\-.]+", " ", re.sub(r"^\d{2}_", "", Path(name).stem)).strip()
    if not s or re.match(r"^(img|dsc|pxl|vid|photo|image|screenshot|capture|wa)?\s*[\d\s]+$", s, re.I) or len(s) > 40:
        return ""
    return s[:1].upper() + s[1:]


def _fmt_date(d: str) -> str:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", d or "")
    return f"{m.group(3)}/{m.group(2)}/{m.group(1)}" if m else (d or "")[:20]


def write_report(outd, plan, segs, chosen, sents, info, total, lang, opts, att, chap_times, ai, lot_info=None, qc=None,
                 pause_stats=None, kw_info=None, rythme_info=None, brand=None, press_info=None, voice_info=None,
                 audio_note=""):
    L = []
    qc = list(qc or [])
    # tes pièces jointes : chacune doit apparaître (sinon verdict ⚠, avec le nom et la raison)
    used_ = {c["v"].get("attachment") for c in chosen}
    for s_ in segs:
        if s_.kind == "insert":
            used_ |= {s_.insert.get("attachment"), (s_.insert.get("asset") or {}).get("attachment")}
    miss_ = [x for x in att if x["id"] not in used_]
    if miss_ and opts.get("mode") == "commentaire":   # voulu : la vidéo commentée garde sa place tout le temps
        qc.append((True, f"mode commentaire : {len(miss_)} autre(s) pièce(s) jointe(s) non posée(s) (voulu)"))
    elif miss_:
        qc.append((False, "pièce(s) jointe(s) absente(s) du montage : " + ", ".join(
            f"{x['name']} ({'aucun silence sûr pour l’insérer sans te couper' if x['kind'] == 'video' else 'pas de place à l’écran au moment prévu'})"
            for x in miss_[:8])))
    # logo manquant à l'écran = visible par le public → compte dans le verdict
    for n_ in (brand or {}).get("notes") or []:
        if n_.startswith("⚠") and "logo" in n_:
            qc.append((False, n_.lstrip("⚠ ")))
    bad0 = [m for ok, m in (qc or []) if not ok]
    # 1re ligne = le verdict (c'est elle que tu regardes avant de publier ; reprise dans le titre de la release)
    L.append("# ✅ PRÊT À PUBLIER" if qc and not bad0 else "# ⚠ À VÉRIFIER AVANT DE PUBLIER")
    L.append("> 📌 **Ton réflexe** : regarde cette 1re ligne. **✅** = tu peux publier sans tout revisionner. "
             "**⚠** = la ligne « Contrôle qualité » ci-dessous dit exactement quoi et à quel moment ; regarde ce passage "
             "avant de publier.\n")
    L.append(f"## Montage — {plan.get('title') or 'vidéo'}\n")
    if qc:
        bad = [m for ok, m in qc if not ok]
        L.append(("**Contrôle qualité : ✅ tout est bon** — " + " · ".join(m for _, m in qc)) if not bad else
                 ("**Contrôle qualité : ⚠ à vérifier** — " + " · ".join(bad)))
        L.append("")
    L.append(f"- Durée : {tc(info['duration'])} déposée → **{tc(total)}** montée "
             f"(silences : {opts['couper_silences']}) · langue : {lang} · format : {info['w']}x{info['h']}"
             + ("" if info.get("out_orient", "v" if info["h"] > info["w"] * 1.05 else "h")
                == ("v" if info["h"] > info["w"] * 1.05 else "h")
                else f" → montée en {'1080x1920 (vertical forcé)' if info['out_orient'] == 'v' else '1920x1080 (horizontal forcé)'}"))
    if pause_stats and pause_stats.get("cuts"):
        L.append(f"- Silences de plus de 2 s : {pause_stats['cuts']} raccourci(s), {pause_stats['gagne']:.0f} s gagnées — "
                 f"{pause_stats['zoom']} changement(s) de plan (tu n'avais pas bougé), {pause_stats['fondu']} fondu(s) "
                 f"doux, {pause_stats['page']} masquée(s) par l'arrivée d'un média ou d'un extrait")
    if plan.get("fallback"):
        L.append("- ⚠ IA indisponible : montage ZÉRO RISQUE (tes pièces jointes + cartes de tes chiffres clés et phrases fortes, "
                 "habillage, effets et transitions ; aucune photo ni extrait du web). "
                 "Vérifie les secrets GEMINI_API_KEYS / GROQ_API_KEYS.")
    try:
        for w in Path("input/warnings.txt").read_text(encoding="utf-8").splitlines():
            if w.strip():
                L.append(f"- ⚠ {w.strip()}")
    except OSError:
        pass
    if brand is not None:
        b_on = "logo permanent" + (" + grand logo de fin" if brand.get("end") else "") if brand.get("bug") else "sans logo"
        L.append(f"- 🎨 Habillage : {brand.get('why') or 'chaîne par défaut'} — {b_on}")
        for n_ in brand.get("notes") or []:
            L.append(f"  - {n_}")
    if audio_note:
        L.append(f"- 🎙 {audio_note}")
    if voice_info is not None:
        st = voice_info.get("stats") or {}
        L.append(f"- 🎬 Mise en scène par la voix : {voice_info['why']}"
                 + (f" → {st.get('serre', 0)} plan(s) serré(s), {st.get('moyen', 0)} moyen(s), {st.get('large', 0)} large(s), "
                    f"{st.get('punch', 0)} coupe(s) sur un ton qui monte" if voice_info.get("on") else ""))
    if plan.get("_opener_note"):
        L.append(f"- ⚡ {plan['_opener_note']}")
    if plan.get("hook"):
        h0 = sum(x.dur for x in segs[:2] if x.kind == "insert" and x.insert.get("opener"))
        L.append(f"- Accroche ({tc(h0)} → {tc(h0 + 3.5)}) : « {plan['hook']} »")
    if kw_info is not None:
        its = kw_info["items"]
        L.append(f"- Mots-clés « écoutez… » : {len(its)} annonce(s) dans ta vidéo → "
                 f"{sum(1 for i in its if i['inserted'])} extrait(s) inséré(s) juste après")
        for i in its:
            when = tc(out_time(segs, i["t0"]) or 0)
            if i["inserted"] and i.get("card_kw"):
                L.append(f"  - {when} « {i['phrase']} » → 🃏 {i['video']} (à {tc(i.get('out') or 0)}) : "
                         f"{i.get('why') or ''}")
            elif i["inserted"]:
                ck = i.get("check") or {}
                verif = (f" — vérifié ✅ ({ck.get('score')}/10)" if ck.get("ok") else
                         (f" — ⚠ cohérence douteuse : {ck.get('reason')}" if ck else " — non vérifié (IA indisponible)"))
                L.append(f"  - {when} « {i['phrase']} » → {i['video']} {tc(i['a'])} → {tc(i['b'])} (à {tc(i['out'])}) : "
                         f"{i.get('why') or ''}{verif}")
            else:
                L.append(f"  - {when} « {i['phrase']} » → ⚠ non inséré : {i['why']}")
        for g in kw_info.get("ignored") or []:
            L.append(f"  - {tc(out_time(segs, g['t0']) or 0)} « {g['text']}… » → ignoré : tu continues ta phrase, ce "
                     f"n'est pas une annonce d'extrait")
    if rythme_info is not None:
        ins_t = sorted(s.out0 for s in segs if s.kind == "insert" and not s.insert.get("opener"))
        first5 = sum(1 for t in ins_t if t < 300)
        L.append(f"- Rythme ({rythme_info['rule']}) : {len(ins_t)} extrait(s) vidéo au total, dont {first5} dans les "
                 f"5 premières minutes — ajoutés pour tenir le rythme : {len(rythme_info['added'])} extrait(s), "
                 f"{len(rythme_info.get('cards') or [])} article(s) / photo(s)")
        KIND_ = {"article": "article", "photo": "ta photo", "wiki": "photo libre"}
        for c_ in rythme_info.get("cards") or []:
            L.append(f"  - {tc(out_time(segs, c_['t']) or 0)} → {KIND_.get(c_['kind'], c_['kind'])} « {c_['label']} » : "
                     f"{c_['why']} — vérifié ✅ ({(c_.get('check') or {}).get('score')}/10)")
        for d_ in rythme_info.get("thinned") or []:
            L.append(f"  - retiré pour garder un rythme régulier ({d_['gap']:.0f} s après l'élément précédent) : "
                     f"{d_['label']}")
        if rythme_info.get("why"):
            L.append(f"  - ⚠ aucun extrait vidéo ajouté : {rythme_info['why']}")
        placed_t = {round(s.insert.get("forced_t") or -1, 2) for s in segs if s.kind == "insert" and s.insert.get("rythme")}
        for r in rythme_info["added"]:
            ok_ = round(r["t"], 2) in placed_t
            ck = r.get("check") or {}
            L.append(f"  - {tc(out_time(segs, r['t']) or 0)} → {r['video']} {tc(r['a'])} → {tc(r['b'])} : {r['why']}"
                     + (f" — vérifié ✅ ({ck.get('score')}/10)" if ck.get("ok") else "")
                     + ("" if ok_ else " — ⚠ refusé au montage (silence pas assez sûr)"))
        # trous fusionnés en plages qui ne se chevauchent pas (une ligne par plage, raisons regroupées)
        merged = []
        for h in sorted(rythme_info["holes"], key=lambda h: h["t0"]):
            if merged and h["t0"] <= merged[-1]["t1"] + 1:
                merged[-1]["t1"] = max(merged[-1]["t1"], h["t1"])
                if h["why"] not in merged[-1]["why"]:
                    merged[-1]["why"].append(h["why"])
            else:
                merged.append({"t0": h["t0"], "t1": h["t1"], "why": [h["why"]]})
        for h in merged:
            a_, b_ = out_time(segs, h["t0"]), out_time(segs, h["t1"])
            if a_ is not None and b_ is not None and b_ > a_:
                L.append(f"  - ⚠ entre {tc(a_)} et {tc(b_)} : pas d'extrait — " + " ; ".join(h["why"][:3]))
    if opts.get("_sans_recherche"):
        L.append("- 🔒 Recherche automatique désactivée : TES articles, vidéos et photos sont montés, plus des photos libres "
                 "Wikimedia des personnes / lieux cités (après les tiennes, sans Gemini).")
    elif opts.get("_recherche_complete"):
        L.append("- 🔎 Recherche COMPLÈTE (clé Gemini payante) : toutes les affirmations vérifiables, vidéos regardées et "
                 "articles lus par Gemini pour trouver le bon passage — tes fichiers passent toujours en premier.")
    elif opts.get("_recherche_legere"):
        L.append(f"- 🔎 Recherche légère (économe pour ta clé Gemini) : au plus {C.LIGHT_CLAIMS} affirmations, "
                 f"{C.LIGHT_BUDGET} demandes IA max chacune, aucune vidéo regardée ni article lu par Gemini (sous-titres et "
                 "titres seulement) — tes fichiers passent toujours en premier.")
    if lot_info:
        age = f", il y a {lot_info['age']} jour(s)" if lot_info.get("age") is not None else ""
        if lot_info.get("origine"):
            o = lot_info["origine"]
            L.append(f"- 🔗 Lot lancé par OSINT-teleprompter- pour le live « {(o.get('court') or o.get('sujet') or '')[:120]} » "
                     f"(script `prompter/{o.get('dossier', '')}`)")
        L.append(f"- Vid-o-presse-finder : lot **{lot_info['lot']}**{age} — {lot_info['clips']} extrait(s) et "
                 f"{lot_info['articles']} article(s) disponibles → {len(lot_info['placed']['inserts'])} déclaration(s) en "
                 f"rapport avec ce que tu dis ({lot_info['video_ok']} en vidéo, {lot_info['cards']} en carte car la vidéo "
                 f"n'a pas pu être téléchargée), {len(lot_info['placed']['articles'])} article(s)")
        if lot_info.get("age") and lot_info["age"] > 7:
            L.append("  ⚠ ce lot date de plus d'une semaine : relance Vid-o-presse-finder sur ton sujet avant le montage.")
    elif opts.get("finder") != "non":
        L.append("- Vid-o-presse-finder : aucun lot de résultats trouvé.")
    if press_info is not None:
        L.append(f"\n## 🔎 Recherche par affirmation ({len(press_info['claims'])})\n")
        for it in press_info["claims"]:
            p = it["p"]
            when = tc(out_time(segs, sents[p["after"]]["t0"]) or 0) if 0 <= p["after"] < len(sents) else "?"
            nv, na, ns = it["found"]
            L.append(f"- {when} « {p['target']}{' — ' + p['claim'] if p.get('claim') else ''} » → {it['status']}"
                     + (f" ({nv} vidéo(s), {na} article(s), {ns} message(s) trouvés)" if any(it["found"]) else ""))
            if it.get("detail"):
                L.append(f"  - 🔍 {it['detail']}")
        soc = press_info.get("social") or {}
        if soc:
            L.append(f"- Telegram : {soc.get('telegram', '—')} · Reddit : {soc.get('reddit', '—')}")
            for k_, v_ in soc.items():
                if str(v_).startswith("⚠"):
                    L.append(f"  - 🔧 À régler ({k_}, n'empêche pas de publier) : {str(v_).lstrip('⚠ ')}")
        msgs, seen_m = [], set()
        for m_ in press_info.get("messages") or []:
            if m_.get("url") and m_["url"] not in seen_m:
                seen_m.add(m_["url"])
                msgs.append(m_)
        if msgs:
            L.append(f"\n## 📨 Messages Telegram trouvés ({len(msgs)}) — utilisés ou non dans la vidéo\n")
            for m_ in msgs[:20]:
                about = f" — sur « {m_['claim']['target']} »" if isinstance(m_.get("claim"), dict) else ""
                vid = " 🎬 vidéo" if m_.get("video_url") else ""
                L.append(f"- {m_.get('source') or 'Telegram'} ({_fmt_date(m_.get('date', '')) or '?'}){vid} : "
                         f"{(m_.get('texte') or m_.get('titre') or '')[:180]} — {m_.get('url')}{about}")
            if len(msgs) > 20:
                L.append(f"- … et {len(msgs) - 20} autre(s)")
    contre = list((press_info or {}).get("contre") or []) + list((lot_info or {}).get("contre") or [])
    if contre:
        L.append("\n## 🛡 Ce qui te contredit (à anticiper : réponds-y avant qu'on te le sorte en commentaire)\n")
        seen_ = set()
        for c in contre:
            if c.get("url") in seen_:
                continue
            seen_.add(c.get("url"))
            about = f" — sur « {c['claim']['target']} »" if isinstance(c.get("claim"), dict) else ""
            L.append(f"- {c.get('source') or c.get('domaine', '')} ({_fmt_date(c.get('date', '')) or '?'}) : "
                     f"{(c.get('titre') or '')[:160]} — {c.get('url')}{about}")
    if plan.get("title"):
        L.append(f"\n## Pour YouTube\n**Titre conseillé** : {plan['title']}\n")
        if plan.get("description"):
            L.append(plan["description"] + "\n")
        # mots-clés et hashtags DANS la description (sans le mot « tags »), et la même liste en mots-clés YouTube :
        # le direct et la vidéo programmée les reçoivent automatiquement (liveYOUTUBE-AUTO lit cette section)
        if plan.get("tags"):
            L.append(", ".join(plan["tags"]) + "\n")
        if plan.get("hashtags"):
            L.append(" ".join(plan["hashtags"]) + "\n")
        if plan.get("tags"):
            L.append(f"**Mots-clés YouTube** : {', '.join(plan['tags'])}\n")
        L.append(f"**Langue** : {lang}\n")
        if plan.get("_podcast"):
            L.append("**Podcast** : oui\n")
    if plan.get("_miniature_note"):
        L.append(f"**Miniature** : {plan['_miniature_note']}"
                
                 + "\n")
    if plan.get("chapters"):
        L.append("**Chapitres** (à coller dans la description) :\n```")
        c0_ = plan["chapters"][0]
        L.append("0:00 " + (c0_["title"] if c0_["s"] == 0 and not c0_.get("cache") else (plan.get("hook") or plan.get("title") or "Introduction")))
        last = 0.0
        for i, c in enumerate(plan["chapters"]):
            t = out_time(segs, sents[c["s"]]["t0"]) if c["s"] < len(sents) else None
            # YouTube : le 1er chapitre est toujours 0:00 (déjà écrit), puis au moins 10 s entre deux chapitres
            if t is None or c.get("cache") or (i == 0 and plan["chapters"][0]["s"] == 0) or t < last + 10:
                continue
            L.append(f"{tc(t)} {c['title']}")
            last = t
        L.append("```")
    L.append("\n## Ce qui apparaît, où et quand\n")
    L.append("| Quand (vidéo finale) | Quoi | Où | Pourquoi (ce que tu dis) | Source |")
    L.append("|---|---|---|---|---|")
    for s in segs:
        if s.kind == "split":
            v = s.panel["v"]
            if v.get("kind") == "commentaire":   # vidéo commentée en pause à côté de toi (mode commentaire)
                tit = v.get("label") or ""
                quoi = "▶ La vidéo commentée continue, sans son" if v.get("type") == "suite" else "Image du passage que tu annonces"
                L.append(f"| {tc(s.out0)} → {tc(s.out0 + s.dur)} | {quoi}{(' : ' + tit) if tit else ''} "
                         f"| à côté de toi | (tu parles) | vidéo commentée |")
                continue
            what = {"person": "Photo (personne)", "place": "Photo (lieu)", "thing": "Photo", "event": "Photo (événement)",
                    "article": "Article de presse", "figure": "Chiffre clé", "quote": "Citation",
                    "attachment": "Ta photo", "statement": "Déclaration (carte)", "outro": "Carte de fin"}.get(v["kind"], v["kind"])
            lab = v.get("text") or v.get("label") or ""
            side = ("à droite de toi" if s.side == "left" else "à gauche de toi") if info.get("out_orient", "h" if info["w"] >= info["h"] else "v") == "h" else "sous toi"
            said = sents[v["s0"]]["text"][:110] if isinstance(v.get("s0"), int) and v["s0"] < len(sents) else ""
            L.append(f"| {tc(s.out0)} → {tc(s.out0 + s.dur)} | {what} : {lab} | {side} | « {said} » | {v.get('source', '—')} |")
        elif s.kind == "insert":
            a = s.insert["asset"]
            said = sents[s.insert["after"]]["text"][:110] if 0 <= s.insert["after"] < len(sents) else ""
            tr = " (sous-titres traduits)" if a.get("translated") else ""
            if s.insert.get("collage"):
                L.append(f"| {tc(s.out0)} → {tc(s.out0 + s.dur)} | **💥 Collage choc** | plein écran | tes paroles les plus dures : "
                         + " / ".join(f"« {x} »" for x in a["collage"].textes()) + " | ta voix |")
                continue
            if s.insert.get("opener"):
                L.append(f"| {tc(s.out0)} → {tc(s.out0 + s.dur)} | **Ouverture choc**{tr} | dans un cadre à côté de toi (jamais en plein écran), avant que tu "
                         f"parles | passage le plus fort de l'extrait | {a.get('source', '—')} |")
                continue
            L.append(f"| {tc(s.out0)} → {tc(s.out0 + s.dur)} | Extrait vidéo{tr} | dans un cadre à côté de toi "
                     f"(toi qui écoutes, jamais figé ni plein écran) | après « {said} » | {a.get('source', '—')} |")
    used_att = {c["v"].get("attachment") for c in chosen} | {s.insert.get("attachment") for s in segs if s.kind == "insert"} \
        | {(s.insert.get("asset") or {}).get("attachment") for s in segs if s.kind == "insert"}
    left = [x["name"] for x in att if x["id"] not in used_att]
    if left:
        L.append(f"\n⚠ Pièces jointes non placées (aucun moment ne s'y prêtait, ou place prise) : {', '.join(left)}")
    dropped = [v for v in plan["visuals"] if v.get("asset") and not any(c["v"] is v for c in chosen)]
    if dropped:
        L.append(f"\nVisuels écartés pour garder l'écran respirable : {len(dropped)}")
    try:
        L.append(f"\n🤖 {ai.usage_line()} (transcription par Groq / Whisper : non comptée, elle n'utilise pas Gemini)")
    except Exception:  # noqa: BLE001
        pass
    if ai.errors:
        L.append(f"\n<details><summary>⚠ Incidents IA ({len(ai.errors)}) — demandes restées sans réponse (aucune source "
                 f"disponible)</summary>\n\n" + "\n".join(f"- {e}" for e in ai.errors[:15]) + "\n</details>")
    if getattr(ai, "recovered", 0):
        L.append(f"\nIA : {ai.recovered} refus momentané(s) (limite de débit, requête trop longue pour une source…) "
                 f"rattrapé(s) automatiquement par une autre source — sans effet sur le montage.")
    (outd / "PLAN.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    slim = {k: v for k, v in plan.items() if k != "visuals"}
    slim["visuals"] = [{k: v for k, v in x.items() if k != "asset"} for x in plan["visuals"]]
    save_json(outd / "plan.json", slim)


if __name__ == "__main__":
    sys.exit(main())
