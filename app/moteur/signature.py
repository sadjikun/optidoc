"""Ce PDF est-il signé ? La réponse décide si on a le droit d'y toucher.

Un document signé est rendu intact, donc jamais désarmé : se faire passer pour
signé est une porte d'entrée. Un simple champ `/Sig` rempli de n'importe quoi
ne suffit donc pas. On exige ce sans quoi aucun lecteur ne peut
vérifier une signature : la zone d'octets couverte et la signature elle-même.

Ce n'est PAS une validation : un attaquant peut imiter la structure, ou signer
pour de vrai. C'est pourquoi le contenu actif d'un document signé est toujours
recherché et signalé (`desarmement.restant`).
"""

from __future__ import annotations

import re
from pathlib import Path

import pikepdf

_PROFONDEUR_MAX = 8


def _exploitable(valeur, taille: int) -> bool:
    """`/ByteRange` (paires début, longueur, dans le fichier) et `/Contents`."""
    if not isinstance(valeur, pikepdf.Dictionary):
        return False
    zones, contenu = valeur.get("/ByteRange"), valeur.get("/Contents")
    if not isinstance(contenu, pikepdf.String) or not bytes(contenu).strip(b"\0"):
        return False
    if not isinstance(zones, pikepdf.Array) or len(zones) < 4 or len(zones) % 2:
        return False
    bornes = [int(z) for z in zones]
    return bornes[0] == 0 and all(
        debut >= 0 and longueur > 0 and debut + longueur <= taille
        for debut, longueur in zip(bornes[::2], bornes[1::2]))


def _valeurs(champ, profondeur: int = 0):
    """Valeurs des champs de signature remplis, sous-champs compris."""
    if profondeur > _PROFONDEUR_MAX or not isinstance(champ, pikepdf.Dictionary):
        return  # un sous-champ malformé ne doit pas cacher les autres
    if str(champ.get("/FT")) == "/Sig" and champ.get("/V") is not None:
        yield champ.get("/V")
    for enfant in champ.get("/Kids") or []:
        yield from _valeurs(enfant, profondeur + 1)


def etat(pdf: pikepdf.Pdf, chemin: Path) -> str:
    """« signe », « inexploitable » (champ rempli, mais pas une signature) ou « absente »."""
    taille, trouve = chemin.stat().st_size, "absente"
    formulaire = pdf.Root.get("/AcroForm")
    champs = formulaire.get("/Fields") if isinstance(formulaire, pikepdf.Dictionary) else None
    for champ in champs or []:
        try:
            for valeur in _valeurs(champ):
                if _exploitable(valeur, taille):
                    return "signe"
                trouve = "inexploitable"
        except Exception:
            continue  # champ malformé : les autres comptent toujours
    return trouve


def document_signe(pdf: pikepdf.Pdf, chemin: Path) -> bool:
    return etat(pdf, chemin) == "signe"


# --------------------------------------------------- ce que la signature annonce

_SIGNATURES_MAX = 5  # le rapport voyage dans un en-tête HTTP
_LONGUEUR_MAX = 100
_DATE_PDF = re.compile(r"D:(\d{4})(\d\d)(\d\d)(?:(\d\d)(\d\d)(\d\d)?)?(?:(Z)|([+-]\d\d)'?(\d\d)?)?")


def _texte(valeur) -> str | None:
    if not isinstance(valeur, (str, pikepdf.String)):
        return None
    propre = "".join(c for c in str(valeur) if c.isprintable()).strip()
    return propre[:_LONGUEUR_MAX] or None


def _date(valeur) -> str | None:
    """Date PDF (`D:20260716161218Z`) en ISO 8601, sans fuseau s'il n'est pas dit."""
    lu = _DATE_PDF.match(str(valeur)) if isinstance(valeur, pikepdf.String) else None
    if not lu:
        return None
    an, mois, jour, h, m, s, utc, dh, dm = lu.groups()
    if h is None:
        return f"{an}-{mois}-{jour}"
    fuseau = "Z" if utc else f"{dh}:{dm or '00'}" if dh else ""
    return f"{an}-{mois}-{jour}T{h}:{m}:{s or '00'}{fuseau}"


def _certificat(contenu: bytes) -> tuple[str | None, str | None]:
    """(titulaire, émetteur) du certificat du signataire, lus sans être vérifiés."""
    from cryptography.hazmat.primitives.serialization import pkcs7
    from cryptography.x509.oid import NameOID

    def nom(entite):
        for champ in (NameOID.COMMON_NAME, NameOID.ORGANIZATION_NAME):
            if trouves := entite.get_attributes_for_oid(champ):
                return _texte(trouves[0].value)
        return None

    # `/Contents` est complété par des zéros : garder la seule structure DER.
    if contenu[:1] == b"\x30" and len(contenu) > 6 and contenu[1] & 0x80:
        n = contenu[1] & 0x7F
        contenu = contenu[:2 + n + int.from_bytes(contenu[2:2 + n], "big")]
    certificats = pkcs7.load_der_pkcs7_certificates(contenu)
    # Le signataire est celui qui n'a émis aucun autre certificat du lot.
    emetteurs = {c.issuer for c in certificats if c.issuer != c.subject}
    signataire = next((c for c in certificats if c.subject not in emetteurs), certificats[0])
    return nom(signataire.subject), nom(signataire.issuer)


def decrire(pdf: pikepdf.Pdf, chemin: Path) -> list[dict]:
    """Ce que chaque signature ANNONCE. Rien n'est vérifié : n'importe qui peut
    fabriquer un certificat au nom de son choix."""
    if not document_signe(pdf, chemin):
        return []
    octets = chemin.read_bytes()
    descriptions = []
    for champ in pdf.Root.AcroForm.Fields:
        valeurs = []
        try:
            for valeur in _valeurs(champ):
                if _exploitable(valeur, len(octets)):
                    valeurs.append(valeur)
        except Exception:
            pass  # sous-champ malformé : garder les signatures déjà trouvées
        for valeur in valeurs[:_SIGNATURES_MAX - len(descriptions)]:
            try:
                titulaire, emetteur = _certificat(bytes(valeur.Contents))
            except Exception:  # autre format de signature : le reste vaut toujours
                titulaire = emetteur = None
            fin = int(valeur.ByteRange[-2]) + int(valeur.ByteRange[-1])
            descriptions.append({
                "signataire": titulaire or _texte(valeur.get("/Name")),
                "emetteur": emetteur,
                "date": _date(valeur.get("/M")),
                "raison": _texte(valeur.get("/Reason")),
                "couvre_tout_le_fichier": not octets[fin:].strip(),
            })
    return descriptions
