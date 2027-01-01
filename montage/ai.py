"""Accès à l'IA (gratuit) : réutilise le moteur de Vid-o-presse-finder (rotation des 5 clés Gemini, tous les modèles
gratuits, relais Groq → Cerebras → OpenRouter, mémoire des quotas). Si ce moteur est indisponible, un client
minimal intégré prend le relais (Gemini puis Groq). Jamais bloquant : sans IA, le montage se fait quand même."""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time

import requests

log = logging.getLogger("montage.ai")


def keys(*names: str) -> list[str]:
    out = []
    for n in names:
        for k in re.split(r"[\s,;]+", os.environ.get(n, "") or ""):
            k = k.strip()
            if k and k not in out:
                out.append(k)
    return out


def mode_payant() -> bool:
    return bool(os.environ.get("GEMINI_PAYANTE", "").strip()) and os.environ.get("IA_MODE", "").strip().lower() != "gratuit"


def groq_keys() -> list[str]:
    ks = keys("GROQ_API_KEYS", "GROQ_API_KEY", "GROQ_API_KEYS_PLUS")
    ks += [k for k in keys("FALLBACK_LLM_KEYS") if k.startswith("gsk_") and k not in ks]
    return ks


def parse_json_loose(t: str):
    t = (t or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except ValueError:
        pass
    for a, b in (("{", "}"), ("[", "]")):
        i, j = t.find(a), t.rfind(b)
        if i >= 0 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except ValueError:
                continue
    raise ValueError("réponse IA illisible")


def gemini_models(key: str, timeout: float = 20) -> list[str]:
    """Modèles Flash RÉELLEMENT accessibles avec cette clé, du plus récent au plus ancien (liste demandée à Google :
    gratuite, ne consomme aucun quota). Aucun nom figé : un modèle retiré par Google disparaît tout seul.
    Repli (Google injoignable) : les alias « latest », qui suivent toujours le dernier modèle."""
    base = ["gemini-flash-latest", "gemini-flash-lite-latest"]
    try:
        r = requests.get("https://generativelanguage.googleapis.com/v1beta/models", params={"key": key, "pageSize": 200},
                         timeout=timeout)
        if r.status_code != 200:
            return base
        found = []
        for m in r.json().get("models") or []:
            name = str(m.get("name") or "").replace("models/", "")
            acts = m.get("supportedGenerationMethods") or []
            if "flash" in name and "generateContent" in acts and not re.search(r"image|tts|audio|live|embed|think", name):
                found.append(name)

        def rank(n):
            v = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
            ver = float(v.group(1)) if v else 0.0
            return (-ver, "lite" in n, "preview" in n or "exp" in n, len(n))
        found.sort(key=rank)
        return list(dict.fromkeys(["gemini-flash-latest"] + found + base))
    except (requests.RequestException, ValueError):
        return base


class _MiniGemini:
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"

    def __init__(self, ks):
        self.keys = ks
        self.dead: set = set()
        self.i = 0
        self._models = None

    @property
    def MODELS(self):   # découverts une fois, au premier besoin (secours seulement)
        if self._models is None:
            self._models = gemini_models(self.keys[0])[:8]
            log.info("IA de secours : modèles Gemini %s", ", ".join(self._models))
        return self._models

    def json(self, prompt, image=None, timeout=150):
        parts = []
        if image:
            parts.append({"inline_data": {"mime_type": image[0], "data": base64.b64encode(image[1]).decode()}})
        parts.append({"text": prompt})
        last = ""
        for _ in range(len(self.keys) * len(self.MODELS)):
            k = self.keys[self.i % len(self.keys)]
            self.i += 1
            for m in self.MODELS:
                if (k, m) in self.dead:
                    continue
                try:
                    r = requests.post(self.URL.format(m=m), params={"key": k}, timeout=timeout, json={
                        "contents": [{"role": "user", "parts": parts}],
                        "safetySettings": [{"category": c, "threshold": "BLOCK_NONE"} for c in ("HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH", "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")],
                        "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"}})
                except requests.RequestException as e:
                    last = str(e)
                    continue
                if r.status_code == 200:
                    try:
                        return parse_json_loose(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                    except (KeyError, IndexError, ValueError) as e:
                        last = str(e)
                        continue
                last = f"HTTP {r.status_code} {r.text[:120]}"
                # écarté pour le run : modèle introuvable/refusé à CETTE clé, ou quota du JOUR ; une limite par minute
                # (429 sans « per day ») est passagère : ni la clé ni le modèle ne sont condamnés
                if r.status_code in (404, 410, 400, 403) or (r.status_code == 429 and re.search(
                        r"per ?day|perday|daily", r.text, re.I)):
                    self.dead.add((k, m))
                elif r.status_code == 429:
                    time.sleep(5)
                if r.status_code >= 500:
                    time.sleep(3)
        raise RuntimeError(f"Gemini indisponible : {last}")


class _MiniGroq:
    URL = "https://api.groq.com/openai/v1/chat/completions"
    MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")

    def __init__(self, ks):
        self.keys = ks
        self.morts = set()

    def json(self, prompt, image=None, timeout=120):
        if image:
            raise RuntimeError("Groq : pas d'image")
        last = ""
        # chaque modèle Groq a SES limites : un modèle saturé (429) ou retiré → le suivant AUSSITÔT
        modeles = list(dict.fromkeys([self.MODEL, "openai/gpt-oss-120b", "llama-3.3-70b-versatile", "qwen/qwen3-32b"]))
        for k in self.keys:
            for mod in modeles:
                if (k, mod) in self.morts:
                    continue
                try:
                    r = requests.post(self.URL, headers={"Authorization": f"Bearer {k}"}, timeout=timeout, json={
                        "model": mod, "temperature": 0.3, "response_format": {"type": "json_object"},
                        "messages": [{"role": "user", "content": prompt + "\n\nRéponds uniquement en JSON."}]})
                except requests.RequestException as e:
                    last = str(e)
                    continue
                if r.status_code == 200:
                    try:
                        return parse_json_loose(r.json()["choices"][0]["message"]["content"])
                    except (KeyError, IndexError, ValueError) as e:
                        last = str(e)
                        continue
                last = f"HTTP {r.status_code} {r.text[:120]}"
                if r.status_code == 410 or r.status_code in (400, 404) and re.search(r"model|terms acceptance|decommission", r.text, re.I) \
                        or (r.status_code == 429 and re.search(r"per ?day|daily|tpd|rpd", r.text, re.I)):
                    self.morts.add((k, mod))      # retiré, réservé ou quota du jour de CE modèle : plus réessayé
        raise RuntimeError(f"Groq indisponible : {last}")


class AI:
    payant = False            # valeurs par défaut (objets créés sans __init__, ex. tests)
    payante_morte = False
    mini_libre: list = []

    def __init__(self):
        self.router = None
        self.mini = []
        self.calls = 0
        self.errors: list[str] = []     # échecs réels (aucune source n'a répondu)
        self.recovered = 0              # incidents rattrapés par une autre source (sans effet sur le montage)
        self.waited = 0
        self.by_source: dict[str, int] = {}   # qui a répondu : Gemini / relais (Groq, Cerebras, OpenRouter) / aucun
        try:   # compteur de coût branché même si le moteur principal échoue (le client intégré passe aussi par requests)
            from quote_finder import cout_ia as _cout
            _cout.installer()
        except Exception:  # noqa: BLE001
            pass
        try:
            from quote_finder.llm import LLMRouter  # moteur de Vid-o-presse-finder (cloné par le workflow)
            r = LLMRouter.from_env()
            if r.has_text:
                self.router = r
                log.info("IA : moteur Vid-o-presse-finder (rotation des clés et des modèles)")
        except Exception as e:  # noqa: BLE001
            log.info("IA : moteur Vid-o-presse-finder indisponible (%s) → client intégré", str(e)[:120])
        libre = []
        g = keys("GEMINI_API_KEYS", "GEMINI_API_KEY", "GEMINI_API_KEYS_PLUS", "GEMINI_API_KEYS_PARTAGE")
        if g:
            libre.append(_MiniGemini(g))
        gq = groq_keys()
        if gq:
            libre.append(_MiniGroq(gq))
        # MODE CLÉ PAYANTE (secret GEMINI_PAYANTE) : seule cette clé Gemini sert ; les clients gratuits restent en
        # réserve et ne prennent le relais que si Google refuse la clé payante (facturation coupée…).
        self.payant = mode_payant()
        self.payante_morte = False
        self.mini_libre = []
        if self.payant:
            os.environ["GEMINI_PAYANT"] = "1"
            self.mini, self.mini_libre = [_MiniGemini([os.environ["GEMINI_PAYANTE"].strip()])], libre
        else:
            self.mini = libre

    @property
    def ok(self) -> bool:
        return bool(self.router or self.mini)

    def _gem_used(self) -> int:
        try:
            return sum((self.router.gemini.used or {}).values()) if self.router and self.router.gemini else 0
        except Exception:  # noqa: BLE001
            return 0

    def _count(self, src: str) -> None:
        self.by_source[src] = self.by_source.get(src, 0) + 1

    def _clients(self):
        if self.payant and not self.payante_morte and self.router is not None and not getattr(self.router, "payant", True):
            self.payante_morte = True       # le moteur principal a constaté le refus de la clé payante
        return self.mini + (self.mini_libre if self.payante_morte else [])

    def _once(self, prompt, image, media_key, errs):
        if self.router:
            try:
                g0 = self._gem_used()
                r = self.router.generate_json(prompt, inline_media=image, media_key=media_key)
                self._count("Gemini" if self._gem_used() > g0 else "relais")
                return r
            except Exception as e:  # noqa: BLE001
                errs.append(str(e)[:160])
                log.warning("IA (moteur principal) : %s", str(e)[:160])
        for c in self._clients():
            if isinstance(c, _MiniGroq) and len(prompt) > 18_000:
                continue   # offre gratuite Groq ≈ 8 000 jetons par requête : une requête aussi longue serait refusée (413)
            try:
                r = c.json(prompt, image=image)
                self._count("Gemini" if isinstance(c, _MiniGemini) else "relais Groq")
                return r
            except Exception as e:  # noqa: BLE001
                errs.append(str(e)[:160])
                log.warning("IA (%s) : %s", type(c).__name__, str(e)[:160])
                if self.payant and not self.payante_morte and c is self.mini[0] and re.search(
                        r"HTTP (401|402|403)|API.?key|API_KEY|BILLING_DISABLED|billing (is |has been )?(not enabled|disabled)|"
                        r"credits? (are )?depleted|prepayment", str(e), re.I) and not re.search(r"HTTP 429|RESOURCE_EXHAUSTED", str(e)):
                    # (26/12/2026) un simple 429 « …check your plan and billing details » n'est PAS des crédits épuisés
                    self.payante_morte = True
                    # 🛑 règle : jamais de montage de repli (gratuit / sans IA) publié → arrêt net, rien n'est publié.
                    # Repli gratuit volontaire : variable MONTAGE_REPLI_GRATUIT = oui.
                    if os.environ.get("MONTAGE_REPLI_GRATUIT", "").lower() != "oui":
                        msg = ("IA payante indisponible (crédits Gemini épuisés ou clé refusée) : montage ARRÊTÉ, rien n'est publié. "
                               "Recharge https://aistudio.google.com/projects puis relance le même montage.")
                        try:
                            if os.environ.get("GITHUB_STEP_SUMMARY"):
                                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as _f:
                                    _f.write(f"\n### 🛑 {msg}\n")
                        except OSError:
                            pass
                        log.error("::error::%s", msg)
                        raise SystemExit(1)
                    try:
                        if os.environ.get("GITHUB_STEP_SUMMARY"):
                            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as _f:
                                _f.write("\n### ⚠️ Clé Gemini PAYANTE refusée par Google : ce lancement a tourné sur les API GRATUITES. Vérifie la facturation (console Google Cloud) ou le secret GEMINI_PAYANTE.\n")
                    except OSError:
                        pass
                    log.warning("::warning::Clé Gemini PAYANTE refusée par Google → ce run repasse sur les API GRATUITES. "
                                "Vérifie la facturation ou le secret GEMINI_PAYANTE.")
                    return self._once(prompt, image, media_key, errs)
        return None

    def json(self, prompt: str, image: tuple | None = None, media_key: str = ""):
        """Réponse JSON de l'IA, ou None si toute l'IA est indisponible (le montage continue sans).
        Un moteur qui échoue alors qu'un autre répond = incident RATTRAPÉ (compté, pas affiché comme une erreur).
        Tous en échec à cause d'une limite de débit (429 / quota) : une 2e tentative après une pause."""
        self.calls += 1
        errs: list[str] = []
        r = self._once(prompt, image, media_key, errs)
        if r is None and errs and any(re.search(r"429|quota|rate|limit|RESOURCE_EXHAUSTED|timeout|tempor|503|502|500", e, re.I)
                                      for e in errs) and self.waited < 240:
            log.info("IA : toutes les sources momentanément saturées → nouvel essai dans 45 s")
            time.sleep(45)
            self.waited += 45
            r = self._once(prompt, image, media_key, errs)
        if r is None:
            self._count("sans réponse")
            self.errors.extend(errs)
        elif errs:
            self.recovered += len(errs)
        return r

    def usage_line(self) -> str:
        """« IA : 34 demandes — Gemini 31 (gemini-2.5-flash 25, gemini-2.5-flash-lite 6), relais 3 » (PLAN.md)."""
        if not self.calls:
            return "IA : aucune demande"
        parts = []
        for k in ("Gemini", "relais", "relais Groq", "sans réponse"):
            n = self.by_source.get(k, 0)
            if not n:
                continue
            if k == "Gemini" and self.router and getattr(self.router, "gemini", None):
                det = ", ".join(f"{m} {c}" for m, c in sorted((self.router.gemini.used or {}).items(), key=lambda x: -x[1]))
                parts.append(f"Gemini {n}" + (f" ({det})" if det else ""))
            elif k == "relais":
                parts.append(f"relais Groq / Cerebras / OpenRouter {n}")
            else:
                parts.append(f"{k} {n}")
        return f"IA : {self.calls} demande(s) — " + ", ".join(parts)

    def save_quota(self):
        try:
            from quote_finder import quota
            quota.state().save()
        except Exception:  # noqa: BLE001
            pass
