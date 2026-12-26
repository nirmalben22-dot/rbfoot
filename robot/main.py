"""Point d'entrée : python -m robot.main --mode run|check"""
from __future__ import annotations

import argparse
import logging
import sys

from .actualites import Actualites
from .base import DOSSIER_SORTIE, Etat, charger_config, configurer_journal, jour_utc, secret
from .direct import Direct
from .quiz import QuizQuotidien
from .services import ApiFootball, ErreurCritique, ErreurService, EspnFootball, Gemini, Publieur

log = logging.getLogger("robot")


def _source_direct(cfg: dict) -> str:
    return str(cfg.get("direct", {}).get("source", "espn")).lower()


def verifier(cfg: dict) -> int:
    """Vérifie chaque clé et chaque source, puis affiche un diagnostic clair."""
    ok = True
    print("\n=========== VÉRIFICATION DU ROBOT ===========\n")

    source = _source_direct(cfg)
    comps = cfg.get("direct", {}).get("competitions", [])
    ids = {int(x["id"]) for x in comps}

    if source in ("espn", "auto"):
        try:
            espn = EspnFootball(comps)
            st = espn.statut()
            n = len(espn.matchs_du_jour(jour_utc(), ids))
            print(
                f"✅ Direct ({st['source']}) : connecté sur {st['nb_ligues']} compétitions "
                f"({n} match(s) aujourd'hui)."
            )
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  Direct (ESPN) : {e}")
            if source == "espn":
                ok = False

    if source in ("api_football", "auto"):
        cle = secret("API_FOOTBALL_KEY")
        if not cle:
            if source == "api_football":
                print("❌ API_FOOTBALL_KEY manquante (Secrets GitHub).")
                ok = False
        else:
            api = ApiFootball(cle)
            try:
                st = api.statut()
                abo = st.get("subscription", {})
                req = st.get("requests", {})
                print(
                    f"✅ API-Football : forfait « {abo.get('plan')} », "
                    f"{req.get('current')}/{req.get('limit_day')} appels utilisés aujourd'hui."
                )
                try:
                    n = len(api.matchs_du_jour(jour_utc(), ids))
                    print(f"✅ API-Football : accès aux matchs du jour OK ({n} match(s)).")
                except Exception as e:  # noqa: BLE001
                    print(f"⚠️  API-Football : clé valide, mais matchs du jour refusés :\n    {e}")
                    if source == "api_football":
                        ok = False
            except Exception as e:  # noqa: BLE001
                symbole = "❌" if source == "api_football" else "⚠️ "
                print(f"{symbole} API-Football : {e}")
                if source == "api_football":
                    ok = False

    cle = secret("GEMINI_API_KEY")
    if not cle:
        print("❌ GEMINI_API_KEY manquante.")
        ok = False
    else:
        try:
            g = Gemini(cle, cfg.get("gemini", {}).get("modeles", []))
            rep = g.json('Réponds exactement {"ok": true}')
            print(f"✅ Gemini : répond correctement ({rep}).")
        except Exception as e:  # noqa: BLE001
            print(f"❌ Gemini : {e}")
            ok = False

    pid, jeton = secret("FB_PAGE_ID"), secret("FB_PAGE_TOKEN")
    if not pid or not jeton:
        print("❌ FB_PAGE_ID ou FB_PAGE_TOKEN manquant.")
        ok = False
    else:
        try:
            p = Publieur(pid, jeton, cfg.get("facebook", {}).get("version_api", "v25.0"), True, DOSSIER_SORTIE)
            print(f"✅ Facebook : connecté à la page « {p.verifier()} ».")
        except Exception as e:  # noqa: BLE001
            print(f"❌ Facebook : {e}")
            ok = False

    import time as _t
    import feedparser
    import requests
    from .actualites import liste_flux
    from .services import UA

    print("\n--- Sources d'actualités (articles des dernières 24 h) ---")
    for flux in liste_flux(cfg.get("actualites", {})):
        try:
            r = requests.get(flux["url"], headers=UA, timeout=20)
            r.raise_for_status()
            n = len(feedparser.parse(r.content).entries)
            print(f"{'✅' if n else '⚠️ '} {flux['nom']} : {n} article(s).")
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  {flux['nom']} illisible ({e}).")
        if flux.get("genre") == "google":
            _t.sleep(1)

    print("\n" + ("🎉 Tout est prêt." if ok else "Corrigez les points marqués ❌ puis relancez la vérification.") + "\n")
    return 0 if ok else 1


def _lancer_direct(cfg: dict, etat: Etat, pub: Publieur) -> None:
    source = _source_direct(cfg)
    comps = cfg.get("direct", {}).get("competitions", [])
    cle = secret("API_FOOTBALL_KEY")

    if source == "espn":
        Direct(cfg, etat, EspnFootball(comps), pub).lancer()
        return

    if source == "api_football":
        if not cle:
            raise ErreurCritique("Direct : API_FOOTBALL_KEY absente.")
        Direct(cfg, etat, ApiFootball(cle, etat), pub).lancer()
        return

    # Mode "auto" : tente API-Football si la clé existe, sinon bascule automatiquement sur ESPN
    if cle:
        try:
            Direct(cfg, etat, ApiFootball(cle, etat), pub).lancer()
            return
        except Exception as e:  # noqa: BLE001
            log.warning("API-Football indisponible (%s), bascule automatique sur ESPN gratuit.", e)
    Direct(cfg, etat, EspnFootball(comps), pub).lancer()


def lancer(cfg: dict, test: bool) -> int:
    erreurs_critiques: list[str] = []
    etat = Etat()
    pub = Publieur(
        secret("FB_PAGE_ID"),
        secret("FB_PAGE_TOKEN"),
        cfg.get("facebook", {}).get("version_api", "v25.0"),
        test,
        DOSSIER_SORTIE,
    )
    fb_ok = True
    if test:
        log.info("MODE TEST : rien n'est publié, les visuels sont enregistrés dans « sortie ».")
    elif not (pub.page_id and pub.jeton):
        erreurs_critiques.append("Clés Facebook manquantes (FB_PAGE_ID ou FB_PAGE_TOKEN).")
        log.error("%s", erreurs_critiques[-1])
        fb_ok = False

    if fb_ok and cfg.get("direct", {}).get("actif", True):
        try:
            _lancer_direct(cfg, etat, pub)
        except ErreurCritique as e:
            log.error("Direct (erreur critique) : %s", e)
            erreurs_critiques.append(str(e))
        except (ErreurService, Exception) as e:  # noqa: BLE001
            log.warning("Direct (panne passagère ignorée) : %s", e)
        etat.sauver()

    if fb_ok and cfg.get("actualites", {}).get("actif", True):
        cle = secret("GEMINI_API_KEY")
        if not cle:
            if test:
                log.warning("Actualités ignorées en mode test : GEMINI_API_KEY absente.")
            else:
                msg = "Actualités : GEMINI_API_KEY absente."
                log.error("%s", msg)
                erreurs_critiques.append(msg)
        else:
            try:
                gemini = Gemini(cle, cfg.get("gemini", {}).get("modeles", []))
                Actualites(cfg, etat, gemini, pub).lancer()
                if cfg.get("quiz", {}).get("actif", True):
                    QuizQuotidien(cfg, etat, gemini, pub).lancer()
            except ErreurCritique as e:
                log.error("Actualités (erreur critique) : %s", e)
                erreurs_critiques.append(str(e))
            except (ErreurService, Exception) as e:  # noqa: BLE001
                log.warning("Actualités (panne passagère ignorée) : %s", e)
            etat.sauver()

    erreurs_critiques.extend(pub.erreurs_critiques)

    log.info(
        "Terminé : %d publication(s)%s, %d erreur(s) critique(s).",
        pub.nb,
        " (test)" if test else "",
        len(erreurs_critiques),
    )

    if erreurs_critiques:
        if not etat.alerte_critique_envoyee():
            etat.marquer_alerte_critique()
            etat.sauver()
            log.error("Alerte critique envoyée (1 maximum par jour) : %s", erreurs_critiques[0])
            return 1
        log.warning(
            "Erreur critique déjà signalée aujourd'hui (%s) : passage marqué OK pour éviter les courriels répétés.",
            erreurs_critiques[0],
        )
        return 0
    return 0


def principal() -> None:
    configurer_journal()
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["run", "check"], default="run")
    args = ap.parse_args()
    cfg = charger_config()
    if args.mode == "check":
        sys.exit(verifier(cfg))
    test = secret("DRY_RUN").lower() not in ("false", "0", "non", "no")
    sys.exit(lancer(cfg, test))


if __name__ == "__main__":
    principal()
