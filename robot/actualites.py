"""Actualités : flux RSS de médias → sélection et réécriture par Gemini → publication."""
from __future__ import annotations

import calendar
import hashlib
import html
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import feedparser
import requests

from . import visuels
from .base import DOSSIER_SORTIE, maintenant
from .services import UA, ErreurCritique, Gemini, Publieur, chercher_photo_sujet

log = logging.getLogger("robot")
ETIQUETTES_VALIDES = {"OFFICIEL", "TRANSFERT", "RUMEUR", "DECLARATION", "BLESSURE", "SCANDALE", "STAT", "INFO"}

# Sites putaclic / fermes à rumeurs creuses qui passent par Google Actualités
SOURCES_BLOQUEES = (
    "tribuna", "zamin", "tu futbolero", "sport.fr", "le10sport",
    "jeunesfooteux", "livefoot", "but! football", "but football",
    "onze mondial", "planete psg", "planète psg", "le phoceen", "le phocéen",
    "madeinfoot", "90min", "fichajes", "el nacional", "defensa central",
    "teamtalk", "caughtoffside", "football insider", "dailysports",
    "score.fr", "foot01", "top mercato", "foot sur 7", "media foot",
    "hommedumatch", "sportune", "footlegend", "we are football",
    "footballclubdemarseille", "coeur marseillais", "parisfans", "canal supporters",
)

# Titres putaclic qui cachent le nom d'un club ou d'un joueur, ou buzz creux
MOTIFS_CLICKBAIT_STRICT = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\bun\s+(?:cador|géant|geant|gros\s+club|grand\s+club|club\s+(?:anglais|espagnol|italien|allemand|saoudien|turc|français|francais|de\s+ligue\s+1|de\s+premier\s+league|de\s+liga|de\s+serie\s+a))\b",
    r"\b(?:un|une|cet|cette|ce)\s+(?:buteur|attaquant|joueur|milieu|défenseur|defenseur|gardien|ailier|pépite|pepite|star|crack|talent|prodige|cible|piste)\s+(?:suivi|pisté|piste|convoité|convoite|ciblé|cible|courtisé|courtise|voulu|visé|vise)\b",
    r"\baffole\s+(?:la\s+premier\s+league|l['’]europe|le\s+mercato|les\s+cadors|la\s+ligue\s+1)\b",
    r"\bsous\s+le\s+charme\s+d[eu']",
    r"\b(?:un|une)\s+(?:ancien|ex)\s+(?:du\s+psg|de\s+l['’]om|du\s+barça|du\s+real)\s+(?:pourrait|serait)\b",
))

# Rumeurs mercato vagues (« intéressé par », « suivi par »...) sans fait concret ni chiffre
MOTIFS_RUMEUR_CREUSE = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\b(?:intéressé|interesse|convoité|convoite|pisté|piste|suivi|courtisé|courtise|ciblé|cible)\s+par\b",
    r"\bs['’]int[eé]resse\s+[àa]\b",
    r"\b(?:dans\s+le\s+viseur|sur\s+les\s+tablettes|fait\s+de\s+l['’](?:œil|oeil)|garde\s+un\s+(?:œil|oeil)|se\s+penche\s+sur|lorgne\s+sur|surveille\s+de\s+près|suit\s+de\s+près|fonce\s+sur)\b",
    r"\b(?:pense\s+à|songe\s+à|rêve\s+d[e']|veut\s+tenter\s+le\s+coup|a\s+tenté\s+le\s+coup)\b",
    r"\b(?:interested\s+in|linked\s+with|keeping\s+tabs\s+on|eyeing\s+a\s+move|monitoring)\b",
))

MOTIF_FAIT_CONCRET = re.compile(
    r"\b(?:officiel|official|officialise|signe|signé|signs|signed|signature|accord\s+total|accord\s+trouvé|"
    r"deal\s+agreed|agrees|agreed|offre\s+de|bid|offer|propose\s+\d|visite\s+médicale|medical|"
    r"clause\s+libératoire|release\s+clause|prolonge|prolongation|contract\s+extension|"
    r"contrat\s+jusqu|résilie|licencié|limogé|sacked|prêt\s+avec\s+option|prêté\s+à)\b|"
    r"\b\d+\s*(?:m€|m£|millions?\s*(?:d['’]euros?|€|£|\$))|[£€$]\s*\d+\s*m\b",
    re.IGNORECASE,
)

MOTS_STOP = {
    "pour", "avec", "dans", "sans", "plus", "vers", "etre", "être", "faire", "fait",
    "foot", "club", "match", "equipe", "équipe", "ligue", "mercato", "transfert", "selon",
    "apres", "après", "avant", "entre", "contre", "tout", "tous", "cette", "sont", "mais",
    "veut", "veulent", "peut", "peuvent", "avoir", "sera", "comme", "aussi", "leur", "leurs",
}


def _est_source_bloquee(source: str) -> bool:
    s = (source or "").strip()
    if not s:
        return False
    # Rejette les médias sans aucune lettre latine (ex. 懂球帝)
    if not re.search(r"[a-zA-Z]", s):
        return True
    s_bas = s.lower()
    return any(b in s_bas for b in SOURCES_BLOQUEES)


def _est_article_inutile(titre: str, resume: str = "") -> bool:
    texte = f"{titre} {resume}".strip()
    if any(m.search(titre) for m in MOTIFS_CLICKBAIT_STRICT):
        return True
    if any(m.search(titre) for m in MOTIFS_RUMEUR_CREUSE):
        if not MOTIF_FAIT_CONCRET.search(texte):
            return True
    return False


def _mots_significatifs(texte: str) -> set[str]:
    return set(re.findall(r"[a-zà-ÿ]{4,}", (texte or "").lower())) - MOTS_STOP


def _normaliser_nom(nom: str) -> tuple[str, str]:
    cle = re.sub(r"[^a-z0-9à-ÿ ]", " ", (nom or "").lower()).strip()
    cle = re.sub(r"\s+", " ", cle)
    if len(cle) < 4:
        return "", ""
    morceaux = [m for m in cle.split() if len(m) >= 3]
    famille = morceaux[-1] if morceaux and len(morceaux[-1]) >= 5 else ""
    return cle, famille


def _contient_mot(texte_norm: str, mot: str) -> bool:
    return bool(mot and re.search(rf"\b{re.escape(mot)}\b", texte_norm))

CONSIGNE = """Tu es le rédacteur en chef de « Verdict Foot », une page Facebook francophone d'actualité football inspirée du style ultra-viral de « Football Autopsie » (suivie par des fans d'Afrique francophone, de France et du Québec).

Compétitions suivies : {competitions}.
Sujets qui intéressent la page : {sujets}.
Ne traite PAS les résultats ou buts des matchs en cours (un autre système s'en charge).

Voici des articles récents (index, source, titre, résumé) :
{articles}

Publications et affaires DÉJÀ TRAITÉES cette année par la page (NE JAMAIS RÉPÉTER la même info dans l'année — même reformulée par un autre média — SAUF s'il y a un VRAI FAIT NOUVEAU / CHANGEMENT CONCRET dans l'affaire : nouvelle offre chiffrée, accord officiel, signature, visite médicale, sanction tombée, retournement réel) :
{deja}

Ta mission : choisis AU MAXIMUM {nb} articles à TRÈS FORT POTENTIEL DE RÉACTIONS ET DE COMMENTAIRES.
PRIORITÉ ABSOLUE :
1. Real Madrid, FC Barcelone, PSG, Manchester City, Arsenal, Liverpool, Bayern, OM, Inter, AC Milan.
2. Superstars ultra-virales : Cristiano Ronaldo, Lionel Messi, Kylian Mbappé, Vinícius Jr., Lamine Yamal, Erling Haaland, Jude Bellingham, Neymar, et grandes stars africaines (Salah, Hakimi, Osimhen, Mané, Lookman, Guirassy, Camavinga, Olise, Doumbé…).
3. Formats qui déclenchent le plus de débats : déclarations provocantes ou piquantes, polémiques d'arbitrage/VAR, offres mercato concrètes ou prix chocs, classements/Tops/Opta, records historiques, moments insolites/hors-terrain marquants.
RÈGLE ANTI-DOUBLON ET QUALITÉ STRICTE (TRÈS IMPORTANT) :
- Si une affaire figure déjà dans la liste ci-dessus (ou dans les événements [DIRECT] d'un match du jour) et que l'article ne fait que répéter la même info, le même but/CSC ou la même interview sous un autre angle, IGNORE-LE absolument.
- Si l'article apporte une VRAIE ÉVOLUTION dans une affaire déjà publiée (ex. offre officielle chiffrée, transfert bouclé, signature, revirement confirmé), tu peux le publier en mettant en avant ce changement et en mettant "evolution_affaire": true.
- REJETTE SYSTÉMATIQUEMENT les infos inutiles ou putaclic :
  * Simple intérêt vague sans offre concrète ni chiffre (« le club X est intéressé par Y », « X fonce sur un joueur suivi par Y », « X dans le viseur de Y », « X sous le charme de Y », « X affole la Premier League »).
  * Titres qui cachent le nom d'un club ou d'un joueur (« un cador de Ligue 1 », « un géant anglais », « un buteur pisté par l'OM »).
  * Résumés ou réactions à un but, un CSC ou un fait de match d'aujourd'hui (le robot direct l'a déjà publié !).
  * Petites rumeurs sur des clubs secondaires ou des jeunes inconnus.
- JAMAIS 2 publications sur le même joueur ou la même affaire dans le même passage.
- Si AUCUN article n'est une vraie grosse info concrète et inédite, renvoie {{"publications": []}}. Mieux vaut 0 publication qu'une info inutile ou répétée !

Style rédactionnel EXACT façon « Football Autopsie » :
- N'invente RIEN. Utilise uniquement les faits présents dans le titre et le résumé.
- Ajoute le drapeau du pays juste après le nom du joueur quand sa nationalité est connue (ex. « Kylian Mbappé 🇫🇷 », « Achraf Hakimi 🇲🇦 », « Victor Osimhen 🇳🇬 », « Lamine Yamal 🇪🇸 »).
- Format court, nerveux et aéré (2 à 5 courts paragraphes maximum, zéro blabla) :
  * Pour une DECLARATION :
    🚨 [Joueur] [Drapeau] ([Club/Sélection]) :
    🗣️ « [citation exacte traduite en français] »
  * Pour un TRANSFERT / RUMEUR / INFO / BLESSURE :
    🚨 [Fait principal très direct, avec 1 ou 2 mots forts en MAJUSCULES si choc : NE VEUT PAS, OFFICIEL, ACCORD TOTAL, PRÊT À, RÉSILIER, BOMBE].
    [1 à 2 lignes courtes de contexte ou montant si présent dans l'article]
  * Pour un classement / STAT :
    🚨 [Titre du classement / record] :
    [lignes courtes numérotées 1. 2. 3. ou puces •]
- Termine le texte sur une nouvelle ligne par le nom simple de la source (ex. « L'Équipe », « Sky Sports », « AS », « Fabrizio Romano / Foot Mercato » — n'attribue JAMAIS à un journaliste si l'article ne le dit pas). Ne mets PAS de hashtags (ils sont ajoutés automatiquement).
- Les articles trouvés en suivant un compte peuvent être hors sujet (simple mention du nom) : ignore-les dans ce cas.
- Étiquette : OFFICIEL seulement si la source confirme que c'est officiel ; RUMEUR pour une piste non confirmée ; DECLARATION pour une prise de parole forte ; TRANSFERT, BLESSURE, SCANDALE, STAT ou INFO sinon.
- Scandales et polémiques : ton neutre et factuel, présomption d'innocence (« accusé de », « visé par une enquête »), aucune insulte.
- titre_visuel : 5 à 14 mots percutants sans émoji en français (utile si aucune photo n'est trouvée).
- mots_cles : 1 à 3 mots exacts tirés de titre_visuel.
- Règles STRICTES pour le choix de la photo (ne JAMAIS montrer un joueur sous le maillot d'un ancien club !) :
  * sujet_photo : nom complet du joueur ou de l'entraîneur principal (ex. "Amine Gouiri", "Kylian Mbappé").
  * club_photo :
    - Rumeur / transfert en cours : mets le club ACTUEL du joueur (JAMAIS le club acheteur potentiel ni un ancien club !).
    - Transfert OFFICIEL signé : mets son NOUVEAU club officiel.
    - Actu sélection nationale (CAN, Mondial, liste des Bleus/Maroc/Algérie…) : mets le nom de la SÉLECTION (ex. "Algérie", "Équipe de France").
    - Joueur libre, coach sans club, retraité ou actu hors-terrain (famille, vie privée, gala) : laisse club_photo = "" et mets portrait_civil = true.
    - Interview rétrospective où le joueur parle spécifiquement de son ANCIEN club : mets le nom de cet ancien club dans club_photo et autoriser_archive = true.
  * sujet_photo_2 & club_photo_2 : UNIQUEMENT s'il s'agit d'un duel, d'une comparaison ou d'un clash entre 2 personnes (visuel split-screen 50/50), avec le club ACTUEL du 2e joueur. Sinon laisse "".
  * sujets_grille : liste de 4 objets {{"nom": "Joueur", "club": "Club actuel"}} UNIQUEMENT si l'article est un classement / Top / Ballon d'Or / liste de plusieurs stars (visuel grille 2x2 de 4 photos). Sinon laisse [].

Réponds UNIQUEMENT avec ce JSON :
{{"publications": [{{"index": 0, "etiquette": "TRANSFERT", "evolution_affaire": false, "titre_visuel": "...", "mots_cles": ["..."], "auteur_citation": "", "sujet_photo": "", "club_photo": "", "portrait_civil": false, "autoriser_archive": false, "sujet_photo_2": "", "club_photo_2": "", "sujets_grille": [], "texte": "..."}}]}}"""


GOOGLE_NEWS = {
    "fr": "hl=fr&gl=FR&ceid=FR:fr",
    "en": "hl=en-GB&gl=GB&ceid=GB:en",
    "es": "hl=es&gl=ES&ceid=ES:es",
    "it": "hl=it&gl=IT&ceid=IT:it",
    "pt": "hl=pt-PT&gl=PT&ceid=PT:pt-150",
    "nl": "hl=nl&gl=NL&ceid=NL:nl",
    "tr": "hl=tr&gl=TR&ceid=TR:tr",
    "de": "hl=de&gl=DE&ceid=DE:de",
}


def liste_flux(c: dict) -> list[dict]:
    """Tous les flux : RSS directs + recherches Google Actualités (comptes suivis)."""
    flux = [dict(f, genre="rss") for f in c.get("flux_rss", [])]
    for s in c.get("comptes_suivis", []):
        q = quote_plus(f"{s['recherche']} when:1d")
        langue = GOOGLE_NEWS.get(s.get("langue", "fr"), GOOGLE_NEWS["fr"])
        flux.append({
            "nom": s["nom"],
            "url": f"https://news.google.com/rss/search?q={q}&{langue}",
            "genre": "google",
            "jamais_officiel": bool(s.get("jamais_officiel")),
        })
    return flux


def _ameliorer_url_image(url: str) -> str:
    # BBC Sport fournit souvent une miniature /240/ qu'on peut demander en /976/
    if "ichef.bbci.co.uk/ace/standard/240/" in url:
        return url.replace("/ace/standard/240/", "/ace/standard/976/")
    return url


def _extraire_image(entry) -> str | None:
    for champ in ("media_content", "media_thumbnail"):
        for item in entry.get(champ) or []:
            url = item.get("url")
            if url and str(url).startswith("http"):
                return _ameliorer_url_image(str(url))
    for enc in entry.get("enclosures") or []:
        url = enc.get("href") or enc.get("url")
        typ = (enc.get("type") or "").lower()
        if url and str(url).startswith("http") and (not typ or typ.startswith("image/")):
            return _ameliorer_url_image(str(url))
    for lk in entry.get("links") or []:
        if (lk.get("type") or "").lower().startswith("image/") and lk.get("href"):
            return _ameliorer_url_image(str(lk["href"]))
    return None


def lire_un_flux(flux: dict, limite: float) -> list[dict]:
    try:
        r = requests.get(flux["url"], headers=UA, timeout=20)
        r.raise_for_status()
        f = feedparser.parse(r.content)
    except Exception as e:  # noqa: BLE001
        log.warning("Flux %s illisible : %s", flux.get("nom"), e)
        return []
    finally:
        if flux.get("genre") == "google":
            time.sleep(1)  # politesse envers Google Actualités
    res = []
    for e in f.entries[:40]:
        t = e.get("published_parsed") or e.get("updated_parsed")
        ts = calendar.timegm(t) if t else maintenant()
        if ts < limite:
            continue
        titre = _nettoyer(e.get("title", ""), 220)
        if not titre:
            continue
        source, suivi = flux.get("nom", "?"), None
        if flux.get("genre") == "google":
            # Titre Google : « Titre de l'article - Nom du média »
            media = _nettoyer((e.get("source") or {}).get("title", ""), 60)
            if not media and " - " in titre:
                media = titre.rsplit(" - ", 1)[1]
            if media and titre.endswith(" - " + media):
                titre = titre[: -len(media) - 3]
            source, suivi = media or "Google Actualités", flux.get("nom")
        lien = e.get("link") or ""
        resume = "" if flux.get("genre") == "google" else _nettoyer(e.get("summary", ""), 400)
        if _est_source_bloquee(source):
            log.debug("Flux %s : source bloquée ignorée (%s).", flux.get("nom"), source)
            continue
        if _est_article_inutile(titre, resume):
            log.debug("Flux %s : article putaclic/rumeur creuse ignoré (%s).", flux.get("nom"), titre)
            continue
        res.append({
            "id": hashlib.sha1((lien or titre).encode()).hexdigest()[:16],
            "source": source,
            "suivi": suivi,
            "jamais_officiel": flux.get("jamais_officiel", False),
            "titre": titre,
            "resume": resume,
            "lien": lien,
            "image": _extraire_image(e),
            "date": ts,
        })
    return res


def _cle_titre(t: str) -> str:
    return re.sub(r"[^a-z0-9]", "", t.lower())[:70]


def _nettoyer(s: str, n: int) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return re.sub(r"\s+", " ", s).strip()[:n]


class Actualites:
    def __init__(self, cfg: dict, etat, gemini: Gemini, pub: Publieur):
        self.cfg = cfg
        self.c = cfg.get("actualites", {})
        self.page = cfg.get("page", {})
        self.etat = etat
        self.gemini = gemini
        self.pub = pub

    # ---------------------------------------------------------------------
    def lancer(self) -> None:
        if self._heure_silence():
            log.info("Actualités : heures de silence, rien n'est publié.")
            return
        restant_jour = int(self.c.get("max_par_jour", 25)) - self.etat.compteur("actus_publiees")
        if restant_jour <= 0:
            log.info("Actualités : maximum du jour atteint.")
            return

        ecart = (maintenant() - self.etat.d.get("dernier_passage_actus", 0)) / 60
        if ecart < float(self.c.get("intervalle_minutes", 15)) - 0.5:
            log.info("Actualités : prochain passage dans %.0f min.", float(self.c.get("intervalle_minutes", 15)) - ecart)
            return

        articles = self._lire_flux()
        vus = set(self.etat.d["actus_vues"])
        if not self.etat.d.get("actus_initialisees"):
            # Premier passage : on mémorise l'existant sans rien publier (évite une avalanche).
            self.etat.d["actus_vues"] += [a["id"] for a in articles]
            self.etat.d["actus_initialisees"] = True
            self.etat.d["dernier_passage_actus"] = maintenant()
            log.info("Actualités : %d articles mémorisés au premier passage (non publiés).", len(articles))
            return

        nouveaux = [a for a in articles if a["id"] not in vus]
        if not nouveaux:
            self.etat.d["dernier_passage_actus"] = maintenant()
            log.info("Actualités : aucun nouvel article.")
            return

        nouveaux = sorted(nouveaux, key=lambda a: a["date"], reverse=True)[:40]
        log.info("Actualités : %d nouvel(s) article(s) à évaluer.", len(nouveaux))

        # Pic horaire soirée (18h-23h heure de Paris) : accélère le rythme comme Football Autopsie
        max_passage = int(self.c.get("max_par_passage", 2))
        try:
            h_paris = datetime.now(ZoneInfo("Europe/Paris")).hour
        except Exception:  # noqa: BLE001
            h_paris = datetime.now(timezone(timedelta(hours=1))).hour
        if 18 <= h_paris <= 23:
            max_passage = int(self.c.get("max_par_passage_soiree", max(max_passage, 3)))

        nb = min(max_passage, restant_jour)
        choix = self._choisir(nouveaux, nb)
        if choix is None:
            # Panne passagère de Gemini : on ne marque PAS les articles comme vus
            log.warning("Actualités : articles conservés pour le prochain passage (Gemini n'a pas répondu).")
            return

        # Réponse valide de Gemini : on marque maintenant les articles évalués comme vus
        self.etat.d["actus_vues"] += [a["id"] for a in nouveaux]
        self.etat.d["dernier_passage_actus"] = maintenant()
        self.etat.sauver()

        sujets_passage: set[str] = set()
        titres_passage: list[set[str]] = []
        for p in choix[:nb]:
            self._publier(p, nouveaux, sujets_passage, titres_passage)

    # ---------------------------------------------------------------------
    def _heure_silence(self) -> bool:
        plage = self.c.get("heures_silence") or []
        if len(plage) != 2:
            return False
        try:
            h = datetime.now(ZoneInfo(self.page.get("fuseau_horaire", "UTC"))).hour
        except Exception:  # noqa: BLE001
            h = datetime.utcnow().hour
        debut, fin = int(plage[0]), int(plage[1])
        return debut <= h < fin if debut < fin else (h >= debut or h < fin)

    def _lire_flux(self) -> list[dict]:
        articles, titres_vus = [], set()
        limite = maintenant() - 8 * 3600
        for flux in liste_flux(self.c):
            for a in lire_un_flux(flux, limite):
                cle = _cle_titre(a["titre"])
                if cle in titres_vus:  # même article trouvé par plusieurs recherches
                    continue
                titres_vus.add(cle)
                articles.append(a)
        return articles

    def _extraire_memoire_pertinente(self, articles: list[dict]) -> str:
        """Retourne les 30 derniers posts, les événements DIRECT des 24h et les posts de l'année sur les mêmes sujets."""
        memoire = self.etat.d.get("memoire_actus") or []
        if not memoire:
            memoire = [h for h in self.etat.d.get("historique", []) if h.get("genre") == "actu"]

        mots_lot: set[str] = set()
        for a in articles:
            mots_lot |= _mots_significatifs(a.get("titre") or "")

        recents = memoire[-30:]
        selection: list[dict] = []
        vus_res: set[str] = set()

        # 1. D'abord tous les anciens posts de l'année qui parlent d'un même sujet/joueur
        for m in reversed(memoire[:-30]):
            res = m.get("resume") or ""
            suj = (m.get("sujet") or "").lower()
            mots_m = _mots_significatifs(f"{suj} {res}")
            if len(mots_m & mots_lot) >= 2 or (suj and any(tok in mots_lot for tok in suj.split() if len(tok) >= 4)):
                if res not in vus_res:
                    vus_res.add(res)
                    selection.append(m)
                if len(selection) >= 50:
                    break

        # 2. Ajoute les 30 publications actus les plus récentes
        for m in recents:
            res = m.get("resume") or ""
            if res not in vus_res:
                vus_res.add(res)
                selection.append(m)

        # 3. Ajoute les événements DIRECT des dernières 24h (évite de republier en actu un but/CSC déjà posté en direct)
        limite_direct = maintenant() - 24 * 3600
        for h in self.etat.d.get("historique", []):
            if h.get("genre") == "direct" and h.get("t", 0) >= limite_direct:
                res = f"[DIRECT] {h.get('resume') or ''}"
                if res not in vus_res:
                    vus_res.add(res)
                    selection.append({"t": h.get("t", 0), "resume": res})

        if not selection:
            return "(aucune)"
        selection.sort(key=lambda x: x.get("t", 0))
        lignes_mem = []
        for m in selection[-90:]:
            dt = datetime.fromtimestamp(m.get("t", 0), tz=timezone.utc).strftime("%Y-%m-%d") if m.get("t") else "?"
            lignes_mem.append(f"- [{dt}] {m.get('resume', '')}")
        return "\n".join(lignes_mem)

    def _choisir(self, articles: list[dict], nb: int) -> list[dict] | None:
        comps = ", ".join(x["nom"] for x in self.cfg.get("direct", {}).get("competitions", []))
        lignes = []
        for i, a in enumerate(articles):
            suivi = f" ; trouvé en suivant : {a['suivi']}" if a.get("suivi") else ""
            lignes.append(f"[{i}] (média : {a['source']}{suivi}) {a['titre']} — {a['resume']}")
        liste = "\n".join(lignes)
        deja = self._extraire_memoire_pertinente(articles)
        consigne = CONSIGNE.format(
            competitions=comps, sujets=" ".join(str(self.c.get("sujets", "")).split()),
            articles=liste, deja=deja, nb=nb,
        )
        try:
            rep = self.gemini.json(consigne)
        except ErreurCritique:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("Actualités : Gemini temporairement indisponible : %s", e)
            return None
        if not isinstance(rep, (dict, list)):
            log.warning("Actualités : format de réponse Gemini inattendu.")
            return None
        pubs = rep.get("publications") if isinstance(rep, dict) else rep
        if not isinstance(pubs, list):
            log.warning("Actualités : clé 'publications' absente de la réponse Gemini.")
            return None
        return [p for p in pubs if isinstance(p, dict)]

    def _publier(
        self,
        p: dict,
        articles: list[dict],
        sujets_passage: set[str] | None = None,
        titres_passage: list[set[str]] | None = None,
    ) -> None:
        try:
            a = articles[int(p.get("index"))]
        except (TypeError, ValueError, IndexError):
            return
        etiquette = str(p.get("etiquette", "INFO")).upper()
        if etiquette not in ETIQUETTES_VALIDES:
            etiquette = "INFO"
        texte = str(p.get("texte") or "").strip()
        titre = str(p.get("titre_visuel") or a["titre"]).strip()
        if not texte:
            return
        if _est_source_bloquee(a.get("source", "")):
            log.info("Actualités : source bloquée ignorée (%s).", a.get("source"))
            return
        if _est_article_inutile(titre, texte) or _est_article_inutile(a["titre"], a.get("resume", "")):
            log.info("Actualités : info putaclic/rumeur creuse ignorée (« %s »).", titre)
            return

        auteur_citation = str(p.get("auteur_citation") or "").strip()
        sujet_photo = str(p.get("sujet_photo") or "").strip() or auteur_citation
        evolution_affaire = bool(p.get("evolution_affaire"))

        mots_nouv = _mots_significatifs(f"{sujet_photo} {titre} {a['titre']}")
        nom_cle, nom_famille = _normaliser_nom(sujet_photo)

        # 1. Anti-doublon dans le même passage (jamais 2 posts sur le même joueur/sujet d'un coup)
        if sujets_passage is not None:
            if (nom_cle and nom_cle in sujets_passage) or (nom_famille and nom_famille in sujets_passage):
                log.info("Actualités : doublon dans le même passage ignoré pour « %s ».", sujet_photo)
                return
        if titres_passage is not None:
            for m_prev in titres_passage:
                if len(mots_nouv & m_prev) >= 3:
                    log.info("Actualités : sujet déjà publié dans ce passage ignoré (« %s »).", titre)
                    return

        # 2. Anti-doublon Direct ↔ Actu (24h) : ne republie pas un but/CSC/rouge déjà posté en direct
        if etiquette != "OFFICIEL":
            limite_direct = maintenant() - 24 * 3600
            for h in self.etat.d.get("historique", []):
                if h.get("genre") != "direct" or h.get("t", 0) < limite_direct:
                    continue
                res_dir = re.sub(r"[^a-z0-9à-ÿ ]", " ", (h.get("resume") or "").lower())
                mots_dir = _mots_significatifs(res_dir)
                meme_joueur_dir = bool(
                    (nom_cle and nom_cle in res_dir)
                    or (nom_famille and _contient_mot(res_dir, nom_famille))
                )
                if meme_joueur_dir or len(mots_nouv & mots_dir) >= 3:
                    log.info("Actualités : fait de match déjà publié en direct ignoré (« %s »).", titre)
                    return

        # 3. Anti-doublon récent (72h) & annuel (365 jours) sur memoire_actus
        if not evolution_affaire:
            memoire = self.etat.d.get("memoire_actus") or self.etat.d.get("historique") or []
            limite_72h = maintenant() - 72 * 3600
            for h in memoire:
                if h.get("genre") == "direct":
                    continue
                res_bas = re.sub(r"[^a-z0-9à-ÿ ]", " ", (h.get("resume") or "").lower())
                suj_bas = re.sub(r"[^a-z0-9à-ÿ ]", " ", (h.get("sujet") or "").lower())
                mots_anc = _mots_significatifs(f"{suj_bas} {res_bas}")
                communs = mots_nouv & mots_anc
                meme_joueur_exact = bool(nom_cle and (nom_cle in res_bas or nom_cle == suj_bas))
                meme_famille = bool(nom_famille and (_contient_mot(res_bas, nom_famille) or _contient_mot(suj_bas, nom_famille)))
                # Même joueur sur une actu non évolutive dans les 72 dernières heures (ex. 2e média qui reprend la même interview)
                if h.get("t", 0) >= limite_72h and (meme_joueur_exact or (meme_famille and len(communs) >= 1)):
                    log.info("Actualités : doublon récent (72h) ignoré pour « %s ».", sujet_photo)
                    return
                # Même affaire sur toute l'année (même joueur + 2 mots communs, ou 4 mots communs)
                if ((meme_joueur_exact or meme_famille) and len(communs) >= 2) or len(communs) >= 4:
                    log.info("Actualités : affaire déjà publiée cette année ignorée (%s).", ", ".join(sorted(communs)[:4]))
                    return

        if a.get("jamais_officiel") and etiquette == "OFFICIEL":
            etiquette = "RUMEUR"
        cite = a["source"].lower() in texte.lower() or (a.get("suivi") or "x" * 50).lower() in texte.lower()
        if not cite:
            texte += f"\n\n{a['source']}"
        if self.c.get("ajouter_lien_source") and a["lien"]:
            texte += f"\n🔗 {a['lien']}"
        tags = self.page.get("hashtags", "")
        if tags:
            texte += f"\n\n{tags}"

        photo = None
        photo_secours = None
        photo_2 = None
        urls_grille: list[str | None] = []
        mots_cles = p.get("mots_cles") if isinstance(p.get("mots_cles"), list) else []
        club_photo = str(p.get("club_photo") or "").strip()
        portrait_civil = bool(p.get("portrait_civil"))
        autoriser_archive = bool(p.get("autoriser_archive"))
        sujet_photo_2 = str(p.get("sujet_photo_2") or "").strip()
        club_photo_2 = str(p.get("club_photo_2") or "").strip()
        sujets_grille = p.get("sujets_grille") if isinstance(p.get("sujets_grille"), list) else []
        commentaire_debat = str(p.get("commentaire_debat") or "").strip()
        style = str(self.c.get("style_visuel", "autopsie")).lower()

        if self.c.get("photos_articles", True):
            if style == "autopsie" and len(sujets_grille) >= 4:
                for item in sujets_grille[:4]:
                    if isinstance(item, dict):
                        nom_g = str(item.get("nom") or "").strip()
                        club_g = str(item.get("club") or "").strip()
                    else:
                        nom_g, club_g = str(item).strip(), ""
                    if nom_g:
                        u = chercher_photo_sujet(nom_g, club=club_g)
                        if u:
                            urls_grille.append(u)
            img_rss = a.get("image")
            est_generique = bool(img_rss and any(m in img_rss.lower() for m in ("paper-talk", "default", "placeholder")))
            photo_sujet = (
                chercher_photo_sujet(
                    sujet_photo,
                    club=club_photo,
                    url_article=a.get("lien", ""),
                    portrait_civil=portrait_civil,
                    autoriser_archive=autoriser_archive,
                )
                if sujet_photo
                else None
            )
            if sujet_photo_2 and sujet_photo_2.lower() != sujet_photo.lower():
                photo_2 = chercher_photo_sujet(sujet_photo_2, club=club_photo_2)
            # Pour un duel 50/50 (2 joueurs), privilégie les deux portraits propres ; sinon la photo RSS de l'article d'abord
            if photo_2 and photo_sujet:
                photo = photo_sujet
                photo_secours = img_rss if (img_rss and not est_generique) else None
            elif img_rss and not est_generique:
                photo = img_rss
                photo_secours = photo_sujet
            else:
                photo = photo_sujet

        try:
            image = None
            if style == "autopsie" and len(urls_grille) == 4:
                image = visuels.grille_2x2(DOSSIER_SORTIE, urls_grille)
            if image is None and style == "autopsie":
                image = visuels.photo_autopsie(
                    DOSSIER_SORTIE, photo_url=photo, photo_url_2=photo_2, photo_secours=photo_secours
                )
            if image is None:
                image = visuels.carte_actu(
                    DOSSIER_SORTIE, self.page, etiquette, titre, a["source"],
                    photo_url=photo, photo_secours=photo_secours,
                    mots_cles=mots_cles, auteur_citation=auteur_citation,
                )
            post_id = self.pub.publier(image, texte)
            if self.c.get("premier_commentaire_debat", True) and commentaire_debat and etiquette not in ("SCANDALE", "BLESSURE"):
                self.pub.commenter(post_id, commentaire_debat)
            cfg_st = self.cfg.get("stories") or {}
            if (
                cfg_st.get("actif", True)
                and cfg_st.get("inclure_actus", True)
                and self.etat.compteur("stories_publiees") < int(cfg_st.get("max_par_jour", 15))
            ):
                try:
                    img_st = visuels.carte_story(DOSSIER_SORTIE, self.page, image, etiquette, titre)
                    if self.pub.publier_story(img_st):
                        self.etat.incrementer("stories_publiees")
                except Exception as e:  # noqa: BLE001
                    log.warning("Story actu ignorée : %s", e)
        except ErreurCritique as e:
            log.error("Actualités : publication refusée : %s", e)
            self.pub.erreurs_critiques.append(str(e))
            return
        except Exception as e:  # noqa: BLE001
            log.warning("Actualités : publication temporairement impossible : %s", e)
            return
        self.etat.incrementer("actus_publiees")
        prefixe_sujet = f"{sujet_photo} — " if sujet_photo and sujet_photo.lower() not in titre.lower() else ""
        self.etat.ajouter_historique("actu", f"{prefixe_sujet}{titre} ({a['source']})", sujet=sujet_photo)
        if sujets_passage is not None:
            if nom_cle:
                sujets_passage.add(nom_cle)
            if nom_famille:
                sujets_passage.add(nom_famille)
        if titres_passage is not None:
            titres_passage.append(mots_nouv)
        self.etat.sauver()
