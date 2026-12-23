"""Le rapport décrit-il ces deux fichiers ?

    python -m app.outils.verifier_rapport original recu.pdf rapport.json

Refait chaque constat à partir des fichiers, sans croire le rapport. Il ouvre des
documents peut-être hostiles : à lancer dans un conteneur sans réseau
(docs/integration.md). Sortie : 0 conforme, 1 écart, 2 vérification impossible."""

from __future__ import annotations

import filecmp
import hashlib
import json
import sys
import tempfile
from pathlib import Path

from ..api.decision import motifs_revue
from ..commun import contrat
from ..commun.erreurs import Refus
from ..moteur import a_part, contenu, rendu, signature
from ..moteur.conversion import convertir_en_pdf
from ..moteur.rapport import Rapport
from ..worker import enfant

#: Par étape. Large : ici, personne n'attend, et un poste lent doit pouvoir finir.
DELAI_S = 600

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


def _comparer(reference: Path, recu: Path, constats: Rapport, annonces: dict, image: bool) -> None:
    """Refait la comparaison avec l'original, sans dépendre de la vitesse de la machine.

    Le service borne la sienne en temps : sur un long document, il annonce combien de
    pages il a comparées. On compare les mêmes, en prenant le temps qu'il faut."""
    if filecmp.cmp(reference, recu, shallow=False):
        constats.controles.update(rendu="IDENTICAL", contenu="IDENTICAL")
        return
    pages = annonces.get("rendu_pages_comparees")
    enfant.noter_contenu(contenu.comparer_livrable(reference, recu, DELAI_S), constats)
    enfant.noter_rendu(rendu.recomparer(reference, recu, pages if type(pages) is int else None,
                                        DELAI_S), constats)
    refaits = constats.controles
    if image and annonces.get("rendu") == "IDENTICAL" and refaits["rendu"] == refaits["contenu"] == "PASSED":
        # La conversion porte sa date : refaite plus tard, elle ne redonne pas les
        # mêmes octets. L'aspect et le contenu, eux, viennent d'être comparés.
        refaits.update(rendu="IDENTICAL", contenu="IDENTICAL")
        del refaits["rendu_pages_comparees"], refaits["contenu_caracteres_compares"]
    for controle, detail in (("rendu", "rendu_pages_comparees"),
                             ("contenu", "contenu_caracteres_compares")):
        # Le service n'avait pas abouti, et l'a dit : réussir ici ne le dément pas.
        if annonces.get(controle) == "UNAVAILABLE":
            refaits[controle] = "UNAVAILABLE"
            refaits.pop(detail, None)


def _refaire(original: Path, recu: Path, annonce: dict, dossier: Path) -> dict:
    """Les mêmes champs que le rapport, tirés des seuls fichiers. `annonce` ne sert
    qu'à savoir ce qui a été demandé (désarmement, PDF/A) et jusqu'où comparer."""
    annonces = annonce["controles"]
    image = original.suffix.lower() != ".pdf"
    reference = original
    if image:
        reference = dossier / "converti.pdf"
        # À part : sur macOS, avoir ouvert un HEIC ici empêcherait la comparaison.
        if a_part.executer(convertir_en_pdf, (original, reference), DELAI_S) is None:
            raise Impossible("image impossible à convertir")
    pages, signe = _pages_et_signature(reference)
    avant, apres = original.read_bytes(), recu.read_bytes()
    demande = annonce.get("desarmement")
    constats = Rapport(fichier=original.name, pages=pages)
    if demande is not None:
        constats.desarmement = {"applique": not signe}
    if _abime(recu):
        constats.controles["structure"] = "RECOVERABLE_SIGNED" if signe else "ABIMEE"
    elif annonces.get("structure") == "REPAIRED" and _abime(reference):
        constats.controles["structure"] = "REPAIRED"  # la compression peut aussi réparer sans le dire
    enfant.controler_sortie(recu, constats, pdfa="pdfa" in annonces,
                            recuperation=constats.controles.get("structure") == "RECOVERABLE_SIGNED")
    # `/convertir` (dépréciée) ne compare pas, et son rapport ne prétend pas l'avoir fait.
    if not (image and not annonce.get("profil") and not {"rendu", "contenu"} & annonces.keys()):
        _comparer(reference, recu, constats, annonces, image)
    refait = {
        "empreintes": {"entree_sha256": hashlib.sha256(avant).hexdigest(),
                       "sortie_sha256": hashlib.sha256(apres).hexdigest()},
        "identique_original": avant == apres,
        "taille_avant": len(avant), "taille_apres": len(apres),
        "gain_pct": round((1 - len(apres) / len(avant)) * 100, 1),
        "pages": pages, "document_signe": signe,
        "controles": constats.controles,
    }
    if demande is not None:
        refait["desarmement.applique"] = not signe
        if signe:
            refait["desarmement.restant"] = bool(constats.desarmement["restant"])
    return refait


def _confronter(original: Path, recu: Path, rapport: dict) -> list[str]:
    profil = rapport.get("profil")
    if profil and profil not in contrat.EXIGENCES:
        raise Impossible(f"profil inconnu de cette version : {profil!r}")
    annonce = {**rapport, "controles": {
        c: v for c, v in rapport["controles"].items() if v is not None}}
    with tempfile.TemporaryDirectory(prefix="optidoc-verif-") as dossier:
        try:
            refait = _refaire(original, recu, annonce, Path(dossier))
        except Refus as refus:  # le PDF reçu ne passe pas les contrôles annoncés
            return [f"contrôle du PDF reçu en échec : {refus}"]

    if (desarmement := annonce.get("desarmement")) is not None:
        annonce["desarmement.applique"] = desarmement.get("applique")
        annonce["desarmement.restant"] = bool(desarmement.get("restant"))
    trouves = [f"{champ} : le rapport dit {annonce.get(champ)!r}, les fichiers disent {valeur!r}"
               for champ, valeur in refait.items() if annonce.get(champ) != valeur]
    manques = [c for c in ("rendu", "contenu") if refait["controles"].get(c) == "UNAVAILABLE"
               and annonce["controles"].get(c) != "UNAVAILABLE"]
    if manques:
        # Une comparaison qui n'aboutit pas ICI ne prouve rien contre le rapport.
        certains = [e for e in trouves if not e.startswith("controles :")]
        if certains:
            return certains
        raise Impossible(f"comparaison non aboutie sur cette machine : {', '.join(manques)}")
    if profil:
        codes = {m["code"] for m in motifs_revue({**rapport, "controles": refait["controles"]},
                                                 **contrat.EXIGENCES[profil])}
        annonces = {m["code"] for m in rapport.get("motifs") or []}
        if codes != annonces:
            trouves.append(f"motifs : le rapport dit {sorted(annonces)}, attendu {sorted(codes)}")
        attendue = "REVIEW_REQUIRED" if codes else "PROCESSED"
        if rapport.get("decision") != attendue:
            trouves.append(f"decision : le rapport dit {rapport.get('decision')}, attendu {attendue}")
    return trouves


def ecarts(original: Path, recu: Path, rapport: dict) -> list[str]:
    """Les affirmations du rapport que les fichiers démentent. Vide : conforme.

    Lève Impossible dès que la vérification n'aboutit pas, quelle qu'en soit la
    cause : seul un écart constaté doit accuser un rapport."""
    try:
        return _confronter(original, recu, rapport)
    except Impossible:
        raise
    except (KeyError, TypeError, AttributeError) as erreur:
        raise Impossible(f"rapport incomplet ou mal formé ({erreur!r})") from erreur
    except Exception as erreur:
        raise Impossible(f"fichier illisible ({type(erreur).__name__} : {erreur})") from erreur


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
