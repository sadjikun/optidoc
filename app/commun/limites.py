"""Limites d'ingestion : ce qu'un fichier hostile peut coûter au maximum.

Taille d'envoi, pixels décodés (bombe de décompression) et nombre de pages sont
contrôlés avant le décodage. Le temps, le processeur et la mémoire sont bornés
par le worker confiné, plus bas. Regroupés ici pour être audités d'un coup.

Réglables par variables d'environnement (déploiement on-prem) :
- OPTIDOC_TAILLE_MAX_MO   (défaut 100)  — plafond d'un fichier déposé
- OPTIDOC_RECEPTION_MAX_MO (défaut 900) — total des envois présents
- OPTIDOC_TRANSFERT_MAX_S (défaut 600) — durée d'un envoi, ou d'une réponse
- OPTIDOC_ATTENTE_MAX_S   (défaut 60)  — attente d'un traitement libre
- OPTIDOC_ATTENTE_MAX_PIECES (défaut 100) — pièces en attente
- OPTIDOC_MAX_PIXELS      (défaut 150e6) — pixels décodés max d'une image
- OPTIDOC_MAX_PAGES       (défaut 3000)  — pages max d'un PDF

"""

from __future__ import annotations

import os
from pathlib import Path


def _entier_env(cle: str, defaut: int) -> int:
    """Entier positif lu dans l'environnement. Absent ou vide : le défaut.

    Une valeur invalide arrête le démarrage : l'ignorer laisserait croire à
    l'exploitant que sa limite est appliquée."""
    brut = os.environ.get(cle, "").strip()
    if not brut:
        return defaut
    if not brut.isdecimal() or int(brut) == 0:
        raise ValueError(f"{cle}={brut!r} : un entier positif est attendu")
    return int(brut)


#: Plafond de taille d'un fichier déposé. Généreux (scans/photos avant
#: compression) mais borné : au-delà, refus sans lire ni parser (413).
TAILLE_MAX_OCTETS = _entier_env("OPTIDOC_TAILLE_MAX_MO", 100) * 1_000_000

#: Octets de tous les envois présents en même temps dans l'API (503 au-delà).
#: À garder sous la taille de `/tmp`, où ils sont reçus (1 Gio dans compose).
RECEPTION_MAX_OCTETS = _entier_env("OPTIDOC_RECEPTION_MAX_MO", 900) * 1_000_000

#: Durée maximale d'un envoi, et d'une réponse. Le silence est borné à part : sans
#: ce total, un appelant qui envoie ou lit un octet par minute garderait ses
#: fichiers chez nous sans fin.
TRANSFERT_MAX_S = _entier_env("OPTIDOC_TRANSFERT_MAX_S", 600)

#: Attente d'un traitement libre, en temps et en nombre de pièces (503 au-delà).
#: Mieux vaut un refus rapide qu'une réponse après le départ de l'appelant.
ATTENTE_MAX_S = _entier_env("OPTIDOC_ATTENTE_MAX_S", 60)
ATTENTE_MAX_PIECES = _entier_env("OPTIDOC_ATTENTE_MAX_PIECES", 100)

#: Taille des morceaux lus en flux : la lecture s'arrête dès le plafond franchi,
#: sans jamais charger l'upload entier en mémoire.
TAILLE_MORCEAU = 1_000_000

#: Plafond de pixels décodés d'une image (bombe de décompression). 150 Mpx
#: couvre un A3 à ~1200 dpi ; bloque un « 60000×60000 » (3,6 Gpx) qui saturerait
#: la RAM. Appliqué GLOBALEMENT à Pillow (backstop, posé par `app/moteur/__init__.py`) ET vérifié explicitement à
#: l'en-tête avant tout décodage (conversion + compression, cf. moteur_pikepdf).
LIMITE_PIXELS = _entier_env("OPTIDOC_MAX_PIXELS", 150_000_000)

#: Plafond de pages d'un PDF — borne les boucles par page (analyse, empreinte,
#: vérification) contre une pagination pathologique.
MAX_PAGES = _entier_env("OPTIDOC_MAX_PAGES", 3000)


# ------------------------------------------------------ worker confiné

#: Délai MUR du worker de parsing complet (pas seulement qpdf) : au-delà, le
#: parent tue le sous-processus. C'est LA borne que le décodage natif en-process
#: ne peut pas offrir — un décodage qui boucle (Pillow/libheif/pdfium) est
#: désormais interrompu, pas juste l'appel qpdf.
DELAI_WORKER_S = _entier_env("OPTIDOC_DELAI_WORKER_S", 300)

#: Nombre maximum de workers simultanés. Le modèle sous-processus rend le
#: parsing réellement parallèle (le handler sync ne l'était pas) : borner évite
#: N décodages lourds concurrents → épuisement mémoire.
CONCURRENCE_MAX = _entier_env("OPTIDOC_CONCURRENCE_MAX", 4)

#: Limites de ressources posées PAR le worker sur lui-même (rlimits POSIX),
#: best-effort (ignorées là où l'OS ne les applique pas). Défense en profondeur
#: derrière le délai mur ; RLIMIT_AS est volontairement large (le borner trop
#: bas casse un gros scan légitime).
MEMOIRE_MAX_OCTETS = _entier_env("OPTIDOC_MEMOIRE_MAX_MO", 4096) * 1_000_000
CPU_MAX_S = _entier_env("OPTIDOC_CPU_MAX_S", 300)
SORTIE_MAX_OCTETS = _entier_env("OPTIDOC_SORTIE_MAX_MO", 500) * 1_000_000


class LimiteDepassee(Exception):
    """Un plafond d'ingestion est franchi : l'API la traduit en 413.

    Distincte de ValueError (fichier refusé pour son contenu → 422) : ici le
    fichier n'est pas « invalide », il est trop gros/trop lourd pour être traité
    en sûreté. La séparation garde le bon code HTTP et le bon message.
    """


async def ecrire_sous_plafond(
    fichier, chemin: Path, taille_max: int | None = None
) -> int:
    """Copie l'upload vers `chemin` en FLUX, en refusant dès le plafond franchi.

    Ne charge jamais l'upload entier en mémoire (contrairement à `read()` nu) et
    s'arrête à la première borne dépassée. Retourne la taille écrite ; lève
    LimiteDepassee si le fichier excède `taille_max` (défaut : TAILLE_MAX_OCTETS,
    lu à l'appel pour rester réglable/testable).
    """
    if taille_max is None:
        taille_max = TAILLE_MAX_OCTETS

    # Rejet immédiat si le framework connaît déjà la taille (part multipart spoolée).
    taille_connue = getattr(fichier, "size", None)
    if taille_connue is not None and taille_connue > taille_max:
        raise LimiteDepassee(
            f"fichier trop volumineux ({taille_connue / 1e6:.0f} Mo) — "
            f"plafond {taille_max // 1_000_000} Mo"
        )

    total = 0
    with chemin.open("wb") as sortie:
        while morceau := await fichier.read(TAILLE_MORCEAU):
            total += len(morceau)
            if total > taille_max:
                raise LimiteDepassee(
                    f"fichier trop volumineux — plafond {taille_max // 1_000_000} Mo dépassé"
                )
            sortie.write(morceau)
    return total


def verifier_pixels(largeur: int, hauteur: int) -> None:
    """Refuse une image dont le nombre de pixels décodés dépasse le plafond.

    Vérifié à l'EN-TÊTE (dimensions connues sans allouer les pixels) : c'est la
    seule borne fiable contre une bombe de décompression, car quelques Ko
    compressés peuvent décoder en plusieurs Go. Lève LimiteDepassee (→ 413).
    """
    if largeur * hauteur > LIMITE_PIXELS:
        raise LimiteDepassee(
            f"image trop volumineuse ({largeur}×{hauteur} = "
            f"{largeur * hauteur // 1_000_000} Mpx) — plafond {LIMITE_PIXELS // 1_000_000} Mpx"
        )
