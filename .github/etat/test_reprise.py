"""python3 .github/etat/test_reprise.py"""
import reprise as R
J = lambda n, c="failure", steps=(): {"id": 1, "name": n, "conclusion": c, "steps": [{"name": s, "conclusion": k, "started_at": "x"} for s, k in steps]}
RUN = {"conclusion": "failure", "run_attempt": 1}
MORT = lambda j: (["Process completed with exit code 143."], "x\n##[error]The runner has received a shutdown signal. This can happen when…")
PERDU = lambda j: (["The hosted runner lost communication with the server. Anything in your workflow…"], "")
VRAI = lambda j: (["Process completed with exit code 1."], "❌ quota épuisé")
d = lambda run=RUN, jobs=(J("assemble", steps=[("Assembler", "success"), ("Publier le résultat", "skipped")]),), rec=(), i=MORT: R.decider(run, list(jobs), list(rec), i)[0]
assert d() and d(i=PERDU)
assert not d(i=VRAI)                                                       # vraie erreur
assert not d(run={**RUN, "run_attempt": 3}) and d(run={**RUN, "run_attempt": 2})
assert not d(run={**RUN, "conclusion": "cancelled"}) and not d(run={**RUN, "conclusion": "success"})
assert not d(rec=[1])                                                      # il a déjà relancé
assert not d(jobs=[J("assemble", steps=[("Publication automatique (liveYOUTUBE-AUTO)", "success")])])
assert not d(jobs=[J("a", steps=[("Publier le résultat", "failure")])])
assert d(jobs=[J("render 1"), J("signal-failure"), J("render 2", "success", [("Publier", "success")])])
assert not R.decider(RUN, [J("a"), J("b")], [], lambda j: MORT(j) if j["name"] == "a" else VRAI(j))[0]     # une panne + une vraie erreur
print("✅ reprise : tout passe")
