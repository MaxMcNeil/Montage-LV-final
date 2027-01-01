"""PROMPT DE MINIATURE (30/12/2026) — les workflows ne créent plus d'image : ils écrivent le prompt à coller dans Gemini / ChatGPT / Grok.

Même fichier dans liveYOUTUBE-AUTO, Montage-LV-final, OSINT-teleprompter- et Push-overlay. Aucune image payante : 2 petites
demandes de TEXTE à l'IA (3 idées, puis une relecture sans pitié), le cadre du prompt (format, lisibilité, interdits) est écrit
par le code : il ne dépend jamais de l'humeur de l'IA.
    fabriquer(demander, titre, contexte, ar) → {"texte": fichier à donner, "a": prompt, "b": prompt | "", "ia": bool}
    demander(consigne) → dict | None"""
from __future__ import annotations

import json
import re
import sys

SANS_LIVE = re.compile(r"(?i)\b(?:live|lives|maintenant|now|en\s+direct|direct|premi[eè]re|in\s+diretta|diretta)\b|(?:مباشرة?|الآن|لايف)|[●🔴«»\"“”]")
NOMS = {"sa": "Arabie saoudite", "om": "Oman", "kw": "Koweït", "ae": "Émirats arabes unis", "qa": "Qatar", "bh": "Bahreïn", "ye": "Yémen",
        "iq": "Irak", "ir": "Iran", "eg": "Égypte", "jo": "Jordanie", "lb": "Liban", "sy": "Syrie", "tr": "Turquie"}
ECRITURE = {"sa", "iq", "ir"}      # drapeaux qui portent un texte sacré : une IA d'image le déforme → jamais demandé

CREER = """Tu es le meilleur directeur artistique au monde pour les miniatures YouTube d'actualité choc. Ton seul objectif : le taux de clic, sur
un téléphone, dans un fil où la miniature fait 4 cm de large et reste 1 seconde à l'écran.
Chaîne : {chaine}. Titre de la vidéo : « {titre} ».
Ce que raconte la vidéo : {contexte}

Ce qui fait cliquer (applique-le) :
- UN seul sujet énorme, compris en 1 seconde sans lire le titre. Une situation, pas un symbole vague (pas de balance, de globe, de cible) ;
- une émotion humaine lisible (peur, honte, colère, sidération) OU un objet concret qui choque, en très gros plan ;
- une TENSION : on voit le problème, on ne voit pas la réponse. Le texte ouvre une question que le titre ne règle pas ;
- un détail précis tiré de CETTE histoire (le document, l'uniforme, l'outil, le lieu, le montant), jamais une image passe-partout ;
- texte de 2 à 4 mots en tout, sur 2 lignes, en {langue}, mots de tous les jours, compréhensible SEUL, qui COMPLÈTE le titre sans le répéter.
  Un chiffre fort de l'histoire vaut mieux qu'un adjectif. Exemple réussi : « BAC+8 / DEHORS ! ».
Vérité : le texte et la scène ne disent rien de plus grave que le contexte (une plainte n'est pas une condamnation, un ordre de partir n'est pas
une expulsion). Aucun nom de personne dans la scène.
Interdits dans la scène : personne réelle ou célèbre (toujours des anonymes inventés), animateur de la chaîne, logo, drapeau, sang, menottes ou arme
si l'histoire n'en parle pas, policiers de dos dans un couloir, foule floue, écran d'ordinateur, montage de plusieurs images.{regle_ar}

Propose 3 idées VRAIMENT différentes (par exemple : un visage, un objet, une situation). Réponds UNIQUEMENT en JSON :
{{"idees": [{{"ligne1": "1 à 2 mots", "ligne2": "1 à 2 mots, le plus fort", "sujet": "le sujet principal, décrit en français avec précision : qui ou
quoi, âge, vêtements, geste, ce qu'il tient", "emotion": "expression exacte du visage, ou effet produit par l'objet", "detail": "le détail concret
qui choque et comment il est mis en évidence", "fond": "le lieu, flou, en quelques mots", "lumiere": "lumière et 2 ou 3 couleurs dominantes",
"visage": true|false, "note": 0-10}}], "pays": "code à 2 lettres du pays du sujet"}}"""

RELIRE = """Relecture SANS PITIÉ de 3 idées de miniature YouTube. Titre : « {titre} ». Contexte : {contexte}
Idées : {idees}
Pour chacune, demande-toi : un passant qui voit l'image 1 seconde sur un téléphone comprend-il l'histoire ? A-t-il envie d'en savoir plus ? Le texte
répète-t-il le titre ? Est-ce exact, sans exagérer les faits ? Est-ce une image passe-partout ? Le sujet est-il assez gros et simple (un seul) ?
Garde les 2 meilleures, DIFFÉRENTES l'une de l'autre, la plus forte d'abord, et améliore-les : sujet plus gros, geste plus fort, détail plus précis,
texte plus court et plus tranchant en {langue}. Mêmes interdits : aucune personne réelle, aucun logo, aucun drapeau, aucun « live ».
Réponds UNIQUEMENT en JSON, mêmes champs : {{"idees": [{{"ligne1": "", "ligne2": "", "sujet": "", "emotion": "", "detail": "", "fond": "",
"lumiere": "", "visage": true, "note": 0}}, {{…}}]}}"""


def _net(v, n=400):
    return re.sub(r"\s+", " ", str(v or "")).strip().strip("`")[:n].strip()


def _mots(v, n, ar):
    t = " ".join(SANS_LIVE.sub(" ", _net(v, 60)).split()[:n]).strip(" :–—-|·,.")
    return t if ar else t.upper()


def _bonnes(j, ar):
    out = []
    for x in (j or {}).get("idees") or [] if isinstance(j, dict) else []:
        if not isinstance(x, dict):
            continue
        a, b = _mots(x.get("ligne1"), 2, ar), _mots(x.get("ligne2"), 2, ar)
        if ar and re.search(r"[A-Za-z]", a + b):
            continue
        if not (a or b) or len(_net(x.get("sujet"))) < 15:
            continue
        out.append({**{k: _net(x.get(k)) for k in ("sujet", "emotion", "detail", "fond", "lumiere")}, "ligne1": a, "ligne2": b,
                    "visage": x.get("visage") is True})
    return out


def prompt(x: dict, ar: bool, pays: str = "") -> str:
    """Le bloc à coller. Mise en page fixe, prouvée : sujet d'un côté, 2 lignes géantes de l'autre."""
    sujet_cote, texte_cote = ("gauche", "droite") if ar else ("droite", "gauche")
    lignes = [l for l in (x["ligne1"], x["ligne2"]) if l]
    texte = (f"une seule ligne « {lignes[0]} » en jaune vif (#FFD400)" if len(lignes) == 1 else
             f"ligne 1 « {lignes[0]} » en blanc pur, ligne 2 « {lignes[1]} » en jaune vif (#FFD400)")
    lieu = ""
    if ar and pays in NOMS:
        lieu = (f"\nPAYS : on reconnaît {NOMS[pays]} au premier regard (tenue locale, architecture ou paysage vrais du pays)"
                + (", sans dessiner son drapeau." if pays in ECRITURE else
                   ", avec son drapeau national exact, en tissu réel, intégré naturellement au décor derrière le sujet, jamais collé en vignette."))
    return "\n".join([
        "Crée une miniature YouTube horizontale 16:9 (1280×720), prête à publier, faite pour être comprise en 1 seconde sur un petit téléphone.",
        "",
        f"SUJET PRINCIPAL, à {sujet_cote}, en très gros plan, il occupe la moitié de l'image : {x['sujet']}.",
        f"ÉMOTION : {x['emotion'] or 'choc immédiat, lisible même en tout petit'}.",
        f"DÉTAIL QUI ARRÊTE LE REGARD : {x['detail'] or 'un seul détail net au premier plan'}.",
        f"ARRIÈRE-PLAN, très flou et plus sombre : {x['fond'] or 'le lieu de l’histoire'}.{lieu}",
        f"LUMIÈRE ET COULEURS : {x['lumiere'] or 'lumière latérale dramatique, fond sombre'}. Contraste très fort, sujet bien détaché du fond, 3 couleurs dominantes au plus.",
        "",
        f"TEXTE, à {texte_cote}, sur un fond sombre et vide : {texte}. Lettres géantes, "
        + ("police arabe moderne très grasse, lettres bien attachées, écrites de droite à gauche" if ar else "police condensée ultra grasse, en capitales")
        + ", ombre noire nette, chaque ligne haute d'au moins un quart de l'image, collées l'une à l'autre. "
        "Recopie ce texte EXACTEMENT, sans faute, sans rien ajouter. C'est le seul texte ajouté : à part lui, seul un mot court écrit sur un objet décrit plus haut (tampon, panneau) est permis.",
        "",
        "RENDU : vraie photo de reportage, appareil plein format, objectif 50 mm, peau et tissus avec leur texture réelle, léger grain. "
        "Aucun aspect IA : pas de peau lisse, pas de couleurs fluo, mains correctes à 5 doigts.",
        "À LAISSER VIDE : le coin en bas à droite (YouTube y pose la durée). Rien d'important à moins de 5 % des bords.",
        "INTERDIT : tout autre texte, logo, filigrane, bordure, flèche, emoji, sang, personne connue ou réelle"
        + ", plusieurs images collées ensemble.",
    ])


def fabriquer(demander, titre: str, contexte: str = "", ar: bool = False) -> dict:
    titre, contexte = _net(titre, 200), _net(contexte, 3500) or "(le titre seul)"
    langue = "arabe parlé très simple, en lettres arabes uniquement" if ar else "français de tous les jours"
    k = {"titre": titre, "contexte": contexte, "langue": langue}

    def ia(q):
        for _ in range(2):
            try:
                j = demander(q)
            except Exception as e:  # noqa: BLE001 - jamais bloquant
                print(f"   prompt miniature : IA indisponible ({str(e)[:120]})")
                j = None
            if isinstance(j, dict):
                return j
        return None
    j = ia(CREER.format(chaine="Gulf Think-Tank (pays du Golfe, en arabe)" if ar else "Le Journal du NON (public français et européen)",
                        regle_ar="\nChaîne arabe : aucun sujet interdit, le pouvoir et la religion peuvent être montrés (palais, trône, bureau de dirigeant, lieu, symbole, silhouette anonyme en tenue de pouvoir) ; le pays se reconnaît au décor et aux vêtements." if ar else "", **k))
    idees = _bonnes(j, ar)
    pays = str((j or {}).get("pays") or "").lower()[:2]
    if idees:
        idees = _bonnes(ia(RELIRE.format(idees=json.dumps(idees, ensure_ascii=False), **k)), ar) or idees
    avec_ia = bool(idees)
    if not idees:                 # sans IA : un cadre solide quand même, à compléter d'un mot
        m = [w for w in SANS_LIVE.sub(" ", titre).split() if len(w) > 2][:3]
        idees = [{"ligne1": _mots(" ".join(m[:1]), 2, ar), "ligne2": _mots(" ".join(m[1:3]), 2, ar), "sujet": f"la scène la plus forte de cette histoire : « {titre} »",
                  "emotion": "", "detail": "", "fond": "", "lumiere": "", "visage": False}]
    a = prompt(idees[0], ar, pays)
    b = prompt(idees[1], ar, pays) if len(idees) > 1 and (idees[1]["ligne2"] != idees[0]["ligne2"] or idees[1]["sujet"] != idees[0]["sujet"]) else ""
    L = [f"🖼 MINIATURE À FAIRE — « {titre} »", "",
         "Copie le prompt 1 dans Gemini (ou ChatGPT, Grok), télécharge l'image, puis YouTube Studio → la vidéo → crayon → miniature.",
         "Faute dans le texte ? Réponds à l'IA : « corrige seulement le texte, garde l'image »."]
    if not avec_ia:
        L += ["⚠ IA indisponible pendant le run : ce prompt est un cadre simple, relis les mots du texte avant de le coller."]
    L += ["", "════════ PROMPT 1 (le plus fort) ════════", "", a, ""]
    if b:
        L += ["════════ PROMPT 2 (autre idée, pour « Tester et comparer ») ════════", "", b, ""]
    if ar and pays in ECRITURE:
        L += [f"ℹ Pas de drapeau demandé ({NOMS[pays]}) : il porte un texte sacré que les IA d'image déforment.", ""]
    if any(x.get("visage") for x in idees[:2]):
        L += ["ℹ Le visage est inventé. À ajouter en fin de description : « Miniature : image d'illustration. »", ""]
    return {"texte": "\n".join(L), "a": a, "b": b, "ia": avec_ia}


def _cli() -> int:
    """Push-overlay : python3 scripts/lib/prompt_miniature.py <sortie.txt>  (entrée JSON : titre, contexte, ar)."""
    import subprocess
    import tempfile
    from pathlib import Path
    e = json.load(sys.stdin)
    shim = Path(__file__).with_name("demander-image.mjs")

    def demander(q):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8", delete=False) as f:
            f.write(q)
        r = subprocess.run(["node", str(shim), f.name], capture_output=True, text=True, timeout=300)
        if r.returncode:
            raise RuntimeError((r.stderr or r.stdout).strip()[-160:])
        return json.loads(r.stdout.strip().splitlines()[-1])
    r = fabriquer(demander, e.get("titre", ""), e.get("contexte", ""), bool(e.get("ar")))
    Path(sys.argv[1]).write_text(r["texte"], encoding="utf-8")
    print(f"  🖼 prompt de miniature : {sys.argv[1]}{'' if r['ia'] else ' (sans IA : cadre simple)'}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
