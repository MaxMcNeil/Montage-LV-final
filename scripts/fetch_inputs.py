#!/usr/bin/env python3
"""Récupère ce que tu as déposé :
  - la vidéo principale → input/video.<ext>
  - les pièces jointes (photos, vidéos) → input/attachments/
  - tes consignes (texte de la release) → input/notes.txt, et les réglages écrits « réglage: valeur » → input/options.json

Sources acceptées :
  1. une Release GitHub (tag qui commence par « montage ») : la plus grosse vidéo jointe = ta vidéo, le reste = pièces
     jointes. Vidéo trop lourde pour GitHub (> 2 Go) : colle son lien Google Drive dans la description.
  2. un lien Google Drive (fichier, ou DOSSIER pour les pièces jointes), un lien direct, ou un tag de release
     (champ « source » / « pieces_jointes » du formulaire Run workflow).
Google Drive : rclone si le secret RCLONE_CONF existe (aucune limite), sinon gdown (fichier partagé « Tous les
utilisateurs disposant du lien »)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

VIDEO = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".3gp", ".mts")
IMAGE = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif", ".avif")
KEYS = ["couper_silences", "sous_titres", "recherche_presse", "max_inserts", "duree_max_insert", "images_web",
        "effets_sonores", "fin", "langue", "finder", "ouverture_choc", "silences_longs", "mots_cles", "rythme",
        "affirmations", "chaine", "logo", "mise_en_scene", "voix_studio", "format", "vitesse", "habillage", "decor", "pack"]
ALIASES = {"orientation": "format", "speed": "vitesse", "velocita": "vitesse", "velocità": "vitesse", "voix": "voix_studio", "studio": "voix_studio", "son_studio": "voix_studio", "channel": "chaine", "canale": "chaine", "claims": "affirmations", "affirmation": "affirmations", "cadence": "rythme", "rythme_extraits": "rythme", "retention": "rythme", "silences": "couper_silences", "coupe": "couper_silences", "sous-titres": "sous_titres", "subtitles": "sous_titres",
           "presse": "recherche_presse", "inserts": "max_inserts", "insertions": "max_inserts", "duree_insert": "duree_max_insert",
           "photos_web": "images_web", "effets": "effets_sonores", "sons": "effets_sonores", "carte_fin": "fin",
           "lang": "langue", "language": "langue", "lot": "finder", "vid_o_presse_finder": "finder",
           "resultats": "finder", "recherche": "finder",
           "synchro": "finder", "mots-cles": "mots_cles", "mot_cle": "mots_cles", "keyword": "mots_cles",
           "keyword_montage": "mots_cles", "ecoutez": "mots_cles", "silences_long": "silences_longs", "longs_silences": "silences_longs",
           "pauses_longues": "silences_longs", "choc": "ouverture_choc", "accroche_choc": "ouverture_choc",
           "intro_choc": "ouverture_choc", "ouverture": "ouverture_choc", "synchro_finder": "finder", "vid-o-presse-finder": "finder"}
REPO = os.environ.get("REPO", "")
WARN: list[str] = []   # problèmes à afficher en tête de PLAN.md
IN = Path("input")
RAW = IN / "raw"
ATT = IN / "attachments"
DRIVE_RE = r"https?://(?:drive|docs)\.google\.com/[^\s)>\"'\]]+"


MOI_RE = re.compile(r"^moi(?![a-zà-ÿ])", re.I)   # « moi.mp4 », « Moi_debat.mov », « moi2 » — pas « moins… », « Moïse… »


def is_mine(name: str) -> bool:
    return bool(MOI_RE.match(name or ""))


def die(msg: str):
    print(f"::error::{msg}")
    sys.exit(1)


def sh(cmd: list, check=True, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, **kw)
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "").strip()[-600:])
    return r


def out(k, v):
    p = os.environ.get("GITHUB_OUTPUT")
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{k}={v}\n")


# ---------------------------------------------------------------- Google Drive
def drive_id(u: str) -> tuple[str | None, bool]:
    m = re.search(r"/folders/([A-Za-z0-9_-]{10,})", u)
    if m:
        return m.group(1), True
    m = re.search(r"/(?:file/)?d/([A-Za-z0-9_-]{10,})", u) or re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", u)
    if m:
        return m.group(1), False
    if re.fullmatch(r"[A-Za-z0-9_-]{25,}", u.strip()):
        return u.strip(), False
    return None, False


_remote = None


def rclone_remote() -> str | None:
    global _remote
    if _remote is not None:
        return _remote or None
    conf = os.environ.get("RCLONE_CONF", "").strip()
    _remote = ""
    if not conf:
        return None
    for k in range(3):   # installation (réseau parfois capricieux) : 3 essais, puis message clair
        if shutil.which("rclone"):
            break
        subprocess.run("curl -sSf --retry 3 https://rclone.org/install.sh | sudo bash >/dev/null 2>&1", shell=True)
    if not shutil.which("rclone"):
        print("::warning::rclone n'a pas pu être installé : Google Drive en mode lien public (gdown) seulement")
        WARN.append("rclone indisponible (installation échouée) : Google Drive lu en mode lien public seulement")
        return None
    p = Path.home() / ".config/rclone/rclone.conf"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(conf + "\n", encoding="utf-8")
    m = re.search(r"^\[([^\]]+)\]", conf, re.M)
    _remote = m.group(1) if m else ""
    return _remote or None


def from_drive(link: str, dest: Path) -> list[Path]:
    did, folder = drive_id(link)
    if not did:
        print(f"::warning::Lien Google Drive non reconnu : {link}")
        return []
    dest.mkdir(parents=True, exist_ok=True)
    before = set(dest.rglob("*"))
    rem = rclone_remote()
    try:
        if rem:
            print(f"Google Drive ({'dossier' if folder else 'fichier'} {did}) → rclone")
            if folder:
                sh(["rclone", "copy", f"{rem}:", dest, "--drive-root-folder-id", did, "--drive-acknowledge-abuse", "-q"])
            else:
                sh(["rclone", "backend", "copyid", f"{rem}:", did, f"{dest}/", "--drive-acknowledge-abuse", "-q"])
        else:
            print(f"Google Drive ({'dossier' if folder else 'fichier'} {did}) → gdown (lien public)")
            if folder:
                sh(["gdown", "--folder", "-q", f"https://drive.google.com/drive/folders/{did}", "-O", dest], timeout=3600)
            else:
                sh(["gdown", "-q", f"https://drive.google.com/uc?id={did}", "-O", f"{dest}/"], timeout=3600)
    except Exception as e:  # noqa: BLE001
        print(f"::warning::Téléchargement Google Drive refusé ({link}) : {str(e)[-300:]}\n"
              "→ partage le fichier « Tous les utilisateurs disposant du lien → Lecteur », ou ajoute le secret RCLONE_CONF "
              "(indispensable si Google affiche « quota de téléchargement dépassé »).")
        return []
    return [p for p in dest.rglob("*") if p.is_file() and p not in before]


RCLONE_PATH_RE = re.compile(r"^([A-Za-z0-9_ .-]+):(?!//)(.*)$")


def is_rclone_path(s: str) -> bool:
    """« gdrive:resultats/moi-x.mp4 », « gdrive:montage-joints » (chemin rclone, comme dans le dépôt fond vert)."""
    s = (s or "").strip()
    return bool(s) and not s.lower().startswith(("http:", "https:")) and bool(RCLONE_PATH_RE.match(s))


def from_rclone(path: str, dest: Path) -> list[Path]:
    """Copie un fichier OU un dossier Google Drive donné en chemin rclone. Le nom du stockage tapé (« gdrive: »)
    est remplacé par celui de ton RCLONE_CONF s'il est différent."""
    rem = rclone_remote()
    if not rem:
        msg = f"chemin Google Drive « {path} » ignoré : secret RCLONE_CONF absent (ou rclone indisponible)"
        print(f"::warning::{msg}")
        WARN.append(msg)
        return []
    m = RCLONE_PATH_RE.match(path.strip())
    sub = m.group(2).strip().strip("/") if m else path
    full = f"{rem}:{sub}"
    dest.mkdir(parents=True, exist_ok=True)
    before = set(dest.rglob("*"))
    print(f"Google Drive (rclone) : {full}")
    r = sh(["rclone", "copy", full, dest, "--drive-acknowledge-abuse", "-q", "--retries", "3"], check=False,
           timeout=7200)
    got = [p for p in dest.rglob("*") if p.is_file() and p not in before]
    if r.returncode != 0 or not got:
        msg = f"rien récupéré sur Google Drive pour « {path} » ({(r.stderr or '').strip()[-160:] or 'dossier vide ?'})"
        print(f"::warning::{msg}")
        WARN.append(msg)
    return got


_DEJA_REPRIS: set = set()


def reprendre_joints(rem: str, joints: str) -> None:
    """RELANCE (option « reprendre ») : les pièces jointes du DERNIER montage réussi, rangées dans
    montage-joints-utilises/<date>-<id>, reviennent dans le dossier montage-joints. Rien à restaurer à la main."""
    if (os.environ.get("REPRENDRE_JOINTS") or "non").strip().lower() not in ("oui", "dernier", "yes", "1", "true"):
        return
    if (rem, joints) in _DEJA_REPRIS:
        return
    _DEJA_REPRIS.add((rem, joints))
    r = sh(["rclone", "cat", f"{rem}:montage-joints-utilises/dernier.txt"], check=False)
    st = (r.stdout or "").strip().splitlines()[0] if (r.stdout or "").strip() else ""
    if not st:
        msg = "reprendre : aucun rangement précédent trouvé (montage-joints-utilises/dernier.txt) — dossier pris tel quel"
        print(f"::warning::{msg}")
        WARN.append(msg)
        return
    m = sh(["rclone", "move", f"{rem}:montage-joints-utilises/{st}", f"{rem}:{joints}", "-q"], check=False)
    if m.returncode == 0:
        print(f"♻ Pièces jointes du dernier montage ({st}) remises dans « {joints} »")
    else:
        msg = f"reprendre : rangement « {st} » non remis dans « {joints} » ({(m.stderr or '').strip()[-150:]})"
        print(f"::warning::{msg}")
        WARN.append(msg)


def quand(nom: str, mtime: float = 0.0) -> str:
    """Date d'un enregistrement : celle écrite dans son nom (20261229-0205), sinon la date du fichier."""
    m = re.search(r"(20\d{6})[-_ ]?(\d{4,6})?", Path(nom).stem)
    if m:
        return m.group(1) + (m.group(2) or "").ljust(6, "0")
    return time.strftime("%Y%m%d%H%M%S", time.gmtime(mtime)) if mtime else ""


TRACE_CHAINE = "montage-joints-utilises/derniere-chaine.txt"   # vidéo fond vert du dernier montage en chaîne


def mes_videos(rem: str, joints: str) -> list[str]:
    """Tes enregistrements « moi… » présents dans montage-joints, sous la forme nom|taille."""
    ls = sh(["rclone", "lsf", f"{rem}:{joints}", "--files-only", "-R", "--format", "ps", "--separator", "|"], check=False)
    lignes = [x.strip() for x in (ls.stdout or "").splitlines()]
    return [x for x in lignes if is_mine(Path(x.split("|")[0]).name) and is_video(Path(x.split("|")[0]))]


def fond_vert(video: Path) -> bool:
    """Vrai si l'image est envahie de vert d'incrustation (enregistrement brut, fond pas encore remplacé)."""
    parts = []
    for t in ("1", "5", "15"):
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", t, "-i", str(video), "-frames:v", "1", "-vf", "scale=64:36",
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
        px = r.stdout
        if len(px) == 64 * 36 * 3:
            vert = sum(1 for i in range(0, len(px), 3) if px[i + 1] > 70 and px[i + 1] > 1.35 * px[i] and px[i + 1] > 1.2 * px[i + 2])
            parts.append(vert / (64 * 36))
    return bool(parts) and sorted(parts)[len(parts) // 2] > 0.25


def noter_chaine(rem: str, vid: str) -> None:
    """Retient la vidéo (fond vert déjà remplacé) du dernier montage ; vid vide = le dernier n'était pas en chaîne."""
    if vid:
        joints = (os.environ.get("CHAINE_JOINTS") or os.environ.get("MONTAGE_JOINTS_DRIVE") or "montage-joints").strip().strip("/")
        r = sh(["rclone", "rcat", f"{rem}:{TRACE_CHAINE}"], check=False, input="\n".join([vid] + mes_videos(rem, joints)) + "\n")
        if r.returncode != 0:
            print("::warning::vidéo de la chaîne non mémorisée (Drive) : « reprendre » demandera le champ « source »")
    else:
        sh(["rclone", "deletefile", f"{rem}:{TRACE_CHAINE}", "-q"], check=False)


def video_chaine(vid: str, rem: str, dest: Path) -> Path:
    """Télécharge la vidéo de la chaîne par son identifiant Drive. Échec = arrêt : jamais un autre enregistrement à sa place."""
    dest.mkdir(parents=True, exist_ok=True)
    for _ in range(3):
        r = sh(["rclone", "backend", "copyid", f"{rem}:", vid, f"{dest}/", "--drive-acknowledge-abuse", "-q"], check=False)
        got = [f for f in dest.iterdir() if f.is_file()]
        if r.returncode == 0 and got:
            return got[0]
    die("La vidéo (fond vert déjà remplacé) de ton dernier montage n'est plus sur Google Drive (gardée 2 jours) : "
        "rien n'est monté ni publié. Relance le fond vert, ou mets ta vidéo dans le champ « source ».")


def joints_mine() -> str | None:
    """Nom du fichier « moi… » présent dans le dossier Drive montage-joints (None s'il n'y en a pas ou pas de Drive)."""
    joints = (os.environ.get("MONTAGE_JOINTS_DRIVE") or "montage-joints").strip().strip("/")
    if os.environ.get("JOINTS_DRIVE", "oui").strip().lower() in ("non", "no", "0", "false"):
        return None
    rem = rclone_remote()
    if not rem:
        return None
    ls = sh(["rclone", "lsf", f"{rem}:{joints}", "--files-only", "-R"], check=False)
    mine = [x.strip() for x in (ls.stdout or "").splitlines() if is_mine(Path(x.strip()).name) and is_video(Path(x.strip()))]
    return max(mine, key=lambda x: quand(x)) if mine else None


def drive_joints(dest: Path) -> list[Path]:
    """Montage lancé à la main / par une release : les photos et vidéos du dossier Drive « montage-joints » sont prises
    aussi (comme dans la chaîne). Seuls les fichiers réellement pris sont retirés du dossier après un montage RÉUSSI
    (input/joints-utilises.txt), jamais avant."""
    joints = (os.environ.get("MONTAGE_JOINTS_DRIVE") or "montage-joints").strip().strip("/")
    if os.environ.get("JOINTS_DRIVE", "oui").strip().lower() in ("non", "no", "0", "false"):
        return []
    rem = rclone_remote()
    if not rem:
        return []
    reprendre_joints(rem, joints)
    ls = sh(["rclone", "lsf", f"{rem}:{joints}", "--files-only", "-R"], check=False)
    pris = [x.strip() for x in (ls.stdout or "").splitlines() if MEDIA_RE.search(x.strip())]
    if not pris:
        print(f"Dossier Drive « {joints} » : vide")
        return []
    lst = IN / "joints-liste.txt"
    lst.write_text("\n".join(pris) + "\n", encoding="utf-8")
    dest.mkdir(parents=True, exist_ok=True)
    r = sh(["rclone", "copy", f"{rem}:{joints}", dest, "--files-from", lst, "--drive-acknowledge-abuse", "-q",
            "--retries", "3"], check=False, timeout=7200)
    got = sorted(p for p in dest.rglob("*") if p.is_file())
    if r.returncode != 0:
        msg = f"une partie des fichiers de « {joints} » n'a pas pu être téléchargée"
        print(f"::warning::{msg}")
        WARN.append(msg)
    (IN / "joints-utilises.txt").write_text("\n".join(str(p.relative_to(dest)) for p in got) + ("\n" if got else ""),
                                          encoding="utf-8")
    out("joints_dossier", joints)
    print(f"Dossier Drive « {joints} » : {len(got)} fichier(s) → " + ", ".join(p.name for p in got))
    return got


# ---------------------------------------------------------------- Releases
def release_body(tag: str) -> str:
    try:
        j = json.loads(sh(["gh", "release", "view", tag, "--repo", REPO, "--json", "body,name"]).stdout)
    except Exception:  # noqa: BLE001
        return ""
    body = j.get("body") or ""
    return body.split("<!-- etat-auto -->")[0]


def asset_names(tag: str) -> list[str]:
    try:
        j = json.loads(sh(["gh", "release", "view", tag, "--repo", REPO, "--json", "assets"]).stdout)
        return [a["name"] for a in j.get("assets") or []]
    except Exception:  # noqa: BLE001
        return []


def waiting_releases(exclude: set) -> list[str]:
    """Releases « pièces jointes en attente » : tag qui ne commence ni par montage ni par out-, sans fichier « moi… »,
    publiées depuis moins de 3 jours. Leurs photos/vidéos sont ajoutées au montage (puis ces releases sont supprimées)."""
    import datetime as dt
    try:
        j = json.loads(sh(["gh", "release", "list", "--repo", REPO, "--limit", "40", "--json",
                           "tagName,createdAt,publishedAt,isDraft,name"]).stdout)
    except Exception:  # noqa: BLE001
        return []
    now = dt.datetime.now(dt.timezone.utc)
    out_tags = []
    for r in j:
        t = r["tagName"]
        if r.get("isDraft") or t in exclude or t.lower().startswith(("montage", "out-")) \
                or (r.get("name") or "").startswith("✅"):  # déjà utilisée par un montage : seulement si tu la cites
            continue
        try:
            # date de PUBLICATION (un brouillon publié plus tard compte à partir de sa publication)
            when = r.get("publishedAt") or r["createdAt"]
            age = now - dt.datetime.fromisoformat(when.replace("Z", "+00:00"))
        except ValueError:
            continue
        if age > dt.timedelta(days=3):
            continue
        names = asset_names(t)
        if names and not any(is_mine(n) for n in names):
            out_tags.append(t)
    return out_tags


def from_release(tag: str, dest: Path | None = None) -> list[Path]:
    dest = dest or RAW
    dest.mkdir(parents=True, exist_ok=True)
    print(f"Release {tag} : téléchargement des fichiers joints")
    try:
        sh(["gh", "release", "download", tag, "--repo", REPO, "--dir", dest, "--clobber"], timeout=3600)
    except RuntimeError as e:
        if "no assets" not in str(e).lower():
            msg = f"release « {tag} » introuvable ou illisible ({str(e)[:120]})"
            print(f"::warning::{msg}")
            WARN.append(msg)
    return [p for p in dest.rglob("*") if p.is_file()]


def from_url(u: str, dest: Path) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w.-]", "_", Path(u.split("?")[0]).name) or "fichier"
    if not name.lower().endswith(VIDEO + IMAGE + (".json",)):   # .json : liste des passages (mode commentaire)
        name += ".mp4"
    f = dest / name
    try:
        sh(["curl", "-fL", "--retry", "3", "-o", f, u], timeout=3600)
        return [f]
    except RuntimeError as e:
        print(f"::warning::Téléchargement impossible ({u}) : {e}")
        return []


# ---------------------------------------------------------------- réglages écrits dans la description
def parse_body(body: str) -> tuple[str, dict, list[str]]:
    opts, keep, links = {}, [], re.findall(DRIVE_RE, body)
    for line in body.splitlines():
        m = re.match(r"^\s*[-*•]?\s*([A-Za-zéèàçùîïô_ -]{3,25})\s*[:=]\s*(.+?)\s*$", line)
        if m:
            k = m.group(1).strip().lower().replace(" ", "_").replace("-", "_")
            for a_, b_ in (("é", "e"), ("è", "e"), ("î", "i"), ("ï", "i"), ("ô", "o"), ("à", "a"), ("ç", "c"), ("ù", "u")):
                k = k.replace(a_, b_)
            k = ALIASES.get(k, k)
            if k in KEYS:
                opts[k] = m.group(2).strip().lower()
                continue
        keep.append(re.sub(DRIVE_RE, "", line))
    notes = "\n".join(keep).strip()
    return notes, opts, links


TS = r"(\d{1,2}(?::\d{1,2}){0,2}(?:[.,]\d+)?)"
CUT_RE = re.compile(r"^\s*[-*•]?\s*(.+?\.[A-Za-z0-9]{2,4})\s*[=:]\s*" + TS + r"\s*(?:-|–|—|à|a|to)\s*" + TS + r"\s*$", re.I)


def ts(s: str) -> float:
    """« 1:20 » → 80 s ; « 1:02:03 » → 3723 s ; « 95 » → 95 s ; « 1:20,5 » → 80.5 s."""
    sec = 0.0
    for part in s.replace(",", ".").split(":"):
        sec = sec * 60 + float(part)
    return sec


def parse_cuts(text: str) -> tuple[str, dict]:
    """Lignes « fichier.mp4 = 1:20-1:45 » : passage imposé pour une de tes vidéos jointes (facultatif)."""
    cuts, keep = {}, []
    for line in (text or "").splitlines():
        m = CUT_RE.match(line)
        if m and m.group(1).lower().endswith(VIDEO):
            a, b = ts(m.group(2)), ts(m.group(3))
            if b > a:
                cuts[m.group(1).strip().lower()] = [a, b]
                continue
        keep.append(line)
    return "\n".join(keep), cuts


def is_video(p: Path) -> bool:
    return p.suffix.lower() in VIDEO


def commentaire_actif() -> bool:
    return (os.environ.get("MONTAGE_MODE") or "").strip().lower().startswith("comment")


def passages_commentaire(joints: str | None = None, local: list | None = None) -> None:
    """MODE COMMENTAIRE : la liste des passages écrite par le prompteur (montage-joints/commentaire-passages.json) →
    input/commentaire-passages.json. Rangée avec la vidéo commentée après un montage réussi (jamais reprise par erreur
    pour une autre vidéo). Absente : le montage le dit dans PLAN.md et se fait comme d'habitude (jamais bloquant)."""
    if not commentaire_actif() or DOC_ACTIF[0]:
        return
    joints = (joints or os.environ.get("CHAINE_JOINTS") or os.environ.get("MONTAGE_JOINTS_DRIVE")
              or "montage-joints").strip().strip("/")
    dst = IN / "commentaire-passages.json"
    dst.unlink(missing_ok=True)
    # jointe à la release / donnée en pièce jointe : prise telle quelle (rien à ranger dans Drive)
    loc = [f for f in (local or []) if f.name.lower().endswith("passages.json")]
    if loc:
        shutil.copy(loc[0], dst)
        print(f"Mode commentaire : liste des passages prise dans les fichiers joints ({loc[0].name})")
        return
    if os.environ.get("JOINTS_DRIVE", "oui").strip().lower() in ("non", "no", "0", "false"):
        print("::warning::mode commentaire : dossier Drive non lu (essai sur une branche) et aucune liste des passages "
              "jointe → montage normal")
        return
    rem = rclone_remote()
    if not rem:
        msg = "mode commentaire : pas de Google Drive (RCLONE_CONF) → liste des passages du prompteur introuvable"
        print(f"::warning::{msg}")
        WARN.append(msg)
        return
    r = sh(["rclone", "copyto", f"{rem}:{joints}/commentaire-passages.json", dst, "-q", "--retries", "3"], check=False)
    if r.returncode != 0 or not dst.exists():
        msg = (f"mode commentaire : « commentaire-passages.json » absent du dossier « {joints} » — lance d'abord le "
               "prompteur (OSINT-teleprompter) en mode « commentaire d'une vidéo »")
        print(f"::warning::{msg}")
        WARN.append(msg)
        return
    try:
        d = json.loads(dst.read_text(encoding="utf-8"))
        print(f"Mode commentaire : {len(d.get('passages') or [])} passage(s) du prompteur pour « {d.get('video')} »")
    except ValueError:
        print("::warning::mode commentaire : commentaire-passages.json illisible")
    lst = IN / "joints-utilises.txt"
    old = lst.read_text(encoding="utf-8") if lst.exists() else ""
    if "commentaire-passages.json" not in old.split():
        lst.write_text(old + "commentaire-passages.json\n", encoding="utf-8")


DOC_ACTIF = [False]


def document_commentaire(rem: str | None, joints: str) -> set:
    """📄 MODE COMMENTAIRE D'UN DOCUMENT (27/12/2026) : la liste des citations écrite par le prompteur
    (montage-joints/commentaire-document.json) + les pages du document (Drive montage-documents/<dossier>/) →
    input/document/. Choisie seulement si elle est PLUS RÉCENTE que la liste d'un commentaire de vidéo (jamais une vieille
    liste appliquée à un nouveau commentaire). Retourne les noms des fichiers du document (PDF / photos) : ce ne sont
    jamais des pièces jointes à insérer telles quelles. Jamais bloquant."""
    if not commentaire_actif() or not rem:
        return set()
    r = sh(["rclone", "lsjson", f"{rem}:{joints}", "--files-only", "--include", "commentaire-*.json"], check=False)
    try:
        dates = {x["Name"]: x.get("ModTime") or "" for x in json.loads(r.stdout or "[]")}
    except ValueError:
        return set()
    if "commentaire-document.json" not in dates:
        return set()
    if dates.get("commentaire-passages.json", "") > dates["commentaire-document.json"]:
        print("Mode commentaire : la liste d'un commentaire de VIDÉO est plus récente que celle du document → commentaire de vidéo")
        return set()
    dst = IN / "document"
    shutil.rmtree(dst, ignore_errors=True)
    (dst / "pages").mkdir(parents=True, exist_ok=True)
    j = dst / "commentaire-document.json"
    sh(["rclone", "copyto", f"{rem}:{joints}/commentaire-document.json", j, "-q", "--retries", "3"], check=False)
    try:
        d = json.loads(j.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("::warning::mode document : commentaire-document.json illisible → montage normal")
        return set()
    fichiers = set((d.get("document") or {}).get("fichiers") or [])
    sh(["rclone", "copy", f"{rem}:montage-documents/{d.get('dossier', '')}", dst / "pages", "-q", "--retries", "3"], check=False)
    manquent = [p["image"] for p in d.get("pages") or [] if not (dst / "pages" / p["image"]).exists()]
    if manquent or not d.get("pages"):
        msg = f"mode document : pages du document absentes de Drive montage-documents ({', '.join(manquent[:3])}) → document non affiché"
        print(f"::warning::{msg}")
        WARN.append(msg)
        shutil.rmtree(dst, ignore_errors=True)
        return fichiers
    DOC_ACTIF[0] = True
    print(f"📄 Mode commentaire d'un DOCUMENT : « {(d.get('document') or {}).get('titre') or '?'} » — "
          f"{len(d.get('ouvertures') or []) + len(d.get('passages') or [])} citation(s), {len(d.get('renvois') or [])} renvoi(s), "
          f"{len(d.get('pages') or [])} page(s)")
    lst = IN / "joints-utilises-doc.txt"
    lst.write_text("\n".join(["commentaire-document.json"] + sorted(fichiers)) + "\n", encoding="utf-8")
    return fichiers


MEDIA_RE = re.compile(r"\.(" + "|".join(e.lstrip(".") for e in VIDEO + IMAGE) + r")$", re.I)


def _ajouter_doc_utilises():
    """Fichiers du document commenté (+ sa liste) ajoutés à joints-utilises.txt : rangés après un montage réussi."""
    d = IN / "joints-utilises-doc.txt"
    if not d.exists():
        return
    u = IN / "joints-utilises.txt"
    old = u.read_text(encoding="utf-8").split() if u.exists() else []
    new = [x for x in d.read_text(encoding="utf-8").splitlines() if x.strip() and x not in old]
    if new:
        u.write_text("\n".join(old + new) + "\n", encoding="utf-8")


def chaine():
    """CHAÎNE (fond vert → montage → shorts) : la vidéo arrive par son identifiant Google Drive (privée), les
    photos/vidéos à insérer sont prises dans le dossier Drive « montage-joints » (obligatoires si synchro Finder = non).
    La liste exacte des fichiers pris est notée dans input/joints-utilises.txt : seuls ceux-là seront retirés du dossier
    après un montage réussi (un fichier ajouté pendant le montage reste pour la prochaine vidéo)."""
    vid = os.environ.get("CHAINE_VIDEO_ID", "").strip()
    cid = os.environ.get("CHAINE_ID", "").strip()
    joints = (os.environ.get("CHAINE_JOINTS") or "montage-joints").strip().strip("/")
    print(f"🔗 Chaîne {cid} : vidéo Drive {vid} · pièces jointes : dossier « {joints} »")
    for f in ("joints-utilises.txt", "joints-liste.txt"):
        (IN / f).unlink(missing_ok=True)
    rem = rclone_remote()
    if not rem and os.environ.get("RCLONE_CONF", "").strip():
        die("Chaîne : rclone n'a pas pu être installé sur la machine GitHub (réseau) : relance ce run (« Re-run jobs »).")
    if not rem:
        die("Chaîne : le secret RCLONE_CONF est absent dans montage-lv-final. La chaîne transmet la vidéo par Google Drive "
            "(privé) : ajoute RCLONE_CONF (même compte Google que RCLONE_CONFIG du dépôt fond vert), puis « Re-run jobs ».")
    dl = RAW / "chaine"
    dl.mkdir(parents=True, exist_ok=True)
    for k in range(3):
        r = sh(["rclone", "backend", "copyid", f"{rem}:", vid, f"{dl}/", "--drive-acknowledge-abuse", "-q"], check=False)
        if r.returncode == 0 and any(dl.iterdir()):
            break
        print(f"::warning::Google Drive, essai {k + 1} : {(r.stderr or '').strip()[-200:]}")
    vids = [f for f in dl.iterdir() if f.is_file()]
    if not vids:
        die(f"Chaîne : vidéo introuvable sur Google Drive (identifiant {vid}). RCLONE_CONF doit être le MÊME compte Google "
            "que RCLONE_CONFIG du dépôt fond vert. Le fichier est gardé 2 jours dans Drive, dossier chaine/.")
    main_video = vids[0]
    reprendre_joints(rem, joints)
    noter_chaine(rem, vid)
    doc_fichiers = document_commentaire(rem, joints)
    # photos / vidéos du dossier montage-joints
    ls = sh(["rclone", "lsf", f"{rem}:{joints}", "--files-only", "-R"], check=False)
    # ta vidéo brute « moi… » (source du fond vert) n'est JAMAIS un extrait, et n'est jamais retirée de ton Drive
    # 📄 les photos du document commenté non plus (le document s'affiche autrement : surligné au fil de ta voix)
    tout = [l.strip() for l in (ls.stdout or "").splitlines() if MEDIA_RE.search(l.strip()) and l.strip() not in doc_fichiers]
    pris = [l for l in tout if not is_mine(Path(l).name)]
    if len(pris) < len(tout):
        print(f"Dossier « {joints} » : ta vidéo « moi… » est ignorée (déjà montée via le fond vert, laissée sur ton Drive)")
    if not pris:   # « montage-joints » est un PLUS : vide, le montage continue
        print(f"Dossier « {joints} » vide : pas grave, le montage continue sans pièces jointes")
    n = 0
    if pris:
        lst = IN / "joints-liste.txt"
        lst.write_text("\n".join(pris) + "\n", encoding="utf-8")
        jd = RAW / "joints"
        r = sh(["rclone", "copy", f"{rem}:{joints}", jd, "--files-from", lst, "--drive-acknowledge-abuse", "-q"], check=False)
        if r.returncode != 0:
            msg = f"une partie des fichiers de « {joints} » n'a pas pu être téléchargée"
            print(f"::warning::{msg} : {(r.stderr or '').strip()[-200:]}")
            WARN.append(msg)
        got = sorted(p for p in jd.rglob("*") if p.is_file()) if jd.exists() else []
        if not got:
            msg = f"fichiers du dossier « {joints} » non téléchargés (Drive) : montage fait sans eux"
            print(f"::warning::{msg}")
            WARN.append(msg)
        ok = []
        for f in got:
            n += 1
            shutil.move(str(f), ATT / f"{n:02d}_{f.name}")
            ok.append(str(f.relative_to(jd)))
        (IN / "joints-utilises.txt").write_text("\n".join(ok) + ("\n" if ok else ""), encoding="utf-8")
        print(f"Dossier « {joints} » : {len(ok)} fichier(s) → " + ", ".join(ok))
    _ajouter_doc_utilises()
    # tes captures / photos / vidéos déposées dans une RELEASE de ce dépôt (n'importe quel nom, ex. « Pour_Montages »,
    # moins de 3 jours, pas encore utilisée) : prises aussi en chaîne — avant, seul le dossier Drive était lu
    consumed = []
    for t in waiting_releases(set()):
        got = from_release(t, RAW / f"attente_{re.sub(r'[^A-Za-z0-9_-]', '_', t)}")
        got = [g for g in got if MEDIA_RE.search(g.name) and not is_mine(g.name)]
        if not got:
            continue
        consumed.append(t)
        for f in got:
            n += 1
            shutil.move(str(f), ATT / f"{n:02d}_{f.name}")
        print(f"Release « {t} » : {len(got)} pièce(s) jointe(s) → " + ", ".join(g.name for g in got))
    out("consumed", " ".join(consumed))
    passages_commentaire(joints)
    ext = main_video.suffix.lower() if is_video(main_video) else ".mp4"
    dst = IN / f"video{ext}"
    shutil.move(str(main_video), dst)
    shutil.rmtree(RAW, ignore_errors=True)
    notes, cuts = parse_cuts(os.environ.get("NOTES") or "")
    notes, opts, _ = parse_body(notes)
    # recherche : ton choix dans le fond vert (« 🔗 Chaîne — recherche ») — légère par défaut, ou non. Lot Finder : jamais.
    opts["finder"] = "non"
    rech = (os.environ.get("CHAINE_RECHERCHE") or "legere").strip().lower()
    if rech in ("non", "no", "false", "0"):
        opts["recherche_presse"] = "non"
        print("Recherche automatique : désactivée (tes photos, vidéos et captures d'articles uniquement)")
    else:
        opts["recherche_presse"] = "oui"
        print("Recherche : légère (articles / vidéos / presse, économe) + tes fichiers de montage-joints")
    (IN / "notes.txt").write_text(notes, encoding="utf-8")
    (IN / "warnings.txt").write_text("\n".join(WARN), encoding="utf-8")
    (IN / "options.json").write_text(json.dumps(opts, ensure_ascii=False, indent=1), encoding="utf-8")
    (IN / "cuts.json").write_text(json.dumps(cuts, ensure_ascii=False, indent=1), encoding="utf-8")
    stem = re.sub(r"^moi(?![a-zà-ÿ])[-_ ]*", "", main_video.stem, flags=re.I) or main_video.stem
    base = re.sub(r"[^\w.-]", "_", stem)[:40] or "video"
    out("video", str(dst))
    out("base", base)
    out("consumed", "")
    out("joints", str(n))
    print(f"Vidéo : {dst} ({dst.stat().st_size / 1e6:.0f} Mo) · pièces jointes : {n} · réglages : {opts}")
    r = sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", dst], check=False)
    if r.returncode != 0 or not r.stdout.strip():
        die("Chaîne : le fichier reçu n'est pas une vidéo lisible.")


def main():
    IN.mkdir(exist_ok=True)
    ATT.mkdir(parents=True, exist_ok=True)
    for f in IN.glob("video.*"):
        f.unlink()
    if os.environ.get("CHAINE_VIDEO_ID", "").strip():
        return chaine()
    src = (os.environ.get("SOURCE") or "").strip()
    pieces = (os.environ.get("PIECES") or "").strip()
    tag = (os.environ.get("EVENT_TAG") or "").strip()
    body = ""
    files: list[Path] = []
    for f in ("joints-utilises.txt", "joints-liste.txt"):
        (IN / f).unlink(missing_ok=True)
    # relance d'un commentaire : la vidéo DÉJÀ passée par le fond vert, jamais un enregistrement brut « moi… »
    reprise: list[Path] = []
    vid_chaine = ""
    vid = ""
    reprise_cmt = (not src and not tag and commentaire_actif()
                   and (os.environ.get("REPRENDRE_JOINTS") or "non").strip().lower() in ("oui", "dernier", "yes", "1", "true"))
    if src.startswith("chaine:") or reprise_cmt:
        rem = rclone_remote()
        if not rem:
            die("Google Drive indisponible : la vidéo du dernier montage ne peut pas être reprise. Relance.")
        if src:
            vid = src.split(":", 1)[1].strip()
        else:
            joints = (os.environ.get("MONTAGE_JOINTS_DRIVE") or "montage-joints").strip().strip("/")
            reprendre_joints(rem, joints)   # d'abord, pour voir TOUS tes enregistrements
            r = sh(["rclone", "cat", f"{rem}:{TRACE_CHAINE}"], check=False)
            trace = [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
            vid = trace[0] if trace else ""
            # un enregistrement ajouté DEPUIS le dernier montage (vidéo normale, sans fond vert) passe toujours devant
            if vid and vid != "direct":
                nouveaux = [x for x in mes_videos(rem, joints) if x not in trace[1:]]
                if nouveaux:
                    print(f"Nouvel enregistrement depuis le dernier montage ({nouveaux[0].split('|')[0]}) : c'est lui qui est monté")
                    vid = "direct"
        if vid and vid != "direct":   # « direct » : le dernier montage n'était pas en chaîne, ta vidéo « moi… » est la bonne
            vid_chaine = vid
            reprise = [video_chaine(vid, rem, RAW / "reprise")]
            files += reprise
            print(f"♻ Vidéo du dernier montage en chaîne reprise (fond vert déjà remplacé) : {reprise[0].name}")
    if src and not src.startswith("chaine:"):
        if is_rclone_path(src):
            files += from_rclone(src, RAW)
        elif re.search(r"(drive|docs)\.google\.com", src) or re.fullmatch(r"[A-Za-z0-9_-]{25,}", src):
            files += from_drive(src, RAW)
        elif src.startswith("http"):
            files += from_url(src, RAW)
        else:
            tag = src
    if tag and os.environ.get("GITHUB_EVENT_NAME") == "release" and not tag.lower().startswith("montage"):
        names = asset_names(tag)
        if not any(is_mine(n) for n in names) and not re.search(DRIVE_RE, release_body(tag)):
            # release sans ta vidéo : c'est une réserve de pièces jointes pour le prochain montage
            print(f"Release {tag} : pas de fichier « moi… » ni de lien Drive → pièces jointes en attente du prochain montage")
            out("skip", "1")
            subprocess.run(["bash", "scripts/release-status.sh", tag, "wait",
                            "pièces jointes en attente : elles seront ajoutées au prochain montage (release « montage… » "
                            "ou Run workflow) dans les 3 jours"])
            return
    if tag:
        out("tag", tag)
        body = release_body(tag)
        files += from_release(tag)
    elif not src and not reprise:
        # pas de source : 1) ta vidéo « moi… » déposée dans le dossier Drive montage-joints (dépôt le plus récent, prioritaire)
        #                 2) sinon la dernière release « montage… »
        moi_drive = joints_mine()
        if moi_drive:
            print(f"Pas de source : ta vidéo « {moi_drive} » est prise dans le dossier Drive montage-joints")
        else:
            r = sh(["gh", "release", "list", "--repo", REPO, "--limit", "40", "--json", "tagName", "-q", ".[].tagName"],
                   check=False)
            tags = [t for t in r.stdout.split() if t.lower().startswith("montage")]
            if not tags:
                die("Aucune vidéo à monter. Dépose ta vidéo (nom commençant par « moi », ex. moi-live.mp4) dans le dossier "
                    "Drive montage-joints puis relance, OU remplis le champ « source » (ex. gdrive:resultats/moi.mp4), OU "
                    "publie une release « montage-001 » avec ta vidéo.")
            tag = tags[0]
            out("tag", tag)
            body = release_body(tag)
            files += from_release(tag)
    body, cuts = parse_cuts(body)
    extra_notes, cuts2 = parse_cuts(os.environ.get("NOTES") or "")
    cuts.update(cuts2)
    notes, opts, links = parse_body(body)
    if extra_notes.strip():
        n3, o3, l3 = parse_body(extra_notes)  # réglages écrits dans le champ « consignes » du formulaire
        opts.update(o3)
        links += l3
        notes = (notes + "\n" + n3).strip()
    # releases de pièces jointes : citées dans le champ « pieces_jointes » (ex. « Video »), ou en attente (< 3 jours)
    toks = [t for t in re.split(r"[\s,;]+", pieces) if t]
    rc_paths = [t for t in toks if is_rclone_path(t)]
    named = [t for t in toks if not t.startswith("http") and not is_rclone_path(t)]
    consumed = []
    for t in dict.fromkeys(named + waiting_releases({tag} if tag else set())):
        if t == tag:
            continue
        got = from_release(t, RAW / f"attente_{re.sub(r'[^A-Za-z0-9_-]', '_', t)}")
        if got:
            consumed.append(t)
            files += got
            b2, c2 = parse_cuts(release_body(t))
            cuts.update(c2)
            n2, _, l2 = parse_body(b2)
            if n2.strip():
                notes = (notes + "\n" + n2).strip()
            links += l2
            print(f"Pièces jointes prises dans la release « {t} » : {', '.join(p.name for p in got)}")
    out("consumed", " ".join(consumed))
    # tout est téléchargé d'abord (release, liens Drive de la description, champ « pieces_jointes »)
    first_link: list[Path] = []
    extra = links + re.findall(DRIVE_RE, pieces) + [u for u in re.findall(r"https?://\S+", pieces) if "google.com" not in u]
    for k, u in enumerate(extra):
        got = from_drive(u, RAW / f"lien{k}") if "google.com" in u else from_url(u, RAW / f"lien{k}")
        if k == 0 and u in links:
            first_link = got
        files += got
    for k, u in enumerate(rc_paths):   # « gdrive:dossier » ou « gdrive:dossier/fichier.mp4 » dans pieces_jointes
        files += from_rclone(u, RAW / f"rc{k}")
    files += drive_joints(RAW / "joints")   # dossier Drive montage-joints (comme dans la chaîne)
    passages_commentaire(local=files)
    big = lambda fs: sorted([f for f in fs if is_video(f)], key=lambda f: f.stat().st_size, reverse=True)  # noqa: E731
    # vidéo principale :
    #   1. un fichier dont le nom commence par « moi » (moi.mp4, Moi_intro.mov…), où qu'il soit (release ou Drive) ;
    #   2. sinon la plus grosse vidéo jointe à la release (ou donnée en « source ») ;
    #   3. sinon la vidéo du premier lien Drive de la description.
    # plusieurs « moi… » (anciens enregistrements restés dans le dossier) : LE PLUS RÉCENT, jamais le plus lourd
    # (29/12/2026 : un enregistrement du 26 avait été monté et publié à la place de celui du jour)
    mine = sorted(big([f for f in files if is_mine(f.name)]),
                  key=lambda f: (f.parent == RAW, quand(f.name, f.stat().st_mtime)), reverse=True)
    direct = big([f for f in files if f.parent == RAW])   # fichiers de la release / de la source elle-même
    # mode commentaire : la vidéo commentée (dossier montage-joints, ou du nom donné par le prompteur) n'est JAMAIS
    # prise pour ta vidéo
    if commentaire_actif():
        try:
            vc = json.loads((IN / "commentaire-passages.json").read_text(encoding="utf-8")).get("video") or ""
        except (OSError, ValueError):
            vc = ""
        k = lambda n: re.sub(r"[\W_]+", "", Path(n).stem.lower())   # noqa: E731
        commentee = lambda f: bool(vc) and k(f.name).endswith(k(vc))   # noqa: E731
        direct = [f for f in direct if not commentee(f)]
        rest = [f for f in files if not ((RAW / "joints") in f.parents or commentee(f))]
    else:
        rest = files
    main_video = (reprise or mine or direct or big(first_link) or big(rest) or [None])[0]
    if main_video is None:
        die("Aucune vidéo trouvée : joins ta vidéo à la release (ou colle son lien Google Drive partagé dans la description).")
    print(f"Ta vidéo : {main_video.name}" + (" (nom commençant par « moi »)" if main_video in mine else ""))
    if reprise_cmt and not reprise and not vid and fond_vert(main_video):
        die(f"Reprise : « {main_video.name} » est un enregistrement brut sur fond vert. Rien n'est monté ni publié : passe-le "
            "par le fond vert, ou mets la bonne vidéo dans le champ « source ». (Sans « reprendre », il serait monté tel quel.)")
    if len([f for f in mine if f != main_video]) and (reprise or len(mine) > 1):
        msg = (f"{len(mine)} vidéos « moi… » trouvées ({', '.join(f.name for f in mine[:4])}) : la plus RÉCENTE est montée "
               f"({main_video.name}), les anciennes sont ignorées (jamais utilisées comme extraits)")
        print(f"::warning::{msg}")
        WARN.append(msg)
    # ta vidéo venue du dossier montage-joints : JAMAIS retirée de ton Drive (seuls les extraits utilisés le sont)
    jdir = RAW / "joints"
    lst_used = IN / "joints-utilises.txt"
    if lst_used.exists() and jdir in main_video.parents:
        rel = str(main_video.relative_to(jdir))
        keep = [x for x in lst_used.read_text(encoding="utf-8").splitlines() if x.strip() and x.strip() != rel]
        lst_used.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
        print(f"« {main_video.name} » vient de montage-joints : il y restera (pas retiré après le montage)")
    n = 0
    # les autres « moi… » sont tes anciens enregistrements : ni extraits, ni retirés de ton Drive
    anciens = [f for f in files if is_mine(f.name) and f != main_video]
    if anciens and lst_used.exists():
        hors = {str(f.relative_to(jdir)) for f in anciens if jdir in f.parents}
        keep = [x for x in lst_used.read_text(encoding="utf-8").splitlines() if x.strip() and x.strip() not in hors]
        lst_used.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
    # ce que « reprendre » devra remonter la prochaine fois (source choisie à la main = on ne devine pas : rien de noté)
    if rem_trace := rclone_remote():
        noter_chaine(rem_trace, vid_chaine if reprise else "direct" if commentaire_actif() and main_video in mine else "")
    for f in files:
        if f == main_video or is_mine(f.name) or not f.exists():
            continue
        if f.suffix.lower() in VIDEO + IMAGE:
            n += 1
            shutil.move(str(f), ATT / f"{n:02d}_{f.name}")
    ext = main_video.suffix.lower() if is_video(main_video) else ".mp4"
    dst = IN / f"video{ext}"
    shutil.move(str(main_video), dst)
    shutil.rmtree(RAW, ignore_errors=True)
    (IN / "notes.txt").write_text(notes, encoding="utf-8")
    # tag de release : « montage-solo-… » = sans Vid-o-presse-finder (juste tes pièces jointes)
    if tag and "finder" not in opts and re.search(r"solo|sans", tag.lower()):
        opts["finder"] = "non"
        print(f"Tag « {tag} » : montage SANS Vid-o-presse-finder")
    (IN / "warnings.txt").write_text("\n".join(WARN), encoding="utf-8")
    (IN / "options.json").write_text(json.dumps(opts, ensure_ascii=False, indent=1), encoding="utf-8")
    (IN / "cuts.json").write_text(json.dumps(cuts, ensure_ascii=False, indent=1), encoding="utf-8")
    for k, (a, b) in cuts.items():
        print(f"Passage imposé : {k} de {a:.1f} s à {b:.1f} s")
    base = re.sub(r"[^\w.-]", "_", main_video.stem)[:40] or "video"
    out("video", str(dst))
    out("base", base)
    print(f"Vidéo : {dst} ({dst.stat().st_size / 1e6:.0f} Mo) · pièces jointes : {n} · réglages : {opts or 'par défaut'}")
    if notes:
        print(f"Consignes : {notes[:300]}")
    r = sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", dst], check=False)
    if r.returncode != 0 or not r.stdout.strip():
        die("Le fichier n'est pas une vidéo lisible (lien Drive privé ? page web reçue à la place de la vidéo ?).")


def tri():
    """Décision rapide (quelques secondes, sans rien installer) pour une release publiée : faut-il monter ?
    - tag « montage… » → oui ;  - fichier « moi… » ou lien Google Drive dans la description → oui ;
    - sinon c'est une release de pièces jointes → 📎 EN ATTENTE, pas de montage (rien n'est supprimé)."""
    ev = os.environ.get("GITHUB_EVENT_NAME", "")
    tag = (os.environ.get("EVENT_TAG") or "").strip()
    go = "1"
    if ev == "release":
        if tag.lower().startswith("out-"):
            go = "0"
        elif not tag.lower().startswith("montage"):
            names = asset_names(tag)
            if not any(is_mine(n) for n in names) and not re.search(DRIVE_RE, release_body(tag)):
                go = "0"
                print(f"Release « {tag} » : pièces jointes (pas de fichier « moi… ») → en attente du prochain montage")
                subprocess.run(["bash", "scripts/release-status.sh", tag, "wait",
                                "pièces jointes en attente : elles seront ajoutées au prochain montage (release « montage… » "
                                "ou Run workflow) dans les 3 jours, ou quand tu écris « " + tag + " » dans pieces_jointes"])
    out("go", go)
    print(f"Montage : {'oui' if go == '1' else 'non'}")


if __name__ == "__main__":
    if sys.argv[1:] == ["tri"]:
        tri()
    else:
        main()
