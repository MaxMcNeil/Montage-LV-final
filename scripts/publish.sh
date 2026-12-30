#!/usr/bin/env bash
# Dépose le montage (output/montage-final.mp4) et son plan (PLAN.md, plan.json) :
#   - Google Drive (si le secret RCLONE_CONF existe) : TOUJOURS une copie dans le dossier des résultats
#     (variable RCLONE_DEST, sinon « <ton stockage>:resultats », comme le dépôt fond vert) — quelle que soit la taille ;
#   - release GitHub « out-montage » si < 1,9 Go (une seule : chaque nouveau montage remplace le précédent) ;
#   - si ni Drive ni release : Artifacts du run (14 jours).
# Tes releases déposées (vidéos « montage… », pièces jointes) ne sont JAMAIS supprimées automatiquement :
# seul l'état de leur titre change (✅ TERMINÉ…). Tu les supprimes toi-même quand tu veux.
# Dossier Drive montage-joints : seuls les fichiers réellement pris par CE montage sont rangés (Drive
# « montage-joints-utilises », 10 jours), et seulement si le montage a bien été déposé quelque part.
set -uo pipefail

# Pièces jointes utilisées : RANGÉES (jamais à la corbeille) dans montage-joints-utilises/<date>-<id>, pour pouvoir
# relancer le même montage sans rien restaurer (option « reprendre »). Rangements de plus de 10 jours : supprimés.
ranger_joints() { # remote dossier liste id
  local R="$1" D="$2" L="$3" ST
  ST="$(date -u +%Y%m%d-%H%M)-$(printf '%s' "$4" | tr -c 'A-Za-z0-9_-' '_' | cut -c1-40)"
  rclone move "$R:$D" "$R:montage-joints-utilises/$ST" --files-from "$L" -q || return 1
  printf '%s\n' "$ST" > /tmp/dernier-rangement.txt
  rclone copyto /tmp/dernier-rangement.txt "$R:montage-joints-utilises/dernier.txt" -q || true
  # ménage : rangements de plus de 10 jours, d'après la DATE DU DOSSIER (jamais celle des fichiers, qui gardent leur
  # date d'origine : une photo téléchargée il y a 2 semaines ne doit pas être supprimée juste après son rangement)
  local lim d; lim=$(date -u -d '10 days ago' +%Y%m%d)
  rclone lsf "$R:montage-joints-utilises" --dirs-only 2>/dev/null | while read -r d; do
    d="${d%/}"
    [[ "$d" =~ ^([0-9]{8})- ]] && [ "${BASH_REMATCH[1]}" -lt "$lim" ] && [ "$d" != "$ST" ] \
      && rclone purge "$R:montage-joints-utilises/$d" -q 2>/dev/null || true
  done
}
F=output/montage-final.mp4
SUM="${GITHUB_STEP_SUMMARY:-/dev/stdout}"
TAG_OUT="${TAG_OUT:-out-montage}"   # essai lancé sur une branche : out-montage-essai (ton résultat reste intact)
[ -s "$F" ] || { echo "::error::Aucune vidéo rendue"; exit 1; }
MB=$(( $(stat -c %s "$F") / 1048576 ))
# verdict du contrôle qualité (1re ligne de PLAN.md) : affiché dans le titre du résultat et l'état de ta release
if head -1 output/PLAN.md 2>/dev/null | grep -q "✅"; then VERDICT="✅ prêt à publier"; else VERDICT="⚠ à vérifier (voir PLAN.md)"; fi
if [ -s output/bloque.flag ]; then VERDICT="🛑 PUBLICATION BLOQUÉE (voir le détail)"; fi
FMT=$(ffprobe -v error -select_streams v:0 -show_entries stream=width,height -of csv=p=0 output/montage-final.mp4 2>/dev/null \
      | awk -F, '{print ($1 >= $2) ? "HORIZONTAL" : "VERTICAL"}')
NAME="A-PUBLIER-montage-${BASE:-video}-${FMT:-video}.mp4"
# ⚡ commentaire en Short : son nom le dit → la publication le programme comme Short (jamais en direct ni en Première)
[ -s output/short.flag ] && NAME="A-PUBLIER-montage-${BASE:-video}-SHORT.mp4"
cp "$F" "output/$NAME"
# vidéo horizontale + Shorts enchaînés : version VERTICALE propre, c'est elle qui part aux Shorts
SNAME="$NAME"; EXTRA=()
if [ -s output/montage-shorts-vertical.mp4 ]; then
  SNAME="pour-les-Shorts-seulement-${BASE:-video}-vertical.mp4"
  # « les deux » formats (ou version verticale en mode commentaire) : la verticale est une 2e vidéo À PUBLIER
  [ -s output/deux-formats.flag ] && SNAME="A-PUBLIER-montage-${BASE:-video}-VERTICAL.mp4"
  cp output/montage-shorts-vertical.mp4 "output/$SNAME"
  EXTRA=("output/$SNAME")
  MBV=$(( $(stat -c %s "output/$SNAME") / 1048576 )); [ "$MBV" -gt "$MB" ] && MB=$MBV
fi
# miniature YouTube (faite avec le montage, sans demande d'IA en plus) : à côté de la vidéo
[ -s output/prompt-miniature.txt ] && EXTRA+=("output/prompt-miniature.txt")   # 🖼 prompt à coller dans Gemini
MINI=""
if [ -s output/miniature.jpg ]; then
  MINI="A-PUBLIER-montage-${BASE:-video}-MINIATURE.jpg"; cp output/miniature.jpg "output/$MINI"; EXTRA+=("output/$MINI")
fi
MINI_V=""   # miniature du DIRECT (16:9, pour le direct vertical), quand une version verticale existe
if [ -s output/miniature-direct.jpg ]; then
  MINI_V="A-PUBLIER-montage-${BASE:-video}-MINIATURE-DIRECT.jpg"; cp output/miniature-direct.jpg "output/$MINI_V"; EXTRA+=("output/$MINI_V")
fi

for t in ${CONSUMED:-}; do  # releases de pièces jointes utilisées : gardées (pour relancer), marquées ✅
  bash scripts/release-status.sh "$t" ok "pièces jointes utilisées par le montage du $(date -u +%d/%m/%Y) — réutilisables en écrivant « $t » dans le champ pieces_jointes" || true
done

# ---------- Google Drive : toujours une copie dans le dossier des résultats ----------
OU=()
REMOTE=""
REL_URL=""
DRIVE_ID=""
if [ -n "${RCLONE_CONF:-}" ]; then
  for _i in 1 2 3; do command -v rclone >/dev/null && break; curl -sSf --retry 3 https://rclone.org/install.sh | sudo bash >/dev/null 2>&1 || sleep 5; done
  mkdir -p ~/.config/rclone && printf '%s\n' "$RCLONE_CONF" > ~/.config/rclone/rclone.conf
  REMOTE=$(grep -m1 -oE '^\[[^]]+\]' ~/.config/rclone/rclone.conf | tr -d '[]')
  DEST_DIR="${RCLONE_DEST:-}"
  [ -n "$DEST_DIR" ] || DEST_DIR="$REMOTE:resultats"
  case "$DEST_DIR" in *:*) DEST_DIR="$REMOTE:${DEST_DIR#*:}";; *) DEST_DIR="$REMOTE:$DEST_DIR";; esac   # bon nom de stockage
  if command -v rclone >/dev/null && [ -n "$REMOTE" ]; then
    if rclone copyto "output/$NAME" "$DEST_DIR/$NAME" --retries 5 --drive-chunk-size 64M -q; then
      L=$(stat -c %s "output/$NAME")
      R=$(rclone size "$DEST_DIR/$NAME" --json 2>/dev/null | python3 -c 'import sys,json;print(json.load(sys.stdin)["bytes"])' 2>/dev/null || echo 0)
      if [ "$L" = "$R" ]; then
        rclone copyto output/PLAN.md "$DEST_DIR/${NAME%.mp4}-PLAN.md" -q || true
        [ -n "$MINI" ] && { rclone copyto "output/$MINI" "$DEST_DIR/$MINI" -q || echo "::warning::Copie Google Drive de la miniature impossible"; }
        [ -n "$MINI_V" ] && { rclone copyto "output/$MINI_V" "$DEST_DIR/$MINI_V" -q || echo "::warning::Copie Google Drive de la miniature du direct impossible"; }
        OU+=("Google Drive \`$DEST_DIR/$NAME\`")
        if [ "$SNAME" != "$NAME" ]; then
          rclone copyto "output/$SNAME" "$DEST_DIR/$SNAME" --retries 5 --drive-chunk-size 64M -q \
            || echo "::warning::Copie Google Drive de la version verticale impossible"
        fi
        DRIVE_ID=$(rclone lsjson "$DEST_DIR/$SNAME" --no-mimetype 2>/dev/null | python3 -c 'import sys,json
try:
    a=json.load(sys.stdin); print(a[0].get("ID","") if a else "")
except Exception: print("")' 2>/dev/null || true)
      else
        echo "::warning::Copie Google Drive incomplète ($L / $R octets)"
      fi
    else
      echo "::warning::Copie Google Drive impossible (espace plein ? jeton RCLONE_CONF expiré ?)"
    fi
  else
    echo "::warning::rclone indisponible : pas de copie Google Drive"
  fi
fi

# ---------- Release GitHub (si < 1,9 Go) ----------
if [ "$MB" -lt "${RELEASE_MAX_MB:-1900}" ]; then
  for t in $(gh release list --repo "$REPO" --limit 100 --json tagName -q '.[].tagName' | grep -Fx "$TAG_OUT" || true); do
    gh release delete "$t" --repo "$REPO" -y --cleanup-tag || true
  done
  { echo "## $VERDICT"; echo; cat output/controle.md 2>/dev/null; echo; echo "🎬 **Ton dernier montage** ($(date -u +%d/%m/%Y)) — remplacé à chaque nouveau montage."
    [ ${#OU[@]} -gt 0 ] && { echo; echo "Copie aussi sur ${OU[0]}."; }
    echo; echo "**Nouveau montage** : Releases → *Draft a new release* → tag \`montage-001\`, \`montage-002\`… → joins ta vidéo (+ photos, vidéos) → *Publish*."; echo; echo "---"; echo;
    head -c 120000 output/PLAN.md; } > /tmp/notes.md
  if gh release create "$TAG_OUT" --repo "$REPO" --prerelease --title "🎬 RÉSULTAT — Montage final — $VERDICT" --notes-file /tmp/notes.md; then
    for i in 1 2 3; do
      if gh release upload "$TAG_OUT" "output/$NAME" "${EXTRA[@]}" output/PLAN.md output/plan.json --repo "$REPO" --clobber; then
        OU+=("[🎬 RÉSULTAT — Montage final](https://github.com/$REPO/releases/tag/$TAG_OUT)")
        REL_URL="https://github.com/$REPO/releases/download/$TAG_OUT/$SNAME"; break
      fi
      sleep 8
    done
  else
    echo "::warning::Release impossible"
  fi
else
  echo "Montage de $MB Mo : trop lourd pour une release GitHub (2 Go max) → Google Drive seulement"
fi

if [ ${#OU[@]} -eq 0 ]; then
  echo "artifact=1" >> "${GITHUB_OUTPUT:-/dev/null}"
  MSG="$VERDICT — montage ($MB Mo) → onglet Actions, ce run, section Artifacts (14 jours)"
else
  MSG="$VERDICT — montage ($MB Mo) → $(IFS='|'; echo "${OU[*]}" | sed 's/|/ + /g')"
  # montage déposé : on retire de montage-joints UNIQUEMENT les fichiers pris par ce montage
  if [ -n "$REMOTE" ] && [ -s input/joints-utilises.txt ]; then
    JD="${JOINTS_DOSSIER:-montage-joints}"
    ranger_joints "$REMOTE" "$JD" input/joints-utilises.txt "solo" \
      && echo "Dossier Drive « $JD » : $(wc -l < input/joints-utilises.txt) fichier(s) rangé(s) dans « montage-joints-utilises » (pour une relance : option « reprendre »)." \
      || echo "::warning::Le dossier « $JD » n'a pas pu être vidé : retire ces fichiers à la main avant la prochaine vidéo."
  fi
fi
# pour les Shorts enchaînés (lancement à la main avec « chaine_shorts = oui ») : où trouver le montage
{ echo "video_url=${REL_URL:-}"; echo "video_id=${DRIVE_ID:-}"; echo "video_nom=$SNAME"; } >> "${GITHUB_OUTPUT:-/dev/null}"
{ echo "### $MSG"; echo; cat output/PLAN.md; } >> "$SUM"
bash scripts/release-status.sh "${SRC_TAG:-}" ok "$MSG"
