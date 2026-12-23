"""Client minimal OptiDoc (Python 3.9+, dépendance : httpx ou requests).

    pip install httpx
    python client.py piece.jpg --profil archivage

Ce qu'un intégrateur doit retenir :
- la réponse 200 EST le PDF ; le rapport est dans l'en-tête X-OptiDoc-Rapport ;
- brancher la suite du traitement sur rapport["decision"] et les codes de
  rapport["motifs"] — jamais sur les libellés ;
- une erreur est un problem+json (RFC 9457) : brancher sur corps["code"] ;
- 503 CAPACITE_ATTEINTE : réessayer après Retry-After ;
- envoyer X-Request-ID (votre identifiant de dossier/pièce) pour corréler.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

import httpx

URL = os.environ.get("OPTIDOC_URL", "http://localhost:8127")
CLE = os.environ.get("OPTIDOC_API_KEY")


class ErreurOptiDoc(Exception):
    def __init__(self, probleme: dict):
        super().__init__(f"{probleme.get('code')}: {probleme.get('detail')}")
        self.code = probleme.get("code")
        self.requete_id = probleme.get("requete_id")


def normaliser(chemin: Path, profil: str = "kyc", requete_id: str | None = None,
               tentatives: int = 5) -> tuple[bytes, dict]:
    """Renvoie (pdf, rapport). Lève ErreurOptiDoc pour un refus motivé."""
    entetes = {"X-Request-ID": requete_id or uuid.uuid4().hex}
    if CLE:
        entetes["X-API-Key"] = CLE
    for _ in range(tentatives):
        with chemin.open("rb") as flux:
            reponse = httpx.post(f"{URL}/v1/normaliser", params={"profil": profil},
                                 headers=entetes, files={"fichier": (chemin.name, flux)},
                                 timeout=450)  # > attente + antivirus + traitement, aux réglages par défaut
        if reponse.status_code == 503 and "Retry-After" in reponse.headers:
            time.sleep(float(reponse.headers["Retry-After"]))
            continue
        if reponse.status_code != 200:
            raise ErreurOptiDoc(reponse.json())
        return reponse.content, json.loads(reponse.headers["X-OptiDoc-Rapport"])
    raise ErreurOptiDoc({"code": "CAPACITE_ATTEINTE", "detail": "toujours saturé"})


def main() -> int:
    analyseur = argparse.ArgumentParser()
    analyseur.add_argument("fichier", type=Path)
    analyseur.add_argument("--profil", default="kyc",
                           choices=["kyc", "archivage", "optimisation", "messagerie"])
    args = analyseur.parse_args()
    try:
        pdf, rapport = normaliser(args.fichier, args.profil)
    except ErreurOptiDoc as erreur:
        print(f"refusé [{erreur.code}] requête {erreur.requete_id} : {erreur}", file=sys.stderr)
        return 1
    sortie = args.fichier.with_name(f"{args.fichier.stem}_optidoc.pdf")
    sortie.write_bytes(pdf)
    print(f"{sortie} : {rapport['taille_avant']} → {rapport['taille_apres']} octets, "
          f"décision {rapport['decision']}")
    for motif in rapport["motifs"]:
        print(f"  revue : {motif['code']} — {motif['libelle']}")
    return 0 if rapport["decision"] == "PROCESSED" else 10


if __name__ == "__main__":
    sys.exit(main())
