"""Conversion d'images en PDF — JPG, PNG ou HEIC.

Principes (mêmes que le moteur de compression) :
- stateless : un fichier entrant, un fichier sortant, rien d'autre ;
- fidélité d'abord : JPEG et PNG sont ENVELOPPÉS sans ré-encodage
  (img2pdf recopie les octets ; aucune génération de perte). La compression
  est un geste séparé (/compresser) — jamais implicite ;
- HEIC/HEIF : transcodage JPEG inévitable, le format PDF ne connaît pas le
  codec HEVC. Qualité 85 (quasi transparente sur photo) + orientation EXIF
  appliquée aux pixels. Les photos d'iPhone sont
  donc acceptées telles quelles ;
- page A4, orientée comme l'image, image ajustée aux proportions près.
  Les pixels ne sont jamais rééchantillonnés par la mise en page (placement
  vectoriel) — le dpi effectif résultant est rapporté ;
- option PDF/A-1b : sortie conforme ISO 19005-1
  validée veraPDF — OutputIntent sRGB (profil ICC v2 sRGB2014 du consortium,
  librement redistribuable, embarqué dans app/moteur/data/) + marqueur XMP posés par
  img2pdf. PDF/A-1 exige des profils ICC v2 : une image qui embarque un profil
  v4 (smartphones) voit ses pixels convertis vers sRGB et le profil retiré —
  seul cas où un JPEG est ré-encodé (q85, signalé par avertissement).
"""

from __future__ import annotations

import io
import time
from pathlib import Path

import img2pdf
import pillow_heif
from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError

from ..commun import limites
from ..commun.erreurs import Refus
from ..commun.formats import FORMATS_ACCEPTES
from .rapport import Rapport

pillow_heif.register_heif_opener()

#: Profil ICC v2 de l'OutputIntent PDF/A (sRGB2014, consortium ICC —
#: redistribution libre). PDF/A-1 refuse les profils ICC v4.
PROFIL_SRGB = Path(__file__).parent / "data" / "sRGB2014.icc"

#: Qualité du transcodage JPEG des HEIC. Plus conservateur que la passe de
#: compression (q40) : convertir ne doit pas dégrader — compresser, si.
QUALITE_TRANSCODAGE = 85

_A4_PORTRAIT = (img2pdf.mm_to_pt(210), img2pdf.mm_to_pt(297))


#: Décodeurs ouverts aux fichiers reçus. Pillow en essaie une quarantaine quelle
#: que soit l'extension : un TIFF ou un DDS nommé `.jpg` atteignait le sien.
_DECODEURS = ("JPEG", "PNG", "HEIF")


def _ouvrir(chemin: Path) -> Image.Image:
    try:
        return Image.open(chemin, formats=_DECODEURS)
    except UnidentifiedImageError as erreur:
        raise Refus("image illisible : le contenu n'est ni un JPG, ni un PNG, ni un HEIC",
                    "DOCUMENT_ILLISIBLE") from erreur


def _lire_dimensions(chemin: Path) -> tuple[int, int]:
    with _ouvrir(chemin) as image:
        # Bombe de décompression : contrôler le nombre de pixels À L'EN-TÊTE,
        # avant exif_transpose qui, lui, décoderait les pixels. La
        # rotation ne change pas le nombre de pixels : le contrôle reste valide.
        limites.verifier_pixels(image.width, image.height)
        # les dimensions utiles sont celles APRÈS orientation EXIF
        image = ImageOps.exif_transpose(image)
        return image.width, image.height


def _normaliser_srgb(image: Image.Image, avertissements: list[str]) -> tuple[Image.Image, bool]:
    """Ramène l'image dans l'espace sRGB de l'OutputIntent PDF/A.

    Un profil ICC embarqué (souvent v4 sur photo de smartphone) violerait
    PDF/A-1 : les pixels sont convertis vers sRGB et le profil abandonné —
    l'image devient DeviceRGB, couvert par l'OutputIntent. Sans profil,
    rien n'est touché. Retourne (image, modifiée ?)."""
    profil = image.info.get("icc_profile")
    if profil:
        try:
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            image = ImageCms.profileToProfile(
                image,
                ImageCms.ImageCmsProfile(io.BytesIO(profil)),
                ImageCms.createProfile("sRGB"),
            )
            image.info.pop("icc_profile", None)
            avertissements.append(
                "profil colorimétrique converti vers sRGB (exigence PDF/A)"
            )
            return image, True
        except Exception:
            # profil illisible : l'abandonner suffit (les octets d'image sont
            # ré-encodés sans lui) — signaler la nuance possible
            image.info.pop("icc_profile", None)
            avertissements.append(
                "profil colorimétrique illisible retiré (exigence PDF/A) : "
                "nuances de couleur possiblement affectées"
            )
            return image, True
    if image.mode == "CMYK":
        avertissements.append("image CMJN convertie en RVB (exigence PDF/A)")
        return image.convert("RGB"), True
    return image, False


def _preparer_octets(chemin: Path, avertissements: list[str], pdfa: bool = False) -> bytes:
    """Octets prêts pour img2pdf : recopie fidèle quand le PDF sait embarquer
    le format, transcodage contrôlé sinon. En mode PDF/A, les images portant
    un profil ICC sont normalisées sRGB (seul cas de ré-encodage d'un JPEG)."""
    suffixe = chemin.suffix.lower()

    if suffixe in (".heic", ".heif"):
        with _ouvrir(chemin) as image:
            if getattr(image, "n_frames", 1) > 1:
                avertissements.append(
                    "HEIC multi-images (rafale/live) : seule l'image principale est convertie"
                )
            image = ImageOps.exif_transpose(image)
            if pdfa:
                image, _ = _normaliser_srgb(image, avertissements)
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            tampon = io.BytesIO()
            image.save(tampon, format="JPEG", quality=QUALITE_TRANSCODAGE, optimize=True)
        avertissements.append(
            f"transcodage HEIC → JPEG (qualité {QUALITE_TRANSCODAGE}) : "
            "le format PDF ne supporte pas le codec HEVC"
        )
        return tampon.getvalue()

    if suffixe == ".png":
        with _ouvrir(chemin) as image:
            aplatir = image.mode in ("RGBA", "LA", "PA") or (
                image.mode == "P" and "transparency" in image.info
            )
            normalisee = False
            if pdfa:
                image, normalisee = _normaliser_srgb(image, avertissements)
            if aplatir:
                # img2pdf refuse l'alpha : aplatir sur fond blanc, sans perte
                image = image.convert("RGBA")
                fond = Image.new("RGB", image.size, (255, 255, 255))
                fond.paste(image, mask=image.getchannel("A"))
                image = fond
                avertissements.append("transparence PNG aplatie sur fond blanc")
            if aplatir or normalisee:
                tampon = io.BytesIO()
                image.save(tampon, format="PNG", optimize=True)  # sans perte
                return tampon.getvalue()
        return chemin.read_bytes()

    # JPEG : recopie telle quelle (img2pdf gère l'orientation EXIF via /Rotate),
    # SAUF si le mode PDF/A impose la normalisation sRGB → ré-encodage q85
    if pdfa:
        with _ouvrir(chemin) as image:
            if image.info.get("icc_profile") or image.mode == "CMYK":
                # les octets vont changer : appliquer l'EXIF aux pixels d'abord
                image = ImageOps.exif_transpose(image)
                image, _ = _normaliser_srgb(image, avertissements)
                tampon = io.BytesIO()
                image.save(tampon, format="JPEG", quality=QUALITE_TRANSCODAGE, optimize=True)
                avertissements.append(
                    f"JPEG ré-encodé (qualité {QUALITE_TRANSCODAGE}) pour la conformité PDF/A"
                )
                return tampon.getvalue()
    return chemin.read_bytes()


def convertir_en_pdf(entree: Path, sortie: Path, pdfa: bool = False) -> Rapport:
    """Convertit une image (JPG/PNG/HEIC) en PDF une page A4.

    `pdfa=True` produit un PDF/A-1b (ISO 19005-1, validé veraPDF) destiné à
    l'archivage SAE/GED : OutputIntent sRGB + marqueur XMP. Seule concession à
    la fidélité : un JPEG porteur d'un profil ICC est normalisé sRGB (signalé).

    Lève ValueError pour un format non accepté ou une image illisible —
    l'API le traduit en 422, comme pour le moteur de compression.
    """
    depart = time.monotonic()
    suffixe = entree.suffix.lower()
    if suffixe not in FORMATS_ACCEPTES:
        raise Refus(
            f"format non pris en charge : {suffixe or 'inconnu'} "
            f"(acceptés : {', '.join(sorted(FORMATS_ACCEPTES))})", "FORMAT_NON_PRIS_EN_CHARGE"
        )

    rapport = Rapport(fichier=entree.name, taille_avant=entree.stat().st_size, pages=1)

    try:
        largeur_px, hauteur_px = _lire_dimensions(entree)
        octets = _preparer_octets(entree, rapport.avertissements, pdfa=pdfa)
    except Image.DecompressionBombError as erreur:
        # Pillow attrape lui-même les images > 2× le plafond dès l'ouverture :
        # même verdict que notre contrôle d'en-tête → plafond (413), pas 422.
        raise limites.LimiteDepassee(
            "image trop volumineuse : dépasse le plafond de pixels autorisé"
        ) from erreur
    except (ValueError, limites.LimiteDepassee):
        raise  # refus de contenu (422) ou plafond dépassé (413) : garder le motif
    except Exception as erreur:
        raise Refus(f"image illisible : {erreur}", "DOCUMENT_ILLISIBLE") from erreur

    # A4 orienté comme l'image ; l'image est ajustée dedans, proportions
    # conservées, pixels intacts (placement vectoriel, pas de resize)
    page = _A4_PORTRAIT if hauteur_px >= largeur_px else _A4_PORTRAIT[::-1]
    try:
        sortie.write_bytes(
            img2pdf.convert(
                octets,
                layout_fun=img2pdf.get_layout_fun(page),
                pdfa=str(PROFIL_SRGB) if pdfa else None,
            )
        )
    except Exception as erreur:
        raise Refus(f"conversion en PDF impossible : {erreur}", "DOCUMENT_ILLISIBLE") from erreur

    # dpi effectif de l'image posée sur sa page (info du rapport, comme au
    # moteur) : l'ajustement aux proportions près est dicté par l'axe le plus
    # contraignant → échelle = min sur les deux axes, en points par pixel
    echelle = min(page[0] / largeur_px, page[1] / hauteur_px)
    rapport.dpi_effectif = round(72 / echelle)
    rapport.dpi_final = rapport.dpi_effectif
    rapport.noter("CONVERSION", "APPLIED", "PDFA_1B" if pdfa else "PDF")
    rapport.taille_apres = sortie.stat().st_size
    rapport.duree_s = time.monotonic() - depart
    return rapport
