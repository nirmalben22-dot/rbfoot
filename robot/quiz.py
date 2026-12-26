"""Quiz quotidien interactif (Devinez l'équipe / Qui est ce joueur ?) façon Football Autopsie."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import visuels
from .base import DOSSIER_SORTIE
from .services import ErreurCritique, Gemini, Publieur

log = logging.getLogger("robot")

CONSIGNE_QUIZ_EQUIPE = """Tu crées un quiz football ultra-viral pour une page Facebook francophone (« Verdict Foot »), dans le style exact de « Football Autopsie » : un XI de départ représenté uniquement par les nationalités (codes pays à 2 lettres) d'une équipe CÉLÈBRE (actuelle ou légendaire : Real Madrid, FC Barcelone, PSG, Manchester City, Liverpool, Bayern, Arsenal, Inter, AC Milan, Chelsea, Équipe de France, Maroc, Sénégal, Côte d'Ivoire, Brésil, Argentine…).

Quiz déjà publiés récemment (NE PAS RÉPÉTER) :
{deja}

Règles strictes :
- Choisis une équipe 100 % réelle, célèbre et vérifiable (ex. finale de LDC, équipe championne, ou XI type d'un grand club cette saison).
- Total EXACT de 11 joueurs répartis en lignes tactiques de l'ATTAQUE (ligne 0) jusqu'au GARDIEN (dernière ligne, 1 seul code pays). Exemple pour un 4-3-3 : [["BR","FR","BR"], ["EN","UY","FR"], ["FR","DE","BR","ES"], ["BE"]].
- Utilise des codes pays ISO à 2 lettres parmi : FR, ES, EN, BR, AR, PT, DE, IT, NL, BE, HR, UY, CO, MA, SN, CI, CM, DZ, NG, ML, EG, GH, CD, TN, TR, NO, SE, DK, CH, PL, AT, UA, JP, KR, US, MX, RS, SI, SC, EC, CL, GA, GN, BF, BJ, TG.
- Donne un indice court sans dévoiler le nom de l'équipe (ex. "Finale LDC 2022" ou "Champion d'Angleterre 2024" ou "Saison 2025-2026").
- Réponds UNIQUEMENT avec ce JSON :
{{"id_quiz": "real-madrid-2022", "formation": "4-3-3", "indice": "Finale LDC 2022", "lignes": [["BR","FR","UY"], ["DE","BR","HR"], ["FR","AT","BR","ES"], ["BE"]], "legende": "🧠 QUIZ DU JOUR : Devinez de quelle équipe il s'agit ! 👇\\n\\nSeuls les vrais connaisseurs trouvent en moins de 10 secondes 🔥"}}"""

CONSIGNE_QUIZ_JOUEUR = """Tu crées un quiz football ultra-viral « QUI EST CE JOUEUR ? » pour une page Facebook francophone (« Verdict Foot »), dans le style de « Football Autopsie ».

Quiz déjà publiés récemment (NE PAS RÉPÉTER) :
{deja}

Règles strictes :
- Choisis un joueur très célèbre (star actuelle ou légende : Europe, Afrique, Amérique du Sud) avec un parcours de 3 à 6 clubs 100 % EXACT dans l'ordre chronologique.
- N'écris JAMAIS le nom du joueur dans parcours, indices ou legende.
- Donne 2 indices courts et vérifiables (ex. "Ballon d'Or africain", "Vainqueur de la Ligue des champions", "International français").
- Réponds UNIQUEMENT avec ce JSON :
{{"id_quiz": "sadio-mane", "parcours": ["FC Metz", "RB Salzbourg", "Southampton", "Liverpool", "Bayern Munich", "Al-Nassr"], "indices": ["Vainqueur de la CAN", "Vainqueur de la Ligue des champions"], "legende": "🧠 QUIZ DU JOUR : Qui est ce joueur ? 👇\\n\\nDonnez votre réponse en commentaire sans tricher 🔥"}}"""


class QuizQuotidien:
    def __init__(self, cfg: dict, etat, gemini: Gemini, pub: Publieur):
        self.cfg = cfg
        self.c = cfg.get("quiz", {})
        self.page = cfg.get("page", {})
        self.etat = etat
        self.gemini = gemini
        self.pub = pub

    def lancer(self) -> None:
        if not self.c.get("actif", True):
            return
        try:
            tz_paris = ZoneInfo("Europe/Paris")
        except Exception:  # noqa: BLE001
            tz_paris = timezone(timedelta(hours=1))
        now_paris = datetime.now(tz_paris)
        jour_paris = now_paris.strftime("%Y-%m-%d")
        if self.etat.d.get("quiz_publie_jour") == jour_paris:
            return
        heure_min = int(self.c.get("heure_paris", 18))
        if now_paris.hour < heure_min:
            return

        deja_liste = self.etat.d.setdefault("quiz_historique", [])
        deja = "\n".join(f"- {q}" for q in deja_liste[-30:]) or "(aucun)"

        # Alterne 1 jour « Devinez l'équipe ! », 1 jour « Qui est ce joueur ? »
        est_equipe = (now_paris.toordinal() % 2 == 0)
        consigne = (CONSIGNE_QUIZ_EQUIPE if est_equipe else CONSIGNE_QUIZ_JOUEUR).format(deja=deja)
        try:
            rep = self.gemini.json(consigne, temperature=0.7)
        except ErreurCritique:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("Quiz quotidien : Gemini temporairement indisponible : %s", e)
            return

        if not isinstance(rep, dict):
            return

        tags = self.page.get("hashtags", "")
        id_quiz = str(rep.get("id_quiz") or jour_paris)[:60]
        legende = str(rep.get("legende") or "🧠 QUIZ DU JOUR ! Donnez votre réponse en commentaire 👇").strip()
        if tags:
            legende += f"\n\n{tags}"

        try:
            if est_equipe:
                lignes = rep.get("lignes") or []
                total = sum(len(li) for li in lignes if isinstance(li, list))
                if total != 11:
                    log.warning("Quiz équipe ignoré (nombre de joueurs != 11 : %d).", total)
                    return
                image = visuels.carte_quiz_equipe(
                    DOSSIER_SORTIE,
                    self.page,
                    str(rep.get("formation") or "4-3-3"),
                    lignes,
                    str(rep.get("indice") or ""),
                )
            else:
                parcours = [str(c) for c in (rep.get("parcours") or []) if c]
                if len(parcours) < 3:
                    log.warning("Quiz joueur ignoré (parcours trop court).")
                    return
                indices = [str(x) for x in (rep.get("indices") or []) if x]
                image = visuels.carte_quiz_joueur(DOSSIER_SORTIE, self.page, parcours, indices)

            self.pub.publier(image, legende)
        except ErreurCritique as e:
            log.error("Quiz quotidien refusé : %s", e)
            self.pub.erreurs_critiques.append(str(e))
            return
        except Exception as e:  # noqa: BLE001
            log.warning("Quiz quotidien temporairement impossible : %s", e)
            return

        self.etat.d["quiz_publie_jour"] = jour_paris
        deja_liste.append(id_quiz)
        self.etat.d["quiz_historique"] = deja_liste[-60:]
        self.etat.ajouter_historique("quiz", f"Quiz {id_quiz}")
        self.etat.sauver()
