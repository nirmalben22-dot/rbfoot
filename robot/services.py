"""Connexions aux services extérieurs : ESPN (gratuit), API-Football, Gemini, Facebook."""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

log = logging.getLogger("robot")
UA = {"User-Agent": "Mozilla/5.0 (robot-foot; +https://github.com/nirmalben22-dot/rbfoot)"}
UA_WIKI = {"User-Agent": "robot-foot/1.0 (https://github.com/nirmalben22-dot/rbfoot)"}
_CACHE_SUJETS: dict[str, str | None] = {}


def _normaliser_recherche(s: str) -> str:
    return re.sub(r"[^a-z0-9à-ÿ ]", " ", (s or "").lower()).strip()


def _titre_correspond(sujet: str, titre: str) -> bool:
    """Vérifie que la page Wikipédia trouvée correspond bien au joueur/club demandé."""
    mots_sujet = [m for m in _normaliser_recherche(sujet).split() if len(m) >= 3]
    if not mots_sujet:
        return False
    t_norm = _normaliser_recherche(titre)
    # Le nom de famille (dernier mot significatif) ou au moins la moitié des mots doit figurer dans le titre
    if mots_sujet[-1] in t_norm:
        return True
    communs = sum(1 for m in mots_sujet if m in t_norm)
    return communs >= max(1, (len(mots_sujet) + 1) // 2)


def _annee_depuis_texte(txt: str) -> int | None:
    annees = [int(y) for y in re.findall(r"(?:19|20)\d{2}", txt or "") if 2000 <= int(y) <= 2035]
    return max(annees) if annees else None


def _url_trop_ancienne(url: str, annee_min: int) -> bool:
    """Détecte une photo datée dans son URL (/2022/, _2023, etc.) plus vieille que annee_min."""
    if not url:
        return False
    # Cherche une année explicite dans le chemin ou le nom de fichier (hors timestamps 10 chiffres)
    chemin = url.split("?")[0]
    annees = [int(y) for y in re.findall(r"(?<![0-9])(20[0-2]\d)(?![0-9])", chemin)]
    return bool(annees) and max(annees) < annee_min


def _extraire_og_image(url: str, autoriser_archive: bool = False) -> str | None:
    """Extrait la vraie photo HD (og:image / twitter:image) d'un article d'actualité récent."""
    if not url or not url.startswith("http") or "news.google.com" in url:
        return None
    annee_min = datetime.now(timezone.utc).year - 1
    try:
        r = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"},
            timeout=8,
            allow_redirects=True,
        )
        if r.status_code != 200 or "text/html" not in (r.headers.get("Content-Type") or "").lower():
            return None
        html_debut = r.text[:40000]
        for pat in (
            r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url)?["\']',
            r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']',
        ):
            m = re.search(pat, html_debut, re.I)
            if m:
                img_url = m.group(1).strip().replace("&amp;", "&")
                bas = img_url.lower()
                if (
                    img_url.startswith("http")
                    and not bas.split("?")[0].endswith(".svg")
                    and not any(k in bas for k in ("logo", "favicon", "default", "placeholder", "avatar", "sprite", "paper-talk"))
                ):
                    if not autoriser_archive and _url_trop_ancienne(img_url, annee_min):
                        continue
                    return img_url
    except Exception:  # noqa: BLE001
        return None
    return None


def _chercher_photo_actu_recente(
    sujet: str,
    club: str = "",
    portrait_civil: bool = False,
    autoriser_archive: bool = False,
) -> str | None:
    """Cherche la photo HD d'un article d'actualité récent (Bing News RSS -> og:image éditeur).
    Garantit une photo récente (maillot actuel, sélection ou civil/conférence de presse)."""
    from urllib.parse import quote, unquote
    import feedparser

    annee = datetime.now(timezone.utc).year
    requetes = []
    if portrait_civil:
        requetes.append(f"{sujet} conférence OR interview {annee}")
        requetes.append(f"{sujet} football {annee}")
    elif club:
        requetes.append(f"{sujet} {club} football")
        requetes.append(f"{sujet} {club}")
    else:
        requetes.append(f"{sujet} football {annee}")
        requetes.append(f"{sujet} football")
    headers_nav = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}

    mots_sujet = [m for m in _normaliser_recherche(sujet).split() if len(m) >= 3]
    nom_famille = mots_sujet[-1] if mots_sujet else ""
    mots_club = [m for m in _normaliser_recherche(club).split() if len(m) >= 2] if club else []

    for req_txt in requetes:
        try:
            r = requests.get(
                f"https://www.bing.com/news/search?q={quote(req_txt)}&format=rss&mkt=fr-FR",
                headers=headers_nav,
                timeout=10,
            )
            if r.status_code != 200:
                continue
            feed = feedparser.parse(r.content)
        except Exception:  # noqa: BLE001
            continue

        entries = list(feed.entries or [])[:8]
        # Si un club/sélection est demandé, teste d'abord les articles qui citent aussi ce club/sélection
        if mots_club:
            entries.sort(
                key=lambda e: any(mc in _normaliser_recherche(e.get("title", "")) for mc in mots_club),
                reverse=True,
            )

        for entry in entries[:6]:
            titre_art = _normaliser_recherche(entry.get("title", ""))
            if nom_famille and nom_famille not in titre_art:
                continue
            lk = entry.get("link") or ""
            m_url = re.search(r"url=([^&]+)", lk)
            real_url = unquote(m_url.group(1)) if m_url else lk
            og = _extraire_og_image(real_url, autoriser_archive=autoriser_archive)
            if og:
                return og
    return None


def _chercher_photo_commons_recente(sujet: str, club: str = "", autoriser_archive: bool = False) -> str | None:
    """Cherche une photo récente (année en cours ou précédente) sur Wikimedia Commons avec le club actuel."""
    annee_min = 2000 if autoriser_archive else (datetime.now(timezone.utc).year - 1)
    requetes = [f"{sujet} {club}"] if club else []
    requetes.append(f"{sujet} {datetime.now(timezone.utc).year}")
    for q in requetes:
        try:
            r = requests.get(
                "https://commons.wikimedia.org/w/api.php",
                headers=UA_WIKI,
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrnamespace": 6,
                    "gsrsearch": q,
                    "gsrlimit": 6,
                    "prop": "imageinfo",
                    "iiprop": "url|extmetadata",
                    "iiurlwidth": 1080,
                    "format": "json",
                },
                timeout=10,
            )
            if r.status_code != 200:
                continue
            pages = (r.json().get("query") or {}).get("pages") or {}
        except Exception:  # noqa: BLE001
            continue

        meilleurs = []
        for pg in pages.values():
            titre = pg.get("title") or ""
            ii = (pg.get("imageinfo") or [{}])[0]
            url = ii.get("thumburl") or ii.get("url")
            if not url or url.lower().split("?")[0].endswith(".svg"):
                continue
            dt_str = ((ii.get("extmetadata") or {}).get("DateTimeOriginal") or {}).get("value", "")
            annee = _annee_depuis_texte(dt_str) or _annee_depuis_texte(titre) or 0
            if annee >= annee_min:
                meilleurs.append((annee, url))
        if meilleurs:
            meilleurs.sort(key=lambda x: x[0], reverse=True)
            return meilleurs[0][1]
    return None


def chercher_photo_sujet(
    sujet: str,
    contexte: str = "football",
    club: str = "",
    url_article: str = "",
    portrait_civil: bool = False,
    autoriser_archive: bool = False,
) -> str | None:
    """Trouve une vraie photo HD À JOUR (maillot actuel, sélection ou civil) du joueur/coach nommé.
    Ne ressort jamais une vieille photo d'un ancien club, sauf si autoriser_archive=True
    (ex. interview rétrospective où le joueur parle de son ancien club).
    """
    sujet = (sujet or "").strip()
    club = (club or "").strip()
    if len(sujet) < 3:
        return None
    cle = f"{sujet.lower()}|{club.lower()}|{int(portrait_civil)}|{int(autoriser_archive)}|{url_article[:80]}"
    if cle in _CACHE_SUJETS:
        return _CACHE_SUJETS[cle]

    # 1. Photo directement dans la page de l'article d'origine (hors Google News)
    if url_article:
        og = _extraire_og_image(url_article, autoriser_archive=autoriser_archive)
        if og:
            _CACHE_SUJETS[cle] = og
            return og

    # 2. Photo d'un article d'actualité récent parlant du joueur (+ club actuel / sélection / civil)
    photo_actu = _chercher_photo_actu_recente(
        sujet, club=club, portrait_civil=portrait_civil, autoriser_archive=autoriser_archive
    )
    if photo_actu:
        _CACHE_SUJETS[cle] = photo_actu
        return photo_actu

    # 3. Wikimedia Commons récent (2025/2026) avec le club actuel (ou archive si interview rétrospective)
    photo_commons = _chercher_photo_commons_recente(sujet, club=club, autoriser_archive=autoriser_archive)
    if photo_commons:
        _CACHE_SUJETS[cle] = photo_commons
        return photo_commons

    # 4. Wikipédia en dernier recours (refuse les vieilles photos < annee_min sauf si autoriser_archive=True)
    annee_min = 2000 if autoriser_archive else (datetime.now(timezone.utc).year - 1)
    resultat = None
    for lang in ("fr", "en"):
        requetes = [f"{sujet} {contexte}", sujet] if contexte else [sujet]
        for req_txt in requetes:
            try:
                r = requests.get(
                    f"https://{lang}.wikipedia.org/w/api.php",
                    headers=UA_WIKI,
                    params={
                        "action": "query",
                        "list": "search",
                        "srsearch": req_txt,
                        "srlimit": 3,
                        "format": "json",
                    },
                    timeout=10,
                )
                if r.status_code != 200:
                    continue
                hits = (r.json().get("query") or {}).get("search") or []
            except Exception:  # noqa: BLE001
                continue

            for hit in hits:
                titre = hit.get("title") or ""
                if not _titre_correspond(sujet, titre):
                    continue
                try:
                    ri = requests.get(
                        f"https://{lang}.wikipedia.org/w/api.php",
                        headers=UA_WIKI,
                        params={
                            "action": "query",
                            "titles": titre,
                            "prop": "pageimages",
                            "pithumbsize": 1080,
                            "format": "json",
                        },
                        timeout=10,
                    )
                    if ri.status_code != 200:
                        continue
                    pages = (ri.json().get("query") or {}).get("pages") or {}
                    pg = next(iter(pages.values()), {})
                    url = (pg.get("thumbnail") or {}).get("source")
                    if url and not url.lower().split("?")[0].endswith(".svg"):
                        annee_url = _annee_depuis_texte(url)
                        if autoriser_archive or (annee_url is not None and annee_url >= annee_min):
                            resultat = url
                            break
                except Exception:  # noqa: BLE001
                    continue
            if resultat:
                break
        if resultat:
            break

    _CACHE_SUJETS[cle] = resultat
    return resultat


_CACHE_PORTRAITS: dict[str, str | None] = {}
_CACHE_COACHS: dict[str, str] = {}


def chercher_entraineur(club: str) -> str:
    """Récupère l'entraîneur / sélectionneur actuel via Wikidata (propriété P286, toujours à jour)."""
    club = (club or "").strip()
    if len(club) < 2:
        return ""
    cle = club.lower()
    if cle in _CACHE_COACHS:
        return _CACHE_COACHS[cle]

    nom_coach = ""
    try:
        # 1. Trouve l'identifiant Wikidata (QID) du club ou de la sélection via Wikipédia EN
        titres_cands = [club, f"{club} F.C.", f"{club} CF", f"{club} national football team"]
        qid = None
        r1 = requests.get(
            "https://en.wikipedia.org/w/api.php",
            headers=UA_WIKI,
            params={
                "action": "query",
                "titles": "|".join(titres_cands),
                "redirects": 1,
                "prop": "pageprops",
                "ppprop": "wikibase_item",
                "format": "json",
            },
            timeout=8,
        )
        if r1.status_code == 200:
            pages = list(((r1.json().get("query") or {}).get("pages") or {}).values())
            # Privilégie une page dont le titre évoque un club ou une sélection (pas le pays/ville seul)
            pages.sort(
                key=lambda p: any(
                    k in (p.get("title") or "").lower()
                    for k in ("f.c.", "fc", "cf", "football", "united", "city", "hotspur", "saint-germain", "madrid", "barcelona", "bayern", "inter", "milan", "juventus", "arsenal", "chelsea", "liverpool", "olympique", "borussia", "atletico", "atlético")
                ),
                reverse=True,
            )
            for pg in pages:
                q_cand = (pg.get("pageprops") or {}).get("wikibase_item")
                if q_cand:
                    # Vérifie que cette entité a bien un P286 (entraîneur)
                    rw = requests.get(
                        "https://www.wikidata.org/w/api.php",
                        headers=UA_WIKI,
                        params={"action": "wbgetentities", "ids": q_cand, "props": "claims", "format": "json"},
                        timeout=8,
                    )
                    if rw.status_code == 200:
                        claims = (((rw.json().get("entities") or {}).get(q_cand) or {}).get("claims") or {}).get("P286") or []
                        if claims:
                            qid = q_cand
                            actifs = [c for c in claims if not (c.get("qualifiers") or {}).get("P582")]
                            chosen = next((c for c in actifs if c.get("rank") == "preferred"), actifs[-1] if actifs else claims[-1])
                            cid = (((chosen.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}).get("id")
                            if cid:
                                rc = requests.get(
                                    "https://www.wikidata.org/w/api.php",
                                    headers=UA_WIKI,
                                    params={"action": "wbgetentities", "ids": cid, "props": "labels", "languages": "fr|en", "format": "json"},
                                    timeout=8,
                                )
                                if rc.status_code == 200:
                                    lbls = (((rc.json().get("entities") or {}).get(cid) or {}).get("labels") or {})
                                    nom_coach = (lbls.get("fr") or lbls.get("en") or {}).get("value") or ""
                            break
        # 2. Recherche de secours si aucun titre direct n'avait P286
        if not nom_coach:
            rs = requests.get(
                "https://en.wikipedia.org/w/api.php",
                headers=UA_WIKI,
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": f"{club} football",
                    "gsrlimit": 2,
                    "prop": "pageprops",
                    "ppprop": "wikibase_item",
                    "format": "json",
                },
                timeout=8,
            )
            if rs.status_code == 200:
                for pg in ((rs.json().get("query") or {}).get("pages") or {}).values():
                    q_cand = (pg.get("pageprops") or {}).get("wikibase_item")
                    if not q_cand:
                        continue
                    rw = requests.get(
                        "https://www.wikidata.org/w/api.php",
                        headers=UA_WIKI,
                        params={"action": "wbgetentities", "ids": q_cand, "props": "claims", "format": "json"},
                        timeout=8,
                    )
                    if rw.status_code != 200:
                        continue
                    claims = (((rw.json().get("entities") or {}).get(q_cand) or {}).get("claims") or {}).get("P286") or []
                    if not claims:
                        continue
                    actifs = [c for c in claims if not (c.get("qualifiers") or {}).get("P582")]
                    chosen = next((c for c in actifs if c.get("rank") == "preferred"), actifs[-1] if actifs else claims[-1])
                    cid = (((chosen.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}).get("id")
                    if cid:
                        rc = requests.get(
                            "https://www.wikidata.org/w/api.php",
                            headers=UA_WIKI,
                            params={"action": "wbgetentities", "ids": cid, "props": "labels", "languages": "fr|en", "format": "json"},
                            timeout=8,
                        )
                        if rc.status_code == 200:
                            lbls = (((rc.json().get("entities") or {}).get(cid) or {}).get("labels") or {})
                            nom_coach = (lbls.get("fr") or lbls.get("en") or {}).get("value") or ""
                    if nom_coach:
                        break
    except Exception:  # noqa: BLE001
        nom_coach = ""

    _CACHE_COACHS[cle] = nom_coach
    return nom_coach


def _sans_accents(s: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))


def _chercher_cutouts_tsdb(club: str) -> dict[str, str]:
    """Tente de récupérer les détourages officiels PNG (strCutout) de l'effectif en 2 appels max."""
    if not club or len(club) < 3:
        return {}
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"}
    try:
        r1 = requests.get(
            "https://www.thesportsdb.com/api/v1/json/123/searchteams.php",
            params={"t": club},
            headers=h,
            timeout=6,
        )
        if r1.status_code != 200:
            return {}
        teams = (r1.json().get("teams") or [])
        team = next((t for t in teams if (t.get("strSport") or "").lower() == "soccer"), teams[0] if teams else None)
        tid = (team or {}).get("idTeam")
        if not tid:
            return {}
        r2 = requests.get(
            "https://www.thesportsdb.com/api/v1/json/123/lookup_all_players.php",
            params={"id": tid},
            headers=h,
            timeout=6,
        )
        if r2.status_code != 200:
            return {}
        out: dict[str, str] = {}
        for pl in r2.json().get("player") or []:
            nm = _normaliser_recherche(_sans_accents(pl.get("strPlayer") or ""))
            url = pl.get("strCutout") or pl.get("strThumb")
            if nm and url and str(url).startswith("http"):
                out[nm] = str(url)
        return out
    except Exception:  # noqa: BLE001
        return {}


def _batch_portraits_wiki(noms: list[str], lang: str = "en") -> dict[str, str]:
    """Récupère les portraits de jusqu'à 11 joueurs en 1 seule requête Wikipédia (exact + redirections)."""
    if not noms:
        return {}
    try:
        r = requests.get(
            f"https://{lang}.wikipedia.org/w/api.php",
            headers=UA_WIKI,
            params={
                "action": "query",
                "titles": "|".join(noms[:20]),
                "redirects": 1,
                "prop": "pageimages",
                "pithumbsize": 400,
                "format": "json",
            },
            timeout=10,
        )
        if r.status_code != 200:
            return {}
        q = r.json().get("query") or {}
    except Exception:  # noqa: BLE001
        return {}

    norm_map = {x["from"]: x["to"] for x in (q.get("normalized") or [])}
    redir_map = {x["from"]: x["to"] for x in (q.get("redirects") or [])}
    thumbs: dict[str, str] = {}
    for pg in (q.get("pages") or {}).values():
        t = pg.get("title") or ""
        src = (pg.get("thumbnail") or {}).get("source")
        if t and src and not src.lower().split("?")[0].endswith(".svg"):
            thumbs[t] = src

    res: dict[str, str] = {}
    for nom in noms:
        cur = norm_map.get(nom, nom)
        cur = redir_map.get(cur, cur)
        if cur in thumbs:
            res[nom] = thumbs[cur]
    return res


def chercher_portraits_equipe(joueurs: list[dict], club: str = "") -> dict[str, str]:
    """Trouve le portrait visage HD de chaque titulaire (TheSportsDB cutout -> Wikipédia en/fr)."""
    noms = []
    for j in joueurs:
        n = (j.get("nom_complet") or j.get("nom") or "").strip()
        if n and n != "?" and n not in noms:
            noms.append(n)
    if not noms:
        return {}

    resultats: dict[str, str] = {}
    manquants: list[str] = []
    for n in noms:
        cle = f"{n.lower()}|{club.lower()}"
        if cle in _CACHE_PORTRAITS:
            if _CACHE_PORTRAITS[cle]:
                resultats[n] = _CACHE_PORTRAITS[cle]
        else:
            manquants.append(n)

    if not manquants:
        return resultats

    # 1. Tente les détourages officiels PNG de l'effectif (TheSportsDB, 2 requêtes max)
    cutouts = _chercher_cutouts_tsdb(club)
    if cutouts:
        encore = []
        for n in manquants:
            n_norm = _normaliser_recherche(_sans_accents(n))
            mots = n_norm.split()
            trouve = cutouts.get(n_norm)
            if not trouve and mots:
                famille = mots[-1]
                if len(famille) >= 4:
                    cands = [u for k, u in cutouts.items() if famille in k.split()]
                    if len(cands) == 1:
                        trouve = cands[0]
            if trouve:
                resultats[n] = trouve
                _CACHE_PORTRAITS[f"{n.lower()}|{club.lower()}"] = trouve
            else:
                encore.append(n)
        manquants = encore

    # 2. Requête Wikipédia groupée (en puis fr) : ultra-rapide, 1 appel par langue
    for lang in ("en", "fr"):
        if not manquants:
            break
        trouves = _batch_portraits_wiki(manquants, lang=lang)
        for n, url in trouves.items():
            resultats[n] = url
            _CACHE_PORTRAITS[f"{n.lower()}|{club.lower()}"] = url
        manquants = [n for n in manquants if n not in trouves]

    # 3. Recherche ciblée Wikipédia pour les derniers manquants (ex. orthographe ESPN légèrement différente)
    for n in list(manquants):
        trouve = None
        for lang, mot in (("en", "footballer"), ("fr", "football")):
            try:
                r = requests.get(
                    f"https://{lang}.wikipedia.org/w/api.php",
                    headers=UA_WIKI,
                    params={
                        "action": "query",
                        "generator": "search",
                        "gsrsearch": f"{n} {mot}",
                        "gsrlimit": 2,
                        "prop": "pageimages",
                        "pithumbsize": 400,
                        "format": "json",
                    },
                    timeout=8,
                )
                if r.status_code != 200:
                    continue
                for pg in ((r.json().get("query") or {}).get("pages") or {}).values():
                    titre = pg.get("title") or ""
                    src = (pg.get("thumbnail") or {}).get("source")
                    if src and not src.lower().split("?")[0].endswith(".svg") and _titre_correspond(n, titre):
                        trouve = src
                        break
            except Exception:  # noqa: BLE001
                continue
            if trouve:
                break
        _CACHE_PORTRAITS[f"{n.lower()}|{club.lower()}"] = trouve
        if trouve:
            resultats[n] = trouve

    return resultats


class ErreurService(Exception):
    """Erreur passagère (panne réseau, surcharge, 5xx) : avertissement uniquement."""


class ErreurCritique(ErreurService):
    """Erreur bloquante (clé invalide, compte suspendu, refus Facebook)."""


# Correspondance entre identifiants API-Football et slugs publics ESPN
SLUGS_ESPN: dict[int, str] = {
    2: "uefa.champions",
    3: "uefa.europa",
    848: "uefa.europa.conf",
    39: "eng.1",
    140: "esp.1",
    61: "fra.1",
    135: "ita.1",
    78: "ger.1",
    88: "ned.1",
    94: "por.1",
    203: "tur.1",
    307: "ksa.1",
    253: "usa.1",
    66: "fra.coupe_de_france",
    45: "eng.fa",
    143: "esp.copa_del_rey",
    137: "ita.coppa_italia",
    81: "ger.dfb_pokal",
    6: "caf.nations",
    12: "caf.champions",
    1: "fifa.world",
    29: "fifa.worldq.caf",
    32: "fifa.worldq.uefa",
    5: "uefa.nations",
}


# =========================================================================
#  ESPN SOCCER (gratuit, sans clé, sans quota quotidien, avec photos)
# =========================================================================
def _parse_horloge(texte: str, valeur_sec: float | None = None) -> tuple[int, int | None]:
    """Convertit une horloge ESPN ('45'+3'', '36'', '90'+5'') en (minute, additionnel)."""
    s = (texte or "").replace("'", "").strip()
    m = re.match(r"^(\d+)\s*\+\s*(\d+)$", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.match(r"^(\d+)$", s)
    if m:
        return int(m.group(1)), None
    if valeur_sec is not None and valeur_sec > 0:
        return max(1, int(round(valeur_sec / 60))), None
    return 0, None


def _statut_espn(status: dict) -> tuple[str, int]:
    st_type = status.get("type") or {}
    name = (st_type.get("name") or "").upper()
    state = (st_type.get("state") or "").lower()
    elapsed, extra = _parse_horloge(status.get("displayClock", ""), status.get("clock"))
    minute = elapsed + (extra or 0)

    if "POSTPONED" in name:
        return "PST", 0
    if "CANCELED" in name or "CANCELLED" in name:
        return "CANC", 0
    if "ABANDONED" in name:
        return "ABD", 0

    if state == "pre":
        return "NS", 0
    if state == "post" or st_type.get("completed"):
        if "PEN" in name:
            return "PEN", minute or 120
        if "AET" in name or "EXTRA" in name:
            return "AET", minute or 120
        return "FT", minute or 90
    if state == "in":
        if "HALFTIME" in name:
            return "HT", 45
        if "FIRST_HALF" in name:
            return "1H", minute
        if "SECOND_HALF" in name:
            return "2H", minute
        if "EXTRA" in name or "OVERTIME" in name:
            return "ET", minute
        if "SHOOTOUT" in name or "PEN" in name:
            return "P", minute or 120
        if "DELAY" in name or "SUSP" in name or "INT" in name:
            return "INT", minute
        return "LIVE", minute
    return "NS", 0


def _timestamp_iso(date_str: str) -> int:
    if not date_str:
        return 0
    try:
        dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return 0


def _photo_headshot_espn(athlete_id: str | None, headshots: dict[str, str]) -> str | None:
    if not athlete_id:
        return None
    aid = str(athlete_id)
    if aid in headshots:
        return headshots[aid]
    if aid.isdigit():
        return f"https://a.espncdn.com/i/headshots/soccer/players/full/{aid}.png"
    return None


def _extraire_photo_match(summary: dict) -> str | None:
    article = summary.get("article") or {}
    for img in article.get("images") or []:
        url = img.get("url")
        if url:
            return url
    for vid in summary.get("videos") or []:
        url = vid.get("thumbnail")
        if url:
            return url
    venue = (summary.get("gameInfo") or {}).get("venue") or {}
    for img in venue.get("images") or []:
        url = img.get("href") or img.get("url")
        if url:
            return url
    return None


def _extraire_evenements_espn(summary: dict, headshots: dict[str, str], teams_by_id: dict[str, str]) -> list[dict]:
    events = []
    raw_list = summary.get("keyEvents") or []
    for ke in raw_list:
        t = ke.get("type") or {}
        type_text = (t.get("text") or "").lower()
        type_slug = (t.get("type") or "").lower()
        full_text = (ke.get("text") or "").lower()
        short_text = (ke.get("shortText") or "").lower()
        combined = f"{type_text} {type_slug} {short_text}"

        # Ignore les tirs au but de fin de match (affichés dans le score final)
        if ke.get("shootout") or "shootout" in combined:
            continue

        ev_type = None
        ev_detail = ""
        if ke.get("scoringPlay") or ("goal" in type_text and "disallow" not in combined and "cancel" not in combined and "no goal" not in full_text):
            ev_type = "Goal"
            if ke.get("ownGoal") or "own goal" in combined or "own goal" in full_text:
                ev_detail = "Own Goal"
            elif ke.get("penaltyKick") or "penalty" in combined:
                ev_detail = "Penalty"
            else:
                ev_detail = "Normal Goal"
        elif "penalty" in combined and any(w in combined or w in full_text for w in ("miss", "saved", "failed", "wide", "bar", "post")):
            ev_type = "Goal"
            ev_detail = "Missed Penalty"
        elif ke.get("redCard") or "red card" in combined or "second yellow" in combined:
            ev_type = "Card"
            ev_detail = "Red Card"
        elif ("var" in combined or "var decision" in full_text) and any(
            w in combined or w in full_text for w in ("disallow", "cancel", "no goal", "overturn")
        ):
            ev_type = "Var"
            ev_detail = "Goal cancelled"

        if not ev_type:
            continue

        clk = ke.get("clock") or {}
        elapsed, extra = _parse_horloge(clk.get("displayValue", ""), clk.get("value"))
        parts = ke.get("participants") or []
        p0 = (parts[0].get("athlete") or {}) if len(parts) >= 1 and isinstance(parts[0], dict) else {}
        p1 = (parts[1].get("athlete") or {}) if len(parts) >= 2 and isinstance(parts[1], dict) else {}
        team_obj = ke.get("team") or {}
        tid = str(team_obj.get("id") or "")
        tname = team_obj.get("displayName") or teams_by_id.get(tid, "")
        pid = str(p0.get("id") or "")

        events.append({
            "type": ev_type,
            "detail": ev_detail,
            "time": {"elapsed": elapsed, "extra": extra},
            "player": {
                "id": pid or p0.get("displayName"),
                "name": p0.get("displayName") or p0.get("shortName") or "?",
                "photo": _photo_headshot_espn(pid, headshots),
            },
            "assist": {
                "id": str(p1.get("id") or "") or None,
                "name": p1.get("displayName") or p1.get("shortName") or None,
            },
            "team": {"id": tid, "name": tname},
        })

    # Grosses occasions manquées (poteau, barre transversale, raté à bout portant) depuis le fil commentaire
    headshots_par_nom = {}
    for r in summary.get("rosters") or []:
        for entry in r.get("roster") or []:
            ath = entry.get("athlete") or {}
            nom_a = (ath.get("displayName") or "").lower().strip()
            aid_a = str(ath.get("id") or "")
            if nom_a and aid_a:
                headshots_par_nom[nom_a] = (aid_a, _photo_headshot_espn(aid_a, headshots))

    for c in summary.get("commentary") or []:
        play = c.get("play") or {}
        ptype = ((play.get("type") or {}).get("text") or "").lower()
        txt = (c.get("text") or "").lower()
        detail = None
        if ptype == "shot hit woodwork" or "hits the left post" in txt or "hits the right post" in txt or "hits the bar" in txt:
            detail = "Crossbar" if "bar" in txt else "Post"
        elif ptype == "shot off target" and ("very close range" in txt or "six yard box" in txt):
            detail = "Big Miss"
        if not detail:
            continue

        t_disp = (c.get("time") or {}).get("displayValue", "")
        elapsed, extra = _parse_horloge(t_disp)
        parts = play.get("participants") or []
        p0 = (parts[0].get("athlete") or {}) if len(parts) >= 1 and isinstance(parts[0], dict) else {}
        p_nom = p0.get("displayName") or p0.get("shortName") or "?"
        aid_trouve, photo_trouvee = headshots_par_nom.get(p_nom.lower().strip(), ("", None))
        pid = str(p0.get("id") or aid_trouve or "")
        team_obj = play.get("team") or {}
        tid = str(team_obj.get("id") or "")
        tname = team_obj.get("displayName") or teams_by_id.get(tid, "")
        events.append({
            "type": "Chance",
            "detail": detail,
            "time": {"elapsed": elapsed, "extra": extra},
            "player": {
                "id": pid or p_nom,
                "name": p_nom,
                "photo": photo_trouvee or _photo_headshot_espn(pid, headshots),
            },
            "assist": {"id": None, "name": None},
            "team": {"id": tid, "name": tname},
        })

    return events


class EspnFootball:
    """Source gratuite et sans clé pour le direct des matchs (API publique ESPN)."""

    BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"

    def __init__(self, competitions: list[dict]):
        self.slugs: dict[int, str] = {}
        self.noms: dict[int, str] = {}
        for c in competitions:
            cid = int(c["id"])
            slug = c.get("espn_slug") or SLUGS_ESPN.get(cid)
            if slug:
                self.slugs[cid] = slug
                self.noms[cid] = c.get("nom", slug)
        self._match_meta: dict[str, tuple[str, int]] = {}

    def _get_json(self, url: str, **params) -> dict:
        try:
            r = requests.get(url, headers=UA, params=params or None, timeout=20)
        except requests.RequestException as e:
            raise ErreurService(f"ESPN réseau indisponible : {e}") from e
        if r.status_code != 200:
            raise ErreurService(f"ESPN HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            raise ErreurService(f"ESPN JSON invalide : {e}") from e

    def statut(self) -> dict:
        slug = next(iter(self.slugs.values()), "eng.1")
        data = self._get_json(f"{self.BASE}/{slug}/scoreboard")
        league = ((data.get("leagues") or [{}])[0]).get("name", slug)
        return {"source": "ESPN (gratuit, sans clé)", "test_ligue": league, "nb_ligues": len(self.slugs)}

    def _normaliser_depuis_competition(
        self,
        eid: str,
        date_str: str,
        comp: dict,
        league_id: int,
        slug: str,
        events: list[dict] | None = None,
        photo_match: str | None = None,
        compos: dict | None = None,
        stats_joueurs: list[dict] | None = None,
    ) -> dict:
        competitors = comp.get("competitors") or []
        home = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0] if competitors else {})
        away = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1] if len(competitors) > 1 else {})

        def _team(c: dict) -> dict:
            t = c.get("team") or {}
            logo = t.get("logo")
            if not logo and t.get("logos"):
                logo = (t["logos"][0] or {}).get("href")
            return {
                "id": str(t.get("id") or ""),
                "name": t.get("displayName") or t.get("shortDisplayName") or t.get("name") or "?",
                "logo": logo,
                "color": str(t.get("color") or "").lstrip("#"),
                "alt_color": str(t.get("alternateColor") or "").lstrip("#"),
            }

        def _int_opt(val) -> int | None:
            if val is None or val == "":
                return None
            try:
                return int(val)
            except (TypeError, ValueError):
                return None

        short, elapsed = _statut_espn(comp.get("status") or {})
        pen_h = _int_opt(home.get("shootoutScore"))
        pen_a = _int_opt(away.get("shootoutScore"))

        return {
            "fixture": {
                "id": int(eid) if str(eid).isdigit() else eid,
                "timestamp": _timestamp_iso(date_str or comp.get("date", "")),
                "status": {"short": short, "elapsed": elapsed},
            },
            "league": {"id": league_id, "name": self.noms.get(league_id, slug)},
            "teams": {"home": _team(home), "away": _team(away)},
            "goals": {"home": _int_opt(home.get("score")), "away": _int_opt(away.get("score"))},
            "score": {"penalty": {"home": pen_h, "away": pen_a}},
            "events": events or [],
            "espn_slug": slug,
            "photo_match": photo_match,
            "compos": compos or {},
            "stats_joueurs": stats_joueurs or [],
        }

    def matchs_du_jour(self, jour: str, ids_competitions: set[int]) -> list[dict]:
        date_espn = jour.replace("-", "")
        resultats: list[dict] = []
        echecs = 0
        cibles = [(cid, slug) for cid, slug in self.slugs.items() if not ids_competitions or cid in ids_competitions]
        for cid, slug in cibles:
            try:
                data = self._get_json(f"{self.BASE}/{slug}/scoreboard", dates=date_espn)
            except ErreurService as e:
                log.warning("ESPN (%s) temporairement indisponible : %s", self.noms.get(cid, slug), e)
                echecs += 1
                continue
            for ev in data.get("events") or []:
                eid = str(ev.get("id") or "")
                comps = ev.get("competitions") or []
                if not eid or not comps:
                    continue
                self._match_meta[eid] = (slug, cid)
                resultats.append(
                    self._normaliser_depuis_competition(eid, ev.get("date", ""), comps[0], cid, slug)
                )
        if cibles and echecs == len(cibles):
            raise ErreurService("ESPN temporairement indisponible sur toutes les compétitions.")
        return resultats

    def matchs_par_ids(self, ids: list[int], meta_par_id: dict[str, dict] | None = None) -> list[dict]:
        resultats: list[dict] = []
        echecs = 0
        for mid in ids:
            sid = str(mid)
            meta = (meta_par_id or {}).get(sid, {})
            slug = meta.get("espn_slug") or (self._match_meta.get(sid) or (None, 0))[0]
            cid = int(meta.get("league_id") or (self._match_meta.get(sid) or ("", 0))[1] or 0)
            if not slug:
                continue
            try:
                summary = self._get_json(f"{self.BASE}/{slug}/summary", event=sid)
            except ErreurService as e:
                log.warning("ESPN détail match %s indisponible : %s", sid, e)
                echecs += 1
                continue
            header = summary.get("header") or {}
            comps = header.get("competitions") or []
            if not comps:
                continue
            comp = comps[0]

            # Photos des joueurs + compositions officielles + stats individuelles depuis les feuilles de match
            headshots: dict[str, str] = {}
            compos: dict[str, dict] = {}
            stats_joueurs: list[dict] = []
            home_id = next((str((c.get("team") or {}).get("id") or "") for c in comp.get("competitors") or [] if c.get("homeAway") == "home"), "")
            away_id = next((str((c.get("team") or {}).get("id") or "") for c in comp.get("competitors") or [] if c.get("homeAway") == "away"), "")

            def _stat_int(d_st: dict, cle_s: str) -> int:
                try:
                    return int(float(d_st.get(cle_s) or 0))
                except (TypeError, ValueError):
                    return 0

            for r in summary.get("rosters") or []:
                team_r = r.get("team") or {}
                tid_r = str(team_r.get("id") or "")
                tnom_r = team_r.get("displayName") or team_r.get("name") or ""
                cote_r = "home" if (tid_r and tid_r == home_id) else ("away" if (tid_r and tid_r == away_id) else "")
                titulaires = []
                remplacants = []
                for entry in r.get("roster") or []:
                    ath = entry.get("athlete") or {}
                    aid = str(ath.get("id") or "")
                    hs = ath.get("headshot")
                    url = hs.get("href") if isinstance(hs, dict) else (hs if isinstance(hs, str) else None)
                    if aid and url:
                        headshots[aid] = url
                    if entry.get("starter"):
                        try:
                            place = int(entry.get("formationPlace") or 99)
                        except (TypeError, ValueError):
                            place = 99
                        titulaires.append((
                            place,
                            str(entry.get("jersey") or ""),
                            ath.get("shortName") or ath.get("displayName") or "?",
                            ath.get("displayName") or ath.get("shortName") or "?",
                            _photo_headshot_espn(aid, headshots),
                        ))
                    else:
                        r_nom = ath.get("shortName") or ath.get("displayName") or ""
                        if r_nom:
                            remplacants.append({
                                "num": str(entry.get("jersey") or ""),
                                "nom": r_nom,
                            })
                    st_map = {s.get("name"): s.get("displayValue") for s in (entry.get("stats") or []) if s.get("name")}
                    if st_map and (_stat_int(st_map, "appearances") > 0 or entry.get("starter") or entry.get("subbedIn")):
                        stats_joueurs.append({
                            "nom": ath.get("displayName") or ath.get("shortName") or "?",
                            "equipe": tnom_r,
                            "cote": cote_r,
                            "poste": ((entry.get("position") or {}).get("abbreviation") or "").upper(),
                            "remplacant": bool(not entry.get("starter") and (_stat_int(st_map, "subIns") > 0 or entry.get("subbedIn"))),
                            "buts": _stat_int(st_map, "totalGoals"),
                            "passes": _stat_int(st_map, "goalAssists"),
                            "tirs": _stat_int(st_map, "totalShots"),
                            "tirs_cadres": _stat_int(st_map, "shotsOnTarget"),
                            "fautes_subies": _stat_int(st_map, "foulsSuffered"),
                            "arrets": _stat_int(st_map, "saves"),
                            "buts_encaisses": _stat_int(st_map, "goalsConceded"),
                            "rouge": _stat_int(st_map, "redCards"),
                        })
                if len(titulaires) >= 11:
                    titulaires.sort(key=lambda x: x[0])
                    cote = cote_r or ("home" if "home" not in compos else "away")
                    compos[cote] = {
                        "formation": str(r.get("formation") or ""),
                        "titulaires": [
                            {"num": num, "nom": nom, "nom_complet": nom_c, "photo": ph}
                            for _, num, nom, nom_c, ph in titulaires[:11]
                        ],
                        "remplacants": remplacants[:12],
                    }

            teams_by_id = {}
            for c in comp.get("competitors") or []:
                t = c.get("team") or {}
                if t.get("id"):
                    teams_by_id[str(t["id"])] = t.get("displayName") or t.get("name") or ""

            events = _extraire_evenements_espn(summary, headshots, teams_by_id)
            photo_match = _extraire_photo_match(summary)
            resultats.append(
                self._normaliser_depuis_competition(
                    sid, comp.get("date", ""), comp, cid, slug,
                    events=events, photo_match=photo_match, compos=compos, stats_joueurs=stats_joueurs,
                )
            )
        if ids and echecs == len(ids):
            raise ErreurService("ESPN temporairement indisponible pour le suivi en direct.")
        return resultats


# =========================================================================
#  API-FOOTBALL (optionnel si vous réactivez votre compte)
# =========================================================================
class ApiFootball:
    BASE = "https://v3.football.api-sports.io"

    def __init__(self, cle: str, etat=None):
        self.cle = cle
        self.etat = etat
        self.restant: int | None = None

    def get(self, chemin: str, **params) -> list:
        try:
            r = requests.get(
                f"{self.BASE}/{chemin}",
                headers={"x-apisports-key": self.cle},
                params=params,
                timeout=25,
            )
        except requests.RequestException as e:
            raise ErreurService(f"API-Football réseau : {e}") from e
        if self.etat is not None and chemin != "status":
            self.etat.incrementer("appels_api_football")
        rest = r.headers.get("x-ratelimit-requests-remaining")
        if rest is not None and rest.lstrip("-").isdigit():
            self.restant = int(rest)
        if r.status_code in (401, 403):
            raise ErreurCritique(f"API-Football clé refusée (HTTP {r.status_code}) : {r.text[:200]}")
        if r.status_code != 200:
            raise ErreurService(f"API-Football HTTP {r.status_code} : {r.text[:200]}")
        data = r.json()
        erreurs = data.get("errors")
        if erreurs:
            if isinstance(erreurs, dict):
                msg = " ; ".join(f"{k}: {v}" for k, v in erreurs.items())
            else:
                msg = str(erreurs)
            if isinstance(erreurs, dict) and "plan" in erreurs:
                msg += (
                    "  →  Votre forfait gratuit API-Football ne donne pas accès à cette saison. "
                    "Utilisez source: espn dans config.yaml."
                )
            bas = msg.lower()
            if (isinstance(erreurs, dict) and any(k in erreurs for k in ("token", "access"))) or any(
                m in bas for m in ("suspended", "invalid", "not valid", "unauthorized")
            ):
                raise ErreurCritique(f"API-Football : {msg}")
            raise ErreurService(f"API-Football : {msg}")
        return data.get("response") or []

    def statut(self) -> dict:
        try:
            r = requests.get(f"{self.BASE}/status", headers={"x-apisports-key": self.cle}, timeout=20)
        except requests.RequestException as e:
            raise ErreurService(f"API-Football réseau : {e}") from e
        data = r.json()
        if data.get("errors"):
            raise ErreurCritique(f"API-Football : {data['errors']}")
        return data.get("response") or {}

    def matchs_du_jour(self, jour: str, ids_competitions: set[int]) -> list:
        tous = self.get("fixtures", date=jour, timezone="UTC")
        return [m for m in tous if m.get("league", {}).get("id") in ids_competitions]

    def matchs_par_ids(self, ids: list[int], meta_par_id: dict[str, dict] | None = None) -> list:
        res = []
        for i in range(0, len(ids), 20):  # 20 matchs maximum par appel
            lot = ids[i : i + 20]
            res += self.get("fixtures", ids="-".join(str(x) for x in lot))
        return res


# =========================================================================
#  GEMINI
# =========================================================================
class Gemini:
    BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(self, cle: str, modeles: list[str]):
        self.cle = cle
        self.modeles = modeles

    def json(self, consigne: str, temperature: float = 0.4) -> dict:
        derniere = None
        for modele in self.modeles:
            try:
                r = requests.post(
                    f"{self.BASE}/{modele}:generateContent",
                    headers={"x-goog-api-key": self.cle, "Content-Type": "application/json"},
                    json={
                        "contents": [{"role": "user", "parts": [{"text": consigne}]}],
                        "generationConfig": {
                            "temperature": temperature,
                            "responseMimeType": "application/json",
                        },
                    },
                    timeout=90,
                )
            except requests.RequestException as e:
                derniere = f"{modele} : {e}"
                continue
            txt_bas = r.text.lower()
            if r.status_code in (401, 403) or (
                r.status_code == 400 and ("api_key_invalid" in txt_bas or "api key not valid" in txt_bas)
            ):
                raise ErreurCritique(f"Clé Gemini invalide (HTTP {r.status_code}) : {r.text[:200]}")
            if r.status_code in (404, 429, 500, 502, 503, 504) or (
                r.status_code == 400 and "model" in txt_bas
            ):
                derniere = f"{modele} : HTTP {r.status_code}"
                log.info("Gemini %s indisponible (HTTP %s), modèle suivant…", modele, r.status_code)
                continue
            if r.status_code != 200:
                raise ErreurService(f"Gemini HTTP {r.status_code} : {r.text[:300]}")
            data = r.json()
            try:
                parties = data["candidates"][0]["content"]["parts"]
                texte = "".join(p.get("text", "") for p in parties).strip()
            except (KeyError, IndexError):
                derniere = f"{modele} : réponse vide ({str(data)[:150]})"
                continue
            texte = texte.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            try:
                return json.loads(texte)
            except json.JSONDecodeError:
                derniere = f"{modele} : JSON invalide"
                continue
        raise ErreurService(f"Aucun modèle Gemini n'a répondu ({derniere})")


# =========================================================================
#  FACEBOOK (Graph API) — avec un mode « test » qui ne publie rien
# =========================================================================
class Publieur:
    def __init__(self, page_id: str, jeton: str, version: str, test: bool, dossier_sortie: Path):
        self.page_id = page_id
        self.jeton = jeton
        self.version = version
        self.test = test
        self.sortie = dossier_sortie
        self.sortie.mkdir(parents=True, exist_ok=True)
        self.nb = 0
        self.erreurs_critiques: list[str] = []

    def verifier(self) -> str:
        try:
            r = requests.get(
                f"https://graph.facebook.com/{self.version}/{self.page_id}",
                params={"fields": "name,id", "access_token": self.jeton},
                timeout=20,
            )
        except requests.RequestException as e:
            raise ErreurService(f"Facebook réseau indisponible : {e}") from e
        data = r.json()
        if "error" in data:
            raise ErreurCritique(f"Facebook : {data['error'].get('message')}")
        return data.get("name", "?")

    def publier(self, image: Path, texte: str) -> str:
        if self.test:
            self.nb += 1
            (self.sortie / f"{image.stem}.txt").write_text(texte, encoding="utf-8")
            log.info("[TEST, non publié] %s\n%s", image.name, texte)
            return "test"
        for essai in range(3):
            try:
                with open(image, "rb") as f:
                    r = requests.post(
                        f"https://graph.facebook.com/{self.version}/{self.page_id}/photos",
                        data={"message": texte, "published": "true", "access_token": self.jeton},
                        files={"source": (image.name, f, "image/png")},
                        timeout=60,
                    )
            except requests.RequestException as e:
                if essai < 2:
                    time.sleep(5)
                    continue
                raise ErreurService(f"Facebook réseau temporairement indisponible : {e}") from e
            data = r.json() if r.content else {}
            if r.status_code == 200 and "id" in data:
                self.nb += 1
                log.info("Publié sur Facebook (%s) : %s", data["id"], texte.splitlines()[0])
                time.sleep(2)
                return data["id"]
            err = (data.get("error") or {}).get("message", r.text[:200])
            if r.status_code >= 500:
                if essai < 2:
                    time.sleep(5)
                    continue
                raise ErreurService(f"Facebook temporairement indisponible (HTTP {r.status_code}) : {err}")
            raise ErreurCritique(f"Facebook a refusé la publication : {err}")
        raise ErreurService("Facebook temporairement indisponible")

    def publier_album(self, images: list[Path], texte: str) -> str:
        """Publie plusieurs images dans un seul post Facebook (ex. 2 terrains tactiques de compos)."""
        valides = [im for im in images if im is not None]
        if not valides:
            raise ErreurService("Aucune image à publier")
        if len(valides) == 1:
            return self.publier(valides[0], texte)
        if self.test:
            self.nb += 1
            (self.sortie / f"{valides[0].stem}.txt").write_text(texte, encoding="utf-8")
            log.info("[TEST, album non publié] %s\n%s", ", ".join(im.name for im in valides), texte)
            return "test-album"

        media_ids: list[str] = []
        for img in valides:
            try:
                with open(img, "rb") as f:
                    r = requests.post(
                        f"https://graph.facebook.com/{self.version}/{self.page_id}/photos",
                        data={"published": "false", "access_token": self.jeton},
                        files={"source": (img.name, f, "image/png")},
                        timeout=60,
                    )
                d = r.json() if r.content else {}
                if r.status_code == 200 and d.get("id"):
                    media_ids.append(str(d["id"]))
            except requests.RequestException as e:
                log.warning("Album upload photo échoué (%s) : %s", img.name, e)

        if len(media_ids) < 2:
            return self.publier(valides[0], texte)

        payload = {"message": texte, "access_token": self.jeton}
        for i, mid in enumerate(media_ids):
            payload[f"attached_media[{i}]"] = json.dumps({"media_fbid": mid})

        try:
            r2 = requests.post(
                f"https://graph.facebook.com/{self.version}/{self.page_id}/feed",
                data=payload,
                timeout=60,
            )
            d2 = r2.json() if r2.content else {}
            if r2.status_code == 200 and d2.get("id"):
                self.nb += 1
                log.info("Album publié sur Facebook (%s, %d images) : %s", d2["id"], len(media_ids), texte.splitlines()[0])
                time.sleep(2)
                return str(d2["id"])
            log.warning("Album refusé (HTTP %s), bascule sur photo simple : %s", r2.status_code, str(d2)[:180])
        except requests.RequestException as e:
            log.warning("Album réseau indisponible, bascule sur photo simple : %s", e)

        return self.publier(valides[0], texte)

    def commenter(self, post_id: str, texte: str) -> None:
        """Publie un premier commentaire en tant que page (relance de débat façon Football Autopsie)."""
        texte = (texte or "").strip()
        if not texte or not post_id:
            return
        if self.test:
            log.info("[TEST, 1er commentaire Auteur] %s", texte)
            return
        try:
            r = requests.post(
                f"https://graph.facebook.com/{self.version}/{post_id}/comments",
                data={"message": texte, "access_token": self.jeton},
                timeout=20,
            )
            if r.status_code == 200:
                log.info("1er commentaire publié sous %s : %s", post_id, texte)
            else:
                log.warning("1er commentaire ignoré (HTTP %s) : %s", r.status_code, r.text[:150])
        except requests.RequestException as e:
            log.warning("1er commentaire réseau ignoré : %s", e)

    def publier_story(self, image: Path) -> str | None:
        """Publie une image 9:16 en Story Facebook de la page (flux officiel en 2 étapes)."""
        if self.test:
            log.info("[TEST, Story non publiée] %s", image.name)
            return "test-story"
        try:
            # Étape 1 : téléversement de la photo en mode non publié (published=false)
            with open(image, "rb") as f:
                r1 = requests.post(
                    f"https://graph.facebook.com/{self.version}/{self.page_id}/photos",
                    data={"published": "false", "access_token": self.jeton},
                    files={"source": (image.name, f, "image/png")},
                    timeout=60,
                )
            d1 = r1.json() if r1.content else {}
            photo_id = d1.get("id")
            if r1.status_code != 200 or not photo_id:
                log.warning("Story étape 1 ignorée (HTTP %s) : %s", r1.status_code, str(d1)[:180])
                return None

            # Étape 2 : publication officielle en Story via /{page_id}/photo_stories
            r2 = requests.post(
                f"https://graph.facebook.com/{self.version}/{self.page_id}/photo_stories",
                data={"photo_id": photo_id, "access_token": self.jeton},
                timeout=30,
            )
            d2 = r2.json() if r2.content else {}
            if r2.status_code == 200 and (d2.get("success") or d2.get("post_id")):
                sid = str(d2.get("post_id") or photo_id)
                log.info("Publié en Story Facebook (%s) : %s", sid, image.name)
                return sid
            log.warning("Story étape 2 ignorée (HTTP %s) : %s", r2.status_code, str(d2)[:180])
            return None
        except Exception as e:  # noqa: BLE001 — ne doit jamais bloquer le robot
            log.warning("Story temporairement impossible : %s", e)
            return None
