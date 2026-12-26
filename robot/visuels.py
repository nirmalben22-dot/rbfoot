"""Création des visuels (images 1080 x 1350) avec Pillow et photos du direct / d'actualités."""
from __future__ import annotations

import hashlib
import io
import logging
import re
import textwrap
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .base import DOSSIER_POLICES
from .services import UA, UA_WIKI

log = logging.getLogger("robot")
L, H = 1080, 1350
_CACHE_LOGOS: dict[str, Image.Image | None] = {}
_CACHE_PHOTOS: dict[str, Image.Image | None] = {}


def _hex(c: str, defaut=(11, 18, 32)) -> tuple:
    c = (c or "").lstrip("#")
    try:
        return tuple(int(c[i : i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return defaut


def _titre(taille: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(DOSSIER_POLICES / "Anton-Regular.ttf"), taille)


def _texte(taille: int, graisse: int = 700) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(str(DOSSIER_POLICES / "Montserrat-Variable.ttf"), taille)
    try:
        f.set_variation_by_axes([graisse])
    except Exception:  # noqa: BLE001
        pass
    return f


def _sans_emoji(s: str) -> str:
    # Les polices ne contiennent pas les émojis : on les retire des images.
    return re.sub(r"[\U0001F000-\U0001FFFF☀-➿️]", "", s or "").strip()


_UA_IMAGE = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
}


def _charger_photo(url: str | None) -> Image.Image | None:
    if not url or not str(url).startswith("http"):
        return None
    if url not in _CACHE_PHOTOS:
        try:
            entetes = UA_WIKI if ("wikimedia.org" in url or "wikipedia.org" in url) else _UA_IMAGE
            r = requests.get(url, headers=entetes, timeout=12)
            r.raise_for_status()
            im = Image.open(io.BytesIO(r.content)).convert("RGBA")
            if im.width < 80 or im.height < 80:
                _CACHE_PHOTOS[url] = None
            else:
                _CACHE_PHOTOS[url] = im
        except Exception as e:  # noqa: BLE001
            log.info("Photo indisponible (%s)", e)
            _CACHE_PHOTOS[url] = None
    return _CACHE_PHOTOS[url]


def _fond(couleur_fond, accent) -> Image.Image:
    img = Image.new("RGB", (L, H), couleur_fond)
    d = ImageDraw.Draw(img)
    # léger dégradé vertical
    for y in range(H):
        k = y / H
        c = tuple(int(couleur_fond[i] * (1 - 0.35 * k)) for i in range(3))
        d.line([(0, y), (L, y)], fill=c)
    # bandes diagonales discrètes
    calque = Image.new("RGBA", (L, H), (0, 0, 0, 0))
    dc = ImageDraw.Draw(calque)
    for x in range(-H, L, 90):
        dc.line([(x, H), (x + H, 0)], fill=(255, 255, 255, 9), width=26)
    img.paste(calque, (0, 0), calque)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, L, 14], fill=accent)
    return img


def _fond_photo_match(couleur_fond, accent, photo: Image.Image) -> Image.Image:
    """Fond illustré par la photo du match en direct avec voile sombre dégradé lisible."""
    base = ImageOps.fit(photo.convert("RGB"), (L, H), centering=(0.5, 0.35)).convert("RGBA")
    voile = Image.new("RGBA", (L, H), (0, 0, 0, 0))
    dv = ImageDraw.Draw(voile)
    for y in range(H):
        k = y / H
        # Sombre en haut (titre), un peu plus transparent au milieu (photo visible), très sombre en bas (infos)
        if k < 0.28:
            alpha = int(195 - 50 * (k / 0.28))
        elif k < 0.58:
            alpha = int(145 + 35 * ((k - 0.28) / 0.30))
        else:
            alpha = int(180 + 62 * ((k - 0.58) / 0.42))
        dv.line([(0, y), (L, y)], fill=(couleur_fond[0], couleur_fond[1], couleur_fond[2], min(245, alpha)))
    img = Image.alpha_composite(base, voile).convert("RGB")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, L, 14], fill=accent)
    return img


def _medaillon_joueur(photo: Image.Image, taille: int, bordure: tuple) -> Image.Image:
    """Portrait circulaire du joueur (buteur / carton rouge) encadré."""
    cercle = Image.new("RGBA", (taille, taille), (0, 0, 0, 0))
    dc = ImageDraw.Draw(cercle)
    dc.ellipse([4, 4, taille - 5, taille - 5], fill=(18, 28, 48, 235))

    interieur = taille - 16
    portrait = ImageOps.fit(photo.convert("RGBA"), (interieur, interieur), centering=(0.5, 0.2))
    masque = Image.new("L", (interieur, interieur), 0)
    ImageDraw.Draw(masque).ellipse([0, 0, interieur - 1, interieur - 1], fill=255)
    cercle.paste(portrait, (8, 8), masque)
    dc.ellipse([3, 3, taille - 4, taille - 4], outline=bordure, width=6)
    return cercle


def _redimensionner(police: ImageFont.FreeTypeFont, taille: int) -> ImageFont.FreeTypeFont:
    axes = None
    try:
        axes = police.get_variation_axes()
        valeurs = police.get_variation_coords()
    except Exception:  # noqa: BLE001
        valeurs = None
    nouvelle = police.font_variant(size=taille)
    if axes and valeurs:
        try:
            nouvelle.set_variation_by_axes(valeurs)
        except Exception:  # noqa: BLE001
            pass
    return nouvelle


def _centrer(d: ImageDraw.ImageDraw, y: int, texte: str, police, couleur, largeur_max=L - 120) -> int:
    texte = _sans_emoji(texte)
    while police.size > 20 and d.textlength(texte, font=police) > largeur_max:
        police = _redimensionner(police, police.size - 4)
    w = d.textlength(texte, font=police)
    d.text(((L - w) / 2, y), texte, font=police, fill=couleur)
    bbox = d.textbbox((0, 0), texte, font=police)
    return y + (bbox[3] - bbox[1])


def _logo(url: str | None, nom: str, taille: int, accent) -> Image.Image:
    img = None
    if url:
        if url not in _CACHE_LOGOS:
            try:
                r = requests.get(url, headers=UA, timeout=10)
                r.raise_for_status()
                _CACHE_LOGOS[url] = Image.open(io.BytesIO(r.content)).convert("RGBA")
            except Exception as e:  # noqa: BLE001
                log.info("Logo indisponible (%s)", e)
                _CACHE_LOGOS[url] = None
        img = _CACHE_LOGOS[url]
    if img is not None:
        return ImageOps.contain(img, (taille, taille))
    # Pas de logo : pastille contrastée avec les initiales
    p = Image.new("RGBA", (taille, taille), (0, 0, 0, 0))
    d = ImageDraw.Draw(p)
    c_bord = accent if isinstance(accent, tuple) and len(accent) >= 3 else (255, 255, 255)
    c_fond = c_bord[:3] + (230,)
    c_txt = (16, 22, 34) if (0.299 * c_bord[0] + 0.587 * c_bord[1] + 0.114 * c_bord[2]) > 158 else (255, 255, 255)
    d.ellipse([0, 0, taille - 1, taille - 1], fill=c_fond, outline=(255, 255, 255, 220), width=5)
    initiales = "".join(m[0] for m in re.findall(r"[A-Za-zÀ-ÿ]+", nom)[:3]).upper() or "?"
    f = _titre(int(taille * 0.38))
    w = d.textlength(initiales, font=f)
    bb = d.textbbox((0, 0), initiales, font=f)
    d.text(((taille - w) / 2, (taille - (bb[3] - bb[1])) / 2 - bb[1]), initiales, font=f, fill=c_txt)
    return p


def _pied(d, nom_page, accent):
    d.rectangle([0, H - 96, L, H], fill=(0, 0, 0))
    _centrer(d, H - 76, nom_page.upper(), _texte(38, 800), accent)


def _nom_fichier(dossier: Path, prefixe: str, *cles) -> Path:
    h = hashlib.sha1("|".join(map(str, cles)).encode()).hexdigest()[:10]
    return dossier / f"{prefixe}-{h}.png"


def carte_match(
    dossier: Path,
    page: dict,
    titre: str,
    competition: str,
    dom: dict,
    ext: dict,
    score: str,
    ligne1: str = "",
    ligne2: str = "",
    logos: bool = True,
    couleur_titre=None,
    photo_fond: str | None = None,
    photo_joueur: str | None = None,
    photo_joueur_secours: str | None = None,
) -> Path:
    """dom/ext = {"nom": ..., "logo": url}"""
    fond = _hex(page.get("couleur_fond"))
    accent = _hex(page.get("couleur_accent"), (0, 230, 118))
    coul_principale = couleur_titre or accent

    im_fond = _charger_photo(photo_fond)
    img = _fond_photo_match(fond, accent, im_fond) if im_fond is not None else _fond(fond, accent)
    d = ImageDraw.Draw(img)

    _centrer(d, 70, competition.upper(), _texte(36, 600), (210, 220, 235))
    _centrer(d, 130, titre, _titre(165), coul_principale)

    im_joueur = _charger_photo(photo_joueur)
    if im_joueur is None and photo_joueur_secours and photo_joueur_secours != photo_fond:
        im_joueur = _charger_photo(photo_joueur_secours)

    # Logos + score (légèrement remontés si un portrait de joueur est affiché dessous)
    t = 225 if im_joueur is not None else 250
    y_logos = 390 if im_joueur is not None else 455
    for equipe, cx in ((dom, L * 0.2), (ext, L * 0.8)):
        lg = _logo(equipe.get("logo") if logos else None, equipe.get("nom", ""), t, accent)
        img.paste(lg, (int(cx - lg.width / 2), int(y_logos + (t - lg.height) / 2)), lg)
        nom = _sans_emoji(equipe.get("nom", ""))
        f = _texte(36, 700)
        while d.textlength(nom, font=f) > 330 and f.size > 22:
            f = _texte(f.size - 2, 700)
        w = d.textlength(nom, font=f)
        d.text((cx - w / 2, y_logos + t + 24), nom, font=f, fill=(255, 255, 255))

    fs = _titre(148)
    w = d.textlength(score, font=fs)
    bb = d.textbbox((0, 0), score, font=fs)
    d.text(((L - w) / 2, y_logos + (t - (bb[3] - bb[1])) / 2 - bb[1]), score, font=fs, fill=(255, 255, 255))

    y = 895
    if im_joueur is not None:
        med = _medaillon_joueur(im_joueur, 190, coul_principale)
        img.paste(med, (int((L - med.width) / 2), 710), med)
        y = 935

    if ligne1:
        d.rounded_rectangle([60, y - 16, L - 60, y + 104], radius=24, fill=(255, 255, 255))
        _centrer(d, y + 10, ligne1, _texte(54, 800), fond, largeur_max=L - 180)
        y += 140
    if ligne2:
        for morceau in textwrap.wrap(_sans_emoji(ligne2), 42)[:2]:
            y = _centrer(d, y, morceau, _texte(36, 600), (225, 232, 242)) + 14
    _pied(d, page.get("nom", ""), accent)

    chemin = _nom_fichier(
        dossier, "direct", titre, competition, dom.get("nom"), ext.get("nom"),
        score, ligne1, ligne2, photo_fond or "", photo_joueur or "",
    )
    img.save(chemin, "PNG", optimize=True)
    return chemin



ETIQUETTES = {
    "OFFICIEL": (0, 200, 83),
    "TRANSFERT": (41, 121, 255),
    "RUMEUR": (255, 171, 0),
    "DECLARATION": (255, 196, 0),
    "BLESSURE": (255, 87, 34),
    "SCANDALE": (213, 0, 0),
    "STAT": (0, 188, 212),
    "INFO": (124, 77, 255),
}

LIBELLES_ETIQUETTES = {
    "DECLARATION": "DÉCLARATION",
}


def _normaliser_mot(s: str) -> str:
    return re.sub(r"[^a-z0-9à-ÿ€£$]", "", (s or "").lower())


def _construire_tokens_colores(lignes: list[str], mots_cles: list[str] | None) -> list[list[tuple[str, bool]]]:
    """Repère dans chaque ligne les mots à mettre en couleur accent (style Football Autopsie)."""
    phrases = [
        [_normaliser_mot(w) for w in str(mc).split() if _normaliser_mot(w)]
        for mc in (mots_cles or [])
    ]
    phrases = [p for p in phrases if p]

    mots_plats: list[tuple[int, int, str, str]] = []
    for li_idx, li in enumerate(lignes):
        for w_idx, mot in enumerate(li.split()):
            mots_plats.append((li_idx, w_idx, mot, _normaliser_mot(mot)))

    surlignes: set[tuple[int, int]] = set()
    n = len(mots_plats)
    for ph in phrases:
        k = len(ph)
        for i in range(n - k + 1):
            if all(mots_plats[i + j][3] == ph[j] for j in range(k)):
                for j in range(k):
                    surlignes.add((mots_plats[i + j][0], mots_plats[i + j][1]))

    resultat: list[list[tuple[str, bool]]] = []
    for li_idx, li in enumerate(lignes):
        resultat.append([(mot, (li_idx, w_idx) in surlignes) for w_idx, mot in enumerate(li.split())])
    return resultat


def _dessiner_lignes_surlignees(
    d: ImageDraw.ImageDraw,
    x: int,
    y: int,
    tokens_lignes: list[list[tuple[str, bool]]],
    police: ImageFont.FreeTypeFont,
    interligne: int,
    coul_surlignage: tuple,
    centrer: bool = False,
) -> int:
    espace = d.textlength(" ", font=police)
    for ligne_tokens in tokens_lignes:
        if not ligne_tokens:
            y += interligne
            continue
        largeur_tot = sum(d.textlength(m, font=police) for m, _ in ligne_tokens) + espace * max(0, len(ligne_tokens) - 1)
        cx = (L - largeur_tot) / 2 if centrer else x
        for mot, est_cle in ligne_tokens:
            coul = coul_surlignage if est_cle else (255, 255, 255)
            # Légère ombre portée pour lisibilité parfaite sur photo
            d.text((cx + 3, y + 3), mot, font=police, fill=(0, 0, 0))
            d.text((cx, y), mot, font=police, fill=coul)
            cx += d.textlength(mot, font=police) + espace
        y += interligne
    return y


def carte_actu(
    dossier: Path,
    page: dict,
    etiquette: str,
    titre: str,
    source: str,
    photo_url: str | None = None,
    photo_secours: str | None = None,
    mots_cles: list[str] | None = None,
    auteur_citation: str = "",
) -> Path:
    fond = _hex(page.get("couleur_fond"))
    accent = _hex(page.get("couleur_accent"), (0, 230, 118))
    etiquette = (etiquette or "INFO").upper()
    coul = ETIQUETTES.get(etiquette, ETIQUETTES["INFO"])
    libelle = LIBELLES_ETIQUETTES.get(etiquette, etiquette)
    est_citation = etiquette == "DECLARATION"
    coul_surlignage = (255, 214, 0) if etiquette in ("DECLARATION", "RUMEUR") else accent
    titre = _sans_emoji(titre).upper()
    auteur_citation = _sans_emoji(auteur_citation).upper()

    im_photo = _charger_photo(photo_url) or _charger_photo(photo_secours)
    if im_photo is not None:
        # Style Football Autopsie : photo HD plein cadre + dégradé sombre cinématique en bas
        img = ImageOps.fit(im_photo.convert("RGB"), (L, H - 96), centering=(0.5, 0.22))
        toile = Image.new("RGB", (L, H), fond)
        toile.paste(img, (0, 0))

        calque = Image.new("RGBA", (L, H), (0, 0, 0, 0))
        dc = ImageDraw.Draw(calque)
        # Léger assombrissement en haut pour le badge
        for y in range(0, 190):
            alpha = int(155 * (1 - y / 190))
            dc.line([(0, y), (L, y)], fill=(0, 0, 0, alpha))
        # Fondu progressif puissant sur la moitié basse pour le texte
        debut_fondu = 430
        for y in range(debut_fondu, H - 96):
            k = (y - debut_fondu) / max(1, (H - 96 - debut_fondu))
            alpha = int(248 * (k ** 1.35))
            dc.line([(0, y), (L, y)], fill=(fond[0], fond[1], fond[2], min(252, alpha)))
        img = Image.alpha_composite(toile.convert("RGBA"), calque).convert("RGB")
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, L, 12], fill=coul_surlignage)

        # Étiquette en haut à gauche
        fe = _texte(38, 800)
        w = d.textlength(libelle, font=fe)
        d.rounded_rectangle([54, 46, 54 + w + 54, 118], radius=36, fill=coul)
        d.text((81, 58), libelle, font=fe, fill=(10, 14, 24) if etiquette in ("DECLARATION", "RUMEUR") else (255, 255, 255))

        # Filigrane discret du nom de page en haut à droite
        nom_page = _sans_emoji(page.get("nom", "")).upper()
        if nom_page:
            fp = _texte(26, 800)
            wp = d.textlength(nom_page, font=fp)
            d.text((L - wp - 54 + 2, 66 + 2), nom_page, font=fp, fill=(0, 0, 0))
            d.text((L - wp - 54, 66), nom_page, font=fp, fill=(255, 255, 255))

        # Zone texte en bas (entre y=675 et y=1140)
        y_zone_debut = 690 if est_citation else 665
        hauteur_dispo = 395 if (est_citation and auteur_citation) else 455
        lignes, f, taille = [titre], _titre(62), 62
        for taille in (104, 92, 82, 74, 66, 58, 52):
            f = _titre(taille)
            largeur_car = d.textlength("M", font=f) * 0.62
            lignes = textwrap.wrap(titre, max(10, int((L - 120) / largeur_car)))
            hauteur = len(lignes) * taille * 1.12
            if hauteur <= hauteur_dispo and all(d.textlength(li, font=f) <= L - 120 for li in lignes):
                break

        lignes = lignes[:5]
        hauteur_bloc = int(len(lignes) * taille * 1.12)
        y_texte = y_zone_debut + max(0, int((hauteur_dispo - hauteur_bloc) / 2))

        if est_citation:
            fq = _titre(130)
            d.text((54, y_texte - 96), "“", font=fq, fill=coul_surlignage)

        tokens = _construire_tokens_colores(lignes, mots_cles)
        y_apres = _dessiner_lignes_surlignees(d, 58, y_texte, tokens, f, int(taille * 1.12), coul_surlignage)

        if est_citation and auteur_citation:
            d.text((58, min(y_apres + 10, H - 245)), f"— {auteur_citation}", font=_texte(34, 800), fill=coul_surlignage)

        d.rectangle([58, H - 188, 178, H - 180], fill=coul_surlignage)
        d.text((58, H - 166), f"({_sans_emoji(source)})", font=_texte(32, 600), fill=(210, 218, 232))
        _pied(d, page.get("nom", ""), accent)
    else:
        img = _fond(fond, accent)
        d = ImageDraw.Draw(img)

        fe = _texte(42, 800)
        w = d.textlength(libelle, font=fe)
        d.rounded_rectangle([70, 100, 70 + w + 58, 178], radius=39, fill=coul)
        d.text((99, 112), libelle, font=fe, fill=(10, 14, 24) if etiquette in ("DECLARATION", "RUMEUR") else (255, 255, 255))

        lignes, f, taille = [titre], _titre(70), 70
        for taille in (142, 126, 112, 98, 86, 76, 66):
            f = _titre(taille)
            largeur_car = d.textlength("M", font=f) * 0.62
            lignes = textwrap.wrap(titre, max(8, int((L - 140) / largeur_car)))
            hauteur = len(lignes) * taille * 1.12
            if hauteur <= 780 and all(d.textlength(li, font=f) <= L - 140 for li in lignes):
                break
        y = 260
        if est_citation:
            d.text((66, 185), "“", font=_titre(150), fill=coul_surlignage)
            y = 300
        tokens = _construire_tokens_colores(lignes, mots_cles)
        y_apres = _dessiner_lignes_surlignees(d, 70, y, tokens, f, int(taille * 1.12), coul_surlignage)

        if est_citation and auteur_citation:
            d.text((70, min(y_apres + 24, H - 275)), f"— {auteur_citation}", font=_texte(40, 800), fill=coul_surlignage)

        d.rectangle([70, H - 215, 190, H - 207], fill=coul_surlignage)
        d.text((70, H - 190), f"({_sans_emoji(source)})", font=_texte(34, 600), fill=(205, 214, 228))
        _pied(d, page.get("nom", ""), accent)

    chemin = _nom_fichier(dossier, "actu", etiquette, titre, source, photo_url or "", ",".join(mots_cles or []))
    img.save(chemin, "PNG", optimize=True)
    return chemin



def _ajuster_photo_propre(photo: Image.Image) -> Image.Image:
    """Envoie la photo propre bord à bord (ZÉRO bande noire sur les côtés, ZÉRO rognage sur les paysages).
    - Ratio >= 0.78 (4:5, 1:1, 4:3, 3:2, 16:9) : 100 % de l'image conservée intacte, bord à bord en HD.
    - Photo extrêmement haute (ratio < 0.78) : léger cadrage plein cadre 4:5 centré sur le visage (zéro bande noire).
    """
    rgb = photo.convert("RGB")
    w, h = rgb.width, max(1, rgb.height)
    ratio = w / h

    if ratio < 0.78:
        # Plein cadre 4:5 centré sur le haut (visage préservé, aucune bande noire sur les côtés)
        return ImageOps.fit(rgb, (1080, 1350), centering=(0.5, 0.18))

    # AUCUN recadrage et AUCUNE bande : 100 % de l'image d'origine intacte bord à bord
    cible_largeur = 1080 if ratio <= 1.2 else 1200
    if w > cible_largeur or w < 900:
        nouv_h = max(1, int(round(h * (cible_largeur / w))))
        return rgb.resize((cible_largeur, nouv_h), Image.Resampling.LANCZOS)
    return rgb


def photo_autopsie(
    dossier: Path,
    photo_url: str | None,
    photo_url_2: str | None = None,
    photo_secours: str | None = None,
    photo_secours_2: str | None = None,
) -> Path | None:
    """Visuel propre sans texte ni filigrane, sans couper les côtés (ou split-screen 50/50)."""
    im1 = _charger_photo(photo_url) or _charger_photo(photo_secours)
    if im1 is None:
        return None
    im2 = _charger_photo(photo_url_2) or _charger_photo(photo_secours_2)

    if im2 is not None and (photo_url_2 or photo_secours_2) != (photo_url or photo_secours):
        # Split-screen 50/50 format 4:3 (1200x900) : plus large par joueur pour ne pas couper les épaules
        tw, th = 1200, 900
        demi = (tw - 6) // 2
        gauche = ImageOps.fit(im1.convert("RGB"), (demi, th), centering=(0.5, 0.2))
        droite = ImageOps.fit(im2.convert("RGB"), (tw - demi - 6, th), centering=(0.5, 0.2))
        img = Image.new("RGB", (tw, th), (255, 255, 255))
        img.paste(gauche, (0, 0))
        img.paste(droite, (demi + 6, 0))
        chemin = _nom_fichier(dossier, "split", photo_url or photo_secours or "", photo_url_2 or photo_secours_2 or "")
    else:
        img = _ajuster_photo_propre(im1)
        chemin = _nom_fichier(dossier, "photo", photo_url or photo_secours or "")

    img.save(chemin, "PNG", optimize=True)
    return chemin



def carte_programme(
    dossier: Path,
    page: dict,
    date_libelle: str,
    matchs: list[dict],
) -> Path:
    """Visuel 1080x1350 du programme des matchs du jour (AU PROGRAMME AUJOURD'HUI)."""
    fond = _hex(page.get("couleur_fond"))
    accent = _hex(page.get("couleur_accent"), (0, 230, 118))
    img = _fond(fond, accent)
    d = ImageDraw.Draw(img)

    _centrer(d, 48, date_libelle.upper(), _texte(30, 700), (195, 208, 226))
    _centrer(d, 90, "AU PROGRAMME", _titre(112), accent)

    affiches = matchs[:9]
    y = 240
    h_ligne = min(106, max(82, int((H - 360) / max(1, len(affiches)))))

    for m in affiches:
        # Carte translucide par match
        d.rounded_rectangle([46, y, L - 46, y + h_ligne - 12], radius=18, fill=(20, 30, 50))
        # Badge horaire à gauche
        heure = _sans_emoji(m.get("heure", ""))
        d.rounded_rectangle([62, y + 14, 198, y + h_ligne - 26], radius=12, fill=accent)
        fh = _texte(28, 800)
        wh = d.textlength(heure, font=fh)
        bh = d.textbbox((0, 0), heure, font=fh)
        d.text((62 + (136 - wh) / 2, y + 14 + ((h_ligne - 40) - (bh[3] - bh[1])) / 2 - bh[1]), heure, font=fh, fill=fond)

        # Compétition (petit label au-dessus) + affiche
        comp = _sans_emoji(m.get("competition", "")).upper()
        aff = _sans_emoji(m.get("affiche", ""))
        d.text((222, y + 12), comp, font=_texte(20, 700), fill=(150, 175, 205))
        fa = _texte(32, 800)
        while d.textlength(aff, font=fa) > L - 290 and fa.size > 20:
            fa = _texte(fa.size - 2, 800)
        d.text((222, y + 38), aff, font=fa, fill=(255, 255, 255))
        y += h_ligne

    _centrer(d, H - 142, "HEURE DE PARIS (CET)", _texte(24, 600), (165, 180, 200))
    _pied(d, page.get("nom", ""), accent)

    chemin = _nom_fichier(dossier, "programme", date_libelle, len(affiches))
    img.save(chemin, "PNG", optimize=True)
    return chemin



# Couleurs officielles (primaire, secondaire) des grands clubs et sélections
_COULEURS_CLUBS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    # Liga
    "real madrid": ((242, 245, 250), (212, 175, 55)),
    "barcelona": ((0, 77, 152), (165, 0, 68)),
    "barcelone": ((0, 77, 152), (165, 0, 68)),
    "atletico madrid": ((203, 53, 36), (28, 43, 99)),
    "atlético": ((203, 53, 36), (28, 43, 99)),
    "sevilla": ((240, 242, 246), (212, 27, 42)),
    "valencia": ((242, 244, 248), (242, 121, 0)),
    "villarreal": ((250, 212, 20), (0, 81, 158)),
    "athletic": ((210, 24, 38), (255, 255, 255)),
    "real sociedad": ((0, 103, 177), (255, 255, 255)),
    "betis": ((0, 149, 76), (255, 255, 255)),
    # Ligue 1
    "paris saint-germain": ((0, 46, 93), (218, 41, 28)),
    "psg": ((0, 46, 93), (218, 41, 28)),
    "marseille": ((0, 158, 224), (255, 255, 255)),
    "lyon": ((242, 245, 250), (20, 56, 127)),
    "monaco": ((218, 26, 46), (255, 255, 255)),
    "lille": ((224, 30, 42), (17, 34, 77)),
    "lens": ((245, 200, 0), (208, 24, 36)),
    "rennes": ((216, 28, 36), (20, 20, 24)),
    "nice": ((208, 22, 34), (20, 20, 24)),
    "strasbourg": ((0, 114, 188), (255, 255, 255)),
    "nantes": ((245, 212, 18), (0, 138, 68)),
    # Premier League
    "arsenal": ((218, 20, 28), (255, 255, 255)),
    "liverpool": ((200, 16, 46), (252, 209, 22)),
    "manchester city": ((78, 158, 218), (255, 255, 255)),
    "manchester united": ((208, 24, 30), (255, 205, 0)),
    "chelsea": ((3, 70, 148), (255, 255, 255)),
    "tottenham": ((240, 244, 250), (19, 34, 87)),
    "newcastle": ((24, 28, 34), (255, 255, 255)),
    "aston villa": ((103, 14, 54), (149, 191, 229)),
    "west ham": ((122, 38, 58), (27, 177, 231)),
    "brighton": ((0, 87, 184), (255, 255, 255)),
    "bournemouth": ((198, 24, 34), (24, 24, 28)),
    "leeds": ((246, 246, 248), (29, 66, 138)),
    "everton": ((0, 51, 153), (255, 255, 255)),
    "nottingham": ((214, 24, 42), (255, 255, 255)),
    "crystal palace": ((27, 69, 143), (196, 18, 46)),
    "fulham": ((242, 244, 248), (24, 24, 28)),
    "wolverhampton": ((245, 168, 15), (24, 24, 28)),
    "wolves": ((245, 168, 15), (24, 24, 28)),
    "brentford": ((210, 24, 36), (255, 255, 255)),
    "sunderland": ((214, 24, 36), (255, 255, 255)),
    "burnley": ((108, 29, 69), (153, 214, 234)),
    # Bundesliga
    "bayern": ((216, 18, 46), (255, 255, 255)),
    "dortmund": ((250, 216, 16), (20, 20, 22)),
    "leverkusen": ((212, 20, 32), (22, 22, 26)),
    "leipzig": ((242, 244, 248), (216, 18, 52)),
    "frankfurt": ((208, 22, 32), (22, 22, 26)),
    "stuttgart": ((242, 244, 248), (218, 28, 36)),
    # Serie A
    "inter": ((1, 32, 132), (20, 24, 32)),
    "ac milan": ((204, 18, 28), (20, 20, 24)),
    "milan": ((204, 18, 28), (20, 20, 24)),
    "juventus": ((22, 24, 28), (255, 255, 255)),
    "napoli": ((18, 142, 212), (255, 255, 255)),
    "roma": ((142, 28, 44), (240, 188, 66)),
    "lazio": ((118, 182, 226), (255, 255, 255)),
    "atalanta": ((26, 94, 178), (20, 22, 28)),
    "fiorentina": ((92, 42, 148), (255, 255, 255)),
    # Autres Europe + Arabie Saoudite + MLS
    "ajax": ((242, 244, 248), (208, 24, 36)),
    "psv": ((214, 24, 34), (255, 255, 255)),
    "feyenoord": ((210, 24, 34), (22, 22, 26)),
    "benfica": ((212, 20, 32), (255, 255, 255)),
    "porto": ((0, 74, 152), (255, 255, 255)),
    "sporting": ((0, 128, 76), (255, 255, 255)),
    "galatasaray": ((182, 24, 34), (248, 184, 20)),
    "fenerbahce": ((18, 44, 108), (250, 214, 16)),
    "fenerbahçe": ((18, 44, 108), (250, 214, 16)),
    "besiktas": ((24, 26, 30), (255, 255, 255)),
    "al nassr": ((250, 212, 16), (0, 62, 142)),
    "al-nassr": ((250, 212, 16), (0, 62, 142)),
    "al hilal": ((0, 72, 164), (255, 255, 255)),
    "al-hilal": ((0, 72, 164), (255, 255, 255)),
    "al ittihad": ((245, 204, 16), (20, 20, 24)),
    "al-ittihad": ((245, 204, 16), (20, 20, 24)),
    "al ahli": ((0, 132, 74), (255, 255, 255)),
    "al-ahli": ((0, 132, 74), (255, 255, 255)),
    "inter miami": ((236, 132, 168), (24, 24, 28)),
    # Sélections nationales
    "france": ((0, 42, 118), (236, 40, 56)),
    "maroc": ((182, 28, 36), (0, 112, 62)),
    "morocco": ((182, 28, 36), (0, 112, 62)),
    "senegal": ((0, 134, 68), (250, 216, 28)),
    "sénégal": ((0, 134, 68), (250, 216, 28)),
    "algeria": ((0, 112, 60), (255, 255, 255)),
    "algérie": ((0, 112, 60), (255, 255, 255)),
    "ivory coast": ((236, 122, 18), (0, 146, 84)),
    "côte d'ivoire": ((236, 122, 18), (0, 146, 84)),
    "cameroon": ((0, 124, 78), (248, 208, 28)),
    "cameroun": ((0, 124, 78), (248, 208, 28)),
    "nigeria": ((0, 135, 81), (255, 255, 255)),
    "egypt": ((196, 22, 36), (24, 24, 28)),
    "guinea": ((206, 22, 38), (250, 212, 24)),
    "guinée": ((206, 22, 38), (250, 212, 24)),
    "brazil": ((248, 212, 20), (0, 146, 62)),
    "argentina": ((104, 174, 228), (255, 255, 255)),
    "spain": ((186, 20, 32), (246, 196, 24)),
    "portugal": ((182, 20, 34), (0, 112, 58)),
    "england": ((242, 245, 250), (206, 20, 38)),
    "germany": ((242, 245, 250), (24, 26, 30)),
    "italy": ((0, 96, 178), (255, 255, 255)),
    "netherlands": ((236, 112, 16), (255, 255, 255)),
    "belgium": ((198, 20, 34), (250, 210, 22)),
}


def _luminance(rgb: tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _distance_rgb(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def _ajuster_rgb(rgb: tuple[int, int, int], facteur: float) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(c * facteur))) for c in rgb)


def _texte_contraste(fond_rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    return (16, 22, 34) if _luminance(fond_rgb) > 158 else (255, 255, 255)


def _hex_valide(c: str | None) -> tuple[int, int, int] | None:
    s = (c or "").strip().lstrip("#")
    if len(s) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return None
    return tuple(int(s[i : i + 2], 16) for i in (0, 2, 4))


def _couleur_depuis_logo(logo_img: Image.Image | None) -> tuple[int, int, int] | None:
    """Extrait la couleur chromatique dominante du blason si ESPN ne fournit pas de couleur."""
    if logo_img is None:
        return None
    try:
        mini = logo_img.convert("RGBA").resize((48, 48), Image.Resampling.BILINEAR)
        buckets: dict[tuple[int, int, int], list[int]] = {}
        for r, g, b, a in mini.getdata():
            if a < 160:
                continue
            sat = max(r, g, b) - min(r, g, b)
            lum = _luminance((r, g, b))
            # Ignore le pur blanc/noir/gris si le logo contient de vraies couleurs
            if sat < 28 or lum > 240 or lum < 18:
                continue
            cle = (r // 24, g // 24, b // 24)
            acc = buckets.setdefault(cle, [0, 0, 0, 0])
            acc[0] += r
            acc[1] += g
            acc[2] += b
            acc[3] += 1
        if not buckets:
            return None
        meilleur = max(buckets.values(), key=lambda x: x[3])
        n = meilleur[3]
        return (meilleur[0] // n, meilleur[1] // n, meilleur[2] // n)
    except Exception:  # noqa: BLE001
        return None


def _couleurs_equipe(equipe: dict, logo_img: Image.Image | None, defaut: tuple[int, int, int]) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Retourne (primaire, secondaire) aux vraies couleurs du club (catalogue -> ESPN -> logo)."""
    nom_bas = (equipe.get("nom") or "").lower().strip()
    for cle, paire in _COULEURS_CLUBS.items():
        if cle in nom_bas:
            return paire

    prim = _hex_valide(equipe.get("couleur"))
    sec = _hex_valide(equipe.get("couleur_alt"))
    if prim is None:
        prim = _couleur_depuis_logo(logo_img) or defaut
    if sec is None or _distance_rgb(prim, sec) < 55:
        sec = (22, 34, 62) if _luminance(prim) > 160 else (245, 247, 252)
    return prim, sec


def _dessiner_degrade_colonne(
    img: Image.Image,
    x0: int,
    x1: int,
    y0: int,
    y1: int,
    primaire: tuple[int, int, int],
) -> None:
    """Remplit une moitié du visuel avec un dégradé studio riche aux couleurs du club."""
    d = ImageDraw.Draw(img)
    est_clair = _luminance(primaire) > 165
    if est_clair:
        c_haut = _ajuster_rgb(primaire, 1.02)
        c_bas = tuple(max(0, int(c * 0.84)) for c in primaire)
    else:
        c_haut = _ajuster_rgb(primaire, 1.06)
        c_bas = _ajuster_rgb(primaire, 0.38)
    h_tot = max(1, y1 - y0)
    for y in range(y0, y1):
        k = (y - y0) / h_tot
        c = tuple(int(c_haut[i] * (1 - k) + c_bas[i] * k) for i in range(3))
        d.line([(x0, y), (x1, y)], fill=c)


def carte_compo(
    dossier: Path,
    page: dict,
    competition: str,
    dom: dict,
    ext: dict,
    compo_dom: dict,
    compo_ext: dict,
    logos: bool = True,
) -> Path:
    """Visuel 1080x1350 des compositions officielles aux VRAIES couleurs des 2 clubs (split duel)."""
    t_logo = 104
    prim_d, sec_d = _couleurs_equipe(dom, None, (24, 64, 138))
    prim_e, sec_e = _couleurs_equipe(ext, None, (186, 26, 42))

    lg_dom = _logo(dom.get("logo") if logos else None, dom.get("nom", ""), t_logo, sec_d)
    lg_ext = _logo(ext.get("logo") if logos else None, ext.get("nom", ""), t_logo, sec_e)

    # Si le club n'était ni dans le catalogue ni dans ESPN, raffine la couleur depuis le blason téléchargé
    if dom.get("logo") and not dom.get("couleur") and not any(k in (dom.get("nom") or "").lower() for k in _COULEURS_CLUBS):
        prim_d, sec_d = _couleurs_equipe(dom, lg_dom, (24, 64, 138))
    if ext.get("logo") and not ext.get("couleur") and not any(k in (ext.get("nom") or "").lower() for k in _COULEURS_CLUBS):
        prim_e, sec_e = _couleurs_equipe(ext, lg_ext, (186, 26, 42))

    # Évite deux moitiés de la même couleur (ex. Arsenal vs Liverpool -> passe l'extérieur en maillot secondaire)
    if _distance_rgb(prim_d, prim_e) < 95:
        if _distance_rgb(prim_d, sec_e) >= 95:
            prim_e, sec_e = sec_e, prim_e
        else:
            prim_e = (26, 32, 46) if _luminance(prim_d) > 80 else (238, 242, 248)

    img = Image.new("RGB", (L, H), (10, 14, 22))
    _dessiner_degrade_colonne(img, 0, L // 2, 0, H - 96, prim_d)
    _dessiner_degrade_colonne(img, L // 2, L, 0, H - 96, prim_e)

    # Rayons diagonaux subtils + blasons géants en filigrane dans chaque moitié
    calque = Image.new("RGBA", (L, H), (0, 0, 0, 0))
    dc = ImageDraw.Draw(calque)
    for x in range(-H, L, 95):
        dc.line([(x, H), (x + H, 0)], fill=(255, 255, 255, 10), width=24)

    for lg_src, cx_wm in ((lg_dom, L // 4), (lg_ext, 3 * L // 4)):
        if lg_src is not None:
            wm = ImageOps.contain(lg_src.convert("RGBA"), (390, 390))
            r_c, g_c, b_c, a_c = wm.split()
            a_c = a_c.point(lambda v: int(v * 0.11))
            wm = Image.merge("RGBA", (r_c, g_c, b_c, a_c))
            calque.paste(wm, (int(cx_wm - wm.width / 2), 640), wm)

    # Bandeau d'en-tête broadcast sombre et élégant
    dc.rectangle([0, 12, L, 178], fill=(8, 12, 22, 228))
    # Séparateur central discret entre les deux clubs
    dc.line([(L // 2, 178), (L // 2, H - 96)], fill=(255, 255, 255, 65), width=3)

    img = Image.alpha_composite(img.convert("RGBA"), calque).convert("RGB")
    d = ImageDraw.Draw(img)

    # Liserés haut & bas aux couleurs respectives des 2 clubs
    barre_d = sec_d if _luminance(prim_d) > 165 else prim_d
    barre_e = sec_e if _luminance(prim_e) > 165 else prim_e
    d.rectangle([0, 0, L // 2, 12], fill=barre_d)
    d.rectangle([L // 2, 0, L, 12], fill=barre_e)
    d.rectangle([0, 176, L // 2, 182], fill=barre_d)
    d.rectangle([L // 2, 176, L, 182], fill=barre_e)

    _centrer(d, 26, competition.upper(), _texte(26, 700), (200, 212, 228))
    _centrer(d, 64, "COMPO OFFICIELLE", _titre(88), (255, 255, 255))

    # Colonnes des 2 équipes
    colonnes = (
        (dom, compo_dom, lg_dom, prim_d, sec_d, 26, L // 2 - 14),
        (ext, compo_ext, lg_ext, prim_e, sec_e, L // 2 + 14, L - 26),
    )
    y_entete = 198
    for equipe, compo, lg, prim, sec, x1, x2 in colonnes:
        cx = (x1 + x2) / 2
        est_clair = _luminance(prim) > 165
        coul_txt = (16, 22, 34) if est_clair else (255, 255, 255)

        # Halo discret derrière le blason pour la lisibilité sur tous les fonds
        r_halo = 60
        halo_fill = (255, 255, 255) if not est_clair and _luminance(prim) < 42 else None
        if halo_fill:
            d.ellipse([cx - r_halo, y_entete + 2, cx + r_halo, y_entete + 2 + 2 * r_halo], fill=(255, 255, 255))
        img.paste(lg, (int(cx - lg.width / 2), int(y_entete + 10 + (t_logo - lg.height) / 2)), lg)

        # Nom du club
        nom = _sans_emoji(equipe.get("nom", "")).upper()
        fn = _texte(29, 800)
        while d.textlength(nom, font=fn) > (x2 - x1 - 24) and fn.size > 17:
            fn = _texte(fn.size - 2, 800)
        wn = d.textlength(nom, font=fn)
        if not est_clair:
            d.text((cx - wn / 2 + 2, y_entete + 126 + 2), nom, font=fn, fill=(0, 0, 0))
        d.text((cx - wn / 2, y_entete + 126), nom, font=fn, fill=coul_txt)

        # Badge formation aux couleurs secondaires du club
        form = _sans_emoji(compo.get("formation", ""))
        badge_bg = sec if _distance_rgb(prim, sec) >= 60 else ((20, 28, 44) if est_clair else (255, 255, 255))
        badge_fg = _texte_contraste(badge_bg)
        if form:
            ff = _texte(22, 800)
            wf = d.textlength(form, font=ff)
            pw = wf + 36
            d.rounded_rectangle(
                [cx - pw / 2, y_entete + 165, cx + pw / 2, y_entete + 199],
                radius=17,
                fill=badge_bg,
            )
            d.text((cx - wf / 2, y_entete + 169), form, font=ff, fill=badge_fg)

        # 11 titulaires en cartes harmonisées aux couleurs du club
        overlay_rows = Image.new("RGBA", (L, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(overlay_rows)
        y_j = 414
        pas = 75
        h_carte = 63
        row_fill = (255, 255, 255, 208) if est_clair else (8, 12, 22, 128)
        row_outline = (0, 0, 0, 28) if est_clair else (255, 255, 255, 42)
        for idx, j in enumerate((compo.get("titulaires") or [])[:11]):
            ry = y_j + idx * pas
            dr.rounded_rectangle([x1, ry, x2, ry + h_carte], radius=14, fill=row_fill, outline=row_outline, width=2)
        img = Image.alpha_composite(img.convert("RGBA"), overlay_rows).convert("RGB")
        d = ImageDraw.Draw(img)

        nom_j_coul = (16, 22, 34) if est_clair else (248, 250, 255)
        accent_barre = badge_bg
        for idx, j in enumerate((compo.get("titulaires") or [])[:11]):
            ry = y_j + idx * pas
            num = _sans_emoji(str(j.get("num", ""))).strip() or "•"
            jnom = _sans_emoji(str(j.get("nom", "")))

            # Pastille numéro de maillot aux couleurs du club
            bx1, by1, bx2, by2 = x1 + 10, ry + 9, x1 + 66, ry + h_carte - 9
            d.rounded_rectangle([bx1, by1, bx2, by2], radius=10, fill=accent_barre)
            fnum = _texte(25, 800)
            wnum = d.textlength(num, font=fnum)
            bbn = d.textbbox((0, 0), num, font=fnum)
            d.text(
                (bx1 + (bx2 - bx1 - wnum) / 2, by1 + ((by2 - by1) - (bbn[3] - bbn[1])) / 2 - bbn[1]),
                num,
                font=fnum,
                fill=badge_fg,
            )

            # Nom du titulaire
            fj = _texte(27, 700)
            while d.textlength(jnom, font=fj) > (x2 - x1 - 96) and fj.size > 17:
                fj = _texte(fj.size - 2, 700)
            bbj = d.textbbox((0, 0), jnom, font=fj)
            d.text(
                (x1 + 80, ry + (h_carte - (bbj[3] - bbj[1])) / 2 - bbj[1]),
                jnom,
                font=fj,
                fill=nom_j_coul,
            )

    # Pastille centrale « VS » entre les deux blasons
    d.ellipse([L // 2 - 28, y_entete + 34, L // 2 + 28, y_entete + 90], fill=(10, 14, 24), outline=(255, 255, 255), width=3)
    fvs = _texte(22, 800)
    wvs = d.textlength("VS", font=fvs)
    bbvs = d.textbbox((0, 0), "VS", font=fvs)
    d.text((L // 2 - wvs / 2, y_entete + 62 - (bbvs[3] - bbvs[1]) / 2 - bbvs[1]), "VS", font=fvs, fill=(255, 255, 255))

    # Pied de page propre + double liseré aux couleurs des deux clubs
    d.rectangle([0, H - 96, L, H], fill=(8, 12, 22))
    d.rectangle([0, H - 96, L // 2, H - 89], fill=barre_d)
    d.rectangle([L // 2, H - 96, L, H - 89], fill=barre_e)
    _centrer(d, H - 72, page.get("nom", "").upper(), _texte(36, 800), (255, 255, 255))

    chemin = _nom_fichier(dossier, "compo", competition, dom.get("nom"), ext.get("nom"))
    img.save(chemin, "PNG", optimize=True)
    return chemin


_CLUBS_RAYURES_V = {
    "barcelona", "barcelone", "ac milan", "milan", "inter", "juventus",
    "atletico madrid", "atlético", "newcastle", "bournemouth",
    "crystal palace", "athletic", "argentina", "sunderland", "brentford",
}


def _titre_compo_equipe(nom: str) -> str:
    n = _sans_emoji(nom).strip()
    bas = n.lower()
    speciaux = {
        "france": "LA COMPO DES BLEUS",
        "paris saint-germain": "LA COMPO DU PSG",
        "psg": "LA COMPO DU PSG",
        "real madrid": "LA COMPO DU REAL MADRID",
        "fc barcelona": "LA COMPO DU BARÇA",
        "barcelona": "LA COMPO DU BARÇA",
        "barcelone": "LA COMPO DU BARÇA",
        "bayern munich": "LA COMPO DU BAYERN",
        "fc bayern": "LA COMPO DU BAYERN",
        "marseille": "LA COMPO DE L'OM",
        "olympique de marseille": "LA COMPO DE L'OM",
        "lyon": "LA COMPO DE L'OL",
        "olympique lyonnais": "LA COMPO DE L'OL",
        "inter": "LA COMPO DE L'INTER",
        "ac milan": "LA COMPO DE L'AC MILAN",
        "tottenham hotspur": "LA COMPO DE TOTTENHAM",
        "afc bournemouth": "LA COMPO DE BOURNEMOUTH",
        "manchester united": "LA COMPO DE MAN UNITED",
        "manchester city": "LA COMPO DE MAN CITY",
        "borussia dortmund": "LA COMPO DE DORTMUND",
        "atletico madrid": "LA COMPO DE L'ATLÉTICO",
        "atlético madrid": "LA COMPO DE L'ATLÉTICO",
        "maroc": "LA COMPO DES LIONS DE L'ATLAS",
        "senegal": "LA COMPO DES LIONS",
        "sénégal": "LA COMPO DES LIONS",
        "algeria": "LA COMPO DES FENNECS",
        "algérie": "LA COMPO DES FENNECS",
    }
    for k, v in speciaux.items():
        if k == bas or (len(k) >= 6 and k in bas):
            return v
    court = re.sub(r"^(?:AFC|FC|SC|AS|AC|RC|OGC|LOSC|RB)\s+", "", n, flags=re.IGNORECASE).strip() or n
    if court and court[0].upper() in "AEIOUYÉÈÊÀÂÎÔÙ":
        return f"LA COMPO D'{court.upper()}"
    return f"LA COMPO DE {court.upper()}"


def _parse_formation(formation: str) -> list[int]:
    """Convertit '4-2-3-1' en [4, 2, 3, 1] (de la défense vers l'attaque)."""
    nums = [int(x) for x in re.findall(r"\d+", formation or "")]
    if nums and sum(nums) == 10 and all(1 <= x <= 6 for x in nums):
        return nums
    return [4, 3, 3]


def _courbe_quad(p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float], n: int = 12) -> list[tuple[float, float]]:
    pts = []
    for i in range(n + 1):
        t = i / n
        x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t ** 2 * p2[0]
        y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t ** 2 * p2[1]
        pts.append((x, y))
    return pts


def _dessiner_maillot(
    primaire: tuple[int, int, int],
    secondaire: tuple[int, int, int],
    numero: str,
    taille: int = 114,
    rayures: bool = False,
    logo_club: Image.Image | None = None,
) -> Image.Image:
    """Dessine un maillot de foot naturel et réaliste (courbes organiques 3x, plis tissu, col creusé, mini blason, ombre)."""
    s = 3
    w, h = taille * s, int(taille * 1.10) * s
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    # Contour organique du maillot (épaules arrondies, manches naturelles, légère taille cintrée, ourlet courbé)
    contour_n: list[tuple[float, float]] = []
    contour_n += _courbe_quad((0.36, 0.08), (0.50, 0.165), (0.64, 0.08), 14)       # encolure avant
    contour_n += _courbe_quad((0.64, 0.08), (0.76, 0.10), (0.84, 0.17), 10)        # épaule droite
    contour_n += _courbe_quad((0.84, 0.17), (0.93, 0.27), (0.96, 0.38), 10)        # manche droite haut
    contour_n += [(0.84, 0.48), (0.76, 0.40)]                                       # bas manche droite + aisselle
    contour_n += _courbe_quad((0.76, 0.40), (0.74, 0.66), (0.76, 0.90), 12)        # flanc droit
    contour_n += _courbe_quad((0.76, 0.90), (0.50, 0.94), (0.24, 0.90), 14)        # ourlet bas courbé
    contour_n += _courbe_quad((0.24, 0.90), (0.26, 0.66), (0.24, 0.40), 12)        # flanc gauche
    contour_n += [(0.16, 0.48), (0.04, 0.38)]                                       # aisselle + bas manche gauche
    contour_n += _courbe_quad((0.04, 0.38), (0.07, 0.27), (0.16, 0.17), 10)        # manche gauche haut
    contour_n += _courbe_quad((0.16, 0.17), (0.24, 0.10), (0.36, 0.08), 10)        # épaule gauche
    pts = [(int(px * w), int(py * h)) for px, py in contour_n]

    # Intérieur arrière du col (donne immédiatement du volume réaliste)
    col_arriere = _courbe_quad((0.36, 0.08), (0.50, 0.045), (0.64, 0.08), 12) + _courbe_quad((0.64, 0.08), (0.50, 0.165), (0.36, 0.08), 12)
    pts_col_arr = [(int(px * w), int(py * h)) for px, py in col_arriere]

    # Ombre portée douce derrière tout le maillot
    ombre_fond = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(ombre_fond).polygon([(x, y + 6 * s) for x, y in pts], fill=(0, 0, 0, 140))
    ombre_fond = ombre_fond.filter(ImageFilter.GaussianBlur(radius=5 * s))
    canvas = Image.alpha_composite(canvas, ombre_fond)

    # Dessine l'intérieur sombre du col
    col_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(col_layer).polygon(pts_col_arr, fill=_ajuster_rgb(primaire, 0.42) + (255,))
    canvas = Image.alpha_composite(canvas, col_layer)

    # Masque du tissu principal
    masque = Image.new("L", (w, h), 0)
    ImageDraw.Draw(masque).polygon(pts, fill=255)

    # Texture tissu (uni ou rayé verticalement)
    tex = Image.new("RGBA", (w, h), primaire + (255,))
    dt = ImageDraw.Draw(tex)
    if rayures:
        nb_b = 5
        x_deb, x_fin = int(0.22 * w), int(0.78 * w)
        bw = (x_fin - x_deb) / nb_b
        for i in range(nb_b):
            if i % 2 == 1:
                dt.rectangle([int(x_deb + i * bw), 0, int(x_deb + (i + 1) * bw), h], fill=secondaire + (255,))

    # Modelé 3D naturel : dégradé cylindrique + ombres d'aisselles + plis tissu subtils + lumière pectorale
    relief = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dr = ImageDraw.Draw(relief)
    for x in range(w):
        dist = abs((x / max(1, w - 1)) - 0.5) * 2.0
        dr.line([(x, 0), (x, h)], fill=(0, 0, 0, int(74 * (dist ** 1.65))))
    for y in range(int(h * 0.58), h):
        k = (y - h * 0.58) / max(1, h * 0.42)
        dr.line([(0, y), (w, y)], fill=(0, 0, 0, int(52 * k)))
    # Reflet doux poitrine + épaules
    dr.ellipse([int(0.28 * w), int(0.14 * h), int(0.72 * w), int(0.56 * h)], fill=(255, 255, 255, 30))
    # Plis naturels sous les aisselles et le bas du torse
    dr.polygon([(int(0.24 * w), int(0.39 * h)), (int(0.37 * w), int(0.54 * h)), (int(0.25 * w), int(0.58 * h))], fill=(0, 0, 0, 38))
    dr.polygon([(int(0.76 * w), int(0.39 * h)), (int(0.63 * w), int(0.54 * h)), (int(0.75 * w), int(0.58 * h))], fill=(0, 0, 0, 38))
    dr.line([(int(0.25 * w), int(0.40 * h)), (int(0.22 * w), int(0.16 * h))], fill=(0, 0, 0, 50), width=3 * s)
    dr.line([(int(0.75 * w), int(0.40 * h)), (int(0.78 * w), int(0.16 * h))], fill=(0, 0, 0, 50), width=3 * s)
    relief = relief.filter(ImageFilter.GaussianBlur(radius=4 * s))
    tex = Image.alpha_composite(tex, relief)

    # Finitions réalistes : bordure col + poignets de manches dans la couleur secondaire
    dt = ImageDraw.Draw(tex)
    c_trim = secondaire if _distance_rgb(primaire, secondaire) >= 50 else (
        (20, 28, 44) if _luminance(primaire) > 158 else (245, 247, 252)
    )
    pts_encolure = [(int(px * w), int(py * h)) for px, py in _courbe_quad((0.35, 0.08), (0.50, 0.175), (0.65, 0.08), 14)]
    dt.line(pts_encolure, fill=c_trim + (245,), width=4 * s)
    dt.line([(int(0.96 * w), int(0.37 * h)), (int(0.84 * w), int(0.47 * h))], fill=c_trim + (240,), width=4 * s)
    dt.line([(int(0.04 * w), int(0.37 * h)), (int(0.16 * w), int(0.47 * h))], fill=c_trim + (240,), width=4 * s)

    # Mini blason officiel du club sur le cœur (côté droit à l'écran = poitrine gauche du joueur)
    if logo_club is not None:
        t_ecusson = max(14, int(0.145 * w))
        mini_lg = ImageOps.contain(logo_club.convert("RGBA"), (t_ecusson, t_ecusson))
        ex = int(0.64 * w - mini_lg.width / 2)
        ey = int(0.30 * h - mini_lg.height / 2)
        tex.paste(mini_lg, (ex, ey), mini_lg)

    canvas.paste(tex, (0, 0), masque)

    # Numéro de maillot centré naturellement sur le torse
    d = ImageDraw.Draw(canvas)
    num = _sans_emoji(str(numero or "")).strip()[:2]
    if num:
        f_num = _titre(int(taille * 0.34) * s)
        wn = d.textlength(num, font=f_num)
        bb = d.textbbox((0, 0), num, font=f_num)
        nh = bb[3] - bb[1]
        cx_n = (w - wn) / 2
        cy_n = int(0.56 * h) - nh / 2 - bb[1]
        if rayures:
            for ox, oy in ((-3, 0), (3, 0), (0, -3), (0, 3), (-2, -2), (2, 2), (-2, 2), (2, -2)):
                d.text((cx_n + ox * s // 2, cy_n + oy * s // 2), num, font=f_num, fill=(8, 12, 20))
            d.text((cx_n, cy_n), num, font=f_num, fill=(255, 255, 255))
        else:
            c_num = _texte_contraste(primaire)
            c_sh = (255, 255, 255) if c_num[0] < 50 else (0, 0, 0)
            d.text((cx_n + 2, cy_n + 4), num, font=f_num, fill=c_sh + (95,))
            d.text((cx_n, cy_n), num, font=f_num, fill=c_num)

    return canvas.resize((taille, int(taille * 1.10)), Image.Resampling.LANCZOS)


def _nom_court_terrain(nom: str) -> str:
    """Formate le nom du joueur façon panneau TV (ex. 'MBAPPÉ', 'T. HERNANDEZ', 'VINÍCIUS JR.')."""
    n = _sans_emoji(nom).strip()
    if not n:
        return "?"
    if len(n) <= 13:
        return n.upper()
    morceaux = n.split()
    if len(morceaux) >= 2:
        candidat = f"{morceaux[0][0]}. {' '.join(morceaux[1:])}"
        if len(candidat) <= 14:
            return candidat.upper()
        return morceaux[-1].upper()
    return n[:14].upper()


_DETECTEURS_VISAGE = None


def _detecter_visage_bbox(im_rgb: Image.Image) -> tuple[int, int, int, int] | None:
    """Détecte le rectangle exact (x, y, w, h) du visage pour un cadrage tête seule (zéro maillot d'un autre club)."""
    global _DETECTEURS_VISAGE
    try:
        import cv2
        import numpy as np
        if _DETECTEURS_VISAGE is None:
            base = cv2.data.haarcascades
            cls = getattr(cv2, "CascadeClassifier", None) or getattr(getattr(cv2, "objdetect", None), "CascadeClassifier", None)
            if cls is None:
                _DETECTEURS_VISAGE = []
                return None
            # alt2 en premier : beaucoup moins de faux positifs sur les cols/écussons de maillot
            _DETECTEURS_VISAGE = [
                cls(base + "haarcascade_frontalface_alt2.xml"),
                cls(base + "haarcascade_frontalface_default.xml"),
                cls(base + "haarcascade_profileface.xml"),
            ]
        if not _DETECTEURS_VISAGE:
            return None
        arr = np.array(im_rgb)
        gris = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        gris = cv2.equalizeHist(gris)
        h_im, w_im = gris.shape[:2]
        min_sz = max(24, int(min(w_im, h_im) * 0.14))

        for clf in _DETECTEURS_VISAGE:
            if clf.empty():
                continue
            faces = clf.detectMultiScale(gris, scaleFactor=1.1, minNeighbors=5, minSize=(min_sz, min_sz))
            if len(faces) == 0:
                continue
            # Un visage sur un portrait sportif se trouve dans la moitié supérieure (rejette les écussons sur la poitrine)
            candidats = [f for f in faces if (f[1] + f[3] * 0.5) <= h_im * 0.56 and f[1] <= h_im * 0.42]
            if not candidats:
                continue
            meilleur = max(candidats, key=lambda f: int(f[2]) * int(f[3]) * (1.6 - (f[1] + f[3] * 0.5) / max(1, h_im)))
            return int(meilleur[0]), int(meilleur[1]), int(meilleur[2]), int(meilleur[3])
    except Exception:  # noqa: BLE001
        return None
    return None


def _recadrer_tete_seule(photo: Image.Image) -> tuple[Image.Image, bool]:
    """Recadre uniquement sur la TÊTE du joueur (front -> menton) pour ne jamais montrer un ancien/autre maillot."""
    rgba = photo.convert("RGBA")
    a_min, _ = rgba.split()[3].getextrema()
    est_detoure = a_min < 30

    if est_detoure:
        bbox = rgba.getbbox()
        if bbox:
            rgba = rgba.crop(bbox)
        # Pour la détection du visage sur un détourage PNG, compose sur fond neutre temporaire
        fond_tmp = Image.new("RGB", rgba.size, (128, 128, 128))
        fond_tmp.paste(rgba, (0, 0), rgba)
        visage = _detecter_visage_bbox(fond_tmp)
    else:
        visage = _detecter_visage_bbox(rgba.convert("RGB"))

    w, h = rgba.size
    if visage is not None:
        fx, fy, fw, fh = visage
        # Cadrage serré sur la tête (cheveux/front inclus, coupe juste sous le menton avant le col du maillot)
        cote = int(max(fw, fh) * 1.44)
        cx = fx + fw * 0.50
        cy = fy + fh * 0.42
        x1 = int(round(cx - cote / 2))
        y1 = int(round(cy - cote / 2))
        x2 = x1 + cote
        y2 = y1 + cote
        # Ajuste proprement aux bords de l'image sans déformer
        if x1 < 0:
            x2 = min(w, x2 - x1)
            x1 = 0
        if x2 > w:
            x1 = max(0, x1 - (x2 - w))
            x2 = w
        if y1 < 0:
            y2 = min(h, y2 - y1)
            y1 = 0
        if y2 > h:
            y1 = max(0, y1 - (y2 - h))
            y2 = h
        # Assure un carré propre
        cw, ch = max(1, x2 - x1), max(1, y2 - y1)
        if cw != ch:
            s_min = min(cw, ch)
            dx = (cw - s_min) // 2
            x1 += dx
            x2 = x1 + s_min
            y2 = y1 + s_min
        return rgba.crop((x1, y1, x2, y2)), est_detoure

    # Secours sans détection faciale : zoom haut-centre serré sur la tête uniquement (pas le torse)
    if est_detoure:
        cote = int(min(w, h * 0.56))
        x1 = max(0, (w - cote) // 2)
        return rgba.crop((x1, 0, min(w, x1 + cote), min(h, cote))), True
    cote = int(min(w, h) * 0.62)
    x1 = max(0, (w - cote) // 2)
    y1 = max(0, int(h * 0.04))
    return rgba.crop((x1, y1, min(w, x1 + cote), min(h, y1 + cote))), False


def _dessiner_portrait_joueur(
    photo: Image.Image,
    primaire: tuple[int, int, int],
    secondaire: tuple[int, int, int],
    numero: str,
    taille: int = 112,
    est_gk: bool = False,
) -> Image.Image:
    """Dessine un médaillon TÊTE SEULE ultra-net aux couleurs du club + pastille numéro (zéro autre maillot)."""
    s = 2
    marge = 12 * s
    diam = taille * s
    w = diam + marge * 2
    h = diam + marge * 2
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    # Anneau lumineux propre (or royal sur blanc, jaune doré pour le gardien, blanc net sur fonds colorés)
    if est_gk:
        anneau = primaire
    elif _luminance(primaire) > 185 and _luminance(secondaire) > 70:
        anneau = secondaire
    else:
        anneau = (248, 250, 255)

    # Ombre portée douce sous le médaillon
    ombre = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(ombre).ellipse(
        [marge, marge + 5 * s, marge + diam, marge + diam + 5 * s],
        fill=(0, 0, 0, 165),
    )
    ombre = ombre.filter(ImageFilter.GaussianBlur(radius=5 * s))
    canvas = Image.alpha_composite(canvas, ombre)

    # Fond circulaire dégradé aux couleurs du club
    inter = diam - 10 * s
    disque = Image.new("RGBA", (inter, inter), (0, 0, 0, 0))
    dd = ImageDraw.Draw(disque)
    c_bg_haut = _ajuster_rgb(primaire, 0.72) if _luminance(primaire) <= 180 else (30, 42, 68)
    c_bg_bas = _ajuster_rgb(c_bg_haut, 0.42)
    for y in range(inter):
        k = y / max(1, inter - 1)
        c = tuple(int(c_bg_haut[i] * (1 - k) + c_bg_bas[i] * k) for i in range(3))
        dd.line([(0, y), (inter, y)], fill=c + (255,))

    # Recadrage TÊTE SEULE (front -> menton) : aucun autre maillot de club/sélection visible
    tete, est_detoure = _recadrer_tete_seule(photo)
    fit = ImageOps.fit(tete, (inter, inter), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    if est_detoure:
        disque.paste(fit, (0, 0), fit)
    else:
        disque.paste(fit, (0, 0))

    # Masque circulaire net + anneau extérieur aux couleurs du club
    masque = Image.new("L", (inter, inter), 0)
    ImageDraw.Draw(masque).ellipse([0, 0, inter - 1, inter - 1], fill=255)
    cercle = Image.new("RGBA", (diam, diam), (0, 0, 0, 0))
    dc = ImageDraw.Draw(cercle)
    dc.ellipse([0, 0, diam - 1, diam - 1], fill=anneau + (255,))
    cercle.paste(disque, (5 * s, 5 * s), masque)
    dc.ellipse([1, 1, diam - 2, diam - 2], outline=(255, 255, 255, 175), width=2 * s)
    canvas.paste(cercle, (marge, marge), cercle)

    # Pastille numéro de maillot en bas à droite du médaillon
    num = _sans_emoji(str(numero or "")).strip()[:2]
    if num:
        d_num = int(taille * 0.34) * s
        nx = marge + diam - int(d_num * 0.86)
        ny = marge + diam - int(d_num * 0.86)
        d = ImageDraw.Draw(canvas)
        badge_bg = primaire
        badge_fg = _texte_contraste(badge_bg)
        d.ellipse([nx, ny, nx + d_num, ny + d_num], fill=badge_bg + (255,), outline=(255, 255, 255, 240), width=3 * s)
        f_num = _titre(int(taille * 0.21) * s)
        wn = d.textlength(num, font=f_num)
        bb = d.textbbox((0, 0), num, font=f_num)
        d.text(
            (nx + (d_num - wn) / 2, ny + (d_num - (bb[3] - bb[1])) / 2 - bb[1]),
            num,
            font=f_num,
            fill=badge_fg,
        )

    return canvas.resize((taille + 24, taille + 24), Image.Resampling.LANCZOS)


def _coller_avec_ombre(fond: Image.Image, icone: Image.Image, x: int, y: int) -> None:
    """Colle un blason avec une douce ombre portée pour un rendu naturel (zéro pastille artificielle)."""
    rgba = icone.convert("RGBA")
    alpha = rgba.split()[3]
    ombre = Image.new("RGBA", (rgba.width + 24, rgba.height + 24), (0, 0, 0, 0))
    ombre_alpha = alpha.point(lambda v: int(v * 0.55))
    ombre.paste((0, 0, 0, 255), (12, 16), ombre_alpha)
    ombre = ombre.filter(ImageFilter.GaussianBlur(radius=7))
    fond.paste(ombre, (x - 12, y - 12), ombre)
    fond.paste(rgba, (x, y), rgba)


def carte_compo_terrain(
    dossier: Path,
    page: dict,
    competition: str,
    equipe: dict,
    adversaire: dict,
    compo: dict,
    logos: bool = True,
) -> Path:
    """Visuel 1080x1350 sur TERRAIN TACTIQUE 3D naturel avec vrais blasons en tête et maillots du club."""
    prim, sec = _couleurs_equipe(equipe, None, (16, 62, 168))
    lg_eq = _logo(equipe.get("logo") if logos else None, equipe.get("nom", ""), 134, sec)
    lg_adv = _logo(adversaire.get("logo") if logos else None, adversaire.get("nom", ""), 104, (255, 255, 255))
    vrai_logo_eq = _CACHE_LOGOS.get(equipe.get("logo") or "") if logos else None

    if equipe.get("logo") and not equipe.get("couleur") and not any(k in (equipe.get("nom") or "").lower() for k in _COULEURS_CLUBS):
        prim, sec = _couleurs_equipe(equipe, lg_eq, (16, 62, 168))

    # Couleur d'ambiance lumineuse du stade (si maillot blanc/très clair -> lueur dans la couleur secondaire royale)
    est_maillot_clair = _luminance(prim) > 185
    coul_lueur = sec if (est_maillot_clair and _luminance(sec) > 35) else (
        (32, 82, 175) if est_maillot_clair else prim
    )
    coul_lueur2 = sec if _distance_rgb(coul_lueur, sec) >= 55 else _ajuster_rgb(coul_lueur, 1.25)

    # 1. Fond studio sombre organique + rayons lumineux doux aux couleurs du club
    base_rgb = (
        max(4, min(24, int(coul_lueur[0] * 0.12 + 4))),
        max(6, min(28, int(coul_lueur[1] * 0.12 + 6))),
        max(12, min(42, int(coul_lueur[2] * 0.15 + 10))),
    )
    img = Image.new("RGB", (L, H), base_rgb)

    lueur = Image.new("RGBA", (L, H), (0, 0, 0, 0))
    dl = ImageDraw.Draw(lueur)
    dl.ellipse([-260, 40, 500, 920], fill=coul_lueur + (160,))
    dl.ellipse([L - 380, 380, L + 280, 1300], fill=coul_lueur + (135,))
    dl.ellipse([L // 2 - 340, -160, L // 2 + 340, 360], fill=coul_lueur + (115,))
    # Rayons diagonaux diffus (ambiance projecteurs de stade)
    dl.polygon([(-140, 240), (280, 640), (140, 770), (-260, 370)], fill=coul_lueur + (125,))
    dl.polygon([(-90, 400), (360, 820), (270, 900), (-180, 480)], fill=(255, 255, 255, 34))
    dl.polygon([(L - 220, 170), (L + 170, 560), (L + 60, 670), (L - 330, 280)], fill=coul_lueur2 + (50,))
    lueur = lueur.filter(ImageFilter.GaussianBlur(radius=64))
    img = Image.alpha_composite(img.convert("RGBA"), lueur).convert("RGB")

    # 2. En-tête : compétition + formation à gauche, affiche à droite, VRAIS blasons au-dessus du titre
    d = ImageDraw.Draw(img)
    comp_txt = _sans_emoji(competition).upper()
    d.text((40, 38), comp_txt, font=_texte(23, 700), fill=(195, 210, 232))
    form_txt = _sans_emoji(compo.get("formation", ""))
    if form_txt:
        d.text((40, 68), form_txt, font=_texte(26, 800), fill=coul_lueur2 if _luminance(coul_lueur2) > 95 else (235, 240, 250))

    eq_court = re.sub(r"^(?:AFC|FC|SC|AS|AC|RC|OGC)\s+", "", _sans_emoji(equipe.get("nom", "")), flags=re.I).strip()
    adv_court = re.sub(r"^(?:AFC|FC|SC|AS|AC|RC|OGC)\s+", "", _sans_emoji(adversaire.get("nom", "")), flags=re.I).strip()
    affiche_txt = f"{eq_court} - {adv_court}".upper()
    fa = _titre(32)
    while d.textlength(affiche_txt, font=fa) > 360 and fa.size > 20:
        fa = _titre(fa.size - 2)
    wa = d.textlength(affiche_txt, font=fa)
    d.text((L - 38 - wa + 2, 34 + 2), affiche_txt, font=fa, fill=(0, 0, 0))
    d.text((L - 38 - wa, 34), affiche_txt, font=fa, fill=(255, 255, 255))

    # Vrais blasons côte à côte centrés au-dessus du titre (avec ombre portée naturelle)
    y_bl = 52
    x_eq = int(L // 2 - 122 + (128 - lg_eq.width) / 2)
    y_eq = int(y_bl + (134 - lg_eq.height) / 2)
    x_adv = int(L // 2 + 18 + (104 - lg_adv.width) / 2)
    y_adv = int(y_bl + 15 + (104 - lg_adv.height) / 2)
    _coller_avec_ombre(img, lg_eq, x_eq, y_eq)
    _coller_avec_ombre(img, lg_adv, x_adv, y_adv)

    # Grand titre « LA COMPO DU ... »
    d = ImageDraw.Draw(img)
    titre_compo = _titre_compo_equipe(equipe.get("nom", ""))
    ft = _titre(74)
    while d.textlength(titre_compo, font=ft) > L - 100 and ft.size > 40:
        ft = _titre(ft.size - 4)
    wt = d.textlength(titre_compo, font=ft)
    d.text(((L - wt) / 2 + 3, 206 + 4), titre_compo, font=ft, fill=(0, 0, 0))
    d.text(((L - wt) / 2, 206), titre_compo, font=ft, fill=(255, 255, 255))

    # 3. Terrain tactique en perspective 3D (décalé à gauche si entraîneur / remplaçants à afficher à côté)
    entraineur = _sans_emoji(str(compo.get("entraineur") or "")).strip()
    remplacants = [
        r for r in (compo.get("remplacants") or [])
        if isinstance(r, dict) and _sans_emoji(str(r.get("nom") or "")).strip()
    ][:10]
    a_banc = bool(entraineur or remplacants)

    y_top, y_bot = 334, 1236
    if a_banc:
        x_tl, x_tr = 122, 666
        x_bl_p, x_br_p = 20, 768
        cx_terrain = (x_bl_p + x_br_p) // 2
    else:
        x_tl, x_tr = 232, L - 232
        x_bl_p, x_br_p = 28, L - 28
        cx_terrain = L // 2

    # Filigrane ultra-discret du vrai blason du club centré dans le terrain
    if vrai_logo_eq is not None:
        t_wm = 420 if a_banc else 520
        wm = ImageOps.contain(vrai_logo_eq.convert("RGBA"), (t_wm, t_wm))
        rc, gc, bc, ac = wm.split()
        ac = ac.point(lambda v: int(v * 0.06))
        wm = Image.merge("RGBA", (rc, gc, bc, ac))
        img.paste(wm, (int(cx_terrain - wm.width / 2), 490 if a_banc else 450), wm)

    def proj(u: float, v: float, sc: float = 1.0) -> tuple[float, float]:
        vp = max(0.0, min(1.0, v)) ** 1.07
        y = y_top + (y_bot - y_top) * vp
        xl = x_tl + (x_bl_p - x_tl) * vp
        xr = x_tr + (x_br_p - x_tr) * vp
        return (xl + (xr - xl) * u) * sc, y * sc

    calque_t = Image.new("RGBA", (L * 2, H * 2), (0, 0, 0, 0))
    dt = ImageDraw.Draw(calque_t)
    dt.polygon([proj(0, 0, 2), proj(1, 0, 2), proj(1, 1, 2), proj(0, 1, 2)], fill=(0, 0, 0, 56))
    for i in range(0, 10, 2):
        v0, v1 = i / 10.0, (i + 1) / 10.0
        dt.polygon([proj(0, v0, 2), proj(1, v0, 2), proj(1, v1, 2), proj(0, v1, 2)], fill=(255, 255, 255, 8))

    lc = (255, 255, 255, 205)
    lw = 7
    dt.line([proj(0, 0, 2), proj(1, 0, 2), proj(1, 1, 2), proj(0, 1, 2), proj(0, 0, 2)], fill=lc, width=lw)
    dt.line([proj(0, 0.49, 2), proj(1, 0.49, 2)], fill=lc, width=lw)
    cx_m, cy_m = proj(0.5, 0.49, 2)
    rx_m = (proj(0.65, 0.49, 2)[0] - proj(0.35, 0.49, 2)[0]) / 2
    ry_m = rx_m * 0.62
    dt.ellipse([cx_m - rx_m, cy_m - ry_m, cx_m + rx_m, cy_m + ry_m], outline=lc, width=lw)
    dt.ellipse([cx_m - 10, cy_m - 10, cx_m + 10, cy_m + 10], fill=lc)

    dt.line([proj(0.22, 0.0, 2), proj(0.22, 0.16, 2), proj(0.78, 0.16, 2), proj(0.78, 0.0, 2)], fill=lc, width=lw)
    dt.line([proj(0.36, 0.0, 2), proj(0.36, 0.065, 2), proj(0.64, 0.065, 2), proj(0.64, 0.0, 2)], fill=lc, width=6)

    dt.line([proj(0.20, 1.0, 2), proj(0.20, 0.80, 2), proj(0.80, 0.80, 2), proj(0.80, 1.0, 2)], fill=lc, width=lw)
    dt.line([proj(0.35, 1.0, 2), proj(0.35, 0.915, 2), proj(0.65, 0.915, 2), proj(0.65, 1.0, 2)], fill=lc, width=6)
    cx_b, cy_b = proj(0.5, 0.80, 2)
    rx_b = (proj(0.63, 0.80, 2)[0] - proj(0.37, 0.80, 2)[0]) / 2
    dt.arc([cx_b - rx_b, cy_b - rx_b * 0.48, cx_b + rx_b, cy_b + rx_b * 0.48], start=195, end=345, fill=lc, width=lw)

    # Panneau latéral droit « ENTRAÎNEUR + REMPLAÇANTS » (verre fumé élégant sans photos)
    if a_banc:
        px1, py1, px2, py2 = 786, y_top, L - 22, y_bot
        dt.rounded_rectangle(
            [px1 * 2, py1 * 2, px2 * 2, py2 * 2],
            radius=36,
            fill=(6, 10, 20, 162),
            outline=(255, 255, 255, 48),
            width=4,
        )

    calque_t = calque_t.resize((L, H), Image.Resampling.LANCZOS)
    img = Image.alpha_composite(img.convert("RGBA"), calque_t).convert("RGB")
    d = ImageDraw.Draw(img)

    # Remplit le panneau latéral droit (Entraîneur + Remplaçants sans photos)
    if a_banc:
        px1, py1, px2, py2 = 786, y_top, L - 22, y_bot
        accent_pan = coul_lueur2 if _luminance(coul_lueur2) > 95 else (
            coul_lueur if _luminance(coul_lueur) > 95 else (235, 240, 250)
        )
        # Liseré supérieur discret aux couleurs du club
        d.rounded_rectangle([px1 + 24, py1 + 14, px2 - 24, py1 + 20], radius=3, fill=accent_pan)

        y_cur = py1 + 38
        largeur_pan = (px2 - px1) - 36
        if entraineur:
            d.text((px1 + 18, y_cur), "ENTRAÎNEUR", font=_texte(17, 800), fill=accent_pan)
            y_cur += 28
            nom_c_u = entraineur.upper()
            fc = _texte(24, 800)
            lignes_c = textwrap.wrap(nom_c_u, width=15)[:2]
            for lc_txt in lignes_c:
                while d.textlength(lc_txt, font=fc) > largeur_pan and fc.size > 16:
                    fc = _texte(fc.size - 2, 800)
            for lc_txt in lignes_c:
                d.text((px1 + 18, y_cur), lc_txt, font=fc, fill=(255, 255, 255))
                y_cur += fc.size + 6
            y_cur += 14
            d.line([(px1 + 18, y_cur), (px2 - 18, y_cur)], fill=(255, 255, 255), width=1)
            y_cur += 22

        if remplacants:
            d.text((px1 + 18, y_cur), "REMPLAÇANTS", font=_texte(17, 800), fill=accent_pan)
            y_cur += 34
            dispo_h = max(120, (py2 - 20) - y_cur)
            pas_r = min(64, max(42, dispo_h // max(1, len(remplacants))))
            for idx_r, remp in enumerate(remplacants):
                num_r = _sans_emoji(str(remp.get("num") or "")).strip()[:2]
                nom_r = _nom_court_terrain(str(remp.get("nom") or ""))
                if num_r:
                    fn_r = _texte(19, 800)
                    wn_r = d.textlength(num_r, font=fn_r)
                    d.text((px1 + 18 + max(0, 26 - wn_r), y_cur + 2), num_r, font=fn_r, fill=accent_pan)
                    x_nom_r = px1 + 56
                else:
                    x_nom_r = px1 + 18
                max_w_r = (px2 - 16) - x_nom_r
                fr = _texte(21, 700)
                while d.textlength(nom_r, font=fr) > max_w_r and fr.size > 14:
                    fr = _texte(fr.size - 1, 700)
                d.text((x_nom_r, y_cur), nom_r, font=fr, fill=(242, 246, 252))
                if idx_r < len(remplacants) - 1:
                    d.line([(px1 + 18, y_cur + pas_r - 12), (px2 - 18, y_cur + pas_r - 12)], fill=(55, 68, 92), width=1)
                y_cur += pas_r

    # 4. Placement tactique des 11 joueurs avec portraits tête seule (secours maillot 3D)
    titulaires = list((compo.get("titulaires") or [])[:11])
    if not titulaires:
        chemin = _nom_fichier(dossier, "compo_terrain", competition, equipe.get("nom"))
        img.save(chemin, "PNG", optimize=True)
        return chemin

    nom_bas = (equipe.get("nom") or "").lower()
    a_rayures = any(cl in nom_bas for cl in _CLUBS_RAYURES_V)

    champ_est_jaune = (prim[0] > 200 and prim[1] > 165 and prim[2] < 90)
    gk_prim = (0, 196, 92) if champ_est_jaune else (246, 196, 12)
    gk_sec = (16, 22, 34)

    def placer_joueur(joueur: dict, u: float, v: float, est_gk: bool = False) -> None:
        px, py = proj(u, v)
        echelle = (0.86 + 0.13 * v) if a_banc else (0.90 + 0.14 * v)
        photo_j = _charger_photo(joueur.get("photo"))
        if photo_j is not None:
            t_p = int((92 if a_banc else 104) * echelle)
            badge = _dessiner_portrait_joueur(
                photo_j,
                gk_prim if est_gk else prim,
                gk_sec if est_gk else sec,
                str(joueur.get("num", "")),
                taille=t_p,
                est_gk=est_gk,
            )
            mx = int(px - badge.width / 2)
            my = int(py - badge.height * 0.58)
            img.paste(badge, (mx, my), badge)
            ny = my + badge.height - 10
        else:
            t_m = int((102 if a_banc else 116) * echelle)
            maillot = _dessiner_maillot(
                gk_prim if est_gk else prim,
                gk_sec if est_gk else sec,
                str(joueur.get("num", "")),
                taille=t_m,
                rayures=(False if est_gk else a_rayures),
                logo_club=vrai_logo_eq,
            )
            mx = int(px - maillot.width / 2)
            my = int(py - maillot.height * 0.62)
            img.paste(maillot, (mx, my), maillot)
            ny = my + maillot.height - 6

        jnom = _nom_court_terrain(str(joueur.get("nom", "")))
        fn = _titre(int((28 if a_banc else 34) * (0.90 + 0.12 * v)))
        max_w_nom = 166 if a_banc else 225
        while d.textlength(jnom, font=fn) > max_w_nom and fn.size > 17:
            fn = _titre(fn.size - 2)
        wn = d.textlength(jnom, font=fn)
        bord_droit = (x_br_p + 4) if a_banc else (L - 14)
        nx = max(12.0, min(bord_droit - wn, px - wn / 2))
        for ox, oy in ((-2, 0), (2, 0), (0, -2), (0, 2), (2, 3)):
            d.text((nx + ox, ny + oy), jnom, font=fn, fill=(4, 8, 16))
        d.text((nx, ny), jnom, font=fn, fill=(255, 255, 255))

    placer_joueur(titulaires[0], 0.50, 0.885, est_gk=True)

    champ = titulaires[1:11]
    lignes_form = _parse_formation(compo.get("formation", ""))
    nb_lignes = len(lignes_form)
    if nb_lignes == 3:
        v_lignes = [0.665, 0.405, 0.150]
    elif nb_lignes == 4:
        v_lignes = [0.680, 0.480, 0.285, 0.105]
    elif nb_lignes == 5:
        v_lignes = [0.700, 0.545, 0.390, 0.235, 0.100]
    else:
        v_lignes = [0.68 - i * (0.56 / max(1, nb_lignes - 1)) for i in range(nb_lignes)]

    curseur = 0
    for idx_l, count in enumerate(lignes_form):
        groupe = champ[curseur : curseur + count]
        curseur += count
        if not groupe:
            continue
        v_base = v_lignes[min(idx_l, len(v_lignes) - 1)]
        est_defense = (idx_l == 0)
        est_attaque = (idx_l == nb_lignes - 1)

        if count == 1:
            us = [0.50]
        elif count == 2:
            us = [0.33, 0.67]
        elif count == 3:
            us = [0.16, 0.50, 0.84] if est_attaque else [0.22, 0.50, 0.78]
        elif count == 4:
            us = [0.10, 0.36, 0.64, 0.90]
        elif count == 5:
            us = [0.09, 0.295, 0.50, 0.705, 0.91]
        else:
            us = [0.10 + j * (0.80 / max(1, count - 1)) for j in range(count)]

        for j_idx, joueur in enumerate(groupe):
            u = us[j_idx]
            v = v_base
            if est_defense and count >= 4 and (j_idx == 0 or j_idx == count - 1):
                v -= 0.055
            elif est_attaque and count == 3 and j_idx == 1:
                v -= 0.050
            elif not est_defense and not est_attaque and count == 3 and j_idx == 1:
                v += 0.030
            placer_joueur(joueur, u, v, est_gk=False)

    nom_pg = _sans_emoji(page.get("nom", "")).upper()
    if nom_pg:
        _centrer(d, H - 64, nom_pg, _texte(30, 800), (220, 230, 245))

    chemin = _nom_fichier(dossier, "compo_terrain", competition, equipe.get("nom"), adversaire.get("nom"))
    img.save(chemin, "PNG", optimize=True)
    return chemin


def grille_2x2(dossier: Path, urls: list[str | None]) -> Path | None:
    """Grille 2x2 carrée 1080x1080 propre séparée par de fines lignes blanches (façon Football Autopsie)."""
    images = []
    for u in urls:
        im = _charger_photo(u)
        if im is not None:
            images.append(im)
        if len(images) == 4:
            break
    if len(images) < 4:
        return None
    taille = 1080
    sep = 6
    case = (taille - sep) // 2
    img = Image.new("RGB", (taille, taille), (255, 255, 255))
    positions = [(0, 0), (case + sep, 0), (0, case + sep), (case + sep, case + sep)]
    for im, (x, y) in zip(images, positions):
        tuile = ImageOps.fit(im.convert("RGB"), (case, case), centering=(0.5, 0.2))
        img.paste(tuile, (x, y))
    chemin = _nom_fichier(dossier, "grille2x2", *urls[:4])
    img.save(chemin, "PNG", optimize=True)
    return chemin


# Couleurs officielles des principaux pays (bandes verticales ou horizontales) pour dessiner de vrais drapeaux nets
_DRAPEAUX: dict[str, tuple[str, list[tuple[int, int, int]]]] = {
    "FR": ("v", [(0, 35, 149), (255, 255, 255), (237, 41, 57)]),
    "IT": ("v", [(0, 146, 70), (255, 255, 255), (206, 43, 55)]),
    "BE": ("v", [(20, 20, 20), (253, 218, 36), (239, 51, 64)]),
    "CI": ("v", [(247, 127, 0), (255, 255, 255), (0, 158, 96)]),
    "SN": ("v", [(0, 133, 63), (253, 239, 66), (227, 27, 35)]),
    "CM": ("v", [(0, 122, 94), (206, 17, 38), (252, 209, 22)]),
    "ML": ("v", [(20, 181, 58), (252, 209, 22), (206, 17, 38)]),
    "NG": ("v", [(0, 135, 81), (255, 255, 255), (0, 135, 81)]),
    "DZ": ("v", [(0, 98, 51), (255, 255, 255)]),
    "PT": ("v", [(0, 102, 0), (255, 0, 0), (255, 0, 0)]),
    "DE": ("h", [(20, 20, 20), (221, 0, 0), (255, 206, 0)]),
    "ES": ("h", [(170, 21, 27), (241, 191, 0), (170, 21, 27)]),
    "NL": ("h", [(174, 28, 40), (255, 255, 255), (33, 70, 139)]),
    "AR": ("h", [(116, 172, 223), (255, 255, 255), (116, 172, 223)]),
    "HR": ("h", [(255, 0, 0), (255, 255, 255), (23, 23, 150)]),
    "CO": ("h", [(252, 209, 22), (0, 56, 147), (206, 17, 38)]),
    "GH": ("h", [(206, 17, 38), (252, 209, 22), (0, 107, 63)]),
    "EG": ("h", [(206, 17, 38), (255, 255, 255), (20, 20, 20)]),
    "UA": ("h", [(0, 87, 183), (255, 215, 0)]),
    "PL": ("h", [(255, 255, 255), (220, 20, 60)]),
    "AT": ("h", [(237, 41, 57), (255, 255, 255), (237, 41, 57)]),
    "HU": ("h", [(205, 42, 62), (255, 255, 255), (67, 111, 77)]),
    "BR": ("h", [(0, 156, 59), (255, 223, 0), (0, 156, 59)]),
    "MA": ("h", [(193, 39, 45), (0, 98, 51), (193, 39, 45)]),
    "EN": ("h", [(255, 255, 255), (206, 17, 36), (255, 255, 255)]),
    "GB": ("h", [(1, 33, 105), (200, 16, 46), (1, 33, 105)]),
    "UY": ("h", [(0, 56, 168), (255, 255, 255), (0, 56, 168)]),
    "CD": ("h", [(0, 127, 255), (206, 16, 33), (247, 214, 24)]),
    "TN": ("h", [(231, 0, 19), (255, 255, 255), (231, 0, 19)]),
    "TR": ("h", [(227, 10, 23), (255, 255, 255), (227, 10, 23)]),
    "NO": ("h", [(186, 12, 47), (0, 32, 91), (186, 12, 47)]),
    "SE": ("h", [(0, 106, 167), (254, 204, 0), (0, 106, 167)]),
    "DK": ("h", [(198, 12, 48), (255, 255, 255), (198, 12, 48)]),
    "CH": ("h", [(213, 43, 30), (255, 255, 255), (213, 43, 30)]),
    "JP": ("h", [(255, 255, 255), (188, 0, 45), (255, 255, 255)]),
    "KR": ("h", [(255, 255, 255), (205, 46, 58), (0, 71, 160)]),
    "US": ("h", [(10, 49, 97), (179, 25, 66), (255, 255, 255)]),
    "MX": ("v", [(0, 104, 71), (255, 255, 255), (206, 17, 38)]),
    "RS": ("h", [(198, 54, 60), (12, 64, 118), (255, 255, 255)]),
    "SI": ("h", [(255, 255, 255), (0, 92, 230), (237, 28, 36)]),
    "SC": ("h", [(0, 94, 184), (255, 255, 255), (0, 94, 184)]),
    "WAL": ("h", [(255, 255, 255), (211, 7, 49), (0, 173, 54)]),
    "EC": ("h", [(255, 221, 0), (3, 78, 162), (237, 28, 36)]),
    "CL": ("h", [(255, 255, 255), (0, 57, 166), (213, 43, 30)]),
    "GA": ("h", [(0, 158, 96), (252, 209, 22), (58, 117, 196)]),
    "GN": ("v", [(206, 17, 38), (252, 209, 22), (0, 148, 96)]),
    "BF": ("h", [(239, 43, 45), (0, 158, 73)]),
    "BJ": ("v", [(0, 135, 81), (252, 209, 22), (232, 17, 45)]),
    "TG": ("h", [(0, 106, 78), (255, 206, 0), (210, 16, 52)]),
}


def _dessiner_pastille_pays(img: Image.Image, cx: int, cy: int, code: str, r: int = 38) -> None:
    """Dessine un badge circulaire drapeau + code pays ultra-net sur le terrain tactique."""
    code = (code or "?").upper().strip()[:3]
    diam = r * 2
    pastille = Image.new("RGBA", (diam, diam), (0, 0, 0, 0))
    dp = ImageDraw.Draw(pastille)
    info = _DRAPEAUX.get(code)
    if info:
        sens, bandes = info
        n = len(bandes)
        for i, coul in enumerate(bandes):
            if sens == "v":
                x0, x1 = int(i * diam / n), int((i + 1) * diam / n)
                dp.rectangle([x0, 0, x1, diam], fill=coul + (255,))
            else:
                y0, y1 = int(i * diam / n), int((i + 1) * diam / n)
                dp.rectangle([0, y0, diam, y1], fill=coul + (255,))
    else:
        dp.rectangle([0, 0, diam, diam], fill=(32, 52, 84, 255))

    # Masque circulaire + bordure blanche propre
    masque = Image.new("L", (diam, diam), 0)
    ImageDraw.Draw(masque).ellipse([0, 0, diam - 1, diam - 1], fill=255)
    cercle = Image.new("RGBA", (diam, diam), (0, 0, 0, 0))
    cercle.paste(pastille, (0, 0), masque)
    dc = ImageDraw.Draw(cercle)
    dc.ellipse([1, 1, diam - 2, diam - 2], outline=(255, 255, 255, 240), width=4)
    img.paste(cercle, (cx - r, cy - r), cercle)

    # Étiquette code pays sous le drapeau
    d = ImageDraw.Draw(img)
    f = _texte(22, 800)
    w = d.textlength(code, font=f)
    d.rounded_rectangle([cx - w / 2 - 12, cy + r + 5, cx + w / 2 + 12, cy + r + 35], radius=10, fill=(10, 16, 28))
    d.text((cx - w / 2, cy + r + 7), code, font=f, fill=(255, 255, 255))


def carte_quiz_equipe(
    dossier: Path,
    page: dict,
    formation: str,
    lignes_codes: list[list[str]],
    indice: str = "",
) -> Path:
    """Quiz tactique 1080x1080 « DEVINEZ L'ÉQUIPE ! » (format record de commentaires sur Football Autopsie)."""
    fond = _hex(page.get("couleur_fond"))
    accent = _hex(page.get("couleur_accent"), (0, 230, 118))
    taille = 1080
    img = Image.new("RGB", (taille, taille), (12, 86, 44))
    d = ImageDraw.Draw(img)

    # Pelouse à bandes alternées
    for i in range(10):
        c = (15, 102, 52) if i % 2 == 0 else (12, 88, 44)
        d.rectangle([0, i * 108, taille, (i + 1) * 108], fill=c)

    # Lignes du terrain
    lc = (255, 255, 255)
    d.rectangle([42, 168, taille - 42, taille - 108], outline=lc, width=4)
    d.line([(42, 570), (taille - 42, 570)], fill=lc, width=3)
    d.ellipse([taille // 2 - 90, 480, taille // 2 + 90, 660], outline=lc, width=3)
    d.rectangle([taille // 2 - 200, taille - 240, taille // 2 + 200, taille - 108], outline=lc, width=3)
    d.rectangle([taille // 2 - 200, 168, taille // 2 + 200, 275], outline=lc, width=3)

    # Bandeau supérieur titre
    d.rectangle([0, 0, taille, 162], fill=fond)
    d.rectangle([0, 0, taille, 10], fill=accent)
    _centrer(d, 18, "DEVINEZ L'ÉQUIPE !", _titre(76), accent)
    sous = f"{formation}  ·  {indice}" if indice else formation
    _centrer(d, 120, sous.upper(), _texte(24, 700), (210, 222, 238))

    # Placement des lignes tactiques (attaquants en haut -> gardien en bas)
    nb_lignes = max(1, len(lignes_codes))
    y_haut, y_bas = 245, 865
    for idx, ligne in enumerate(lignes_codes):
        cy = int(y_haut + idx * (y_bas - y_haut) / max(1, nb_lignes - 1))
        k = len(ligne)
        for j, code in enumerate(ligne):
            cx = int(125 + (j + 0.5) * (taille - 250) / max(1, k))
            _dessiner_pastille_pays(img, cx, cy, code, r=38)

    # Bandeau bas
    d.rectangle([0, taille - 82, taille, taille], fill=(0, 0, 0))
    _centrer(d, taille - 64, page.get("nom", "").upper(), _texte(34, 800), accent)

    chemin = _nom_fichier(dossier, "quiz_equipe", formation, str(lignes_codes), indice)
    img.save(chemin, "PNG", optimize=True)
    return chemin


def carte_quiz_joueur(
    dossier: Path,
    page: dict,
    parcours: list[str],
    indices: list[str],
) -> Path:
    """Quiz 1080x1080 « QUI EST CE JOUEUR ? » (parcours de clubs + indices)."""
    fond = _hex(page.get("couleur_fond"))
    accent = _hex(page.get("couleur_accent"), (0, 230, 118))
    taille = 1080
    img = Image.new("RGB", (taille, taille), fond)
    d = ImageDraw.Draw(img)
    for y in range(taille):
        k = y / taille
        d.line([(0, y), (taille, y)], fill=tuple(int(fond[i] * (1 - 0.35 * k)) for i in range(3)))
    d.rectangle([0, 0, taille, 12], fill=accent)

    _centrer(d, 34, "QUI EST CE JOUEUR ?", _titre(84), accent)
    _centrer(d, 152, "PARCOURS DE CLUBS", _texte(26, 700), (175, 195, 220))

    # Étapes de clubs
    y = 205
    clubs = [_sans_emoji(c) for c in parcours[:6] if c]
    for i, club in enumerate(clubs):
        d.rounded_rectangle([110, y, taille - 110, y + 74], radius=16, fill=(22, 34, 58), outline=accent if i == len(clubs) - 1 else (48, 68, 102), width=3)
        _centrer(d, y + 18, f"{i + 1}.  {club.upper()}", _texte(32, 800), (255, 255, 255), largeur_max=taille - 260)
        y += 88

    # Indices bonus
    y_ind = max(y + 18, 760)
    for ind in indices[:2]:
        txt = _sans_emoji(ind)
        if txt:
            y_ind = _centrer(d, y_ind, f"• {txt}", _texte(28, 700), (255, 214, 0), largeur_max=taille - 120) + 14

    d.rectangle([0, taille - 82, taille, taille], fill=(0, 0, 0))
    _centrer(d, taille - 64, page.get("nom", "").upper(), _texte(34, 800), accent)

    chemin = _nom_fichier(dossier, "quiz_joueur", "|".join(clubs), "|".join(indices))
    img.save(chemin, "PNG", optimize=True)
    return chemin


def carte_story(
    dossier: Path,
    page: dict,
    image_source: Path,
    etiquette: str,
    titre: str,
) -> Path:
    """Crée une Story Facebook 9:16 (1080x1920) propre à partir du visuel du post (photo entière non coupée)."""
    sw, sh = 1080, 1920
    fond = _hex(page.get("couleur_fond"))
    accent = _hex(page.get("couleur_accent"), (0, 230, 118))
    etiquette = (etiquette or "ACTU").upper()
    libelle = LIBELLES_ETIQUETTES.get(etiquette, etiquette)
    coul_badge = ETIQUETTES.get(etiquette, accent)

    src = Image.open(image_source).convert("RGB")
    # Arrière-plan flouté et assombri issu de la photo du post
    bg = ImageOps.fit(src, (sw, sh), centering=(0.5, 0.3)).filter(ImageFilter.GaussianBlur(radius=28))
    voile = Image.new("RGBA", (sw, sh), (fond[0], fond[1], fond[2], 195))
    img = Image.alpha_composite(bg.convert("RGBA"), voile).convert("RGB")
    d = ImageDraw.Draw(img)

    # Barre supérieure + signature marque + badge catégorie (zone sûre Story : sous y=150)
    d.rectangle([0, 0, sw, 14], fill=accent)
    nom_page = _sans_emoji(page.get("nom", "")).upper()
    if nom_page:
        _centrer(d, 130, nom_page, _texte(36, 800), accent)

    fe = _texte(34, 800)
    wb = d.textlength(libelle, font=fe)
    bx = int((sw - (wb + 56)) / 2)
    d.rounded_rectangle([bx, 195, bx + int(wb) + 56, 260], radius=32, fill=coul_badge)
    coul_txt_badge = (10, 14, 24) if etiquette in ("DECLARATION", "RUMEUR", "DIRECT", "ACTU") else (255, 255, 255)
    d.text((bx + 28, 206), libelle, font=fe, fill=coul_txt_badge)

    # Photo du post ENTIÈRE (ImageOps.contain = zéro pixel coupé !) dans un cadre arrondi
    zone_w, zone_h = sw - 96, 980
    cadre_photo = ImageOps.contain(src, (zone_w, zone_h))
    px = (sw - cadre_photo.width) // 2
    py = 310 + (zone_h - cadre_photo.height) // 2

    # Cadre arrondi + fine bordure lumineuse
    masque = Image.new("L", cadre_photo.size, 0)
    ImageDraw.Draw(masque).rounded_rectangle([0, 0, cadre_photo.width - 1, cadre_photo.height - 1], radius=28, fill=255)
    img.paste(cadre_photo, (px, py), masque)
    d.rounded_rectangle([px - 2, py - 2, px + cadre_photo.width + 2, py + cadre_photo.height + 2], radius=30, outline=(255, 255, 255), width=3)

    # Titre / accroche sous la photo (zone y = py + h + 45 jusqu'à 1730)
    titre_propre = _sans_emoji(titre).upper()
    if titre_propre:
        y_deb = max(py + cadre_photo.height + 48, 1320)
        h_dispo = max(160, 1710 - y_deb)
        lignes, f, taille = [titre_propre], _titre(56), 56
        for taille in (84, 74, 66, 58, 52, 46):
            f = _titre(taille)
            largeur_car = d.textlength("M", font=f) * 0.62
            lignes = textwrap.wrap(titre_propre, max(10, int((sw - 120) / largeur_car)))
            if len(lignes) * taille * 1.14 <= h_dispo and all(d.textlength(li, font=f) <= sw - 120 for li in lignes):
                break
        y_t = y_deb
        for li in lignes[:4]:
            w_li = d.textlength(li, font=f)
            d.text(((sw - w_li) / 2 + 3, y_t + 3), li, font=f, fill=(0, 0, 0))
            d.text(((sw - w_li) / 2, y_t), li, font=f, fill=(255, 255, 255))
            y_t += int(taille * 1.14)

    # Bandeau bas incitatif (zone sûre au-dessus de la barre réponse Story)
    d.rounded_rectangle([140, 1740, sw - 140, 1815], radius=37, fill=accent)
    _centrer(d, 1758, "VOIR LE POST SUR LA PAGE", _texte(30, 800), fond)

    chemin = _nom_fichier(dossier, "story", image_source.name, etiquette, titre_propre)
    img.save(chemin, "PNG", optimize=True)
    return chemin
