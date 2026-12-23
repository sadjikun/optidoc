"""Worker de parsing confiné — le seul endroit où un document est ouvert.

Tout le parsing de fichiers hostiles avec des décodeurs natifs (pikepdf/libqpdf,
Pillow, libheif, pypdfium2, img2pdf) est exécuté ICI, dans un sous-processus
distinct du serveur HTTP, invoqué par requête : `python -m app.worker.enfant …`.

Ce que ce processus séparé apporte, sans coopération de l'hôte :
- **borne mur réelle** sur TOUT le traitement natif — le parent tue le worker
  au délai ;
- **isolation des crashs** — une corruption mémoire qui fait planter un décodeur
  tue le worker, pas le serveur : le service reste debout ;
- **rlimits** CPU/mémoire/taille de sortie posées par le worker sur lui-même ;
- **fraîcheur** — mémoire vierge à chaque fichier (un processus par requête).

Il ne coupe PAS le réseau : c'est le rôle du conteneur worker
(`network_mode: none`, voir docker-compose.yml).

Protocole avec le parent (aucun objet natif ne traverse la frontière) : le
worker écrit un `resultat.json` typé et un code retour.
- statut "ok"      + rapport (métadonnées)     → 200
- statut "refus"   (fichier invalide/illisible) → 422
- statut "plafond" (limite d'ingestion franchie)→ 413
- statut "erreur"  / crash / kill               → 500 (détail journalisé, jamais
                                                  renvoyé au client)
"""

from __future__ import annotations

import argparse
import filecmp
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path

from ..commun import limites
from ..commun.erreurs import Refus


def _appliquer_confinement() -> None:
    """Pose des limites de ressources sur le worker lui-même (best-effort).

    N'échoue jamais : là où l'OS refuse ou ne connaît pas une limite (macOS de
    dev, conteneur restreint), on continue — c'est de la défense en profondeur
    DERRIÈRE la borne mur (le parent, lui, tue toujours au délai)."""
    try:
        import resource
    except ImportError:
        return  # plateforme sans rlimits (best-effort assumé)

    for ressource, plafond in (
        (resource.RLIMIT_AS, limites.MEMOIRE_MAX_OCTETS),
        (resource.RLIMIT_CPU, limites.CPU_MAX_S),
        (resource.RLIMIT_FSIZE, limites.SORTIE_MAX_OCTETS),
    ):
        try:
            _, dur = resource.getrlimit(ressource)
            nouveau = plafond if dur == resource.RLIM_INFINITY else min(plafond, dur)
            resource.setrlimit(ressource, (nouveau, dur))
        except (ValueError, OSError):
            pass

    # Linux : interdire l'acquisition de nouveaux privilèges (exigé aussi par le
    # filtre seccomp ; sur les autres OS, sans objet).
    if sys.platform.startswith("linux"):
        try:
            # Mémoire du conteneur épuisée : le noyau doit tuer CE document,
            # jamais le superviseur (qui ferait tomber tout le service).
            Path("/proc/self/oom_score_adj").write_text("1000")
        except OSError:
            pass
        try:
            import ctypes

            PR_SET_NO_NEW_PRIVS = 38
            ctypes.CDLL("libc.so.6", use_errno=True).prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
        except Exception:
            pass


#: Chemin d'un dossier de requête (spool ou temporaire) : une bibliothèque le
#: cite volontiers dans ses messages (« cannot identify image file '/spool/…' »).
_CHEMIN_INTERNE = re.compile(r"""['"]?/[^\s'"]*optidoc-req-[^/\s'"]+/([^\s'"]*)['"]?""")


def _sans_chemin(message: str) -> str:
    """Retire les chemins internes d'un message destiné au client : seul le nom
    du fichier de travail reste (aucune topologie du serveur divulguée)."""
    return _CHEMIN_INTERNE.sub(lambda m: m.group(1) or "fichier", message)


def _ecrire_resultat(chemin: Path, charge: dict) -> None:
    chemin.write_text(json.dumps(charge, ensure_ascii=True), encoding="ascii")


def _reparer_si_necessaire(sortie: Path, rapport) -> bool:
    """Rend la sortie lisible SANS mode de récupération, ou explique pourquoi pas.

    Un PDF réel à la table des références (xref) abîmée mais récupérable est
    courant ; quand le moteur le rend « intact », la sortie EST ce fichier abîmé.
    Le refuser contredirait le principe « un PDF rendable ressort toujours » et
    accuserait à tort notre traitement. Une passerelle de normalisation répare :
    on réécrit la structure (pikepdf reconstruit la xref) et on le signale.

    Exception : un document signé ne se réécrit jamais (signature invalidée) —
    livré intact, signalé, contrôlé en mode récupération. Retourne True si le
    contrôle final doit tolérer la récupération (cas signé uniquement)."""
    import pikepdf
    from ..moteur import signature

    try:
        with pikepdf.open(sortie, attempt_recovery=False):
            return False
    except pikepdf.PdfError:
        pass
    try:
        with pikepdf.open(sortie) as pdf:  # récupération (reconstruction de la xref)
            if signature.document_signe(pdf, sortie):
                rapport.controles["structure"] = "RECOVERABLE_SIGNED"
                rapport.avertissements.append(
                    "structure du PDF abîmée (récupérable) — document signé livré "
                    "intact, non réparé (la réparation invaliderait la signature)"
                )
                return True
            repare = sortie.with_name("repare.pdf")
            pdf.save(repare)
    except pikepdf.PdfError as exc:
        raise Refus("PDF irrécupérable", "DOCUMENT_ILLISIBLE") from exc
    repare.replace(sortie)
    rapport.noter("REPARATION", "APPLIED")
    rapport.controles["structure"] = "REPAIRED"
    rapport.avertissements.append(
        "structure du PDF réparée (table des références reconstruite)"
    )
    return False


def _decrire_signatures(sortie: Path) -> list[dict]:
    import pikepdf
    from ..moteur import signature

    try:
        with pikepdf.open(sortie) as pdf:
            return signature.decrire(pdf, sortie)
    except Exception:  # information seulement : ne fait jamais échouer un document
        return []


def noter_contenu(mesure: dict | None, rapport) -> None:
    """Le fichier LIVRÉ dit-il la même chose ? Un chiffre changé ne se voit pas
    à la comparaison d'aspect. Écart ou échec : signalé, et la pièce part en revue."""
    if mesure is None:
        rapport.controles["contenu"] = "UNAVAILABLE"
        rapport.avertissements.append("texte et formulaires non comparés à l'original")
        return
    rapport.controles["contenu_caracteres_compares"] = mesure["caracteres"]
    rapport.controles["contenu"] = "DIFFERENT" if mesure["ecarts"] else "PASSED"
    if mesure["ecarts"]:
        rapport.avertissements.append(
            "contenu différent de l'original : " + ", ".join(mesure["ecarts"]))


def noter_rendu(mesure: dict | None, rapport) -> None:
    from ..moteur import rendu

    if mesure is None or not mesure["pages_verifiees"]:
        rapport.controles["rendu"] = "UNAVAILABLE"
        rapport.avertissements.append(
            "aspect du document livré non comparé à l'original : affichage impossible")
        return
    rapport.controles["rendu_pages_comparees"] = mesure["pages_verifiees"]
    if mesure["ecart_tuile"] > rendu.SEUIL_ECART_TUILE:
        rapport.controles["rendu"] = "DIFFERENT"
        rapport.avertissements.append(
            f"le document livré ne ressemble pas à l'original (page {mesure['page']})")
    elif mesure["pages_verifiees"] < rapport.pages:
        # Aucun écart vu, mais tout n'a pas été regardé : pas une réussite.
        rapport.controles["rendu"] = "PARTIAL"
    else:
        rapport.controles["rendu"] = "PASSED"


def controler_rendu(reference: Path, sortie: Path, rapport) -> None:
    """Le fichier LIVRÉ ressemble-t-il au fichier reçu ?

    Le moteur compare déjà ses candidats, mais la réparation, le PDF/A et le
    désarmement réécrivent encore après lui. On ne refuse pas le document : on
    dit ce qui a été constaté, et la décision passe en revue."""
    if filecmp.cmp(reference, sortie, shallow=False):
        rapport.controles["rendu"] = rapport.controles["contenu"] = "IDENTICAL"
        return
    from ..moteur import contenu, rendu

    noter_contenu(contenu.comparer_livrable(reference, sortie), rapport)
    noter_rendu(rendu.comparer_livrable(reference, sortie), rapport)


def controler_sortie(sortie, rapport, *, pdfa: bool = False, recuperation: bool = False):
    """Contrôle le livrable après la dernière écriture, dans le processus isolé."""
    import pikepdf

    try:
        with pikepdf.open(sortie, attempt_recovery=recuperation) as pdf:
            if not rapport.pages or len(pdf.pages) != rapport.pages:
                raise Refus("pagination finale incohérente", "CONTROLE_SORTIE_ECHOUE")
            rapport.controles["pagination"] = "PASSED"
            if pdfa:
                # Constaté sur le livrable, pas déduit du chemin de code :
                # déclaration seulement (la conformité n'est pas certifiée ici).
                with pdf.open_metadata() as meta:
                    declare = meta.get("pdfaid:part") is not None
                rapport.controles["pdfa"] = "DECLARED" if declare else "NOT_APPLIED"
            if rapport.desarmement and rapport.desarmement["applique"]:
                # Juge indépendant du désarmement : autre bibliothèque, autre
                # méthode. Rejouer les mêmes fonctions répéterait leurs oublis.
                from ..moteur import controle_actif

                if restants := controle_actif.inspecter(sortie):
                    raise Refus(
                        "désarmement final incomplet : " + ", ".join(restants),
                        "CONTROLE_SORTIE_ECHOUE",
                    )
                rapport.controles["contenu_cible"] = "PASSED"
            elif rapport.desarmement:
                # Signé, donc livré tel quel : dire ce qu'il contient. Sans cela,
                # une signature (vraie ou imitée) cacherait un script au relecteur.
                from ..moteur import controle_actif

                try:
                    rapport.desarmement["restant"] = controle_actif.inspecter(sortie)
                except Refus:
                    rapport.desarmement["restant"] = ["contenu impossible à inspecter"]
    except pikepdf.PdfError as exc:
        raise Refus("PDF final illisible", "CONTROLE_SORTIE_ECHOUE") from exc


def _traiter(operation: str, entree: Path, sortie: Path, pdfa: bool, taille_cible, desarmer: bool):
    """Aiguille vers le geste demandé, puis désarme la sortie si demandé.

    Les décodeurs sont importés ici (pas au module) : le
    confinement est posé avant de les charger et avant d'ouvrir le moindre
    fichier. L'invariant tenu : aucun fichier n'est lu avant le confinement. Le désarmement est une passe
    FINALE sur la sortie produite : il peut lever (fail-closed sur un fichier
    qu'on ne sait pas désarmer sûrement) → refus 422, jamais de livrable qui se
    prétend désarmé à tort."""
    from ..moteur.conversion import convertir_en_pdf
    from ..moteur.compression import compresser

    debut = time.monotonic()
    reference = entree  # ce à quoi le livrable doit ressembler
    if operation == "compresser":
        rapport = compresser(entree, sortie, taille_cible, pdfa=pdfa)
    elif operation == "convertir":
        rapport = convertir_en_pdf(entree, sortie, pdfa=pdfa)
    elif operation == "normaliser_image":
        # Passerelle : une image doit ressortir OPTIMISÉE, pas seulement
        # enveloppée (une photo de 12 Mo restait à 12 Mo). Conversion fidèle,
        # puis le moteur de compression adaptatif (plancher de lisibilité,
        # garde-fou de taille, PDF/A-2b pour un document sans police).
        # Gardé jusqu'au contrôle du rendu : pdfium n'ouvre pas une image.
        reference = intermediaire = sortie.with_name("converti.pdf")
        conversion = convertir_en_pdf(entree, intermediaire)
        rapport = compresser(intermediaire, sortie, taille_cible, pdfa=pdfa)
        rapport.fichier = entree.name
        rapport.taille_avant = entree.stat().st_size
        rapport.transformations = conversion.transformations + rapport.transformations
        rapport.avertissements = conversion.avertissements + rapport.avertissements
    else:
        raise ValueError(f"opération inconnue : {operation}")

    transforme = time.monotonic()
    # Avant le désarmement : il réécrit le fichier, et la réparation passerait inaperçue.
    recuperation = _reparer_si_necessaire(sortie, rapport)
    if operation == "compresser":
        rapport.signatures = _decrire_signatures(sortie)
    if desarmer:
        from ..moteur import desarmement

        rapport.desarmement = desarmement.desarmer_fichier(sortie)
        if rapport.desarmement["applique"]:
            rapport.noter("DESARMEMENT", "APPLIED")
        else:
            rapport.document_signe = True
            rapport.noter("DESARMEMENT", "NOT_APPLIED", raison="SIGNED_DOCUMENT")
    inspecte = time.monotonic()
    controler_sortie(sortie, rapport, pdfa=pdfa, recuperation=recuperation)
    controle = time.monotonic()
    if operation != "convertir":
        controler_rendu(reference, sortie, rapport)
    if reference != entree:
        reference.unlink(missing_ok=True)
    rapport.taille_apres = sortie.stat().st_size
    fin = time.monotonic()
    rapport.duree_s = fin - debut
    rapport.timings_ms = {
        "transformation": round((transforme - debut) * 1000, 2),
        "desarmement": round((inspecte - transforme) * 1000, 2),
        "verification_finale": round((controle - inspecte) * 1000, 2),
        "comparaison_rendu": round((fin - controle) * 1000, 2),
        "traitement": round(rapport.duree_s * 1000, 2),
    }
    return rapport


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(prog="app.worker.enfant", add_help=True)
    analyseur.add_argument("operation", choices=("compresser", "convertir", "normaliser_image"))
    analyseur.add_argument("entree")
    analyseur.add_argument("sortie")
    analyseur.add_argument("resultat")
    analyseur.add_argument("--pdfa", action="store_true")
    analyseur.add_argument("--desarmer", action="store_true")
    analyseur.add_argument("--taille-cible", type=float, default=None)
    args = analyseur.parse_args(argv)

    _appliquer_confinement()
    if os.environ.get("OPTIDOC_LANDLOCK") == "1":
        from .isolation import confiner
        confiner(Path(args.entree).parent)

    resultat = Path(args.resultat)
    try:
        rapport = _traiter(
            args.operation, Path(args.entree), Path(args.sortie),
            args.pdfa, args.taille_cible, args.desarmer,
        )
    except limites.LimiteDepassee as erreur:
        _ecrire_resultat(resultat, {"statut": "plafond", "message": _sans_chemin(str(erreur))})
        return 0
    except MemoryError:  # RLIMIT_AS : le document se déploie au-delà du plafond
        _ecrire_resultat(resultat, {"statut": "plafond", "message":
                                    "document trop lourd une fois décompressé"})
        return 0
    except ValueError as erreur:  # fichier refusé (format, chiffré, illisible, pages…)
        _ecrire_resultat(resultat, {"statut": "refus", "message": _sans_chemin(str(erreur)),
                                     "code": getattr(erreur, "code", "DOCUMENT_REFUSE")})
        return 0
    except Exception as erreur:
        # Détail (type + trace) vers stderr → capturé et journalisé par le parent,
        # jamais renvoyé au client (divulgation). Le parent rend un 500.
        _ecrire_resultat(resultat, {"statut": "erreur", "type": type(erreur).__name__})
        traceback.print_exc()
        return 1

    rapport.avertissements = [_sans_chemin(a) for a in rapport.avertissements]
    _ecrire_resultat(resultat, {"statut": "ok", "rapport": rapport.resume()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
