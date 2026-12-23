"""Mesure du moteur sur un dossier de PDF : python -m app.outils.cli mon_dossier/

Traite chaque PDF et imprime le tableau des gains.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from ..moteur.compression import compresser


def _taille(octets: int) -> str:
    if octets >= 1_000_000:
        return f"{octets / 1_000_000:.2f} Mo"
    return f"{octets / 1_000:.0f} ko"


def main() -> int:
    analyseur = argparse.ArgumentParser(
        description="OptiDoc — compression adaptative d'un PDF ou d'un dossier"
    )
    analyseur.add_argument("source", type=Path, help="un PDF ou un dossier de PDF")
    analyseur.add_argument(
        "--sortie",
        type=Path,
        default=None,
        help="dossier où conserver les fichiers compressés "
        "(défaut : répertoire temporaire, purgé en fin d'exécution)",
    )
    analyseur.add_argument(
        "--cible-mo",
        type=float,
        default=None,
        help="garde-fou de taille (ex. 10) : autorise des paliers dégradés si nécessaire",
    )
    args = analyseur.parse_args()

    if args.source.is_dir():
        pdfs = sorted(args.source.glob("*.pdf"))
    elif args.source.is_file():
        pdfs = [args.source]
    else:
        print(f"introuvable : {args.source}", file=sys.stderr)
        return 2
    if not pdfs:
        print(f"aucun PDF dans {args.source}", file=sys.stderr)
        return 2

    temporaire = None
    if args.sortie:
        args.sortie.mkdir(parents=True, exist_ok=True)
        destination = args.sortie
    else:
        temporaire = tempfile.TemporaryDirectory(prefix="optidoc-cli-")
        destination = Path(temporaire.name)

    entetes = ("fichier", "pages", "dpi", "avant", "après", "gain", "durée", "action")
    lignes = []
    for pdf in pdfs:
        try:
            rapport = compresser(pdf, destination / pdf.name, args.cible_mo)
        except Exception as erreur:
            lignes.append((pdf.name, "—", "—", "—", "—", "—", "—", f"ERREUR : {erreur}"))
            continue
        lignes.append((
            rapport.fichier,
            str(rapport.pages),
            f"{rapport.dpi_effectif or '—'}→{rapport.dpi_final or '—'}",
            _taille(rapport.taille_avant),
            _taille(rapport.taille_apres),
            f"−{rapport.gain:.0%}" if rapport.gain > 0 else "0%",
            f"{rapport.duree_s:.1f}s",
            rapport.action
            + ("".join(f" ⚠ {a}" for a in rapport.avertissements)),
        ))

    largeurs = [max(len(str(l[i])) for l in [entetes, *lignes]) for i in range(len(entetes) - 1)]
    for ligne in [entetes, *lignes]:
        gauche = "  ".join(str(c).ljust(largeurs[i]) for i, c in enumerate(ligne[:-1]))
        print(f"{gauche}  {ligne[-1]}")

    if temporaire:
        temporaire.cleanup()  # rien ne reste sur le disque
    else:
        print(f"\nfichiers compressés conservés dans : {destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
