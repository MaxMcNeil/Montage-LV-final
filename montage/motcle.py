"""Étiquette rouge du bandeau : UN mot qui fait comprendre le sujet (« BLOCUS », « FAILLITE »), propre à chaque titre.
Jamais de formule toute faite (« À LA UNE », « PARTIE 02 »). Choisi par l'IA ; sinon tiré du titre lui-même."""
import json
import logging
import re
import unicodedata

log = logging.getLogger("montage")

BANNIS = {"a la une", "une", "partie", "actu", "actualite", "info", "infos", "news", "flash", "alerte", "urgent", "direct",
          "live", "breaking", "exclusif", "choc", "scandale", "sujet", "analyse", "dossier", "video", "chapitre",
          "intro", "introduction", "conclusion", "suite", "part", "top story", "in primo piano", "عاجل", "خبر", "أخبار"}
VIDES = set("""le la les un une des du de d l au aux et ou mais donc car que qui quoi dont où ce cet cette ces son sa ses
leur leurs mon ma mes ton ta tes notre votre il elle on ils elles je tu nous vous est sont était sera a ont avait fait
pour par sur sous dans avec sans vers chez entre contre pas plus moins très trop tout toute tous toutes comment pourquoi
quand bord totale total vraiment encore déjà bientôt après avant the and for with from that this what why how is are
il lo gli di che per con non una nel alla في من على إلى عن مع هل ما ماذا كيف لماذا هذا هذه التي الذي بعد قبل""".split())

PROMPT = """Langue : {lang}. Voici des titres affichés en bas d'une vidéo d'actualité.
Pour CHAQUE titre, donne l'étiquette posée au-dessus : UN SEUL mot (deux seulement si indispensable, ex. « GUERRE
CIVILE »), 16 caractères maximum, dans la langue indiquée, qui fait comprendre le sujet d'un coup d'œil : le lieu, la
personne ou l'enjeu précis (ex. « SAHEL », « BLOCUS », « RETRAITES », « EPSTEIN »). Fidèle au titre, rien d'inventé.
INTERDIT : les formules creuses (À la une, Partie, Actu, Info, Alerte, Urgent, Choc, Scandale, Direct, Flash).
Titres : {titres}
Réponds en JSON : {{"mots": ["…"]}} — autant de mots que de titres, dans le même ordre."""


def _nu(s: str) -> str:
    s = "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"\w+", s))


def _bon(mot: str) -> bool:
    n = _nu(mot)
    return bool(n) and len(mot) <= 16 and len(mot.split()) <= 2 and n not in {_nu(b) for b in BANNIS} \
        and not n.startswith(("partie ", "part "))


def du_titre(titre: str) -> str:
    """Repli sans IA : un nom propre du titre, sinon son mot le plus long qui dit quelque chose."""
    mots = [re.sub(r"^\w{1,2}['’]", "", m) for m in re.findall(r"[\w'’-]+", titre or "")]
    utiles = [(i, m.strip("'’-")) for i, m in enumerate(mots)]
    utiles = [(i, m) for i, m in utiles if len(m) > 2 and m.lower() not in VIDES and _bon(m)]
    if not utiles:
        return ""
    propres = [m for i, m in utiles if i > 0 and m[0].isupper()]
    return (propres[0] if propres else max((m for _, m in utiles), key=len)).upper()


def mots(ai, lang: str, titres: list) -> list:
    """Un mot par titre (même ordre). Jamais bloquant."""
    recus = []
    if ai is not None and titres:
        try:
            j = ai.json(PROMPT.format(lang=lang, titres=json.dumps(titres, ensure_ascii=False)))
            recus = [str(m).strip(" .:!?«»\"'") for m in (j.get("mots") or [])]
            if len(recus) != len(titres):      # décalage possible : on ne devine pas quel mot va avec quel titre
                recus = []
        except Exception as e:  # noqa: BLE001
            log.warning("mots-clés du bandeau : IA indisponible (%s) — tirés des titres", e)
    return [recus[i].upper() if i < len(recus) and _bon(recus[i]) else du_titre(t) for i, t in enumerate(titres)]
