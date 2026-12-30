"""Ta vidéo horizontale en montage vertical : ton cadre montre ta tête entière, sans agrandir l'image déjà zoomée."""
from pathlib import Path

from montage.render import Ctx


def ctx(w, h, fh, cx=0.38, cy=0.41):
    return Ctx(Path("x"), {"w": w, "h": h}, {"cx": cx, "cy": cy, "fh": fh}, "v", Path("."), Path("n"), None)


def test_tete_entiere_dans_le_cadre():
    for w, h in ((1920, 1080), (1280, 720)):
        for fh in (0.15, 0.3, 0.48):
            for cx in (0.1, 0.38, 0.9):
                c = ctx(w, h, fh, cx)
                l, hh, x, y = c._carte_large(1056, 940)
                assert 0 <= x and x + l <= w and 0 <= y and y + hh <= h and l % 2 == 0 and hh % 2 == 0
                assert abs(l / hh - 1056 / 940) < 0.02
                assert y <= max(0, (0.41 - 0.62 * fh) * h) + 2          # le haut du crâne n'est jamais coupé


def test_video_verticale_inchangee():
    assert not ctx(1080, 1920, 0.2).large
    assert ctx(1080, 1920, 0.2).carte_chain() == ctx(1080, 1920, 0.2).full_chain(1.0)
