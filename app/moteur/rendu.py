"""Vérification perceptuelle de rendu — le PDF produit ressemble-t-il à l'original ?

Les invariants structurels (`moteur._verifier`) ne voient pas une image
visuellement détruite mais syntaxiquement valide (un pavé noir à la
place d'une photo, dans un PDF parfaitement « valide »). Ce module compare le RENDU des pages
avant/après traitement, en pur code permissif (pypdfium2, BSD-3/Apache-2.0).

Méthode : pages rendues à basse résolution, écart mesuré par tuile (grille
8×8) — le pire écart de tuile attrape une corruption localisée qu'une
moyenne pleine page diluerait. Les seuils sont calibrés : les
recompressions légitimes q40/150 dpi restent loin en dessous, une zone
détruite explose le score.
"""

from __future__ import annotations

import time
from pathlib import Path

from PIL import ImageChops, ImageStat

from .a_part import executer

#: Seuil de rejet sur le pire écart de tuile (0-255). Calibré :
#: recompressions légitimes ≤ 9,2 ; corruptions fabriquées
#: (pavé noir, image détruite) ≥ 108 — le seuil 30 laisse 3× de marge de
#: chaque côté.
SEUIL_ECART_TUILE = 30

#: Résolution de rendu : suffisante pour voir une casse visuelle, assez
#: basse pour rester bon marché (~40 ms/page).
DPI_RENDU = 100

#: Au-delà, les pages vérifiées sont échantillonnées uniformément (première
#: et dernière toujours incluses) — compromis coût/couverture pour les gros
#: documents ; les documents KYC (1-12 pages) sont couverts en entier.
PAGES_VERIFIEES_MAX = 20

#: Contrôle du fichier livré : on densifie au-delà des 20 premières pages, tant
#: que le budget de temps le permet. Le rapport dit combien ont été comparées.
PAGES_FINALES_MAX = 200
BUDGET_FINAL_S = 15
#: Au-delà, la comparaison est abandonnée (une page peut bloquer le rendu).
_DELAI_FINAL_S = 30

#: Grille d'analyse : 8×8 tuiles par page.
_GRILLE = 8


def _indices(nombre_pages: int, maximum: int) -> list[int]:
    if nombre_pages <= maximum:
        return list(range(nombre_pages))
    pas = (nombre_pages - 1) / (maximum - 1)
    return sorted({round(k * pas) for k in range(maximum)})


def _ecarts_page(avant, apres) -> tuple[float, float]:
    """(écart moyen, pire écart de tuile) entre deux rendus PIL, en niveaux
    0-255. Les tailles peuvent différer d'un pixel d'arrondi : on aligne."""
    if avant.size != apres.size:
        apres = apres.resize(avant.size)
    difference = ImageChops.difference(avant, apres).convert("L")
    moyen = ImageStat.Stat(difference).mean[0]
    largeur, hauteur = difference.size
    pire_tuile = 0.0
    for ligne in range(_GRILLE):
        for colonne in range(_GRILLE):
            tuile = difference.crop((
                colonne * largeur // _GRILLE,
                ligne * hauteur // _GRILLE,
                (colonne + 1) * largeur // _GRILLE,
                (ligne + 1) * hauteur // _GRILLE,
            ))
            if tuile.size[0] and tuile.size[1]:
                pire_tuile = max(pire_tuile, ImageStat.Stat(tuile).mean[0])
    return moyen, pire_tuile


def _ordre(nombre_pages: int, maximum: int) -> list[int]:
    """Pages à comparer, réparties d'emblée sur tout le document : s'arrêter en
    route laisse des trous réguliers, jamais une fin de document ignorée."""
    ordre, palier = {}, PAGES_VERIFIEES_MAX
    while True:
        ordre.update(dict.fromkeys(_indices(nombre_pages, min(palier, maximum))))
        if palier >= min(maximum, nombre_pages):
            return list(ordre)[:maximum]
        palier *= 2


def pire_ecart(avant: Path, apres: Path, pages_max: int = PAGES_VERIFIEES_MAX,
               budget_s: float | None = None, arret: int | None = None) -> dict:
    """Compare le rendu de deux PDF page à page, jusqu'à `pages_max` pages ou
    `budget_s` secondes (au moins une page). `arret` : s'arrêter après ce nombre de
    pages, prises dans le même ordre.

    Retourne {'ecart_moyen': float, 'ecart_tuile': float, 'page': int,
    'pages_verifiees': int, 'pages_total': int} — les pires valeurs
    observées et la page (1-indexée) du pire écart de tuile.
    """
    import pypdfium2

    pdf_avant = pypdfium2.PdfDocument(str(avant))
    pdf_apres = pypdfium2.PdfDocument(str(apres))
    try:
        total = min(len(pdf_avant), len(pdf_apres))
        echelle = DPI_RENDU / 72
        resultat = {
            "ecart_moyen": 0.0, "ecart_tuile": 0.0, "page": None,
            "pages_verifiees": 0, "pages_total": total,
        }
        fin = time.monotonic() + budget_s if budget_s else None
        for index in _ordre(total, pages_max):
            if fin and resultat["pages_verifiees"] and time.monotonic() > fin:
                break
            if arret is not None and resultat["pages_verifiees"] >= max(1, arret):
                break
            rendu_avant = pdf_avant[index].render(scale=echelle).to_pil().convert("RGB")
            rendu_apres = pdf_apres[index].render(scale=echelle).to_pil().convert("RGB")
            moyen, tuile = _ecarts_page(rendu_avant, rendu_apres)
            resultat["pages_verifiees"] += 1
            resultat["ecart_moyen"] = max(resultat["ecart_moyen"], moyen)
            if tuile > resultat["ecart_tuile"]:
                resultat["ecart_tuile"] = tuile
                resultat["page"] = index + 1
        return resultat
    finally:
        pdf_avant.close()
        pdf_apres.close()


def comparer_livrable(avant: Path, apres: Path) -> dict | None:
    """`pire_ecart` sur le fichier livré, ou None si la mesure n'a pas abouti."""
    return executer(pire_ecart, (avant, apres, PAGES_FINALES_MAX, BUDGET_FINAL_S), _DELAI_FINAL_S)


def recomparer(avant: Path, apres: Path, pages: int | None, delai_s: float) -> dict | None:
    """La même comparaison, sur les `pages` mêmes pages : le résultat ne dépend pas
    de la vitesse de la machine."""
    return executer(pire_ecart, (avant, apres, PAGES_FINALES_MAX, None, pages), delai_s)
