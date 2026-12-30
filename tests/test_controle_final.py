"""Contrôle final : bloque seulement ce qui est prouvé, laisse partir le reste."""
import subprocess
import pytest
from montage import controle_final as CF


@pytest.fixture(scope="module")
def videos(tmp_path_factory):
    d = tmp_path_factory.mktemp("cf")
    def v(nom, f):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f, "-pix_fmt", "yuv420p", str(d / nom)], check=True)
        return d / nom
    ok = v("ok.mp4", "testsrc2=s=640x360:r=10:d=100")
    noir = v("noir.mp4", "testsrc2=s=640x360:r=10:d=40,drawbox=t=fill:c=black:enable='between(t,20,26)'")
    return ok, noir


def test_ecran_vide_bloque_sauf_extrait(videos):
    ok, noir = videos
    assert CF.ecrans_vides(ok) == []
    v = CF.ecrans_vides(noir)
    assert len(v) == 1 and abs(v[0][0] - 20) <= 1 and abs(v[0][1] - 26) <= 1
    assert CF.ecrans_vides(noir, [(19, 27)]) == []


def _ia(confirme, vus):
    def f(q, img):
        assert img[:2] == b"\xff\xd8"
        vus.append(q)
        if "planche de" in q:
            return {"problemes": [{"image": 2, "type": "autre_sujet", "pourquoi": "ministère indien"}, {"image": 99, "type": "erreur"}, "x"]
                    if "image 1 (0:05)" in q else []}
        return confirme
    return f


def test_confirme_bloque(videos):
    vus = []
    r = CF.controler(_ia({"hors_sujet": True, "certitude": 95, "pourquoi": "MEA India"}, vus), videos[0], "Oman", [(10, 20, "عمان")])
    assert r["bloquants"] == ["0:15 — image hors sujet : MEA India"] and r["vues"] == 10
    assert "عمان" in vus[0] and CF.texte(r)[0].startswith("## 🛑")


@pytest.mark.parametrize("rep", [{"hors_sujet": True, "certitude": 60}, {"hors_sujet": False, "certitude": 99}, None, {"certitude": "?"}])
def test_doute_laisse_partir(videos, rep):
    r = CF.controler(_ia(rep, []), videos[0], "Oman")
    assert not r["bloquants"] and r["notes"]


def test_ia_absente_laisse_partir(videos):
    r = CF.controler(lambda q, i: None, videos[0], "Oman")
    assert not r["bloquants"] and "non contrôlée" in r["notes"][0]


def test_extraits_pas_juges(videos):
    vus = []
    CF.controler(_ia(None, vus), videos[0], "Oman", (), [(0, 60)])
    assert "0:05" not in vus[0] and "(1:05)" in vus[0]
