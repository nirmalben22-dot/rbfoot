"""Direct des matchs : buts, buts annulés, cartons rouges, scores finaux."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import visuels
from .base import DOSSIER_SORTIE, jour_utc, maintenant
from .services import ApiFootball, ErreurCritique, EspnFootball, Publieur, chercher_photo_match_du_jour, chercher_photo_sujet

log = logging.getLogger("robot")

EN_COURS = {"1H", "HT", "2H", "ET", "BT", "P", "LIVE", "INT", "SUSP"}
TERMINES = {"FT", "AET", "PEN", "AWD", "WO"}
ANNULES = {"PST", "CANC", "ABD"}


def _minute(ev: dict) -> str:
    t = ev.get("time") or {}
    e, x = t.get("elapsed"), t.get("extra")
    if e is None:
        return ""
    return f"{e}+{x}'" if x else f"{e}'"


def _cle(ev: dict) -> str:
    t = ev.get("time") or {}
    return "|".join(
        str(v)
        for v in (
            ev.get("type"),
            ev.get("detail"),
            t.get("elapsed"),
            t.get("extra"),
            (ev.get("player") or {}).get("id") or (ev.get("player") or {}).get("name"),
            (ev.get("team") or {}).get("id"),
        )
    )


def _categorie(ev: dict) -> str | None:
    typ = (ev.get("type") or "").lower()
    det = (ev.get("detail") or "").lower()
    if typ == "goal":
        if "missed" in det:
            return "penalty_rate"
        if "own" in det:
            return "csc"
        if "penalty" in det:
            return "but_penalty"
        return "but"
    if typ == "card" and ("red" in det or "second yellow" in det):
        return "rouge"
    if typ == "var" and "goal" in det and ("cancel" in det or "disallow" in det):
        return "but_annule"
    if typ == "chance":
        return "occasion_manquee"
    return None


def _equipes(m: dict) -> tuple[dict, dict]:
    t = m["teams"]
    return (
        {"nom": t["home"]["name"], "logo": t["home"].get("logo"), "id": t["home"]["id"]},
        {"nom": t["away"]["name"], "logo": t["away"].get("logo"), "id": t["away"]["id"]},
    )


def _score(m: dict) -> str:
    g = m.get("goals") or {}
    return f"{g.get('home') if g.get('home') is not None else 0} - {g.get('away') if g.get('away') is not None else 0}"


class Direct:
    def __init__(self, cfg: dict, etat, api: ApiFootball | EspnFootball, pub: Publieur):
        self.cfg = cfg
        self.c = cfg.get("direct", {})
        self.page = cfg.get("page", {})
        self.etat = etat
        self.api = api
        self.pub = pub
        self.noms = {int(x["id"]): x["nom"] for x in self.c.get("competitions", [])}
        self.filtres_clubs = {
            int(x["id"]): [c.lower() for c in x.get("clubs_uniquement", [])]
            for x in self.c.get("competitions", [])
            if x.get("clubs_uniquement")
        }
        self.clubs_compos = [c.lower() for c in self.c.get("clubs_compos", [])]
        self.sans_quota = isinstance(api, EspnFootball)
        self.pro = str(self.c.get("forfait_api_football", "free")).lower() != "free"
        self.source_nom = "espn" if self.sans_quota else "api_football"

    # ---------------------------------------------------------------------
    def lancer(self) -> None:
        self._programme_du_jour()
        self._publier_programme_matin()
        self._verifier_compos()
        actifs = self._matchs_actifs()
        if not actifs:
            log.info("Direct (%s) : aucun match en cours dans vos compétitions.", self.source_nom)
            return
        d = self.etat.d
        if not self.pro and not self.sans_quota:
            ecart = (maintenant() - d.get("dernier_appel_direct", 0)) / 60
            if ecart < float(self.c.get("intervalle_minutes_gratuit", 10)) - 0.5:
                log.info(
                    "Direct (forfait gratuit) : prochain contrôle dans %.0f min.",
                    float(self.c.get("intervalle_minutes_gratuit", 10)) - ecart,
                )
                return
            if self.etat.compteur("appels_api_football") >= 95:
                log.warning("Direct : quota gratuit du jour presque atteint, pause jusqu'à demain.")
                return

        # Suivi continu (ESPN gratuit ou API-Football Pro) : vérifie toutes les 45 s pendant ~4 min
        duree_min = float(self.c.get("duree_suivi_minutes", 4)) if (self.pro or self.sans_quota) else 0
        pas_sec = max(30, int(self.c.get("intervalle_suivi_secondes", 45)))
        fin = maintenant() + max(0.0, duree_min) * 60
        while True:
            d["dernier_appel_direct"] = maintenant()
            matchs = self.api.matchs_par_ids(actifs, d.get("matchs"))
            for m in matchs:
                self._traiter(m)
            self.etat.sauver()
            actifs = self._matchs_actifs()
            if not actifs or maintenant() + pas_sec > fin:
                break
            time.sleep(pas_sec)

    # ---------------------------------------------------------------------
    def _programme_du_jour(self) -> None:
        d = self.etat.d
        jour = jour_utc()
        if (
            d.get("programme_jour") == jour
            and d.get("programme_source") == self.source_nom
            and maintenant() - d.get("programme_maj", 0) < 6 * 3600
        ):
            return
        matchs = self.api.matchs_du_jour(jour, set(self.noms))
        retenus = 0
        for m in matchs:
            lid = int(m["league"]["id"])
            dom, ext = _equipes(m)
            # Filtre optionnel clubs_uniquement (ex. Al-Nassr / Inter Miami sur Saudi/MLS)
            filtre = self.filtres_clubs.get(lid)
            if filtre:
                affiche_bas = f"{dom['nom']} {ext['nom']}".lower()
                if not any(cl in affiche_bas for cl in filtre):
                    continue
            fid = str(m["fixture"]["id"])
            info = d["matchs"].setdefault(fid, {})
            info.update(
                coup_envoi=m["fixture"]["timestamp"],
                competition=self.noms.get(lid, m["league"]["name"]),
                league_id=lid,
                affiche=f"{dom['nom']} - {ext['nom']}",
            )
            if m.get("espn_slug"):
                info["espn_slug"] = m["espn_slug"]
            if m["fixture"]["status"]["short"] in ANNULES:
                info["fini"] = True
            retenus += 1
        d["programme_jour"] = jour
        d["programme_source"] = self.source_nom
        d["programme_maj"] = maintenant()
        log.info("Programme du jour (%s) : %d match(s) retenus dans vos compétitions.", self.source_nom, retenus)

    # ---------------------------------------------------------------------
    def _publier_programme_matin(self) -> None:
        """Publie 1 fois par jour le programme des affiches du jour (AU PROGRAMME AUJOURD'HUI)."""
        if not self.c.get("publier", {}).get("programme_du_jour", True):
            return
        try:
            tz_paris = ZoneInfo("Europe/Paris")
        except Exception:  # noqa: BLE001
            tz_paris = timezone(timedelta(hours=1))
        now_paris = datetime.now(tz_paris)
        jour_paris = now_paris.strftime("%Y-%m-%d")
        if self.etat.d.get("programme_publie_jour") == jour_paris:
            return
        heure_min = int(self.c.get("heure_programme_paris", 10))
        if now_paris.hour < heure_min:
            return

        now_ts = maintenant()
        candidats = []
        for fid, m in self.etat.d["matchs"].items():
            ts = m.get("coup_envoi", 0)
            if m.get("fini") or ts < now_ts - 600:
                continue
            dt_m = datetime.fromtimestamp(ts, tz=tz_paris)
            if dt_m.strftime("%Y-%m-%d") != jour_paris:
                continue
            lid = int(m.get("league_id") or 0)
            aff_bas = (m.get("affiche") or "").lower()
            priorite = 0
            if lid in (1, 2, 6, 5):  # Mondial, LDC, CAN, Ligue des Nations
                priorite = 3
            elif any(cl in aff_bas for cl in self.clubs_compos):
                priorite = 2
            elif lid in (39, 140, 61, 135, 78, 3):
                priorite = 1
            candidats.append({
                "ts": ts,
                "priorite": priorite,
                "heure": dt_m.strftime("%Hh%M"),
                "competition": m.get("competition", ""),
                "affiche": m.get("affiche", ""),
            })
        if not candidats:
            return

        # Trie par importance puis horaire, puis réordonne chronologiquement les 9 meilleures affiches
        top = sorted(candidats, key=lambda x: (-x["priorite"], x["ts"]))[:9]
        top.sort(key=lambda x: x["ts"])

        mois_fr = [
            "", "janvier", "février", "mars", "avril", "mai", "juin",
            "juillet", "août", "septembre", "octobre", "novembre", "décembre",
        ]
        date_fr = f"{now_paris.day} {mois_fr[now_paris.month]} {now_paris.year}"
        lignes = [f"🗓️ AU PROGRAMME AUJOURD'HUI ({date_fr}) !", ""]
        # Regroupe proprement par compétition dans le texte (en plus de l'image)
        par_comp: dict[str, list[dict]] = {}
        for x in top:
            par_comp.setdefault(x["competition"], []).append(x)
        for comp_nom, liste_m in par_comp.items():
            lignes.append(f"🏆 {comp_nom}")
            for x in liste_m:
                lignes.append(f"  ⏰ {x['heure']} · {x['affiche']}")
            lignes.append("")
        lignes.append("📍 Horaires : heure de Paris (GMT+1)")
        tags = self.page.get("hashtags", "")
        if tags:
            lignes.append(f"\n{tags}")
        texte = "\n".join(lignes)

        try:
            image = visuels.carte_programme(DOSSIER_SORTIE, self.page, date_fr, top)
            self.pub.publier(image, texte)
            self._publier_en_story(image, "AU PROGRAMME", f"Les affiches du {date_fr}")
        except ErreurCritique as e:
            log.error("Programme du jour refusé : %s", e)
            self.pub.erreurs_critiques.append(str(e))
            return
        except Exception as e:  # noqa: BLE001
            log.warning("Programme du jour temporairement impossible : %s", e)
            return

        self.etat.d["programme_publie_jour"] = jour_paris
        self.etat.ajouter_historique("direct", f"Programme du jour ({len(top)} affiches)")
        self.etat.sauver()

    # ---------------------------------------------------------------------
    def _est_affiche_compo(self, m_info: dict) -> bool:
        lid = int(m_info.get("league_id") or 0)
        if lid in (1, 2, 6, 5):  # Mondial, LDC, CAN, Ligue des Nations : toutes les affiches
            return True
        aff_bas = (m_info.get("affiche") or "").lower()
        return any(cl in aff_bas for cl in self.clubs_compos)

    def _verifier_compos(self) -> None:
        """Publie les compos officielles 5 à 55 min avant le coup d'envoi des grandes affiches."""
        if not self.c.get("publier", {}).get("compos_officielles", True):
            return
        max_jour = int(self.c.get("max_compos_par_jour", 6))
        if self.etat.compteur("compos_publiees") >= max_jour:
            return
        now = maintenant()
        a_verifier = []
        for fid, info in self.etat.d["matchs"].items():
            if info.get("fini") or info.get("compo_publiee"):
                continue
            if self.sans_quota and not info.get("espn_slug"):
                continue
            ts = info.get("coup_envoi", 0)
            if ts - 55 * 60 <= now <= ts - 5 * 60 and self._est_affiche_compo(info):
                if str(fid).isdigit():
                    a_verifier.append(int(fid))
        if not a_verifier:
            return

        try:
            matchs = self.api.matchs_par_ids(a_verifier, self.etat.d.get("matchs"))
        except Exception as e:  # noqa: BLE001
            log.warning("Compos officielles temporairement indisponibles : %s", e)
            return

        for m in matchs:
            if self.etat.compteur("compos_publiees") >= max_jour:
                break
            fid = str(m["fixture"]["id"])
            info = self.etat.d["matchs"].setdefault(fid, {})
            if info.get("compo_publiee"):
                continue
            compos = m.get("compos") or {}
            cd, ce = compos.get("home"), compos.get("away")
            if not (cd and ce and len(cd.get("titulaires") or []) >= 11 and len(ce.get("titulaires") or []) >= 11):
                continue
            dom, ext = _equipes(m)
            comp = self.noms.get(int(m["league"]["id"]), m["league"]["name"])
            xi_dom = ", ".join(j["nom"] for j in cd["titulaires"])
            xi_ext = ", ".join(j["nom"] for j in ce["titulaires"])
            f_dom = f" ({cd['formation']})" if cd.get("formation") else ""
            f_ext = f" ({ce['formation']})" if ce.get("formation") else ""
            tags = self.page.get("hashtags", "")
            texte = (
                f"📋 COMPOSITIONS OFFICIELLES !\n\n"
                f"🔹 {dom['nom']}{f_dom} : {xi_dom}\n\n"
                f"🔸 {ext['nom']}{f_ext} : {xi_ext}\n\n"
                f"🏆 {comp}\n\n{tags}"
            ).strip()
            try:
                image = visuels.carte_compo(
                    DOSSIER_SORTIE, self.page, comp, dom, ext, cd, ce,
                    logos=self.c.get("logos_des_clubs", True),
                )
                self.pub.publier(image, texte)
                self._publier_en_story(image, "COMPO", f"{dom['nom']} - {ext['nom']}")
            except ErreurCritique as e:
                log.error("Compo officielle refusée : %s", e)
                self.pub.erreurs_critiques.append(str(e))
                return
            except Exception as e:  # noqa: BLE001
                log.warning("Compo officielle temporairement impossible : %s", e)
                continue
            info["compo_publiee"] = True
            self.etat.incrementer("compos_publiees")
            self.etat.ajouter_historique("direct", f"Compo officielle {dom['nom']}-{ext['nom']}")
            self.etat.sauver()

    def _matchs_actifs(self) -> list[int]:
        now = maintenant()
        actifs = []
        for fid, m in self.etat.d["matchs"].items():
            if m.get("fini"):
                continue
            if self.sans_quota and not m.get("espn_slug"):
                continue
            if m.get("coup_envoi", 0) - 180 <= now <= m.get("coup_envoi", 0) + 190 * 60:
                if str(fid).isdigit():
                    actifs.append(int(fid))
        return actifs

    # ---------------------------------------------------------------------
    def _traiter(self, m: dict) -> None:
        fid = str(m["fixture"]["id"])
        info = self.etat.d["matchs"].setdefault(fid, {"coup_envoi": m["fixture"]["timestamp"]})
        vus = self.etat.d["evenements_vus"].setdefault(fid, [])
        statut = m["fixture"]["status"]["short"]
        ecoule = m["fixture"]["status"].get("elapsed") or 0
        comp = self.noms.get(m["league"]["id"], m["league"]["name"])
        dom, ext = _equipes(m)
        publier = self.c.get("publier", {})
        delai = int(self.c.get("delai_max_minutes", 20))
        photos_match = (m.get("photos_match") or []) if self.c.get("photos_direct", True) else []
        photo_match = photos_match[0] if photos_match else (m.get("photo_match") if self.c.get("photos_direct", True) else None)

        if statut in ANNULES:
            info["fini"] = True
            return

        if statut in EN_COURS:
            info["suivi"] = True
        if statut in EN_COURS and not info.get("envoi_publie"):
            info["envoi_publie"] = True
            if publier.get("coups_envoi") and ecoule <= 5:
                self._poster(
                    "COUP D'ENVOI", comp, dom, ext, m,
                    f"🟢 C'est parti ! {dom['nom']} - {ext['nom']}\n🏆 {comp}", "",
                    photo_fond=photo_match,
                )

        for ev in m.get("events") or []:
            cle = _cle(ev)
            if cle in vus:
                continue
            vus.append(cle)
            cat = _categorie(ev)
            if not cat:
                continue
            ev_min = (ev.get("time") or {}).get("elapsed") or 0
            if statut not in EN_COURS:
                continue  # match terminé : les buteurs figurent dans le score final
            if ecoule > 0 and ecoule - ev_min > delai:
                continue  # trop ancien : on ne publie pas en retard
            self._evenement(cat, ev, m, comp, dom, ext, publier, info, photo_match)

        if statut in TERMINES and not info.get("fini"):
            info["fini"] = True
            recent = maintenant() - info.get("coup_envoi", 0) < 150 * 60
            if publier.get("scores_finaux", True) and (info.get("suivi") or recent):
                self._score_final(m, comp, dom, ext, photo_match)

    def _choisir_photo_action(self, m: dict, dom: dict, ext: dict, joueur: str = "", info: dict | None = None) -> str | None:
        """Priorise une vraie photo prise pendant CE match du jour :
        1) Photo presse des dernières heures (Bing News < 4h sur ce match + joueur),
        2) Photos ESPN du match (en alternant s'il y en a plusieurs pour éviter de répéter la même),
        3) Retourne None (le poste basculera sur la photo récente du joueur dans son club actuel)."""
        if not self.c.get("photos_direct", True):
            return None
        photo_presse = chercher_photo_match_du_jour(dom["nom"], ext["nom"], joueur=joueur)
        if photo_presse:
            return photo_presse
        photos = m.get("photos_match") or ([m["photo_match"]] if m.get("photo_match") else [])
        if not photos:
            return None
        if info is not None and len(photos) > 1:
            idx = int(info.get("idx_photo_match", 0)) % len(photos)
            info["idx_photo_match"] = idx + 1
            return photos[idx]
        return photos[0]

    # ---------------------------------------------------------------------
    def _evenement(self, cat, ev, m, comp, dom, ext, publier, info, photo_match=None) -> None:
        joueur = (ev.get("player") or {}).get("name") or "?"
        equipe = (ev.get("team") or {}).get("name") or ""
        photos_actives = self.c.get("photos_direct", True)
        photo_joueur = (ev.get("player") or {}).get("photo") if photos_actives else None
        photo_joueur_secours = chercher_photo_sujet(joueur, club=equipe) if (photos_actives and joueur != "?") else None
        # Cherche d'abord une vraie photo du match du jour (presse temps réel ou photos ESPN)
        photo_action = self._choisir_photo_action(m, dom, ext, joueur="" if joueur == "?" else joueur, info=info) or photo_match
        fond_utilise = photo_action or photo_joueur_secours
        passeur = (ev.get("assist") or {}).get("name")
        mn = _minute(ev)
        sc = _score(m).replace(" ", "")
        ligne_score = f"{dom['nom']} {sc} {ext['nom']}"
        tags = self.page.get("hashtags", "")

        if cat in ("but", "but_penalty", "csc") and publier.get("buts", True):
            if cat == "csc":
                titre, txt = "CSC !", f"😱 BUT CONTRE SON CAMP de {joueur} ({mn}) !"
            elif cat == "but_penalty":
                titre, txt = "BUUUT !", f"🚨⚽ BUUUT SUR PENALTY ! {joueur} transforme à la {mn} !"
            else:
                titre, txt = "BUUUT !", f"🚨⚽ BUUUT ! {joueur} fait trembler les filets ({mn}) !"
            l2 = f"Passe décisive : {passeur}" if passeur and cat == "but" else equipe
            texte = f"{txt}\n\n{ligne_score}\n🏆 {comp}"
            if passeur and cat == "but":
                texte += f"\n🎯 Passe décisive : {passeur}"
            self._poster(
                titre, comp, dom, ext, m, f"{texte}\n\n{tags}".strip(), f"{joueur} {mn}", l2,
                photo_fond=fond_utilise, photo_joueur=photo_joueur, photo_joueur_secours=photo_joueur_secours,
            )

        elif cat == "penalty_rate" and publier.get("penaltys_rates", True):
            self._poster(
                "PENALTY RATÉ", comp, dom, ext, m,
                f"🚨❌ PENALTY RATÉ ! {joueur} ({equipe}) manque sa tentative ({mn}) !\n\n{ligne_score}\n🏆 {comp}\n\n{tags}".strip(),
                f"{joueur} {mn}", equipe, couleur=(255, 171, 0),
                photo_fond=fond_utilise, photo_joueur=photo_joueur, photo_joueur_secours=photo_joueur_secours,
            )

        elif cat == "but_annule" and publier.get("buts_annules_var", True):
            self._poster(
                "BUT ANNULÉ", comp, dom, ext, m,
                f"🚨🚫 BUT ANNULÉ PAR LA VAR ! ({mn})\n{equipe}\n\n{ligne_score}\n🏆 {comp}\n\n{tags}".strip(),
                f"VAR · {mn}", equipe, couleur=(255, 82, 82),
                photo_fond=photo_match, commentaire="Bonne décision de la VAR selon vous ? 👇",
            )

        elif cat == "rouge" and publier.get("cartons_rouges", True):
            self._poster(
                "CARTON ROUGE", comp, dom, ext, m,
                f"🚨🟥 CARTON ROUGE ! {joueur} ({equipe}) est EXPULSÉ ({mn}) !\n\n{ligne_score}\n🏆 {comp}\n\n{tags}".strip(),
                f"{joueur} {mn}", equipe, couleur=(255, 23, 68),
                photo_fond=fond_utilise, photo_joueur=photo_joueur, photo_joueur_secours=photo_joueur_secours,
                commentaire="Mérité ou sévère selon vous ? 👇",
            )

        elif cat == "occasion_manquee" and publier.get("occasions_manquees", True):
            max_occ = int(self.c.get("max_occasions_par_match", 3))
            if info.get("occasions_publiees", 0) >= max_occ:
                return
            det = (ev.get("detail") or "").lower()
            if "crossbar" in det:
                titre = "LA BARRE !"
                accroche = f"😱🔥 LA BARRE TRANSVERSALE ! {joueur} ({equipe}) était tout proche du but ({mn}) !"
                l2 = f"Barre transversale · {equipe}" if equipe else "Barre transversale"
            elif "post" in det:
                titre = "LE POTEAU !"
                accroche = f"😱🔥 LE POTEAU ! {joueur} ({equipe}) trouve le montant ({mn}) !"
                l2 = f"Poteau · {equipe}" if equipe else "Poteau"
            else:
                titre = "OCCASION MANQUÉE"
                accroche = f"😱🔥 QUEL RATÉ ! {joueur} ({equipe}) manque une ÉNORME occasion à bout portant ({mn}) !"
                l2 = f"À bout portant · {equipe}" if equipe else "Grosse occasion manquée"
            info["occasions_publiees"] = info.get("occasions_publiees", 0) + 1
            self._poster(
                titre, comp, dom, ext, m,
                f"{accroche}\n\n{ligne_score}\n🏆 {comp}\n\n{tags}".strip(),
                f"{joueur} {mn}", l2, couleur=(255, 171, 0),
                photo_fond=fond_utilise, photo_joueur=photo_joueur, photo_joueur_secours=photo_joueur_secours,
            )

    def _score_final(self, m, comp, dom, ext, photo_match=None) -> None:
        sc = _score(m)
        buteurs = []
        premier_buteur = ""
        equipe_premier_buteur = ""
        for ev in m.get("events") or []:
            cat = _categorie(ev)
            if cat in ("but", "but_penalty", "csc"):
                nom = (ev.get("player") or {}).get("name") or "?"
                if not premier_buteur and nom != "?":
                    premier_buteur = nom
                    equipe_premier_buteur = (ev.get("team") or {}).get("name") or ""
                suffixe = " (CSC)" if cat == "csc" else " (P)" if cat == "but_penalty" else ""
                buteurs.append(f"{nom} {_minute(ev)}{suffixe}")
        pen = (m.get("score") or {}).get("penalty") or {}
        ligne_tab = ""
        if pen.get("home") is not None:
            ligne_tab = f"Tirs au but : {pen['home']} - {pen['away']}"
        texte = f"TERMINÉ ⏱️\n\n{dom['nom']}  {sc}  {ext['nom']}"
        if ligne_tab:
            texte += f"\n🎯 {ligne_tab}"
        if buteurs:
            texte += "\n\n  ⚽️ " + "\n  ⚽️ ".join(buteurs)
        texte += f"\n\n🏆 {comp}\n\n{self.page.get('hashtags', '')}"
        fond = self._choisir_photo_action(m, dom, ext, joueur=premier_buteur) or photo_match
        if not fond and self.c.get("photos_direct", True) and premier_buteur:
            fond = chercher_photo_sujet(premier_buteur, club=equipe_premier_buteur or dom["nom"])
        self._poster(
            "SCORE FINAL", comp, dom, ext, m, texte.strip(), ligne_tab, ", ".join(buteurs[:4]),
            couleur=(255, 255, 255), photo_fond=fond, commentaire="Votre homme du match ? 👇",
        )

    def _poster(
        self, titre, comp, dom, ext, m, texte, ligne1, ligne2="",
        couleur=None, photo_fond=None, photo_joueur=None, photo_joueur_secours=None,
        commentaire: str = "",
    ) -> None:
        try:
            style = str(self.c.get("style_visuel", "carte")).lower()
            image = None
            if style == "autopsie":
                image = visuels.photo_autopsie(DOSSIER_SORTIE, photo_url=photo_fond, photo_secours=photo_joueur_secours)
            if image is None:
                image = visuels.carte_match(
                    DOSSIER_SORTIE, self.page, titre, comp, dom, ext, _score(m), ligne1, ligne2,
                    logos=self.c.get("logos_des_clubs", True), couleur_titre=couleur,
                    photo_fond=photo_fond, photo_joueur=photo_joueur, photo_joueur_secours=photo_joueur_secours,
                )
            post_id = self.pub.publier(image, texte)
            if commentaire and self.cfg.get("actualites", {}).get("premier_commentaire_debat", True):
                self.pub.commenter(post_id, commentaire)
            self._publier_en_story(image, "DIRECT", f"{titre} · {dom['nom']} {_score(m)} {ext['nom']}")
        except ErreurCritique as e:
            log.error("Publication refusée (%s) : %s", titre, e)
            self.pub.erreurs_critiques.append(str(e))
            return
        except Exception as e:  # noqa: BLE001 — panne passagère : avertissement uniquement
            log.warning("Publication temporairement impossible (%s) : %s", titre, e)
            return
        self.etat.ajouter_historique("direct", texte.splitlines()[0] + " " + f"{dom['nom']}-{ext['nom']}")
        self.etat.sauver()

    def _publier_en_story(self, image, etiquette: str, titre: str) -> None:
        cfg_st = self.cfg.get("stories") or {}
        if not (cfg_st.get("actif", True) and cfg_st.get("inclure_direct", True)):
            return
        if self.etat.compteur("stories_publiees") >= int(cfg_st.get("max_par_jour", 15)):
            return
        try:
            img_st = visuels.carte_story(DOSSIER_SORTIE, self.page, image, etiquette, titre)
            if self.pub.publier_story(img_st):
                self.etat.incrementer("stories_publiees")
        except Exception as e:  # noqa: BLE001
            log.warning("Story direct ignorée : %s", e)
