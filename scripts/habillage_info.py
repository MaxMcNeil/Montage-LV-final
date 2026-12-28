"""Fabrique le fond de plateau et les transitions discrètes de la chaîne (style chaîne info, bleu-blanc-rouge).
Se lance à la main quand on veut les refaire : python3 scripts/habillage_info.py"""
import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

CH = Path(__file__).resolve().parents[1] / "chaines" / "fr"
W, H, FPS = 1920, 1080, 30
BLEU, BLANC, ROUGE = (28, 88, 200), (246, 243, 232), (210, 22, 32)


def fond():
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    halo = np.clip(1 - np.hypot((x - W * 0.68) / (W * 0.75), (y - H * 0.34) / (H * 0.95)), 0, 1)[..., None]
    base = np.array((6, 11, 26), np.float32) + halo * np.array((16, 40, 80), np.float32)
    rouge = np.clip(1 - np.hypot((x - W * 0.02) / (W * 0.5), (y - H * 1.05) / (H * 0.7)), 0, 1)[..., None]
    base += rouge * np.array((60, -4, -8), np.float32)
    bruit = np.random.default_rng(3).normal(0, 1.1, (H, W, 1))        # jamais de « marches » dans le dégradé
    im = Image.fromarray(np.clip(base + bruit, 0, 255).astype(np.uint8)).convert("RGBA")
    g = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(g)
    cx, cy, r = W * 0.76, H * 0.46, H * 0.62                           # globe filaire, discret
    for k in range(9):
        a = abs(math.cos(k * math.pi / 9)) * r
        d.ellipse((cx - a, cy - r, cx + a, cy + r), outline=(130, 175, 255, 30), width=2)
    for k in range(1, 9):
        yy = cy - r * math.cos(k * math.pi / 9)
        a = r * math.sin(k * math.pi / 9)
        d.ellipse((cx - a, yy - a * 0.13, cx + a, yy + a * 0.13), outline=(130, 175, 255, 28), width=2)
    for k in range(-24, 25):                                            # sol du plateau en perspective
        d.line((W / 2 + k * 26, H * 0.80, W / 2 + k * 190, H), fill=(130, 175, 255, 20), width=2)
    for k in range(6):
        d.line((0, H * 0.80 + 7 * k * k, W, H * 0.80 + 7 * k * k), fill=(130, 175, 255, 22), width=2)
    for i, c in enumerate((BLEU, BLANC, ROUGE)):
        d.rectangle((i * W / 3, H - 9, (i + 1) * W / 3, H), fill=c + (215,))
    im.alpha_composite(g)
    im.convert("RGB").save(CH / "fond-plateau.jpg", quality=93)


def _logo(taille, alpha=1.0):
    lg = Image.open(CH / "logo.png").convert("RGBA").resize((taille, taille), Image.LANCZOS)
    if lg.getchannel("A").getextrema()[0] == 255:                       # logo carré : rond
        m = Image.new("L", lg.size, 0)
        ImageDraw.Draw(m).ellipse((0, 0, taille - 1, taille - 1), fill=255)
        lg.putalpha(m)
    lg.putalpha(lg.getchannel("A").point(lambda v: int(v * alpha)))
    return lg


def _ease(p):
    return p * p * (3 - 2 * p)


def ruban(p):
    """Trois rubans fins en biais qui traversent l'image, petit logo au milieu."""
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    x = -520 + _ease(p) * (W + 1040)
    for i, (c, lg) in enumerate(((BLEU, 90), (BLANC, 36), (ROUGE, 90))):
        x0 = x + (-130, -22, 36)[i]
        d.polygon([(x0 + 170, 0), (x0 + 170 + lg, 0), (x0 - 170 + lg, H), (x0 - 170, H)], fill=c + (215,))
    im.alpha_composite(_logo(150), (int(x - 75), H // 2 - 75)) if -75 < x < W - 75 else None
    return im


def anneau(p):
    """Anneaux fins tricolores qui s'ouvrent depuis le petit logo."""
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    force = math.sin(math.pi * p)
    for i, c in enumerate((BLEU, BLANC, ROUGE)):
        r = 110 + _ease(p) * 900 - i * 34
        if r > 20:
            d.ellipse((W / 2 - r, H / 2 - r, W / 2 + r, H / 2 + r), outline=c + (int(230 * force),), width=12)
    im.alpha_composite(_logo(230, min(1.0, force * 1.3) * 0.92), (W // 2 - 115, H // 2 - 115))
    return im


def filets(p):
    """Deux filets tricolores qui se croisent en haut et en bas : le plus discret des trois."""
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    long_ = W * 0.62
    for haut, sens in ((70, 1), (H - 86, -1)):
        x = -long_ + _ease(p) * (W + long_) if sens > 0 else W - _ease(p) * (W + long_)
        for i, c in enumerate((BLEU, BLANC, ROUGE)):
            d.rectangle((x + i * long_ / 3, haut, x + (i + 1) * long_ / 3, haut + 14), fill=c + (240,))
    return im


def video(nom, dessin, duree=1.25):
    """Image transparente + le son d'origine du pack (déjà grave et bas)."""
    cible = CH / "habillage" / f"{nom}_ALPHA.webm"
    with tempfile.TemporaryDirectory() as t:
        n = int(round(duree * FPS))
        for k in range(n):
            dessin(k / (n - 1)).save(f"{t}/{k:03d}.png")
        son = f"{t}/son.ogg"
        a = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(cible), "-vn", "-c:a", "libopus", son]).returncode == 0
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-framerate", str(FPS), "-i", f"{t}/%03d.png"] + (["-i", son] if a else [])
                       + ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "30", "-auto-alt-ref", "0"]
                       + (["-c:a", "copy"] if a else []) + ["-t", f"{duree}", f"{t}/out.webm"], check=True)
        cible.write_bytes(Path(f"{t}/out.webm").read_bytes())


if __name__ == "__main__":
    fond()
    video("T1_Transition_Tricolore", ruban)
    video("T2_Transition_Iris-Logo", anneau)
    video("T3_Transition_Coup-de-Sabre", filets)
