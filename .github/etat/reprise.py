"""🔁 REPRISE AUTOMATIQUE (02/01/2027) — la machine GitHub s'est éteinte en plein travail : le lancement repart tout seul, là où il s'est arrêté
(seuls les morceaux tombés sont refaits). Sans IA, sans cron : seulement après TES lancements.

Relance SEULEMENT si c'est une panne de machine. Jamais si :
  • une vraie erreur est dans le journal (quota, fichier illisible, réglage…) : relancer ne servirait à rien ;
  • tu as annulé toi-même, ou tu as déjà relancé le même workflow (sinon vidéo en double) ;
  • quelque chose est peut-être déjà parti sur YouTube / TikTok / en direct ;
  • c'est déjà le 3e essai."""
import json
import os
import re
import subprocess
import sys
import time

REPO = os.environ.get("GITHUB_REPOSITORY", "")
ESSAIS_MAX = 3
PANNE = re.compile(r"(?i)received a shutdown signal|lost communication with the server|hosted runner (?:lost|encountered)|runner (?:service is stopped|has been terminated|was terminated)|"
                   r"job was not acquired by runner|(?:the )?job was not started because|internal (?:server )?error occurred|No space left on device|exit code 137\b")
# étapes de ménage ou d'alerte : leur échec vient de la panne, il ne dit rien de plus
SIGNAL = re.compile(r"(?i)signal|nettoyage|état|alerte|prévenir")
ENVOI = re.compile(r"(?i)publi(?!er les morceaux)|youtube|tiktok|facebook|programm|diffus|en direct|envoy|lancer (?:les |le )?(?:shorts|montage|fond vert)")


def gh(chemin, brut=False, post=False):
    r = subprocess.run(["gh", "api", *(["-X", "POST"] if post else []), chemin], capture_output=True, text=True, errors="replace", timeout=180)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout)[-200:])
    return r.stdout if brut else json.loads(r.stdout or "{}")


def panne_du_job(job, annotations, journal):
    """True = machine tombée pendant ce job."""
    if PANNE.search(" ".join(annotations)):
        return True
    fin = "\n".join((journal or "").splitlines()[-120:])
    return bool(PANNE.search(fin))


def decider(run, jobs, plus_recents, infos):
    """(relancer ?, raison). infos(job) → (annotations, journal)."""
    if run.get("conclusion") != "failure":
        return False, "lancement réussi ou annulé par toi"
    if int(run.get("run_attempt") or 1) >= ESSAIS_MAX:
        return False, f"déjà {ESSAIS_MAX} essais : ce n'est plus un accident"
    if plus_recents:
        return False, "tu as déjà relancé ce workflow"
    rates = [j for j in jobs if j.get("conclusion") == "failure" and not SIGNAL.search(j.get("name") or "")]
    if not rates:
        return False, "aucun travail en échec"
    for j in rates:
        if not panne_du_job(j, *infos(j)):
            return False, f"vraie erreur dans « {j.get('name')} » (pas une panne de machine)"
    for j in rates:
        for s in j.get("steps") or []:
            if s.get("conclusion") in ("success", "failure") and s.get("started_at") and ENVOI.search(s.get("name") or ""):
                return False, f"« {s['name']} » était déjà commencé : relance automatique refusée pour ne rien publier en double"
    return True, "la machine GitHub s'est éteinte pendant : " + ", ".join(j.get("name") or "?" for j in rates)


def main():
    rid = os.environ["RUN_ID"]
    run = gh(f"repos/{REPO}/actions/runs/{rid}")
    jobs = gh(f"repos/{REPO}/actions/runs/{rid}/jobs?per_page=100").get("jobs") or []

    def recents():
        l = gh(f"repos/{REPO}/actions/workflows/{run['workflow_id']}/runs?per_page=20").get("workflow_runs") or []
        return [x for x in l if x["id"] != run["id"] and x["created_at"] > run["created_at"]]

    def infos(j):
        try:
            ann = [str(a.get("message") or "") for a in gh(f"repos/{REPO}/check-runs/{j['id']}/annotations")]
        except Exception:  # noqa: BLE001
            ann = []
        try:
            log = gh(f"repos/{REPO}/actions/jobs/{j['id']}/logs", brut=True)
        except Exception:  # noqa: BLE001 - machine morte : parfois aucun journal
            log = ""
        return ann, log
    ok, raison = decider(run, jobs, recents(), infos)
    titre = f"{run.get('name')} n° {run.get('run_number')} (essai {run.get('run_attempt')})"
    if ok:
        time.sleep(int(os.environ.get("PAUSE", "60")))
        if recents():
            ok, raison = False, "tu as relancé ce workflow entre-temps"
    if ok:
        err = ""
        for k in range(4):
            try:
                gh(f"repos/{REPO}/actions/runs/{rid}/rerun-failed-jobs", brut=True, post=True)
                break
            except Exception as e:  # noqa: BLE001 - GitHub encore en panne
                err = str(e)
                time.sleep(30 * (k + 1))
        else:
            ok, raison = False, f"GitHub refuse la relance ({err[:120]}) — à la main : gh run rerun {rid} --failed -R {REPO}"
            print(f"::warning::{raison}")
    ligne = f"🔁 {titre} : relancé tout seul — {raison}" if ok else f"{titre} : pas de relance — {raison}"
    print(ligne)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8").write(ligne + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
