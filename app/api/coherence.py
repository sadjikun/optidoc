"""Le rapport se contredit-il ?

La décision croit les contrôles. Si deux informations du rapport s'excluent,
l'une est fausse, et rien ne dit laquelle : la pièce part en revue.
Cette contradiction ne devrait jamais arriver ; on ne parie pas dessus."""

from __future__ import annotations


def contradictions(rapport: dict) -> list[str]:
    """Les affirmations incompatibles, en clair. Vide : le rapport se tient."""
    controles = rapport.get("controles") or {}
    desarmement = rapport.get("desarmement") or {}
    etapes = {t["nom"]: t["statut"] for t in rapport.get("transformations") or []}
    rendu, comparees = controles.get("rendu"), controles.get("rendu_pages_comparees")
    pages = rapport.get("pages")
    signe = rapport.get("document_signe") is True
    identique = rapport.get("identique_original") is True
    applique = desarmement.get("applique") is True
    verdict = desarmement.get("verdict")
    memes_octets = rendu == "IDENTICAL"

    regles = (
        ("document signé mais modifié", signe and not identique),
        ("document signé et pourtant désarmé", signe and applique),
        ("désarmement ignoré pour signature, sans signature",
         verdict == "SKIPPED_SIGNED" and not signe),
        ("contenu actif dit retiré, sans désarmement",
         controles.get("contenu_cible") == "PASSED" and not applique),
        ("verdict de désarmement incompatible",
         bool(desarmement) and applique != (verdict in ("CLEAN", "SANITIZED"))),
        ("éléments retirés incompatibles avec le verdict",
         bool(desarmement.get("retire")) != (verdict == "SANITIZED")),
        ("étape de désarmement incompatible",
         applique != (etapes.get("DESARMEMENT") == "APPLIED")),
        # Réécrire un PDF déjà préparé (désarmement, PDF/A) peut redonner les mêmes octets.
        ("fichier identique, mais converti ou compressé",
         identique and "APPLIED" in (etapes.get("CONVERSION"), etapes.get("COMPRESSION"))),
        ("fichier identique, mais aspect ou contenu comparé comme différent",
         identique and not memes_octets),
        # Une image livrée telle que convertie est identique à sa conversion.
        ("aspect dit identique, mais fichier modifié",
         memes_octets and not identique and etapes.get("CONVERSION") != "APPLIED"),
        ("aspect et contenu ne parlent pas du même fichier",
         memes_octets != (controles.get("contenu") == "IDENTICAL")),
        ("comparaison dite complète, mais des pages manquent",
         rendu == "PASSED" and (not pages or comparees != pages)),
    )
    return [motif for motif, faux in regles if faux]
