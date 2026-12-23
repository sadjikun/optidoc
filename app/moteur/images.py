"""Passe images : pikepdf + Pillow.

Sous-échantillonne les images au-dessus du dpi cible et les ré-encode en JPEG.

Le dpi effectif de chaque image est calculé à partir de son PLACEMENT RÉEL : les
flux de contenu sont parcourus en suivant la matrice de transformation
(q/Q/cm/Do), y compris à travers les Form XObjects.
Une figure en demi-page n'est plus confondue avec un scan pleine page.
L'heuristique pleine page ne subsiste qu'en repli (image jamais dessinée ou
flux imparsable) — repli conservateur : il sous-estime le dpi, donc
sous-échantillonne moins.

Limites assumées :
- noir & blanc 1 bit (CCITT) laissé intact : il pèse rarement ;
- images porteuses de transparence (/SMask, /Mask) laissées intactes plutôt
  que de risquer une casse visuelle ;
- images inline (BI/ID/EI) ignorées.
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import statistics
from pathlib import Path

import pikepdf
from PIL import Image

from ..commun import limites

#: Qualité JPEG Pillow de la recompression.
QUALITE_JPEG = int(os.environ.get("OPTIDOC_PIKEPDF_QUALITE", "40"))

#: En dessous de cette surface, une image est ignorée (logos, puces…) :
#: le gain serait négligeable et le risque de casse inutile.
SURFACE_MINIMALE_PX = 96 * 96


def _dpi_image(largeur_px: int, hauteur_px: int, boite_l_pouces: float, boite_h_pouces: float) -> float:
    """Heuristique de REPLI (pleine page) — même formule que moteur._dpi_image."""
    normal = (largeur_px / boite_l_pouces, hauteur_px / boite_h_pouces)
    tourne = (largeur_px / boite_h_pouces, hauteur_px / boite_l_pouces)
    dx, dy = min(normal, tourne, key=lambda p: abs(p[0] - p[1]))
    return (dx + dy) / 2


# ------------------------------------------------- placement réel (CTM)

_IDENTITE = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _multiplier(m1: tuple, m2: tuple) -> tuple:
    """Produit de matrices PDF `a b c d e f` (convention vecteur-ligne : m1 puis m2)."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _enregistrer_placement(placements: dict, image: pikepdf.Object, ctm: tuple) -> None:
    """Retient, par image, son PLUS GRAND placement (le plus exigeant en pixels) :
    une image réutilisée à plusieurs tailles est dimensionnée pour la plus grande."""
    largeur_pts = math.hypot(ctm[0], ctm[1])  # image = carré unité → colonnes de la CTM
    hauteur_pts = math.hypot(ctm[2], ctm[3])
    if largeur_pts <= 1 or hauteur_pts <= 1:
        return  # placement dégénéré (image invisible) : ne rien conclure
    try:
        cle = image.objgen
        w_px, h_px = int(image.Width), int(image.Height)
    except Exception:
        return
    existant = placements.get(cle)
    if existant is None or largeur_pts * hauteur_pts > existant[0] * existant[1]:
        placements[cle] = (largeur_pts, hauteur_pts, w_px, h_px)


def _parcourir_contenu(
    conteneur,
    ressources: pikepdf.Object | None,
    ctm: tuple,
    placements: dict,
    formes_en_cours: set,
    profondeur: int = 0,
) -> None:
    """Suit la matrice de transformation dans un flux de contenu (q/Q/cm) et
    enregistre la taille d'affichage de chaque image dessinée (Do), en
    descendant dans les Form XObjects avec leur /Matrix composée."""
    if profondeur > 8:
        return
    try:
        instructions = pikepdf.parse_content_stream(conteneur)
    except Exception:
        return  # flux imparsable : les images concernées garderont le repli pleine page
    pile: list[tuple] = []
    for instruction in instructions:
        operateur = str(instruction.operator)
        if operateur == "q":
            pile.append(ctm)
        elif operateur == "Q":
            if pile:
                ctm = pile.pop()
        elif operateur == "cm" and len(instruction.operands) == 6:
            try:
                ctm = _multiplier(tuple(float(x) for x in instruction.operands), ctm)
            except Exception:
                continue
        elif operateur == "Do" and len(instruction.operands) == 1:
            try:
                xobjets = ressources.get("/XObject") if ressources is not None else None
                objet = xobjets.get(str(instruction.operands[0])) if xobjets is not None else None
            except Exception:
                continue
            if objet is None:
                continue
            sous_type = objet.get("/Subtype")
            if sous_type == pikepdf.Name("/Image"):
                _enregistrer_placement(placements, objet, ctm)
            elif sous_type == pikepdf.Name("/Form"):
                try:
                    objgen = objet.objgen
                except Exception:
                    continue
                if objgen in formes_en_cours:
                    continue  # cycle (Form qui se dessine lui-même)
                matrice = ctm
                brute = objet.get("/Matrix")
                if brute is not None:
                    try:
                        matrice = _multiplier(tuple(float(x) for x in brute), ctm)
                    except Exception:
                        pass
                formes_en_cours.add(objgen)
                _parcourir_contenu(
                    objet,
                    objet.get("/Resources") or ressources,  # héritage des ressources de la page
                    matrice,
                    placements,
                    formes_en_cours,
                    profondeur + 1,
                )
                formes_en_cours.discard(objgen)


def _placements_par_page(pdf: pikepdf.Pdf) -> list[dict]:
    """Pour chaque page : {objgen: (largeur_pts, hauteur_pts, largeur_px, hauteur_px)}
    des images effectivement dessinées, à leur plus grande taille d'affichage."""
    resultat = []
    for page in pdf.pages:
        placements: dict = {}
        try:
            _parcourir_contenu(page, page.get("/Resources"), _IDENTITE, placements, set())
        except Exception:
            pass
        resultat.append(placements)
    return resultat


def _dpi_placement(largeur_px: int, hauteur_px: int, largeur_pts: float, hauteur_pts: float) -> float:
    """Résolution effective d'une image à son placement réel. On prend l'axe le
    moins doté en pixels : le sous-échantillonnage calé dessus ne fait jamais
    descendre l'autre axe sous la cible."""
    return min(largeur_px / (largeur_pts / 72), hauteur_px / (hauteur_pts / 72))


def estimer_dpi(chemin: Path, cache=None) -> tuple[int | None, int]:
    """(dpi effectif médian, pages sans image dessinée) — pour l'analyse du moteur.

    Par page : le dpi de l'image dominante (plus grande surface affichée).
    Contrairement à l'heuristique pypdf, voit les images des Form XObjects et
    leur placement réel.
    """
    with pikepdf.open(chemin) as pdf:
        par_page = _placements_par_page(pdf)
        if cache is not None:
            cache.extend(par_page)
    dpi_pages: list[float] = []
    pages_sans_image = 0
    for placements in par_page:
        if not placements:
            pages_sans_image += 1
            continue
        l_pts, h_pts, w_px, h_px = max(placements.values(), key=lambda p: p[0] * p[1])
        dpi_pages.append(_dpi_placement(w_px, h_px, l_pts, h_pts))
    dpi = round(statistics.median(dpi_pages)) if dpi_pages else None
    return dpi, pages_sans_image


def _iterer_images(ressources: pikepdf.Object | None, vus: set, profondeur: int = 0):
    """Toutes les images atteignables depuis des ressources, y compris celles
    nichées dans des Form XObjects (un PDF natif peut y loger l'essentiel de
    son poids)."""
    if ressources is None or profondeur > 8:
        return
    xobjets = ressources.get("/XObject")
    if xobjets is None:
        return
    for _, objet in xobjets.items():
        try:
            objgen = objet.objgen
        except Exception:
            continue
        if objgen in vus:
            continue
        vus.add(objgen)
        sous_type = objet.get("/Subtype")
        if sous_type == pikepdf.Name("/Image"):
            yield objet
        elif sous_type == pikepdf.Name("/Form"):
            yield from _iterer_images(objet.get("/Resources"), vus, profondeur + 1)


def _intouchable(image: pikepdf.Object) -> bool:
    if image.get("/SMask") is not None or image.get("/Mask") is not None:
        return True
    if bool(image.get("/ImageMask", False)):
        return True
    if int(image.get("/BitsPerComponent", 8)) == 1:
        return True
    return False


def _en_pil(image: pikepdf.Object) -> Image.Image | None:
    # Garde-fou bombe de décompression : les dimensions sont dans le dico PDF,
    # lisibles SANS décoder. Au-delà du plafond, on ne décode pas — l'image est
    # laissée intacte (traitée comme « ignorée »), jamais allouée en RAM.
    try:
        if int(image.get("/Width", 0)) * int(image.get("/Height", 0)) > limites.LIMITE_PIXELS:
            return None
    except Exception:
        pass
    try:
        pil = pikepdf.PdfImage(image).as_pil_image()
    except Exception:
        return None  # filtre exotique (JBIG2, CCITT…) : on n'y touche pas
    if pil.mode in ("RGB", "L"):
        return pil
    if pil.mode in ("P", "CMYK", "RGBA", "LA"):
        return pil.convert("RGB")
    if pil.mode == "1":
        return None
    return pil.convert("RGB")


def _traiter_image(image: pikepdf.Object, dpi_effectif: float | None, dpi_cible: int) -> str:
    """Ré-encode une image en JPEG maîtrisé, sous-échantillonnée si au-dessus
    de la cible. Ne remplace que si le flux produit est plus petit (garde-fou
    par image). Retourne le sort de l'image : 'remplacee', 'protegee'
    (transparence/1 bit, politique de prudence) ou 'ignoree' (petite,
    indécodable, ou sans gain)."""
    if _intouchable(image):
        return "protegee"

    pil = _en_pil(image)
    if pil is None or pil.width * pil.height < SURFACE_MINIMALE_PX:
        return "ignoree"

    if dpi_effectif is not None and dpi_effectif > dpi_cible:
        facteur = dpi_cible / dpi_effectif
        pil = pil.resize(
            (max(1, round(pil.width * facteur)), max(1, round(pil.height * facteur))),
            Image.Resampling.LANCZOS,
        )

    tampon = io.BytesIO()
    pil.save(
        tampon,
        format="JPEG",
        quality=QUALITE_JPEG,
        subsampling=2,  # chroma 4:2:0
        optimize=True,
    )
    donnees = tampon.getvalue()

    if len(donnees) >= int(image.get("/Length", 0) or len(image.read_raw_bytes())):
        return "ignoree"

    image.write(donnees, filter=pikepdf.Name("/DCTDecode"))
    image.Width, image.Height = pil.width, pil.height
    image.BitsPerComponent = 8
    image.ColorSpace = pikepdf.Name("/DeviceRGB") if pil.mode == "RGB" else pikepdf.Name("/DeviceGray")
    for cle in ("/DecodeParms", "/Decode", "/Interpolate", "/Intent"):
        if cle in image:
            del image[cle]
    return "remplacee"


# ------------------------------------------------------- déduplication de flux


def _dedupliquer_flux(pdf: pikepdf.Pdf) -> int:
    """Fait pointer les flux strictement identiques vers un objet unique ; les
    doublons orphelins disparaissent à la sauvegarde.

    Critère volontairement strict : mêmes
    octets bruts ET même dictionnaire (les références indirectes sont comparées
    par référence, pas par contenu — deux flux « presque » identiques ne sont
    jamais fusionnés).
    """

    def _texte(valeur) -> str:
        # pikepdf rend les scalaires en types Python nus (int, bool, Decimal…)
        # qui n'ont pas unparse() — un repr déterministe suffit pour comparer
        try:
            return valeur.unparse().decode("latin-1", "replace")
        except AttributeError:
            return repr(valeur)

    def _cle(flux: pikepdf.Object):
        dico = tuple(
            sorted((k, _texte(v)) for k, v in flux.items() if k != "/Length")
        )
        return dico, hashlib.sha1(flux.read_raw_bytes()).digest()

    canoniques: dict = {}
    correspondance: dict = {}  # objgen du doublon -> objet canonique
    for objet in pdf.objects:
        try:
            if not isinstance(objet, pikepdf.Stream):
                continue
            cle = _cle(objet)
        except Exception:
            continue
        canon = canoniques.get(cle)
        if canon is None:
            canoniques[cle] = objet
        elif objet.objgen != canon.objgen:
            correspondance[objet.objgen] = canon
    if not correspondance:
        return 0

    def _remplacer(conteneur, profondeur: int = 0) -> None:
        """Remplace les références vers un doublon par le canonique, dans les
        structures DIRECTES uniquement (les objets indirects sont chacun visités
        par la boucle principale — pas de cycle possible)."""
        if profondeur > 32:
            return
        if isinstance(conteneur, pikepdf.Dictionary):
            elements = list(conteneur.items())
        elif isinstance(conteneur, pikepdf.Array):
            elements = list(enumerate(conteneur))
        else:
            return
        for cle, valeur in elements:
            try:
                if valeur.is_indirect:
                    canon = correspondance.get(valeur.objgen)
                    if canon is not None:
                        conteneur[cle] = canon
                elif isinstance(valeur, (pikepdf.Dictionary, pikepdf.Array)):
                    _remplacer(valeur, profondeur + 1)
            except Exception:
                continue

    for objet in pdf.objects:
        try:
            if isinstance(objet, pikepdf.Stream):
                _remplacer(objet.stream_dict)
            else:
                _remplacer(objet)
        except Exception:
            continue
    _remplacer(pdf.trailer)
    return len(correspondance)


def sous_echantillonner(entree: Path, sortie: Path, dpi: int, cache=None) -> dict:
    """Passe images du moteur.

    La sauvegarde recompresse aussi les flux et génère les object streams :
    l'optimisation sans perte est incluse dans la même passe.

    Chaque image est isolée : une image indigeste est ignorée et comptée,
    jamais fatale au document. Retourne les compteurs
    {'remplacees', 'protegees', 'ignorees', 'echecs', 'dedupliquees'}
    pour le rapport.
    """
    stats = {"remplacees": 0, "protegees": 0, "ignorees": 0, "echecs": 0}
    with pikepdf.open(entree) as pdf:
        # Placement réel de chaque image (CTM) — consolidé sur tout le
        # document : une image partagée entre pages est dimensionnée pour son
        # plus grand placement, où qu'il soit.
        placements: dict = {}
        for par_page in cache or _placements_par_page(pdf):
            for cle, placement in par_page.items():
                existant = placements.get(cle)
                if existant is None or placement[0] * placement[1] > existant[0] * existant[1]:
                    placements[cle] = placement

        deja_vues: set[tuple[int, int]] = set()
        for page in pdf.pages:
            boite = page.mediabox
            l_pouces = abs(float(boite[2]) - float(boite[0])) / 72
            h_pouces = abs(float(boite[3]) - float(boite[1])) / 72
            for image in _iterer_images(page.get("/Resources"), deja_vues):
                try:
                    dpi_eff = None
                    placement = placements.get(image.objgen)
                    if placement is not None:
                        dpi_eff = _dpi_placement(placement[2], placement[3], placement[0], placement[1])
                    elif l_pouces > 0 and h_pouces > 0:
                        # jamais vue dessinée (ou flux imparsable) : repli pleine
                        # page, qui sous-estime le dpi donc sous-échantillonne moins
                        dpi_eff = _dpi_image(
                            int(image.Width), int(image.Height), l_pouces, h_pouces
                        )
                    sort = _traiter_image(image, dpi_eff, dpi)
                except Exception:
                    sort = "echecs"
                else:
                    sort = {"remplacee": "remplacees", "protegee": "protegees"}.get(
                        sort, "ignorees"
                    )
                stats[sort] += 1

        try:
            stats["dedupliquees"] = _dedupliquer_flux(pdf)
        except Exception:
            stats["dedupliquees"] = 0  # jamais fatal : la dédup est un bonus

        pdf.save(
            sortie,
            compress_streams=True,
            recompress_flate=True,
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
        )
    return stats
