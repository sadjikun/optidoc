"""Le rapport d'un traitement, rempli par chaque étape du moteur puis par le worker."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Rapport:
    """Ce que le moteur a constaté et fait — métadonnées uniquement, jamais le contenu."""

    fichier: str
    pages: int = 0
    dpi_effectif: int | None = None  # médiane des pages porteuses d'images
    dpi_final: int | None = None
    #: Étapes demandées ou réalisées, dans l'ordre : codes stables, voir
    #: `contrat.Transformation`. La phrase `action` en est tirée.
    transformations: list[dict] = field(default_factory=list)
    taille_avant: int = 0
    taille_apres: int = 0
    duree_s: float = 0.0
    avertissements: list[str] = field(default_factory=list)
    #: Résultat du désarmement en sortie (None = non demandé). Rempli par le
    #: worker après le geste — voir app.moteur.desarmement.
    desarmement: dict | None = None
    #: Constaté par le moteur, que la signature ait pu être décrite ou non.
    document_signe: bool = False
    #: Ce qu'annoncent les signatures d'un document signé (rien n'est vérifié).
    signatures: list[dict] = field(default_factory=list)
    controles: dict = field(default_factory=dict)
    timings_ms: dict = field(default_factory=dict)

    def noter(self, nom: str, statut: str, methode: str | None = None,
              raison: str | None = None) -> None:
        self.transformations.append(
            {"nom": nom, "statut": statut, "methode": methode, "raison": raison})

    @property
    def action(self) -> str:
        """Les transformations en une phrase. Jamais écrite à la main ni corrigée
        après coup : elle ne peut pas contredire les données."""
        phrase = ""
        for etape in self.transformations:
            if texte := self._phrase(etape):
                lien = ", puis " if etape["nom"] == "COMPRESSION" else " + "
                phrase += (lien if phrase else "") + texte
        if any(e["statut"] == "APPLIED" for e in self.transformations):
            return phrase
        if phrase == "document signé":
            return "document signé — rendu intact"
        return f"{phrase or 'aucun traitement'} — fichier rendu intact"

    def _phrase(self, etape: dict) -> str | None:
        if etape["nom"] == "COMPRESSION" and etape["statut"] != "APPLIED":
            return {"SIGNED_DOCUMENT": "document signé",
                    "INSUFFICIENT_GAIN": "compression non retenue (gain négligeable)",
                    "NO_RELIABLE_RESULT": "compression non retenue (aucun résultat fiable)",
                    }[etape["raison"]]
        if etape["statut"] != "APPLIED":
            return None  # dit par les avertissements et le verdict de désarmement
        extension = self.fichier.rpartition(".")[2].lower()
        return {
            ("CONVERSION", "PDF"): f"conversion {extension} → PDF (A4)",
            ("CONVERSION", "PDFA_1B"): f"conversion {extension} → PDF/A-1b (A4)",
            ("COMPRESSION", "DOWNSAMPLED"):
                f"sous-échantillonnage {self.dpi_effectif} → {self.dpi_final} dpi",
            ("COMPRESSION", "DOWNSAMPLED_DEGRADED"):
                f"sous-échantillonnage dégradé {self.dpi_effectif or '?'} → {self.dpi_final} dpi",
            ("COMPRESSION", "RECOMPRESSED"): "recompression des images (résolution conservée)",
            ("COMPRESSION", "LOSSLESS"): "optimisation sans perte",
            ("PDFA", "PDFA_2B"): "conformisation PDF/A-2b",
            ("REPARATION", None): "réparation de la structure",
            ("DESARMEMENT", None): "réécriture par le désarmement",
        }[etape["nom"], etape["methode"]]

    @property
    def gain(self) -> float:
        if not self.taille_avant:
            return 0.0
        return 1 - self.taille_apres / self.taille_avant

    def resume(self) -> dict:
        return {
            "fichier": self.fichier,
            "pages": self.pages,
            "dpi_effectif": self.dpi_effectif,
            "dpi_final": self.dpi_final,
            "action": self.action,
            "transformations": self.transformations,
            "taille_avant": self.taille_avant,
            "taille_apres": self.taille_apres,
            "gain_pct": round(self.gain * 100, 1),
            "duree_s": round(self.duree_s, 2),
            "avertissements": self.avertissements,
            "desarmement": self.desarmement,
            "document_signe": self.document_signe,
            "signatures": self.signatures,
            "controles": self.controles,
            "timings_ms": self.timings_ms,
        }
