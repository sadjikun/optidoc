"""Codes d'erreur et de revue STABLES — le contrat machine de l'API v1.

Un intégrateur branche son code sur `code`, jamais sur un libellé : les
libellés (français, lisibles) peuvent évoluer, les codes non. Ajouter un code
est compatible ; en renommer ou en retirer un est une rupture de contrat
(nouvelle version majeure de l'API).

Les erreurs HTTP sont rendues au format RFC 9457 (`application/problem+json`) :
`type`, `title`, `status`, `detail` + nos extensions `code` et `requete_id`.
"""

from __future__ import annotations

#: code -> (statut HTTP, titre). Le titre est stable pour un code donné.
ERREURS: dict[str, tuple[int, str]] = {
    "FORMAT_NON_PRIS_EN_CHARGE": (400, "Format de fichier non pris en charge"),
    "AUTHENTIFICATION_REQUISE": (401, "Authentification requise"),
    "ORIGINE_REFUSEE": (403, "Envoi depuis un autre site refusé"),
    "RESSOURCE_INTROUVABLE": (404, "Ressource introuvable"),
    "METHODE_NON_AUTORISEE": (405, "Méthode non autorisée"),
    "ENVOI_INTERROMPU": (408, "Envoi interrompu"),
    "LIMITE_DEPASSEE": (413, "Limite d'ingestion dépassée"),
    "PARAMETRE_INVALIDE": (422, "Requête invalide"),
    "DOCUMENT_ILLISIBLE": (422, "Document illisible"),
    "PDF_CHIFFRE": (422, "PDF chiffré ou protégé par mot de passe"),
    "PLAFOND_PAGES": (422, "Trop de pages"),
    "DESARMEMENT_IMPOSSIBLE": (422, "Désarmement impossible"),
    "CONTROLE_SORTIE_ECHOUE": (422, "Contrôle du document livré en échec"),
    "DELAI_DEPASSE": (422, "Traitement interrompu : délai dépassé"),
    "ANTIVIRUS_REFUS": (422, "Document refusé par l'antivirus"),
    "DOCUMENT_REFUSE": (422, "Document refusé"),
    "ERREUR_INTERNE": (500, "Erreur interne"),
    "CAPACITE_ATTEINTE": (503, "Capacité atteinte, réessayer"),
    "ANTIVIRUS_INDISPONIBLE": (503, "Antivirus indisponible"),
    "SERVICE_INDISPONIBLE": (503, "Service indisponible"),
}

#: Statut HTTP sans code explicite (erreurs du framework) -> code par défaut.
CODE_PAR_STATUT = {400: "FORMAT_NON_PRIS_EN_CHARGE", 401: "AUTHENTIFICATION_REQUISE",
                   403: "ORIGINE_REFUSEE",
                   404: "RESSOURCE_INTROUVABLE", 405: "METHODE_NON_AUTORISEE",
                   408: "ENVOI_INTERROMPU", 413: "LIMITE_DEPASSEE", 422: "DOCUMENT_REFUSE",
                   500: "ERREUR_INTERNE", 503: "SERVICE_INDISPONIBLE"}

#: Motifs de revue (décision REVIEW_REQUIRED) : code -> libellé de référence.
MOTIFS: dict[str, str] = {
    "PDFA_NON_CERTIFIE": "PDF/A déclaré, conformité non certifiée pour ce fichier",
    "PDFA_NON_APPLIQUE": "PDF/A non appliqué (voir avertissements)",
    "DOCUMENT_SIGNE_NON_DESARME": "document signé : désarmement non appliqué",
    "CONTENU_ACTIF_CONSERVE": "document signé contenant du contenu actif, non retiré",
    "DESARMEMENT_NON_VERIFIE": "désarmement non vérifié",
    "RENDU_DIFFERENT": "le document livré ne ressemble pas à l'original",
    "RENDU_NON_VERIFIE": "aspect du document livré non comparé à l'original",
    "RENDU_PARTIEL": "aspect comparé sur une partie des pages seulement",
    "CONTENU_DIFFERENT": "texte, formulaire ou signets différents de l'original",
    "CONTENU_NON_VERIFIE": "texte et formulaires non comparés à l'original",
    "RAPPORT_INCOHERENT": "informations contradictoires dans le rapport",
    "CONTROLE_NON_EFFECTUE": "contrôle obligatoire non effectué",
    "TAILLE_AU_DELA_CIBLE": "taille au-delà de la cible",
    "STRUCTURE_ABIMEE_SIGNE": "structure du PDF abîmée (document signé non réparé)",
}


class Refus(ValueError):
    """Refus motivé d'un document (→ 422) portant un code stable.

    Sous-classe de ValueError : tout le code qui attrape ValueError continue
    de fonctionner ; seul le worker lit `code` pour le transmettre à l'API."""

    def __init__(self, message: str, code: str = "DOCUMENT_REFUSE"):
        super().__init__(message)
        self.code = code
