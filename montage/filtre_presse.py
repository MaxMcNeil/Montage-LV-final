"""Filtre des résultats de la recherche presse (articles, messages Telegram / Reddit, extraits vidéo) — 26/12/2026.
Constaté sur la Première « céréulide / rappel » : cartes Telegram en ANGLAIS sans rapport (PDG de Nestlé limogé, KitKat
volés, salade Taco Bell), une vidéo d'avion hors sujet, une carte montrée deux fois. Règles, sans IA (zéro coût) :
  1) LANGUE : un texte à l'écran est dans la langue de la vidéo (fr → français, ar → arabe…), jamais en anglais par défaut ;
  2) SUJET : il partage au moins 2 mots importants avec ce que tu dis / ce qu'on cherchait (1 si la recherche est très courte) ;
  3) JAMAIS DEUX FOIS : une même carte (même lien ou même titre) n'apparaît qu'une fois dans tout le montage."""
import re
import unicodedata

VIDES = set("""le la les un une des du de d l et ou mais donc or ni car en dans sur sous par pour avec sans chez vers entre
ce cet cette ces son sa ses leur leurs notre nos votre vos mon ma mes qui que quoi dont où est sont été être avoir a ont plus
moins très tout tous toute toutes aussi comme après avant selon contre depuis encore déjà fait faire peut doit the a an of and or
to in on at for with by from is are was were be been has have had this that these those it its as not but into over after about
than more most new says said will would can could just only also its their his her they them we you""".split())
VIDES_AR = set("في من على إلى الى عن مع هذا هذه ذلك تلك التي الذي الذين ما لا لم لن قد كان كانت يكون بعد قبل حتى أو او ثم كل بين عند".split())
EN = set("the and of to in is for on with that by from this was are has have will says said after over about".split())
FR = set("le la les des du de et en un une est pour dans sur que qui par pas plus au aux avec ce cette selon".split())
IT = set("il lo gli della delle dei che non per con una sono nel alla anche".split())
ES = set("los las el del según una por con casi más sus al y hacia tras".split())
PT = set("não dos uma com os ao mais são após pelo pela".split())
DE = set("der und das ist nicht mit ein eine für auf von den dem".split())


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", str(t or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[\u064B-\u065F\u0670\u0640]", "", t).replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")


def langue(texte: str) -> str:
    """'ar', 'fr', 'en', 'it', 'es', 'pt', 'de', 'tr' ou '' (trop court / incertain)."""
    t = str(texte or "")
    lettres = [c for c in t if c.isalpha()]
    if len(lettres) < 12:
        return ""
    if sum(1 for c in lettres if "\u0600" <= c <= "\u06FF") / len(lettres) > 0.4:
        return "ar"
    if len(re.findall(r"[ğışĞİŞ]", t)) >= 2:
        return "tr"
    mots = re.findall(r"[a-zA-Zàâäáéèêëíîïñóôöõãúùûüç']+", t.lower())
    sc = {"en": sum(w in EN for w in mots), "fr": sum(w in FR for w in mots), "it": sum(w in IT for w in mots),
          "es": sum(w in ES for w in mots) + 2 * bool(re.search(r"ñ|¿|¡|ción\b", t.lower())),
          "pt": sum(w in PT for w in mots) + 2 * bool(re.search(r"ção\b|ões\b", t.lower())),
          "de": sum(w in DE for w in mots)}
    best = max(sc, key=sc.get)
    if sc[best] == 0:
        return ""
    second = sorted(sc.values())[-2]
    return best if sc[best] >= second + 1 else ""


def mots_cles(*textes) -> set:
    out = set()
    for t in textes:
        for w in re.findall(r"[\w\u0600-\u06FF]+", _norm(t)):
            if len(w) >= 4 and w not in VIDES and w not in VIDES_AR and not w.isdigit():
                out.add(re.sub(r"^(ال|وال|بال|لل)", "", w)[:6])
    return out


def ok(texte: str, lang: str, cles: set) -> tuple:
    """(gardé ?, raison si écarté)."""
    lg = langue(texte)
    if lang and lg and lg != lang[:2]:
        return False, f"langue {lg} au lieu de {lang[:2]}"
    m = mots_cles(texte)
    besoin = 1 if len(cles) < 4 else 2
    if cles and len(m & cles) < besoin:
        return False, "hors sujet"
    return True, ""


def cle_carte(x: dict) -> str:
    return (str(x.get("url") or "").split("?")[0].rstrip("/").lower()
            or re.sub(r"\W+", " ", _norm(x.get("titre") or x.get("texte") or ""))[:80])
