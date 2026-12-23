"""Moteur de compression adaptative — cœur d'OptiDoc.

Principe : le moteur analyse le document AVANT d'agir,
puis compresse au maximum tant que la lisibilité reste au-dessus d'un plancher.
L'éventuelle taille cible n'est PAS l'objectif : c'est un garde-fou qui autorise,
exceptionnellement et avec avertissement, à descendre sous le plancher.

Règles de robustesse :
- un fichier déjà optimisé ressort intact (jamais de dégradation sans gain réel) ;
- le résultat est toujours vérifié (plus petit que l'entrée, même nombre de pages) ;
- tout se passe dans un répertoire temporaire purgé immédiatement (stateless).
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from ..commun.qpdf import QPDF
from .analyse import analyser
from .archivage import (
    conformiser_pdfa2b,
    motif_non_conformisable,
    pdfa_declaree,
    retirer_marqueur_pdfa,
)
from .rapport import Rapport
from .verification import non_verifiables, relever_empreinte, verifier, verifier_rendu

#: Résolution (dpi) sous laquelle la lisibilité d'un scan est considérée menacée.
#: C'est un paramètre du moteur, jamais exposé à l'utilisateur final.
PLANCHER_LISIBILITE_DPI = 150

#: Paliers autorisés SOUS le plancher, uniquement pour atteindre une taille cible,
#: chacun déclenchant un avertissement. En dessous de 100 dpi, on refuse.
PALIERS_DEGRADES = [120, 100]

#: Marge autour du plancher : à moins de 10 % au-dessus, sous-échantillonner
#: n'apporte rien de significatif.
MARGE_SANS_ACTION = 1.10

#: Gain relatif minimal pour qu'un traitement vaille la peine ; sinon l'original
#: est rendu intact.
GAIN_MINIMAL = 0.05

DELAI_MAX_S = 300  # garde-fou par appel externe

#: Quand la passe images suffit déjà, la version sans perte n'est qu'un essai : elle
#: gagne rarement, et peut durer plus que tout le reste sur un gros scan. L'attendre
#: ferait dépasser le délai du worker à une pièce déjà prête.
DELAI_ESSAI_S = 2


def _executer(commande: list[str], codes_acceptes: tuple[int, ...] = (0,),
              delai_s: float = DELAI_MAX_S) -> None:
    resultat = subprocess.run(
        commande, capture_output=True, text=True, timeout=delai_s
    )
    if resultat.returncode not in codes_acceptes:
        outil = Path(commande[0]).name
        detail = (resultat.stderr or resultat.stdout).strip()[-400:]
        raise RuntimeError(f"{outil} a échoué (code {resultat.returncode}) : {detail}")


def _sous_echantillonner(entree: Path, sortie: Path, dpi: int, placements=None) -> dict:
    """Passe images : sous-échantillonnage + ré-encodage JPEG maîtrisé.

    Retourne les statistiques du backend (images remplacées/protégées/en échec)."""
    from . import images

    return images.sous_echantillonner(entree, sortie, dpi, placements)


def _optimiser_sans_perte(entree: Path, sortie: Path, delai_s: float = DELAI_MAX_S) -> None:
    # code 3 = « succès avec avertissements » : qpdf a écrit une sortie
    # exploitable malgré des irrégularités du fichier source (fréquent sur des
    # PDF réels) — la vérification d'intégrité tranchera, pas le code retour
    _executer([
        QPDF,
        "--compress-streams=y",
        "--object-streams=generate",
        "--recompress-flate",
        str(entree),
        str(sortie),
    ], codes_acceptes=(0, 3), delai_s=delai_s)


@dataclass(frozen=True)
class Tentative:
    """Un candidat à la livraison et tout ce que le rapport en dirait.

    Rejeter une tentative rejette aussi sa méthode, son dpi et ses
    avertissements : le rapport ne peut décrire que le fichier livré."""

    chemin: Path
    #: Code de `contrat.Transformation.methode`.
    methode: str
    dpi_final: int | None
    avertissements: tuple[str, ...] = ()
    #: Statistiques de la passe images ; None si aucun pixel n'a été touché.
    images: dict | None = None

    @property
    def taille(self) -> int:
        return self.chemin.stat().st_size


@dataclass(frozen=True)
class _Contexte:
    """Ce que toutes les étapes lisent, et qu'aucune ne remplace.

    `rapport` ne reçoit ici que des constats vrais quelle que soit l'issue
    (« telle passe a échoué ») ; le reste appartient à la tentative."""

    entree: Path
    dossier: Path
    rapport: Rapport
    empreinte: dict
    placements: list

    @property
    def dpi(self) -> int | None:
        return self.rapport.dpi_effectif

    def signaler(self, message: str) -> None:
        self.rapport.avertissements.append(message)

    def gain_suffisant(self, tentative: Tentative) -> bool:
        return tentative.taille < self.rapport.taille_avant * (1 - GAIN_MINIMAL)

    def passe_sous_la_cible(self, tentative: Tentative, taille_cible_mo: float | None) -> bool:
        """Un petit gain compte s'il fait tenir la taille demandée : rendre
        l'original le ferait dépasser."""
        return bool(taille_cible_mo) and (
            tentative.taille <= taille_cible_mo * 1_000_000 < self.rapport.taille_avant)


# ------------------------------------------------------------------ tentatives


def _tenter_images(ctx: _Contexte) -> Tentative | None:
    """La passe images est toujours tentée : au-dessus du plancher elle
    sous-échantillonne ; en dessous (seuil 1.0 non franchi) elle se contente
    de ré-encoder les images en JPEG maîtrisé — décisif sur les PDF aux
    images Flate non compressées (CNI : −94 % à résolution identique)."""
    chemin = ctx.dossier / "traite.pdf"
    try:
        images = _sous_echantillonner(ctx.entree, chemin, PLANCHER_LISIBILITE_DPI, ctx.placements)
    except Exception as erreur:
        ctx.signaler(f"passe images inapplicable ({str(erreur)[:160]})")
        return None
    if ctx.dpi is None or ctx.dpi <= PLANCHER_LISIBILITE_DPI * MARGE_SANS_ACTION:
        return Tentative(chemin, "RECOMPRESSED", ctx.dpi, images=images)
    return Tentative(chemin, "DOWNSAMPLED", PLANCHER_LISIBILITE_DPI, images=images)


def _sans_perte(ctx: _Contexte, delai_s: float = DELAI_MAX_S) -> Tentative:
    chemin = ctx.dossier / "sans_perte.pdf"
    _optimiser_sans_perte(ctx.entree, chemin, delai_s)
    return Tentative(chemin, "LOSSLESS", ctx.dpi)


def classer(tentatives: list[Tentative]) -> list[Tentative]:
    """De la plus légère à la plus lourde ; à poids égal, celle sans perte d'abord.

    Livrer la première qui passe la vérification garantit qu'aucune autre, fidèle,
    n'est à la fois plus légère et au moins aussi bonne."""
    return sorted(tentatives, key=lambda t: (t.taille, t.images is not None))


def _verifier_candidat(ctx: _Contexte, tentative: Tentative) -> None:
    """Lève si le candidat ne préserve pas le document (structure, puis rendu)."""
    verifier(ctx.empreinte, tentative.chemin)
    if tentative.images is not None:  # la passe images a touché des pixels
        verifier_rendu(ctx.entree, tentative.chemin)


def _premiere_fidele(ctx: _Contexte, tentatives: list[Tentative]) -> Tentative | None:
    for tentative in classer(tentatives):
        try:
            _verifier_candidat(ctx, tentative)
            return tentative
        except Exception as erreur:
            ctx.signaler(f"vérification d'intégrité échouée ({str(erreur)[:200]}) — "
                         "version écartée")
    return None


def _meilleure_tentative(ctx: _Contexte) -> Tentative | None:
    """La plus légère qui préserve le document. Le gain ne vaut rien si le contenu souffre.

    La version sans perte est toujours essayée : elle gagne parfois sur la passe
    images, et livre alors les images d'origine. Un essai court si la passe images
    suffit déjà ; tout le temps nécessaire si elle est la seule issue."""
    images = _tenter_images(ctx)
    if images is not None and ctx.gain_suffisant(images):
        tentatives, sans_perte_essaye = [images], True
        try:
            tentatives.append(_sans_perte(ctx, DELAI_ESSAI_S))
        except Exception:  # trop long ou impossible : repris plus bas s'il devient nécessaire
            sans_perte_essaye = False
        retenue = _premiere_fidele(ctx, tentatives)
        if retenue is not None or sans_perte_essaye:
            return retenue
        images = None  # écartée : ne pas la revérifier
    tentatives = [images] if images is not None else []
    try:
        tentatives.append(_sans_perte(ctx))
    except Exception as erreur:
        ctx.signaler(f"optimisation sans perte inapplicable ({str(erreur)[:160]})")
    return _premiere_fidele(ctx, tentatives)


def _viser_taille(ctx: _Contexte, base: Tentative, taille_cible_mo: float) -> Tentative:
    """Taille cible = garde-fou, pas objectif. `base` est déjà vérifiée.

    On ne descend sous le plancher que si cela fait tenir la cible : à défaut,
    livrer 100 dpi ferait perdre en lisibilité un document qui resterait trop
    gros. Du plus lisible au moins lisible : le premier palier valide est le bon."""
    cible = int(min(taille_cible_mo * 1_000_000, 1e15))  # 1e308 Mo déborde en infini
    if base.taille <= cible:
        return base
    for palier in PALIERS_DEGRADES:
        if ctx.dpi is not None and ctx.dpi <= palier:
            continue  # inutile de « réduire » vers un palier déjà dépassé
        chemin = ctx.dossier / f"palier_{palier}.pdf"
        try:
            images = _sous_echantillonner(ctx.entree, chemin, palier, ctx.placements)
            candidat = Tentative(
                chemin, "DOWNSAMPLED_DEGRADED", palier,
                (f"qualité réduite à {palier} dpi pour viser {taille_cible_mo} Mo",), images)
            if candidat.taille > cible:
                continue
            _verifier_candidat(ctx, candidat)
        except Exception as erreur:
            ctx.signaler(f"palier {palier} dpi écarté ({str(erreur)[:160]})")
            continue
        return candidat
    ctx.signaler(
        f"cible {taille_cible_mo} Mo inatteignable sans sacrifier la lisibilité "
        f"(minimum tenté : {PALIERS_DEGRADES[-1]} dpi) — version la plus lisible livrée ; "
        "envisager de découper le document"
    )
    return base


# ------------------------------------------------------------------ archivage


def _archivable(entree: Path, rapport: Rapport) -> bool:
    motif = motif_non_conformisable(entree)
    if motif is not None:
        rapport.avertissements.append(
            f"sortie non archivable : {motif} — livrée sans marqueur PDF/A"
        )
    return motif is None


def _retirer_declaration(chemin: Path, niveau: str) -> str:
    """Un candidat modifié n'est plus conforme PDF/A : retirer la déclaration
    plutôt que de livrer un document qui ment sur sa conformité.
    Rend l'avertissement à émettre SI ce candidat est livré sans être reconformisé."""
    try:
        retirer_marqueur_pdfa(chemin)
        return (
            f"document déclaré PDF/A-{niveau} : la compression rompt la "
            "conformité — marqueur d'archivage retiré de la copie produite "
            "(l'original n'est pas affecté)"
        )
    except Exception:
        return (
            f"document déclaré PDF/A-{niveau} : la compression rompt la "
            "conformité et le marqueur n'a pas pu être retiré — "
            "NE PAS archiver cette copie"
        )


def _conformiser(sortie: Path, empreinte: dict, rapport: Rapport) -> bool:
    """Conformise PDF/A-2b la sortie déjà écrite, via un fichier voisin
    remplacé atomiquement — en cas d'échec, la sortie normale est livrée
    telle quelle avec avertissement (jamais de marqueur douteux)."""
    temporaire = sortie.with_name(sortie.name + ".pdfa")
    try:
        conformiser_pdfa2b(sortie, temporaire)
        verifier(empreinte, temporaire)
        temporaire.replace(sortie)
        rapport.noter("PDFA", "APPLIED", "PDFA_2B")
        return True
    except Exception as erreur:
        temporaire.unlink(missing_ok=True)
        rapport.avertissements.append(
            f"conformisation PDF/A-2b échouée ({str(erreur)[:160]}) — "
            "sortie livrée sans nouveau marqueur d'archivage"
        )
        rapport.noter("PDFA", "NOT_APPLIED", raison="FAILED")
        return False


# ------------------------------------------------------------------ déroulé


def _choisir(ctx: _Contexte, taille_cible_mo: float | None) -> Tentative | None:
    """Essayer, vérifier, viser la taille. None = rien de fiable à livrer."""
    tentative = _meilleure_tentative(ctx)
    if tentative is not None and taille_cible_mo:
        tentative = _viser_taille(ctx, tentative, taille_cible_mo)
    images = (tentative.images if tentative else None) or {}
    if images.get("protegees"):
        ctx.signaler(f"{images['protegees']} image(s) laissée(s) intacte(s) par prudence "
                     "(transparence ou noir & blanc 1 bit)")
    if images.get("echecs"):
        ctx.signaler(f"{images['echecs']} image(s) illisible(s) ignorée(s)")
    return tentative


def compresser(
    entree: Path,
    sortie: Path,
    taille_cible_mo: float | None = None,
    pdfa: bool = False,
) -> Rapport:
    """Compression adaptative : maximum de gain, lisibilité ET fidélité préservées.

    - document signé électroniquement → rendu intact d'office (une recompression
      invaliderait la signature) ;
    - document déclaré PDF/A → compressé quand même (la copie sert à la
      transmission, l'original archivé n'est pas affecté) mais le marqueur
      d'archivage est retiré de la sortie, avec avertissement — jamais de
      « document menteur » qui prétend une conformité rompue ; s'il ressort
      intact, le marqueur reste ;
    - `pdfa=True` (sortie destinée à l'archivage SAE/GED) : le livrable est
      conformisé PDF/A-2b (OutputIntent sRGB + marqueur XMP, `archivage.py`)
      quand c'est sûr — documents sans police, la famille scan/KYC. Hors périmètre (polices, signé) → sortie normale
      avec avertissement motivé, jamais de marqueur sans conformité plausible ;
    - résolution effective > plancher → sous-échantillonnage au plancher (150 dpi) ;
    - résolution déjà ≤ plancher → recompression des images à résolution conservée
      (Flate → JPEG maîtrisé) ;
    - une version sans perte est toujours essayée : la plus légère des deux qui
      préserve le document est retenue ;
    - taille cible fournie et non atteinte → paliers dégradés (120 puis 100 dpi,
      jamais en dessous) : le premier qui tient la cible, signalé ; si aucun ne la
      tient, la version à 150 dpi (inutile de perdre en lisibilité pour rien) ;
    - le candidat retenu doit préserver les invariants du document (pages, boîtes,
      texte, formulaires, signets, annotations) ET ressembler visuellement à
      l'original (vérification perceptuelle de rendu) — sinon repli ;
    - gain final < 5 % → l'original ressort intact.

    Mode dégradé plutôt qu'échec : un PDF accepté par l'analyse ressort toujours,
    au pire intact avec avertissements — jamais d'erreur pour un fichier rendable.
    """
    depart = time.monotonic()
    rapport = Rapport(fichier=entree.name, taille_avant=entree.stat().st_size)
    # Identifiants PDF valides uniquement pour cet original et ses passes.
    placements = []
    rapport.pages, rapport.dpi_effectif, rapport.avertissements, signe = analyser(
        entree, placements=placements
    )

    rapport.document_signe = signe
    if signe:
        rapport.avertissements.append(
            "signature électronique détectée : toute recompression l'invaliderait"
        )
        if pdfa:
            rapport.avertissements.append(
                "conformisation PDF/A impossible sans invalider la signature — "
                "sortie livrée sans marqueur d'archivage"
            )
        shutil.copyfile(entree, sortie)
        rapport.noter("COMPRESSION", "NOT_APPLIED", raison="SIGNED_DOCUMENT")
        if pdfa:
            rapport.noter("PDFA", "NOT_APPLIED", raison="SIGNED_DOCUMENT")
        rapport.dpi_final = rapport.dpi_effectif
        rapport.taille_apres = rapport.taille_avant
        rapport.duree_s = time.monotonic() - depart
        return rapport

    niveau_declare = pdfa_declaree(entree)
    empreinte = relever_empreinte(entree)
    if illisibles := non_verifiables(empreinte):
        rapport.avertissements.append(
            "non vérifiable après compression, car illisible dans l'original : "
            + ", ".join(illisibles))
    conformisable = pdfa and _archivable(entree, rapport)
    avertissement_pdfa = None

    with tempfile.TemporaryDirectory(prefix="optidoc-") as tmp:
        ctx = _Contexte(entree, Path(tmp), rapport, empreinte, placements)
        tentative = _choisir(ctx, taille_cible_mo)
        raison = "NO_RELIABLE_RESULT"
        if tentative is not None:
            # AVANT le contrôle de gain : la taille comparée est celle du livrable.
            if niveau_declare:
                avertissement_pdfa = _retirer_declaration(tentative.chemin, niveau_declare)
            if not (ctx.gain_suffisant(tentative)
                    or ctx.passe_sous_la_cible(tentative, taille_cible_mo)):
                tentative = None
                raison = "INSUFFICIENT_GAIN"
        if tentative is None:  # l'original reste conforme, marqueur compris
            avertissement_pdfa = None
            rapport.noter("COMPRESSION", "NOT_RETAINED", raison=raison)
            tentative = Tentative(entree, "", rapport.dpi_effectif)
        else:
            rapport.noter("COMPRESSION", "APPLIED", tentative.methode)
        shutil.copyfile(tentative.chemin, sortie)

    rapport.dpi_final = tentative.dpi_final
    rapport.avertissements.extend(tentative.avertissements)
    if pdfa and not conformisable:
        rapport.noter("PDFA", "NOT_APPLIED", raison="OUT_OF_SCOPE")
    conformise = conformisable and _conformiser(sortie, empreinte, rapport)
    if avertissement_pdfa and not conformise:
        rapport.avertissements.append(avertissement_pdfa)
    rapport.taille_apres = sortie.stat().st_size
    rapport.duree_s = time.monotonic() - depart
    return rapport
