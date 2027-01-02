import glob, json, os, pytest
from montage import commentaire as C
MOTS = lambda t: [{"w": w} for w in t.split()]
A = "▶ 🎙 COMMENTAIRE\n" + " ".join(f"le robot numero {i} remplace un ouvrier de l'usine {i*7} sans jamais dormir" for i in range(30))
B = "▶ 🎙 COMMENTAIRE\n" + " ".join(f"la princesse {i} refuse l'accord signe par le ministre {i*3} du petrole" for i in range(30))
LA = {"video": "robert.mp4", "passages": [{"start": 1, "end": 5}], "script": A}
LB = {"video": "riyad.mp4", "passages": [{"start": 2, "end": 9}], "script": B}
VA = MOTS(" ".join(A.split("\n")[1:]))
def test_bonne_liste(): d, m, s = C.verifier_sujet(LA, VA, ["01_robert.mp4"], lambda: 1/0); assert d is LA and not s
def test_mauvaise_liste_arret(): assert C.verifier_sujet(LB, VA, ["riyad.mp4"], lambda: [LB])[2]
def test_mauvaise_liste_reparee(): d, m, s = C.verifier_sujet(LB, VA, ["01_robert.mp4"], lambda: [LB, LA]); assert d is LA and not s
def test_bonne_liste_mais_video_absente(): assert C.verifier_sujet(LB, VA, ["riyad.mp4"], lambda: [LA])[2]
def test_sans_script(monkeypatch):
    monkeypatch.setattr(C, "script_du_commentaire", lambda d: ""); assert not C.verifier_sujet({"passages": [1]}, VA, [])[2]
def test_voix_courte(): assert not C.verifier_sujet(LB, VA[:50], [])[2]
def test_suivi_a_moitie(): assert not C.verifier_sujet(LA, VA[: len(VA) // 2] + MOTS("autre chose " * 200), [])[2]
