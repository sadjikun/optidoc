"""Désarmement en sortie — retire le contenu actif du PDF livré.

À distinguer de la *sûreté du service* (worker confiné, limites d'ingestion),
toujours active et invisible : le désarmement est le geste **sélectionnable**
(profils `kyc` et `archivage`, ou `?desarmer=true`). C'est en grande partie un sous-produit de la
reconstruction du PDF, pas un module à part : on passe sur la sortie déjà
produite par `compresser`/`convertir` et on retire les constructions actives.

Ce qui est retiré, où que ce soit dans le fichier (passe générale sur tous les
objets : chercher aux seuls endroits connus se contourne) :
- les actions qui exécutent, lancent, envoient ou ouvrent un autre fichier
  (`/JavaScript`, `/Launch`, `/SubmitForm`, `/GoToR`…), y compris enchaînées
  (`/Next`), dans un signet ou un champ de formulaire ; les jeux `/AA` ;
- l'action à l'ouverture, sauf une simple navigation interne ;
- les fichiers joints (`/EmbeddedFiles`, `/AF`, `/EF`), le portfolio, le XFA, les
  annotations média et les références à un contenu externe ;
- les liens non web : `file://`, partage réseau, lettre de lecteur ;
- les métadonnées XML qui portent une DTD : le logiciel qui les lira ensuite
  pourrait aller chercher un fichier ou une adresse (XXE) ;
- ce qui entoure le PDF (HTML avant, ZIP après…) : un même fichier ne doit pas
  pouvoir être lu comme autre chose qu'un PDF.
Ce qui est CONSERVÉ : les liens web (http, https, mailto, tel) et la navigation
interne — un hyperlien n'est pas du contenu actif.

Le résultat est jugé par `controle_actif`, qui ne partage aucun code avec ce module.

Honnêteté (pas de surpromesse CDR) : le rapport dit *ce qui a été retiré*, jamais
« ce fichier était malveillant ». C'est un rapport de neutralisation, pas un
verdict. Et ce n'est pas un moteur CDR exhaustif : « désarmement à la
normalisation ».

Deux garde-fous :
- **document signé** (`signature.py`) → on n'y touche PAS et on le signale : le
  retrait invaliderait la signature (règle « document signé rendu intact ») ;
- **fail-closed** : si le désarmement ne peut pas être mené à terme sûrement, on
  lève — jamais livrer un fichier en prétendant à tort qu'il est désarmé.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import pikepdf

from ..commun.erreurs import Refus
from . import signature


class RefusDesarmement(Refus):
    """Fail-closed : on ne sait pas désarmer sûrement → refus 422 codé."""

    def __init__(self, message: str):
        super().__init__(message, "DESARMEMENT_IMPOSSIBLE")


#: Actions PDF neutralisées OÙ QU'ELLES SOIENT : elles exécutent du code, lancent
#: un programme, envoient des données ou ouvrent un autre fichier. `/GoToR`
#: : sa cible peut être un partage réseau (`\\\\hôte\\…`), dont
#: l'ouverture fait fuiter les identifiants Windows ; un renvoi vers un fichier
#: voisin est de toute façon rompu une fois la pièce versée seule en GED.
_ACTIONS_DANGEREUSES = frozenset(
    {
        "/JavaScript", "/Launch", "/ImportData", "/SubmitForm", "/Rendition",
        "/Movie", "/Sound", "/RichMediaExecute", "/GoTo3DView", "/GoToE", "/GoToR",
    }
)

#: Seules actions tolérées là où un lecteur attend une action (liste blanche :
#: un type inconnu est retiré). `/URI` reste sous condition (`_lien_web`).
_ACTIONS_TOLEREES = frozenset(
    {"/GoTo", "/GoToDp", "/URI", "/Named", "/Hide", "/SetOCGState", "/ResetForm", "/Trans", "/Thread"}
)

#: Clés dont la valeur est une action (ou une liste d'actions).
_CLES_ACTION = frozenset({"/A", "/PA", "/Next", "/OpenAction"})

#: Types qu'une ressource peut porter : une police peut s'appeler `/AA` ou `/EF`
#: dans un dictionnaire de ressources, il ne faut pas la prendre pour une action.
_TYPES_RESSOURCES = frozenset({"/Font", "/XObject", "/ExtGState", "/Pattern", "/OCG", "/OCMD"})

_SCHEMA = re.compile(r"([a-z][a-z0-9+.\-]*):", re.IGNORECASE)
_SCHEMAS_WEB = frozenset({"http", "https", "mailto", "tel"})


#: Sous-types d'annotations retirés entièrement : média embarqué ou exécutable,
#: et pièces jointes (vecteur de charge utile classique).
_ANNOTS_A_RETIRER = frozenset(
    {"/Screen", "/Movie", "/Sound", "/RichMedia", "/3D", "/FileAttachment"}
)


def _est_dico(valeur) -> bool:
    return isinstance(valeur, pikepdf.Dictionary) and not isinstance(valeur, pikepdf.Stream)


def _lien_web(uri) -> bool:
    """Lien conservé : http(s), mailto, tel, ou adresse sans schéma (« www.x.sn »).

    Retiré : `file:`, `javascript:`, lettre de lecteur, chemin réseau `\\\\hôte` ou
    `//hôte`, et tout ce qui n'est pas une chaîne lisible."""
    if not isinstance(uri, pikepdf.String):
        return False
    texte = "".join(c for c in str(uri) if c > " ")
    schema = _SCHEMA.match(texte)
    if schema:
        return schema.group(1).lower() in _SCHEMAS_WEB
    return not texte.startswith(("/", "\\"))


def _interdite(valeur, en_position_action: bool) -> str | None:
    """Libellé du motif si `valeur` est une action à retirer, sinon None."""
    if not _est_dico(valeur) or "/S" not in valeur:
        return None
    genre = str(valeur.get("/S"))
    if genre == "/GoToR":
        return "lien(s) vers un fichier externe"
    if genre in _ACTIONS_DANGEREUSES:
        return "action(s) active(s)"
    if not en_position_action:
        return None
    if genre not in _ACTIONS_TOLEREES:
        return "action(s) de type inconnu"
    if genre == "/URI" and not _lien_web(valeur.get("/URI")):
        return "lien(s) non web (file://, partage réseau…)"
    if genre == "/Thread" and "/F" in valeur:
        return "lien(s) vers un fichier externe"
    return None


def _porte_une_dtd(flux) -> bool:
    """Un XMP légitime n'a jamais de DTD. Illisible = traité comme suspect."""
    try:
        texte = flux.read_bytes().replace(b"\0", b"")  # UTF-16 et UTF-32 compris
    except pikepdf.PdfError:
        return True
    return b"<!DOCTYPE" in texte or b"<!ENTITY" in texte


#: Fin normale d'un PDF, suivie au plus de blancs.
_FIN_PDF = re.compile(rb"startxref\s+\d+\s+%%EOF[\s\0]*\Z")


def _entoure(chemin: Path) -> bool:
    """Autre chose que le PDF dans le fichier : avant, après, ou archive ZIP."""
    with chemin.open("rb") as flux:
        debut = flux.read(5)
        flux.seek(max(0, chemin.stat().st_size - 2048))
        fin = flux.read()
    return debut != b"%PDF-" or not _FIN_PDF.search(fin) or zipfile.is_zipfile(chemin)


def _desarmer_objets(pdf, retire: list[str]) -> None:
    """Passe générale : visite TOUS les objets du fichier, pas des emplacements connus.

    Une action se cache derrière un lien (`/Next`), dans un signet, un champ de
    formulaire parent… : chercher aux endroits habituels en oublie toujours un
    Parcours itératif : les objets
    indirects sont énumérés par la bibliothèque, on ne descend que dans les
    valeurs directes — ni cycle, ni récursion."""
    comptes: dict[str, int] = {}

    def noter(motif):
        comptes[motif] = comptes.get(motif, 0) + 1

    def visiter_dico(dico, pile):
        for cle in list(dico.keys()):
            valeur = dico.get(cle)
            if not isinstance(valeur, pikepdf.Object):
                continue
            ressource = _est_dico(valeur) and str(valeur.get("/Type")) in _TYPES_RESSOURCES
            motif = _interdite(valeur, cle in _CLES_ACTION)
            if cle == "/Metadata" and isinstance(valeur, pikepdf.Stream) and _porte_une_dtd(valeur):
                motif = "métadonnées XML avec DTD"
            if motif is None and _est_dico(valeur):
                if cle == "/AA" and not ressource:
                    motif = "jeu(x) d'actions automatiques (/AA)"
                elif cle in ("/EF", "/RF") and (not ressource or any(
                        isinstance(valeur.get(k), pikepdf.Stream) for k in valeur.keys())):
                    motif = "fichier(s) joint(s)"
                elif cle == "/AF" and not ressource:
                    motif = "fichier(s) joint(s)"
            elif motif is None and cle == "/AF" and isinstance(valeur, pikepdf.Array):
                if all(_est_dico(v) for v in valeur):
                    motif = "fichier(s) joint(s)"
            if motif:
                del dico[cle]
                noter(motif)
            elif not valeur.is_indirect:
                pile.append((valeur, cle in _CLES_ACTION))
            elif isinstance(valeur, pikepdf.Array) and cle in _CLES_ACTION:
                pile.append((valeur, True))  # liste indirecte : le contexte compte

    def visiter_tableau(tableau, en_action, pile):
        for i in range(len(tableau) - 1, -1, -1):
            valeur = tableau[i]
            if not isinstance(valeur, pikepdf.Object):
                continue
            motif = _interdite(valeur, en_action)
            if motif:
                del tableau[i]
                noter(motif)
            elif not valeur.is_indirect:
                pile.append((valeur, en_action))

    for objet in pdf.objects:
        pile = [(objet, False)]
        while pile:
            courant, en_action = pile.pop()
            if isinstance(courant, pikepdf.Stream):
                # Contenu déporté dans un fichier externe : même fuite qu'un lien.
                for cle in ("/F", "/FFilter", "/FDecodeParms", "/Ref"):
                    if cle in courant:
                        del courant[cle]
                        noter("référence(s) à un contenu externe")
                if "/PS" in (str(courant.get("/Subtype")), str(courant.get("/Subtype2"))):
                    # Code PostScript : remplacé par un dessin vide, que la page
                    # peut continuer d'appeler sans erreur.
                    for cle in list(courant.keys()):
                        if cle != "/Length":
                            del courant[cle]
                    courant.write(b"")
                    courant.Type, courant.Subtype = pikepdf.Name.XObject, pikepdf.Name.Form
                    courant.BBox = pikepdf.Array([0, 0, 0, 0])
                    noter("code PostScript")
                if "/OPI" in courant:
                    del courant["/OPI"]
                    noter("référence(s) à un contenu externe")
                visiter_dico(courant, pile)
            elif isinstance(courant, pikepdf.Dictionary):
                visiter_dico(courant, pile)
            elif isinstance(courant, pikepdf.Array):
                visiter_tableau(courant, en_action, pile)

    retire.extend(f"{n} {motif}" for motif, n in sorted(comptes.items()))


def _desarmer_catalogue(pdf, retire: list[str]) -> None:
    """Retire le contenu actif au niveau du catalogue (Root)."""
    root = pdf.Root

    # `/OpenAction` : un tableau est une destination (navigation) → intact. Un
    # dictionnaire est une ACTION ; seule `/GoTo` sans chaîne `/Next` est de la
    # navigation (« ouvrir à la page 1 », posé par LaTeX/hyperref sur quasi tout
    # article) → conservée, comme les liens. Toute autre action (JavaScript,
    # Launch, URI ouverte d'office…) ou une chaîne `/Next` est retirée.
    ouverture = root.get("/OpenAction")
    if isinstance(ouverture, pikepdf.Dictionary):
        navigation = str(ouverture.get("/S")) == "/GoTo" and "/Next" not in ouverture
        if not navigation:
            del root["/OpenAction"]
            retire.append("action à l'ouverture (/OpenAction)")

    if "/AA" in root:
        del root["/AA"]
        retire.append("actions automatiques du document (/AA)")

    noms = root.get("/Names")
    if isinstance(noms, pikepdf.Dictionary):
        if "/JavaScript" in noms:
            del noms["/JavaScript"]
            retire.append("scripts JavaScript du document (/Names/JavaScript)")
        if "/EmbeddedFiles" in noms:
            del noms["/EmbeddedFiles"]
            retire.append("fichiers embarqués (/Names/EmbeddedFiles)")
        for cle in ("/Renditions", "/AlternatePresentations"):
            if cle in noms:
                del noms[cle]
                retire.append(f"médias du document (/Names{cle})")

    if "/Collection" in root:  # portfolio : ses pièces jointes viennent d'être retirées
        del root["/Collection"]
        retire.append("portfolio de fichiers (/Collection)")

    if "/Requirements" in root:  # peut porter un script de vérification
        del root["/Requirements"]
        retire.append("exigences du document (/Requirements)")

    base = root.get("/URI")  # préfixe de tous les liens relatifs
    if base is not None and not (_est_dico(base) and _lien_web(base.get("/Base"))):
        del root["/URI"]
        retire.append("base de liens non web (/URI)")

    acroform = root.get("/AcroForm")
    if isinstance(acroform, pikepdf.Dictionary) and "/XFA" in acroform:
        del acroform["/XFA"]
        retire.append("formulaire dynamique XFA")


def _desarmer_pages(pdf, retire: list[str]) -> None:
    """Retire actions automatiques et annotations actives, page par page.

    Toute page non inspectable interdit la livraison."""
    aa_pages = 0
    annots_media = 0
    annots_actions = 0
    pages_non_inspectees = 0

    for page in pdf.pages:
        try:
            if "/AA" in page:
                del page["/AA"]
                aa_pages += 1

            annots = page.get("/Annots")
            if annots is None:
                continue
            if not isinstance(annots, pikepdf.Array):
                raise RefusDesarmement("annotations illisibles")

            gardes = []
            media_retire = False
            for annotation in annots:
                if str(annotation.get("/Subtype")) in _ANNOTS_A_RETIRER:
                    # La vider : l'arbre de structure peut encore la référencer.
                    for cle in list(annotation.keys()):
                        if cle not in ("/Type", "/Subtype", "/Rect", "/P"):
                            del annotation[cle]
                    annots_media += 1
                    media_retire = True
                    continue
                if "/AA" in annotation:
                    del annotation["/AA"]
                    annots_actions += 1
                gardes.append(annotation)

            # Ne réécrire le tableau que si des annotations ont été retirées ;
            # les actions des annotations gardées relèvent de la passe générale.
            if media_retire:
                page.Annots = pikepdf.Array(gardes)
        except Exception:
            pages_non_inspectees += 1

    if aa_pages:
        retire.append(f"actions automatiques de {aa_pages} page(s) (/AA)")
    if annots_media:
        retire.append(f"{annots_media} annotation(s) média ou pièce(s) jointe(s)")
    if annots_actions:
        retire.append(f"{annots_actions} annotation(s) à actions automatiques (/AA)")
    if pages_non_inspectees:
        raise RefusDesarmement(
            f"PARTIAL : inspection incomplète sur {pages_non_inspectees} page(s)"
        )


def desarmer_fichier(chemin: Path) -> dict:
    """Retire le contenu actif d'un PDF déjà produit (sortie de compresser/convertir).

    Auto-contenu : re-détecte lui-même une signature → sûr même appelé seul.

    Retourne un dict destiné au rapport :
    - ``{"applique": False, "motif": "…"}`` si le document est signé (rien
      modifié) ;
    - ``{"applique": True, "retire": [libellés]}`` sinon ; ``retire`` vide =
      inspecté, aucun contenu actif détecté. Le fichier est réécrit dans tous
      les cas : il ne ressort pas identique à l'octet près.

    Lève ``ValueError`` (fail-closed) si le désarmement ne peut pas être mené à
    terme sûrement : on ne livre jamais un fichier en le prétendant désarmé à
    tort. L'API traduit ce refus en 422.
    """
    temporaire = chemin.with_name(chemin.name + ".desarme")
    try:
        with pikepdf.open(chemin) as pdf:
            if signature.document_signe(pdf, chemin):
                return {
                    "applique": False,
                    "verdict": "SKIPPED_SIGNED",
                    "motif": "document signé — désarmement ignoré "
                    "(le retrait invaliderait la signature)",
                }
            retire: list[str] = []
            _desarmer_catalogue(pdf, retire)
            _desarmer_pages(pdf, retire)
            try:
                _desarmer_objets(pdf, retire)
            except Exception as erreur:  # objet illisible : rien ne prouve qu'il est sain
                raise RefusDesarmement("inspection incomplète du document") from erreur
            if _entoure(chemin):
                retire.append("contenu étranger autour du PDF")
            # Toujours réécrire, même sans rien à retirer : seuls les objets
            # atteignables sont recopiés. Une ancienne révision, un objet orphelin
            # ou des octets entre deux objets ne survivent pas, y compris ceux
            # auxquels on n'a pas pensé.
            pages_avant = len(pdf.pages)
            pdf.save(
                temporaire, object_stream_mode=pikepdf.ObjectStreamMode.preserve
            )
    except pikepdf.PdfError as erreur:
        temporaire.unlink(missing_ok=True)
        raise RefusDesarmement(f"désarmement impossible : {erreur}") from erreur

    # Fail-closed : la sortie désarmée doit rester lisible et préserver la
    # pagination — sinon on refuse plutôt que de livrer un document abîmé.
    try:
        with pikepdf.open(temporaire) as verification:
            if len(verification.pages) != pages_avant:
                raise RefusDesarmement(
                    "désarmement a altéré la pagination "
                    f"({pages_avant} → {len(verification.pages)} pages)"
                )
    except pikepdf.PdfError as erreur:
        temporaire.unlink(missing_ok=True)
        raise RefusDesarmement(f"sortie désarmée illisible : {erreur}") from erreur

    temporaire.replace(chemin)
    return {"applique": True, "verdict": "SANITIZED" if retire else "CLEAN", "retire": retire}
