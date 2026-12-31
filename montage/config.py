"""Réglages communs : formats, géométrie de l'écran, palette, polices, textes par langue.

Palette sobre et lisible pour un public de 40 ans et plus : bleu nuit, crème, or discret.
Tout se règle ici (une seule source de vérité)."""
from __future__ import annotations

import re

import os
import shutil
import subprocess
from functools import lru_cache

FPS = 30
SAMPLE_RATE = 48000

# --- formats de sortie -------------------------------------------------------------------------------------
SIZE = {"h": (1920, 1080), "v": (1080, 1920)}

# Géométrie du partage d'écran (x, y, largeur, hauteur) dans l'image finale.
#   card  = toi, dans un cadre arrondi ;  panel = photo / article / chiffre à côté de toi
GEOM = {
    "h": {
        "left": {"card": (96, 96, 760, 888), "panel": (920, 96, 904, 888)},     # toi à gauche, média à droite
        "right": {"card": (1064, 96, 760, 888), "panel": (96, 96, 904, 888)},   # toi à droite, média à gauche
    },
    "v": {  # vertical : toi en haut, média en bas (le « côté » alterne quand même le sens d'entrée du média)
        "left": {"card": (70, 90, 940, 940), "panel": (70, 1090, 940, 720)},
        "right": {"card": (70, 90, 940, 940), "panel": (70, 1090, 940, 720)},
    },
}
CARD_RADIUS = 34
PANEL_RADIUS = 28
SHADOW_PAD = 48          # marge autour des cadres pour l'ombre portée

# --- couleurs (RGB) -------------------------------------------------------------------------------------------
NAVY = (20, 33, 61)
NAVY_DEEP = (11, 19, 38)
CREAM = (255, 255, 255)      # habillage « chaîne info » : blanc franc
PAPER = (255, 255, 255)
GOLD = (204, 0, 18)          # accent des cartes : rouge information
GOLD_HI = (255, 204, 72)     # or lumineux : mots clés et textes courts (contraste ≥ 10:1 sur le bleu nuit)
SUB_YELLOW = (255, 238, 150)  # sous-titres des extraits (jaune pâle : on distingue tout de suite la voix de l'extrait)
INK = (27, 27, 31)
GREY = (110, 110, 116)
RED = (204, 0, 18)


def ass_color(rgb: tuple, alpha: int = 0) -> str:
    """Couleur ASS (&HAABBGGRR). alpha : 0 = opaque, 255 = invisible."""
    r, g, b = rgb
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def ff_color(rgb: tuple, a: float = 1.0) -> str:
    r, g, b = rgb
    return f"0x{r:02X}{g:02X}{b:02X}@{a:.2f}"


# --- polices ---------------------------------------------------------------------------------------------------
# Familles (installées par le workflow : paquet fonts-noto-core). Repli automatique si absentes.
FONT_FAMILY = {
    "serif": "Noto Sans",        # chaîne info : tout en sans-serif gras
    "sans": "Noto Sans",
    "serif_ar": "Noto Sans Arabic",
    "sans_ar": "Noto Sans Arabic",
}


@lru_cache(maxsize=None)
def font_file(kind: str, bold: bool = True) -> str | None:
    """Chemin du fichier de police (pour Pillow). Cherche dans fonts/, puis via fontconfig."""
    fam = FONT_FAMILY.get(kind, kind)
    here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fonts")
    if os.path.isdir(here):
        want = fam.replace(" ", "").lower()
        for f in sorted(os.listdir(here)):
            n = f.lower()
            if n.startswith(want) and n.endswith((".ttf", ".otf")) and (("bold" in n) == bold):
                return os.path.join(here, f)
    if shutil.which("fc-match"):
        try:
            lang = ":lang=ar" if kind.endswith("_ar") else ""
            p = subprocess.run(["fc-match", "-f", "%{file}", f"{fam}:{'bold' if bold else 'regular'}{lang}"],
                               capture_output=True, text=True, timeout=10).stdout.strip()
            if p and os.path.exists(p):
                return p
        except (OSError, subprocess.SubprocessError):
            pass
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.exists(p):
            return p
    return None


def is_rtl(lang: str) -> bool:
    return (lang or "")[:2] in ("ar", "fa", "he", "ur")


def fam(kind: str, lang: str) -> str:
    """Nom de famille ASS selon la langue (l'arabe a ses propres polices)."""
    if is_rtl(lang):
        return FONT_FAMILY["serif_ar" if kind == "serif" else "sans_ar"]
    return FONT_FAMILY[kind]


# --- textes fixes par langue (le reste est écrit par l'IA, dans la langue de la vidéo) -------------------------
UI = {
    "fr": {"source": "Source", "photo": "Photo", "outro": "Le silence arrange toujours quelqu'un. Pas vous.", "sub": "S'ABONNER",
           "translated": "Traduction", "chapter": "Partie"},
    "en": {"source": "Source", "photo": "Photo", "outro": "Silence always suits someone. Not you.", "sub": "SUBSCRIBE",
           "translated": "Translation", "chapter": "Part"},
    "it": {"source": "Fonte", "photo": "Foto", "outro": "Il silenzio fa sempre comodo a qualcuno. Non a voi.", "sub": "ISCRIVITI",
           "translated": "Traduzione", "chapter": "Parte"},
    "ar": {"source": "المصدر", "photo": "صورة", "outro": "السكوت دائماً يخدم أحداً… لكن ليس أنتم", "sub": "اشترك الآن",
           "translated": "ترجمة", "chapter": "الجزء"},
    "es": {"source": "Fuente", "photo": "Foto", "outro": "El silencio siempre le conviene a alguien. A ustedes no.", "sub": "SUSCRIBIRSE",
           "translated": "Traducción", "chapter": "Parte"},
    "de": {"source": "Quelle", "photo": "Foto", "outro": "Schweigen nützt immer jemandem. Nicht Ihnen.", "sub": "ABONNIEREN",
           "translated": "Übersetzung", "chapter": "Teil"},
}


# politesse de fin de JT et mendicité : jamais à l'écran (le bouton suffit)
FIN_FADE = re.compile(r"\b(merci|abonne\w*|suscr\w+|iscriv\w+|grazie|gracias|danke|thank\w*|subscri\w+|abonnier\w*|like[rz]?|partage\w*|au revoir|"
                      r"à bientôt|bonne (?:soirée|journée))\b|شكر|اشترك|تابعون|إلى اللقاء", re.I)


def fin_forte(texte: str, lang: str) -> str:
    """Phrase de la carte de fin : celle de l'IA si elle est forte et courte, sinon celle de la chaîne."""
    t = re.sub(r"\s+", " ", str(texte or "")).strip(" \"«»")
    return t if 3 <= len(t.split()) <= 12 and len(t) <= 80 and not FIN_FADE.search(t) else ui(lang, "outro")


def ui(lang: str, key: str) -> str:
    return UI.get((lang or "fr")[:2], UI["fr"]).get(key, UI["fr"][key])


# --- réglages par défaut (modifiables par le formulaire du workflow ou la description de la release) ----------
DEFAULTS = {
    "couper_silences": "doux",      # doux | dynamique | non
    "sous_titres": "non",           # non (défaut : jamais de sous-titres) | oui
    "recherche_presse": "oui",      # oui | non  (Vid-o-presse-finder)
    "max_inserts": "auto",          # extraits de presse / Finder au maximum : auto = selon la durée (règle du rythme)
    "duree_max_insert": "25",       # secondes max par vidéo insérée (coupée en fin de phrase)
    "images_web": "oui",            # photos libres de droits (Wikimedia Commons) des personnes / lieux / choses citées
    "effets_sonores": "oui",        # petits souffles discrets aux transitions (pas de musique)
    "fin": "oui",                   # carte de fin « merci / abonnez-vous »
    "langue": "auto",               # auto | fr | ar | it | en ...
    "silences_longs": "oui",        # oui : tout silence de plus de 2 s est raccourci (avec effet doux selon ta position)
    "rythme": "oui",                # oui : 5 premières min → un extrait au moins toutes les 60 s ; ensuite toutes les 2 min
    "mots_cles": "oui",             # oui : après « écoutez ça / ascoltate questo / listen to this / اسمعوا هذا… », un passage de ta vidéo jointe
    "ouverture_choc": "oui",        # oui : la vidéo commence par le passage le plus fort de ta vidéo jointe
                                    # (aucune vidéo jointe → la vidéo commence normalement, comme « non »)
    "finder": "dernier",            # dernier | non | <nom d'un lot> : résultats de Vid-o-presse-finder à monter
    "affirmations": "auto",         # auto = selon la durée (~1/min, 4 à 30) ; ou un nombre ; 0 = aucune
    "chaine": "auto",               # auto (langue de la vidéo) | fr | ar | it | en… (dossier chaines/) | non
    "logo": "oui",                  # oui : petit logo permanent + grand logo sur la carte de fin
    "mise_en_scene": "oui",         # oui : plans (zooms) choisis selon ta voix (ton qui monte = plan serré) et ton débit
    "voix_studio": "non",           # oui : ta voix traitée façon studio (clarté, débruitage doux, volume régulier)
    "vitesse": "1",                 # 1 = normale ; 1.1 = 10 % plus rapide (0.8 à 1.5), appliquée avant le montage
    "habillage": "oui",             # oui (horizontal) : là où rien n'est prévu, toi dans ton cadre + carte de ta phrase
    "decor": "non",                 # retiré à ta demande (logo derrière toi) : jamais appliqué
    "mode": "normal",               # normal | commentaire (d'une vidéo) : vidéo commentée en pause à côté de toi, relancée à chaque « écoutez ça »
    "habillage_vertical": "au hasard",  # vidéo VERTICALE seulement : au hasard | newsroom | war room | story | actuel
    "pack": "oui",                  # oui : animations du pack de la chaîne (chaines/<code>/habillage) sur la vidéo horizontale
    "format": "auto",               # auto = même format que ta vidéo | horizontal | vertical (forcé)
}


# recherche légère (une seule clé Gemini) : affirmations cherchées au plus, demandes à l'IA au plus par recherche
LIGHT_CLAIMS = 4
LIGHT_BUDGET = 8
