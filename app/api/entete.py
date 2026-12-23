"""Le rapport voyage dans un en-tête HTTP : le garder assez petit pour arriver.

Le document choisit une partie du rapport (noms des signataires, contenus
trouvés…). Sans borne, un PDF fabriqué faisait un en-tête de 9,5 Ko, qu'un proxy
aux réglages habituels (4 ou 8 Ko) peut rejeter : la pièce serait perdue."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import PurePath

from ..commun.erreurs import MOTIFS

#: Rapport encodé. Laisse la place des autres en-têtes sous 4 Ko.
RAPPORT_MAX_OCTETS = 2800
#: Nom de fichier encodé (un accent y prend 6 octets). Il apparaît deux fois :
#: dans le rapport et dans `Content-Disposition`.
_NOM_MAX_OCTETS = 300


def _taille(valeur) -> int:
    return len(json.dumps(valeur, ensure_ascii=True))


def borner_nom(nom: str, maximum: int = _NOM_MAX_OCTETS) -> str:
    """Coupe la fin du nom, jamais l'extension : elle décide du traitement."""
    chemin = PurePath(nom)
    racine, extension = chemin.stem, chemin.suffix
    if len(extension) > 10:  # pas une extension
        racine, extension = nom, ""
    while racine and _taille(racine + extension) > maximum:
        racine = racine[:-1]
    return racine + extension


def _couper(textes: list[str], nombre: int, longueur: int) -> list[str]:
    gardes = [t if len(t) <= longueur else t[:longueur - 1] + "…" for t in textes[:nombre]]
    reste = len(textes) - nombre
    return gardes + ([f"… et {reste} autre(s)"] if reste > 0 else [])


def _avertissements(nombre: int, longueur: int) -> Callable[[dict], None]:
    def etape(r):
        r["avertissements"] = _couper(r["avertissements"], nombre, longueur)
    return etape


def _signatures(nombre: int, longueur: int) -> Callable[[dict], None]:
    def etape(r):
        r["signatures"] = [
            {c: v[:longueur] if isinstance(v, str) else v for c, v in s.items()}
            for s in (r.get("signatures") or [])[:nombre]]
    return etape


def _contenus(nombre: int, longueur: int) -> Callable[[dict], None]:
    def etape(r):
        if r.get("desarmement"):
            r["desarmement"] = {
                c: _couper(v, nombre, longueur) if isinstance(v, list) else v
                for c, v in r["desarmement"].items()}
    return etape


def _libelles(r: dict) -> None:
    if r.get("motifs"):
        r["motifs"] = [{"code": m["code"], "libelle": MOTIFS[m["code"]]} for m in r["motifs"]]


def _libelles_courts(r: dict) -> None:
    for motif in r.get("motifs") or []:
        motif["libelle"] = _couper([motif["libelle"]], 1, 20)[0]


def _nom_court(r: dict) -> None:
    r["fichier"] = borner_nom(r["fichier"], 80)


#: Du moins utile au plus utile. Les codes, contrôles et empreintes ne sont
#: jamais touchés : la décision reste entière.
_ETAPES = (_libelles, _avertissements(6, 120), _signatures(5, 40), _contenus(8, 60),
           _signatures(2, 30), _avertissements(2, 80), _contenus(3, 40),
           _signatures(1, 20), _avertissements(0, 0), _signatures(0, 0), _contenus(0, 0), _nom_court,
           _libelles_courts)


def encoder(rapport: dict) -> str:
    """Le rapport en JSON ASCII. Raccourci s'il le faut, et `tronque` le dit."""
    rapport = {**rapport, "tronque": False}
    for etape in _ETAPES:
        if _taille(rapport) <= RAPPORT_MAX_OCTETS:
            break
        etape(rapport)
        rapport["tronque"] = True
    if (taille := _taille(rapport)) > RAPPORT_MAX_OCTETS:
        # Un proxy couperait ou refuserait la réponse : mieux vaut une erreur nette.
        raise ValueError(f"rapport de {taille} octets, impossible à raccourcir")
    return json.dumps(rapport, ensure_ascii=True)
