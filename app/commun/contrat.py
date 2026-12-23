"""Contrat public de l'API v1 : schémas du rapport, des erreurs et de /v1/info.

Ces modèles DOCUMENTENT le contrat (OpenAPI, `integration/openapi.json`) et le
font respecter par les tests (validation stricte de chaque rapport produit :
un champ ajouté ou renommé sans mise à jour du modèle fait échouer la suite).
Ils ne sont pas appliqués à l'exécution : un écart de rapport ne doit jamais
transformer un document correctement traité en erreur 500.

Règles d'évolution (SemVer du rapport, `schema_version`) :
- ajouter un champ optionnel, un code d'erreur ou de motif = version mineure ;
- retirer/renommer un champ ou un code, changer un type = version majeure,
  donc nouvelle route (/v2/...).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .erreurs import ERREURS, MOTIFS

VERSION_SCHEMA_RAPPORT = "1.1"

Profil = Literal["kyc", "archivage", "optimisation", "messagerie"]

#: Ce que fait chaque profil — repris dans la doc OpenAPI et /v1/info.
PROFILS: dict[str, str] = {
    "kyc": "Pièce justificative : PDF optimisé et désarmé (contenu actif retiré).",
    "archivage": "Versement GED/SAE : comme kyc, plus sortie PDF/A "
                 "(PDF/A-2b, pour un PDF comme pour une image) quand le document le permet.",
    "optimisation": "Compression seule, sans désarmement ni PDF/A.",
    "messagerie": "Compression avec un garde-fou à 10 Mo (plafond mail courant) ; "
                  "sans désarmement.",
}


#: Ce que chaque profil exige du traitement, et donc de la décision.
EXIGENCES: dict[str, dict] = {
    "kyc": {"pdfa": False, "desarmer": True, "taille_cible": None},
    "archivage": {"pdfa": True, "desarmer": True, "taille_cible": None},
    "optimisation": {"pdfa": False, "desarmer": False, "taille_cible": None},
    "messagerie": {"pdfa": False, "desarmer": False, "taille_cible": 10},
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Desarmement(_Strict):
    applique: bool
    verdict: Literal["CLEAN", "SANITIZED", "SKIPPED_SIGNED"] = Field(
        description="CLEAN : rien de ciblé ; SANITIZED : contenu actif retiré "
        "(voir `retire`) ; SKIPPED_SIGNED : document signé rendu intact.")
    retire: list[str] = Field(default_factory=list, description="Éléments neutralisés (libellés).")
    restant: list[str] | None = Field(
        default=None, description="Document signé seulement : contenu actif constaté et "
        "laissé en place. Vide : rien trouvé. Depuis 1.1.")
    motif: str | None = Field(default=None, description="Pourquoi le désarmement n'a pas été appliqué.")


class Signature(_Strict):
    """Ce que la signature ANNONCE. OptiDoc ne vérifie ni la signature, ni le
    certificat : ces informations peuvent être fausses."""

    signataire: str | None = Field(description="Titulaire du certificat, ou nom déclaré.")
    emetteur: str | None = Field(description="Autorité qui a émis le certificat.")
    date: str | None = Field(description="Date déclarée par le signataire (ISO 8601).")
    raison: str | None
    couvre_tout_le_fichier: bool = Field(
        description="false : le fichier contient des ajouts postérieurs à cette signature "
        "(une autre signature, ou une modification).")


class Transformation(_Strict):
    """Une étape demandée ou réalisée. `action` en est la phrase."""

    nom: Literal["CONVERSION", "COMPRESSION", "PDFA", "REPARATION", "DESARMEMENT"]
    statut: Literal["APPLIED", "NOT_RETAINED", "NOT_APPLIED"] = Field(
        description="APPLIED : a réécrit le fichier ; NOT_RETAINED : essayée, résultat écarté ; "
        "NOT_APPLIED : demandée, mais pas possible (voir `raison`).")
    methode: Literal["PDF", "PDFA_1B", "PDFA_2B", "DOWNSAMPLED", "DOWNSAMPLED_DEGRADED",
                     "RECOMPRESSED", "LOSSLESS"] | None = Field(
        description="DOWNSAMPLED_DEGRADED : résolution sous 150 dpi pour tenir la taille cible.")
    raison: Literal["INSUFFICIENT_GAIN", "NO_RELIABLE_RESULT", "SIGNED_DOCUMENT",
                    "OUT_OF_SCOPE", "FAILED"] | None


class Controles(_Strict):
    """Constats faits sur le document LIVRÉ, après sa dernière écriture."""

    pagination: Literal["PASSED"] | None = None
    pdfa: Literal["DECLARED", "NOT_APPLIED"] | None = Field(
        default=None, description="DECLARED : marqueur PDF/A posé (conformité non "
        "certifiée fichier par fichier) ; NOT_APPLIED : document hors périmètre PDF/A.")
    contenu_cible: Literal["PASSED"] | None = Field(
        default=None, description="Désarmement re-vérifié sur le livrable.")
    structure: Literal["REPAIRED", "RECOVERABLE_SIGNED"] | None = Field(
        default=None, description="REPAIRED : table des références reconstruite ; "
        "RECOVERABLE_SIGNED : structure abîmée mais document signé livré intact.")
    rendu: Literal["IDENTICAL", "PASSED", "PARTIAL", "DIFFERENT", "UNAVAILABLE"] | None = Field(
        default=None, description="Aspect du PDF livré comparé au PDF reçu (pour une image : à "
        "sa conversion en PDF). IDENTICAL : mêmes octets ; PASSED : toutes les pages comparées ; PARTIAL : aucun "
        "écart vu, mais une partie des pages seulement ; UNAVAILABLE : comparaison "
        "impossible. Depuis 1.1.")
    rendu_pages_comparees: int | None = Field(
        default=None, description="Pages comparées, sur `pages`. Depuis 1.1.")
    contenu: Literal["IDENTICAL", "PASSED", "DIFFERENT", "UNAVAILABLE"] | None = Field(
        default=None, description="Texte de toutes les pages, champs et annotations "
        "compris, valeurs du formulaire et signets, comparés à ceux du PDF reçu. Ne voit pas le texte d'un scan ou d'une photo. Depuis 1.1.")
    contenu_caracteres_compares: int | None = Field(
        default=None, description="0 : aucun texte à comparer (scan, photo). Depuis 1.1.")


class Empreintes(_Strict):
    entree_sha256: str = Field(pattern=r"^[0-9a-f]{64}$", description="Fichier reçu, tel quel.")
    sortie_sha256: str = Field(pattern=r"^[0-9a-f]{64}$", description="PDF livré dans la réponse.")


class Motif(_Strict):
    code: Literal[tuple(MOTIFS)] = Field(description="Code stable : brancher le code dessus.")  # type: ignore[valid-type]
    libelle: str = Field(description="Explication lisible (peut évoluer).")


class RapportV1(_Strict):
    """Rapport de traitement, livré dans l'en-tête `X-OptiDoc-Rapport` (JSON,
    caractères non ASCII échappés). Métadonnées uniquement, jamais le contenu."""

    schema_version: str = Field(
        pattern=r"^1\.\d+$", description="Version du rapport. En 1.x, des champs et des codes peuvent "
        "s'ajouter : ignorer ceux que vous ne connaissez pas.")
    requete_id: str = Field(description="Identifiant de corrélation (= en-tête X-Request-ID).")
    fichier: str = Field(description="Nom du fichier reçu (sans chemin).")
    pages: int
    dpi_effectif: int | None = Field(description="Résolution médiane des images au placement réel.")
    dpi_final: int | None
    action: str = Field(description="Ce qui a été fait, en clair (peut évoluer).")
    transformations: list[Transformation] = Field(
        description="Ce qui a été fait, en codes stables, dans l'ordre. Depuis 1.1.")
    identique_original: bool = Field(
        description="true : le PDF livré est le fichier reçu, octet pour octet. Depuis 1.1.")
    taille_avant: int = Field(description="Octets reçus.")
    taille_apres: int = Field(description="Octets livrés.")
    gain_pct: float
    duree_s: float
    avertissements: list[str]
    desarmement: Desarmement | None = Field(description="null si non demandé par le profil.")
    document_signe: bool = Field(
        description="true : PDF signé, livré tel quel. C'est ce champ qui le dit : `signatures` peut "
        "être vide si leur contenu est illisible. Depuis 1.1.")
    signatures: list[Signature] = Field(
        default_factory=list, description="Document signé, livré tel quel : ce qu'annoncent ses "
        "signatures (5 au plus), sans vérification. Depuis 1.1.")
    controles: Controles
    timings_ms: dict[str, float]
    empreintes: Empreintes
    profil: Profil | None = Field(default=None, description="Présent sur /v1/normaliser.")
    decision: Literal["PROCESSED", "REVIEW_REQUIRED"] | None = Field(
        default=None, description="PROCESSED : intégrable sans revue ; REVIEW_REQUIRED : "
        "un humain doit regarder la pièce (voir `motifs`). Présent sur /v1/normaliser.")
    motifs: list[Motif] | None = Field(default=None, description="Vide si PROCESSED.")
    tronque: bool = Field(
        description="true : des libellés ou des listes ont été raccourcis pour tenir dans l'en-tête. "
        "Les codes, contrôles et empreintes sont toujours complets. Depuis 1.1.")


class Probleme(BaseModel):
    """Erreur au format RFC 9457 (`application/problem+json`)."""

    type: str = Field(description="URI du type d'erreur : urn:optidoc:erreur:<code>.")
    title: str
    status: int
    detail: str = Field(description="Explication lisible (peut évoluer).")
    code: Literal[tuple(ERREURS)] = Field(description="Code stable.")  # type: ignore[valid-type]
    requete_id: str
    erreurs: list[dict] | None = Field(default=None, description="Détail des paramètres invalides.")


class Limites(_Strict):
    taille_max_octets: int
    pages_max: int
    pixels_max: int
    delai_max_s: int = Field(description="Traitement, une fois commencé.")
    attente_max_s: int | None = Field(
        default=None, description="Attente d'un traitement libre, avant `delai_max_s`. 503 au-delà.")


class Info(_Strict):
    version: str
    schema_rapport: str
    profils: dict[str, str]
    formats: list[str]
    limites: Limites
    authentification: bool = Field(description="True si l'en-tête X-API-Key est exigé.")


class Disponibilite(_Strict):
    statut: Literal["ok"]
    transport: Literal["uds", "local"]
    isolation: Literal["landlock", "aucune"]


def _schema_ref(nom: str) -> dict:
    return {"$ref": f"#/components/schemas/{nom}"}


def reponses_fichier() -> dict:
    """Réponses documentées des routes qui livrent un PDF."""
    probleme = {"application/problem+json": {"schema": _schema_ref("Probleme")}}
    return {
        200: {
            "description": "PDF livré. Le rapport est dans l'en-tête X-OptiDoc-Rapport.",
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
            "headers": {
                "X-OptiDoc-Rapport": {
                    "description": "Rapport JSON (schéma RapportV1).",
                    "content": {"application/json": {"schema": _schema_ref("RapportV1")}},
                },
                "X-Request-ID": {"description": "Identifiant de corrélation.",
                                 "schema": {"type": "string"}},
            },
        },
        400: {"description": "Format non pris en charge (FORMAT_NON_PRIS_EN_CHARGE).", "content": probleme},
        401: {"description": "Clé d'API absente ou invalide (AUTHENTIFICATION_REQUISE).", "content": probleme},
        403: {"description": "Envoi depuis un autre site web, sur un serveur sans clé (ORIGINE_REFUSEE).", "content": probleme},
        413: {"description": "Limite d'ingestion dépassée (LIMITE_DEPASSEE).", "content": probleme},
        422: {"description": "Requête invalide ou document refusé : voir `code`.", "content": probleme},
        500: {"description": "Erreur interne (ERREUR_INTERNE) — citer `requete_id`.", "content": probleme},
        503: {"description": "Capacité atteinte (en-tête Retry-After) ou dépendance indisponible.",
              "content": probleme, "headers": {"Retry-After": {"schema": {"type": "string"}}}},
    }


def composants() -> dict:
    """Schémas à injecter dans components/schemas de l'OpenAPI."""
    schemas = {}
    for modele in (RapportV1, Probleme):
        schema = modele.model_json_schema(ref_template="#/components/schemas/{model}")
        schemas.update(schema.pop("$defs", {}))
        schemas[modele.__name__] = schema
    # Stricts pour nos tests, ouverts pour les autres : un client qui valide avec
    # le schéma publié ne doit pas rejeter un champ ajouté en version mineure.
    for schema in schemas.values():
        schema.pop("additionalProperties", None)
    return schemas
