"""Le rapport décrit-il ces deux fichiers ?

    python -m app.outils.verifier_rapport original recu.pdf rapport.json

Refait chaque constat à partir des fichiers, sans croire le rapport. Il ouvre des
documents peut-être hostiles : à lancer dans un conteneur sans réseau
(docs/integration.md). Sortie : 0 conforme, 1 écart, 2 vérification impossible."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

from ..api.decision import motifs_revue
from ..commun import contrat, limites
from ..moteur import a_part, signature
from ..moteur.conversion import convertir_en_pdf
from ..moteur.rapport import Rapport
from ..worker import enfant

#: Dit par le service, mais impossible à retrouver dans les fichiers.
NON_REFAITS = ("durées", "étapes suivies", "résolutions", "avertissements", "identité des signataires")


class Impossible(Exception):
    """La vérification ne peut pas être menée."""


def _abime(chemin: Path) -> bool:
    """Ce PDF ne s'ouvre-t-il qu'en reconstruisant sa structure ?"""
    import pikepdf

    try:
        with pikepdf.open(chemin, attempt_recovery=False):
            return False
    except pikepdf.PdfError:
        return True


def _pages_et_signature(chemin: Path) -> tuple[int, bool]:
    import pikepdf

    with pikepdf.open(chemin) as pdf:
        return len(pdf.pages), signature.document_signe(pdf, chemin)


def _refaire(original: Path, recu: Path, annonce: dict, dossier: Path) -> dict:
    """Les mêmes champs que le rapport, tirés des seuls fichiers. `annonce` ne sert
    qu'à savoir ce qui a été demandé (désarmement, PDF/A)."""
    est_pdf = original.suffix.lower() == ".pdf"
    reference = original
    if not est_pdf:
        reference = dossier / "converti.pdf"
        # À part : sur macOS, avoir ouvert un HEIC ici empêcherait la comparaison.
        if a_part.executer(convertir_en_pdf, (original, reference), limites.DELAI_WORKER_S) is None:
            raise Impossible("image impossible à convertir")
    pages, signe = _pages_et_signature(reference)
    avant, apres = original.read_bytes(), recu.read_bytes()
    demande = annonce.get("desarmement")
    constats = Rapport(fichier=original.name, pages=pages)
    if demande is not None:
        constats.desarmement = {"applique": not signe}
    structure = {}
    if _abime(recu):
        structure = {"structure": "RECOVERABLE_SIGNED" if signe else "ABIMEE"}
    elif annonce["controles"].get("structure") == "REPAIRED" and _abime(reference):
        structure = {"structure": "REPAIRED"}  # une compression a aussi pu réparer sans le dire
    enfant.controler_sortie(recu, constats, pdfa="pdfa" in annonce["controles"],
                            recuperation=structure.get("structure") == "RECOVERABLE_SIGNED")
    enfant.controler_rendu(reference, recu, constats)
    if not est_pdf and annonce["controles"].get("rendu") == "IDENTICAL" \
            and constats.controles["rendu"] == constats.controles["contenu"] == "PASSED":
        # La conversion porte sa date : refaite plus tard, elle ne redonne pas les
        # mêmes octets. L'aspect et le contenu, eux, viennent d'être comparés.
        for controle in ("rendu_pages_comparees", "contenu_caracteres_compares"):
            constats.controles.pop(controle)
        constats.controles.update(rendu="IDENTICAL", contenu="IDENTICAL")
    refait = {
        "empreintes": {"entree_sha256": hashlib.sha256(avant).hexdigest(),
                       "sortie_sha256": hashlib.sha256(apres).hexdigest()},
        "identique_original": avant == apres,
        "taille_avant": len(avant), "taille_apres": len(apres),
        "gain_pct": round((1 - len(apres) / len(avant)) * 100, 1),
        "pages": pages, "document_signe": signe,
        "controles": {**structure, **constats.controles},
    }
    if demande is not None:
        refait["desarmement.applique"] = not signe
        if signe:
            refait["desarmement.restant"] = bool(constats.desarmement["restant"])
    return refait


def ecarts(original: Path, recu: Path, rapport: dict) -> list[str]:
    """Les affirmations du rapport que les fichiers démentent. Vide : conforme."""
    from ..commun.erreurs import Refus

    try:
        annonce = {**rapport, "controles": {
            c: v for c, v in rapport["controles"].items() if v is not None}}
        with tempfile.TemporaryDirectory(prefix="optidoc-verif-") as dossier:
            refait = _refaire(original, recu, annonce, Path(dossier))
    except Refus as refus:  # le PDF reçu ne passe pas les contrôles annoncés
        return [f"contrôle du PDF reçu en échec : {refus}"]
    except Impossible:
        raise
    except (KeyError, TypeError, AttributeError) as erreur:
        raise Impossible(f"rapport incomplet ({erreur!r})") from erreur
    except Exception as erreur:
        raise Impossible(f"fichier illisible ({type(erreur).__name__} : {erreur})") from erreur

    if (desarmement := annonce.get("desarmement")) is not None:
        annonce["desarmement.applique"] = desarmement.get("applique")
        annonce["desarmement.restant"] = bool(desarmement.get("restant"))
    trouves = [f"{champ} : le rapport dit {annonce.get(champ)!r}, les fichiers disent {valeur!r}"
               for champ, valeur in refait.items() if annonce.get(champ) != valeur]
    if profil := rapport.get("profil"):
        codes = {m["code"] for m in motifs_revue({**rapport, "controles": refait["controles"]},
                                                 **contrat.EXIGENCES[profil])}
        annonces = {m["code"] for m in rapport.get("motifs") or []}
        if codes != annonces:
            trouves.append(f"motifs : le rapport dit {sorted(annonces)}, attendu {sorted(codes)}")
        attendue = "REVIEW_REQUIRED" if codes else "PROCESSED"
        if rapport.get("decision") != attendue:
            trouves.append(f"decision : le rapport dit {rapport.get('decision')}, attendu {attendue}")
    return trouves


def main(arguments: list[str]) -> int:
    if len(arguments) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    original, recu, chemin = map(Path, arguments)
    try:
        trouves = ecarts(original, recu, json.loads(chemin.read_text(encoding="utf-8")))
    except (Impossible, OSError, ValueError) as erreur:
        print(f"vérification impossible : {erreur}", file=sys.stderr)
        return 2
    for ecart in trouves:
        print(f"ÉCART  {ecart}")
    print("Le rapport ne décrit PAS ces fichiers." if trouves
          else "Conforme : le rapport décrit bien ces deux fichiers.")
    print(f"Non vérifiable à partir des fichiers : {', '.join(NON_REFAITS)}.")
    return 1 if trouves else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
