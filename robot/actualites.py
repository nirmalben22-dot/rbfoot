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
RÈGLE ANTI-DOUBLON ANNUELLE STRICTE :
- Si une affaire figure déjà dans la liste ci-dessus et que l'article ne fait que répéter la même rumeur ou le même constat sans changement concret, IGNORE-LE absolument.
- Si l'article apporte une VRAIE ÉVOLUTION dans une affaire déjà publiée (ex. offre officielle, transfert bouclé, revirement), tu peux le publier en mettant en avant ce changement et en mettant "evolution_affaire": true.
ÉVITE les rumeurs mercato secondaires et floues sans offre concrète sur des clubs mineurs. Si rien n'est assez fort ou nouveau, renvoie une liste vide. Évite les doublons dans un même passage (même info dans deux sources = un seul choix).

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
        res.append({
            "id": hashlib.sha1((lien or titre).encode()).hexdigest()[:16],
            "source": source,
            "suivi": suivi,
            "jamais_officiel": flux.get("jamais_officiel", False),
            "titre": titre,
            "resume": "" if flux.get("genre") == "google" else _nettoyer(e.get("summary", ""), 400),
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

        for p in choix[:nb]:
            self._publier(p, nouveaux)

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
        """Retourne les 30 derniers posts + TOUS les posts de l'année écoulée liés aux mêmes joueurs/clubs."""
        memoire = self.etat.d.get("memoire_actus") or []
        if not memoire:
            memoire = [h for h in self.etat.d.get("historique", []) if h.get("genre") == "actu"]

        # Mots significatifs présents dans le lot d'articles candidats
        mots_stop = {
            "pour", "avec", "dans", "sans", "plus", "vers", "etre", "faire", "fait",
            "foot", "club", "match", "equipe", "ligue", "mercato", "transfert", "selon",
            "apres", "avant", "entre", "contre", "tout", "tous", "cette", "sont", "mais",
        }
        mots_lot: set[str] = set()
        for a in articles:
            for mot in re.findall(r"[a-zà-ÿ]{4,}", (a.get("titre") or "").lower()):
                if mot not in mots_stop:
                    mots_lot.add(mot)

        recents = memoire[-30:]
        selection: list[dict] = []
        vus_res: set[str] = set()

        # 1. D'abord tous les anciens posts de l'année qui parlent d'un même sujet/joueur
        for m in reversed(memoire[:-30]):
            res = m.get("resume") or ""
            suj = (m.get("sujet") or "").lower()
            mots_m = set(re.findall(r"[a-zà-ÿ]{4,}", f"{suj} {res}".lower())) - mots_stop
            if len(mots_m & mots_lot) >= 2 or (suj and any(tok in mots_lot for tok in suj.split() if len(tok) >= 4)):
                if res not in vus_res:
                    vus_res.add(res)
                    selection.append(m)
                if len(selection) >= 50:
                    break

        # 2. Ajoute les 30 publications les plus récentes
        for m in recents:
            res = m.get("resume") or ""
            if res not in vus_res:
                vus_res.add(res)
                selection.append(m)

        if not selection:
            return "(aucune)"
        selection.sort(key=lambda x: x.get("t", 0))
        lignes_mem = []
        for m in selection[-80:]:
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

    def _publier(self, p: dict, articles: list[dict]) -> None:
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
        auteur_citation = str(p.get("auteur_citation") or "").strip()
        sujet_photo = str(p.get("sujet_photo") or "").strip() or auteur_citation
        evolution_affaire = bool(p.get("evolution_affaire"))
        # Anti-doublon annuel : bloque la répétition d'une même affaire sans vrai changement
        if not evolution_affaire:
            mots_stop = {
                "pour", "avec", "dans", "sans", "plus", "vers", "etre", "faire", "fait",
                "foot", "club", "match", "equipe", "ligue", "mercato", "transfert", "selon",
                "apres", "avant", "entre", "contre", "tout", "tous", "cette", "sont", "mais",
            }
            mots_nouv = set(re.findall(r"[a-zà-ÿ]{4,}", f"{sujet_photo} {titre}".lower())) - mots_stop
            nom_cle = re.sub(r"[^a-z0-9à-ÿ ]", " ", sujet_photo.lower()).strip() if len(sujet_photo) >= 4 else ""
            memoire = self.etat.d.get("memoire_actus") or self.etat.d.get("historique") or []
            limite_rapide = maintenant() - 12 * 3600
            for h in memoire:
                res_bas = re.sub(r"[^a-z0-9à-ÿ ]", " ", (h.get("resume") or "").lower())
                suj_bas = re.sub(r"[^a-z0-9à-ÿ ]", " ", (h.get("sujet") or "").lower())
                # Même joueur sur une actu non évolutive dans les 12 dernières heures
                if nom_cle and h.get("t", 0) >= limite_rapide and (nom_cle in res_bas or nom_cle == suj_bas):
                    log.info("Actualités : doublon récent (12h) ignoré pour « %s ».", sujet_photo)
                    return
                # Même affaire sur toute l'année (fort recouvrement de mots-clés + même joueur)
                mots_anc = set(re.findall(r"[a-zà-ÿ]{4,}", f"{suj_bas} {res_bas}")) - mots_stop
                communs = mots_nouv & mots_anc
                if len(communs) >= 4 and (not nom_cle or nom_cle in res_bas or nom_cle == suj_bas):
                    log.info("Actualités : affaire déjà publiée cette année ignorée (%s).", ", ".join(sorted(communs)[:4]))
                    return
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
        self.etat.sauver()
