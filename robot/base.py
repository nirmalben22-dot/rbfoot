"""Outils communs : configuration, mémoire (state.json), journal."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

RACINE = Path(__file__).resolve().parent.parent
FICHIER_CONFIG = RACINE / "config.yaml"
FICHIER_ETAT = RACINE / "state.json"
DOSSIER_SORTIE = RACINE / "sortie"
DOSSIER_POLICES = RACINE / "fonts"

log = logging.getLogger("robot")


def configurer_journal() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )


def charger_config(chemin: Path = FICHIER_CONFIG) -> dict:
    with open(chemin, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def secret(nom: str) -> str:
    return (os.environ.get(nom) or "").strip()


def maintenant() -> float:
    return time.time()


def jour_utc(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc).strftime("%Y-%m-%d")


class Etat:
    """Mémoire persistante du robot, enregistrée dans state.json et sauvegardée par GitHub."""

    def __init__(self, chemin: Path = FICHIER_ETAT):
        self.chemin = chemin
        try:
            self.d = json.loads(chemin.read_text(encoding="utf-8")) if chemin.exists() else {}
        except (OSError, json.JSONDecodeError):
            log.warning("Mémoire illisible, on repart de zéro.")
            self.d = {}
        self.d.setdefault("matchs", {})
        self.d.setdefault("evenements_vus", {})
        self.d.setdefault("actus_vues", [])
        self.d.setdefault("historique", [])
        self.d.setdefault("memoire_actus", [])
        self.d.setdefault("compteurs", {})
        # Migration douce : initialise la mémoire annuelle depuis l'historique existant si vide
        if not self.d["memoire_actus"] and self.d["historique"]:
            for h in self.d["historique"]:
                if h.get("genre") == "actu":
                    self.d["memoire_actus"].append({
                        "t": h.get("t", int(maintenant())),
                        "sujet": "",
                        "resume": h.get("resume", "")[:200],
                    })

    # --- compteurs journaliers -------------------------------------------
    def compteur(self, nom: str) -> int:
        c = self.d["compteurs"].get(nom, {})
        return c.get("n", 0) if c.get("jour") == jour_utc() else 0

    def incrementer(self, nom: str, n: int = 1) -> None:
        self.d["compteurs"][nom] = {"jour": jour_utc(), "n": self.compteur(nom) + n}

    # --- alerte critique (au maximum 1 échec GitHub par jour) ------------
    def alerte_critique_envoyee(self) -> bool:
        return self.d.get("derniere_alerte_jour") == jour_utc()

    def marquer_alerte_critique(self) -> None:
        self.d["derniere_alerte_jour"] = jour_utc()

    # --- historique des publications -------------------------------------
    def ajouter_historique(self, genre: str, resume: str, sujet: str = "") -> None:
        ts = int(maintenant())
        self.d["historique"].append({"t": ts, "genre": genre, "resume": resume[:200]})
        self.d["historique"] = self.d["historique"][-80:]
        if genre == "actu":
            self.d["memoire_actus"].append({
                "t": ts,
                "sujet": (sujet or "")[:80],
                "resume": resume[:200],
            })

    def sauver(self) -> None:
        # Nettoyage : on oublie les matchs de plus de 2 jours.
        limite = maintenant() - 2 * 86400
        for fid in [k for k, m in self.d["matchs"].items() if m.get("coup_envoi", 0) < limite]:
            self.d["matchs"].pop(fid, None)
            self.d["evenements_vus"].pop(fid, None)
        self.d["actus_vues"] = self.d["actus_vues"][-1500:]
        # Mémoire anti-doublon conservée sur 365 jours (toute l'année glissante)
        limite_an = int(maintenant() - 365 * 86400)
        self.d["memoire_actus"] = [
            m for m in self.d["memoire_actus"] if m.get("t", 0) >= limite_an
        ][-2000:]
        tmp = self.chemin.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(self.chemin)
