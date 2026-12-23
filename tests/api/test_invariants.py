"""Ce qui doit être vrai pour chaque document, sans exception."""

from __future__ import annotations

import itertools
import json

import pytest
from fastapi.testclient import TestClient
from hypothesis import example, given, settings, strategies as st

from app.api import application, entete, middleware, transport
from app.api.decision import motifs_revue
from app.commun import contrat, erreurs, limites

from test_attaques import JS, _envoyer, _pdf, _rapport

SIGNATURE = b"<< /Type /Sig /ByteRange [0 10 20 10] /Contents <3082aa> >>"


# --- preuve exhaustive de la décision ---------------------------------

PROFILS = {"kyc": (False, True, None), "archivage": (True, True, None),
           "optimisation": (False, False, None), "messagerie": (False, False, 10)}
ABSENT = "ABSENT"


def _valeurs(champ: str) -> list:
    """Toutes les valeurs du contrat, plus absent, nul et inconnu."""
    schema = contrat.composants()["Controles"]["properties"][champ]["anyOf"][0]
    return [*(schema.get("enum") or [schema["const"]]), None, ABSENT, "VALEUR_FUTURE"]


def _attendu(profil, controles, taille) -> bool:
    """La règle, écrite à part : TOUS les contrôles obligatoires ont réussi."""
    rendu = {"IDENTICAL", "PASSED"} | (
        {"PARTIAL"} if profil in ("optimisation", "messagerie") else set())
    return (controles.get("pagination") == "PASSED"
            and controles.get("rendu") in rendu
            and controles.get("contenu") in ("IDENTICAL", "PASSED")
            and controles.get("structure") in (None, "REPAIRED")
            and (profil not in ("kyc", "archivage") or controles.get("contenu_cible") == "PASSED")
            and profil != "archivage"  # aucun PDF/A n'est encore validé fichier par fichier
            and (profil != "messagerie" or taille is not None and taille <= 10_000_000))


def test_decision_prouvee_sur_tous_les_cas():
    champs = ("pagination", "pdfa", "contenu_cible", "structure", "rendu", "contenu")
    desarmements = [None, {"verdict": "SKIPPED_SIGNED"}, {"verdict": "SKIPPED_SIGNED", "restant": []},
                    {"verdict": "SKIPPED_SIGNED", "restant": ["x"]}, {"verdict": "CLEAN"}]
    cas = automatiques = 0
    # La taille ne compte que pour la messagerie, le détail du désarmement que s'il est demandé.
    axes = [(p, d, t) for p in PROFILS
            for d in (desarmements if p in ("kyc", "archivage") else [None])
            for t in ((None, 10_000_000, 10_000_001) if p == "messagerie" else (None,))]
    for (profil, desarmement, taille), valeurs in itertools.product(
            axes, itertools.product(*map(_valeurs, champs))):
        controles = {c: v for c, v in zip(champs, valeurs) if v != ABSENT}
        rapport = {"controles": controles, "desarmement": desarmement}
        if taille is not None:
            rapport["taille_apres"] = taille
        # La cohérence d'un rapport a sa propre preuve, plus bas.
        motifs = [m for m in motifs_revue(rapport, *PROFILS[profil])
                  if m["code"] != "RAPPORT_INCOHERENT"]
        assert (not motifs) == _attendu(profil, controles, taille), (profil, rapport, motifs)
        assert all(m["code"] in erreurs.MOTIFS for m in motifs)
        cas += 1
        automatiques += not motifs
    assert cas > 50_000 and automatiques  # la preuve a bien couvert les deux issues


# --- un document signé ressort identique ------------------------------

def test_document_signe_modifie_refuse(pdf_signe, monkeypatch):
    """Traitement saboté : il touche au document signé. L'API doit refuser."""
    vrai = transport.executer

    def sabote(operation, entree, sortie, *reste):
        verdict = vrai(operation, entree, sortie, *reste)
        sortie.write_bytes(sortie.read_bytes() + b"\n")
        return verdict

    assert _rapport(_envoyer(pdf_signe.read_bytes()))["document_signe"] is True
    monkeypatch.setattr(transport, "executer", sabote)
    reponse = _envoyer(pdf_signe.read_bytes())
    assert (reponse.status_code, reponse.json()["code"]) == (422, "CONTROLE_SORTIE_ECHOUE")


@pytest.mark.parametrize("champs", [b"%s 42", b"42 %s"])
def test_signature_indescriptible_reste_annoncee(champs):
    """Un sous-champ malformé cachait la signature, et la page ne demandait plus
    de confirmation avant de donner le JavaScript."""
    octets = _pdf(b"/OpenAction " + JS + b" /AcroForm << /Fields [<< /T (x) /Kids ["
                  + champs % (b"<< /FT /Sig /T (s) /V " + SIGNATURE + b" >>") + b"] >>] >>")
    rapport = _rapport(_envoyer(octets))
    assert rapport["document_signe"] is True and len(rapport["signatures"]) == 1
    page = TestClient(application.app).get("/").text
    assert "if (rapport.document_signe) demanderConfirmation" in page


# --- une vérification impossible n'est pas une réussite ---------------

@pytest.mark.parametrize("cle", ["boites", "annotations", "champs_formulaire", "signets",
                                 "longueur_texte"])
def test_mesure_devenue_illisible_rejette_le_candidat(cle, scan_200dpi, monkeypatch):
    from app.moteur import verification as v

    avant = v.relever_empreinte(scan_200dpi)
    v.verifier(avant, scan_200dpi)
    monkeypatch.setattr(v, "relever_empreinte", lambda _: {**avant, cle: v.ILLISIBLE})
    with pytest.raises(RuntimeError, match="illisible après"):
        v.verifier(avant, scan_200dpi)
    # Illisible dès l'original : on ne peut pas comparer, et on le dit.
    v.verifier({**avant, cle: v.ILLISIBLE}, scan_200dpi)
    assert len(v.non_verifiables({**avant, cle: v.ILLISIBLE})) == 1


def test_comparaison_incomplete_n_est_pas_reussie(scan_200dpi, tmp_path, monkeypatch, sans_fork):
    from app.moteur import rendu
    from app.moteur.rapport import Rapport
    from app.worker import enfant

    autre = tmp_path / "b.pdf"
    autre.write_bytes(scan_200dpi.read_bytes() + b"\n")
    for pages, attendu in ((5, "PASSED"), (6, "PARTIAL")):
        monkeypatch.setattr(rendu, "comparer_livrable", lambda *_: {
            "pages_verifiees": 5, "ecart_tuile": 0, "page": None})
        rapport = Rapport(fichier="a.pdf", pages=pages)
        enfant._controler_rendu(scan_200dpi, autre, rapport)
        assert rapport.controles["rendu"] == attendu


# --- le rapport arrive toujours ------------------------------------------------

_texte = st.text(max_size=300)


@settings(max_examples=150, deadline=None)
@example(avertissements=[], contenus=[], signatures=[], nom="\U00010000" * 40)  # déjà vu : 2,8 Ko dépassés
@given(avertissements=st.lists(_texte, max_size=30), contenus=st.lists(_texte, max_size=30),
       signatures=st.lists(st.fixed_dictionaries({
           "signataire": _texte, "emetteur": _texte, "date": st.none(), "raison": _texte,
           "couvre_tout_le_fichier": st.booleans()}), max_size=5), nom=st.text(max_size=300))
def test_rapport_toujours_borne(modele_rapport, avertissements, contenus, signatures, nom):
    rapport = {**modele_rapport, "avertissements": avertissements, "signatures": signatures,
               "fichier": entete.borner_nom(nom),
               "desarmement": {"applique": False, "verdict": "SKIPPED_SIGNED", "retire": [],
                               "restant": contenus, "motif": "x"},
               "motifs": [{"code": c, "libelle": "y" * 300} for c in erreurs.MOTIFS]}
    brut = entete.encoder(rapport)
    assert len(brut) <= entete.RAPPORT_MAX_OCTETS
    lu = json.loads(brut)
    contrat.RapportV1.model_validate(lu)
    assert [m["code"] for m in lu["motifs"]] == list(erreurs.MOTIFS)
    for cle in ("controles", "empreintes", "transformations", "decision"):
        assert lu[cle] == rapport[cle]
    perdu = any(lu[c] != rapport[c] for c in ("avertissements", "signatures", "desarmement", "motifs", "fichier"))
    assert lu["tronque"] or not perdu


@pytest.fixture(scope="module")
def modele_rapport(scan_200dpi):
    return _rapport(_envoyer(scan_200dpi.read_bytes(), profil="archivage"))


def test_entetes_sous_4_ko_avec_un_pdf_fabrique():
    long = b"<FEFF" + ("é" * 100).encode("utf-16-be").hex().encode() + b">"
    champs = b" ".join(b"<< /FT /Sig /T (s) /V << /Type /Sig /ByteRange [0 10 20 10] /Contents <3082aa>"
                       b" /Name " + long + b" /Reason " + long + b" >> >>" for _ in range(5))
    reponse = _envoyer(_pdf(b"/OpenAction " + JS + b" /AcroForm << /Fields [" + champs + b"] >>"),
                       nom="é" * 250 + ".pdf", headers={"X-Request-ID": "r" * 128})
    rapport = _rapport(reponse)
    assert rapport["tronque"] and rapport["fichier"].endswith("é.pdf")
    assert sum(len(c) + len(v) + 4 for c, v in reponse.headers.raw) < 4096


# --- le contrat publié en 1.0 tient toujours -----------------------------------

def test_rapport_compatible_avec_le_contrat_1_0(modele_rapport):
    """Schéma 1.0 tel que publié : rien de ce qu'il promettait n'a disparu."""
    from pathlib import Path

    ancien = json.loads((Path(__file__).parent / "contrat_1_0.json").read_text())
    actuel = contrat.composants()

    def codes(propriete):
        choix = [propriete, *propriete.get("anyOf", [])]
        return {v for p in choix for v in [*p.get("enum", []), *([p["const"]] if "const" in p else [])]}

    def types(propriete):
        return {p.get("type") or p.get("$ref") for p in propriete.get("anyOf", [propriete])}

    for nom, schema in ancien.items():
        assert set(schema.get("required", [])) <= set(actuel[nom].get("required", [])), nom
        for champ, avant in schema["properties"].items():
            apres = actuel[nom]["properties"][champ]
            assert types(avant) == types(apres), (nom, champ)
            if champ != "schema_version":
                assert codes(avant) <= codes(apres), (nom, champ)
    # Un client qui valide avec le schéma publié accepte les ajouts futurs.
    assert "additionalProperties" not in json.dumps(
        {n: {k: v for k, v in s.items() if k != "properties"} for n, s in actuel.items()})


# --- réglages vérifiés au démarrage --------------------------------------------

def test_reglages_incoherents_refusent_de_demarrer(monkeypatch):
    middleware.verifier_reglages()
    monkeypatch.setattr(limites, "RECEPTION_MAX_OCTETS", limites.TAILLE_MAX_OCTETS)
    with pytest.raises(RuntimeError, match="OPTIDOC_RECEPTION_MAX_MO"):
        with TestClient(application.app):
            pass


@pytest.mark.parametrize("valeur", ["abc", "0", "-5", "1.5"])
def test_reglage_invalide_refuse(monkeypatch, valeur):
    monkeypatch.setenv("OPTIDOC_X", valeur)
    with pytest.raises(ValueError, match="OPTIDOC_X"):
        limites._entier_env("OPTIDOC_X", 3)
    monkeypatch.setenv("OPTIDOC_X", "")
    assert limites._entier_env("OPTIDOC_X", 3) == 3


# --- le rapport ne se contredit pas -----------------------------------

def _forme_acceptable(r) -> bool:
    """Écrit à part, à l'envers du code : les SEULES formes de rapport possibles
    pour une pièce intégrée sans humain."""
    c, d = r["controles"], r["desarmement"]
    etapes = {t["nom"] for t in r["transformations"] if t["statut"] == "APPLIED"}
    if r["document_signe"]:  # rendu tel quel, et jamais dit désarmé
        return (r["identique_original"] and not etapes
                and (d is None or (d["verdict"], d["applique"], d["retire"]) == ("SKIPPED_SIGNED", False, []))
                and "contenu_cible" not in c and (c["rendu"], c["contenu"]) == ("IDENTICAL",) * 2)
    if d is None:
        desarmement = "contenu_cible" not in c and "DESARMEMENT" not in etapes
    else:
        desarmement = ("DESARMEMENT" in etapes and d["applique"] is True
                       and (d["verdict"], bool(d["retire"])) in (("CLEAN", False), ("SANITIZED", True)))
    if c["rendu"] == "IDENTICAL":
        aspect = c["contenu"] == "IDENTICAL" and (
            not etapes & {"CONVERSION", "COMPRESSION"} if r["identique_original"] else "CONVERSION" in etapes)
    else:
        aspect = (c["contenu"] == "PASSED" and not r["identique_original"]
                  and (c["rendu"] == "PARTIAL" or c["rendu_pages_comparees"] == r["pages"]))
    return desarmement and aspect


@pytest.mark.parametrize("profil", ["kyc", "optimisation"])
def test_aucun_rapport_contradictoire_n_est_automatique(profil):
    booleens = (True, False)
    automatiques = 0
    for signe, identique, cible, rendu, contenu, comparees, verdict, applique, retire, etapes in \
            itertools.product(booleens, booleens, booleens, ("IDENTICAL", "PASSED", "PARTIAL"),
                              ("IDENTICAL", "PASSED"), (3, 2),
                              (None, "CLEAN", "SANITIZED", "SKIPPED_SIGNED"), booleens, ([], ["x"]),
                              itertools.product(booleens, repeat=3)):
        controles = {"pagination": "PASSED", "rendu": rendu, "contenu": contenu,
                     "rendu_pages_comparees": comparees}
        if cible:
            controles["contenu_cible"] = "PASSED"
        rapport = {
            "pages": 3, "document_signe": signe, "identique_original": identique, "controles": controles,
            "desarmement": verdict and {"applique": applique, "verdict": verdict, "retire": retire},
            "transformations": [{"nom": n, "statut": "APPLIED"} for n, oui in
                                zip(("CONVERSION", "COMPRESSION", "DESARMEMENT"), etapes) if oui]}
        automatique = not motifs_revue(rapport, *PROFILS[profil])
        attendu = _forme_acceptable(rapport) and (
            profil == "optimisation" or cible and rendu != "PARTIAL")
        assert automatique == attendu, rapport
        automatiques += automatique
    assert automatiques


# --- le contenu du fichier livré est celui du fichier reçu ------------

def _document(texte: bytes, valeur: bytes = b"A", signet: bytes = b"S") -> bytes:
    import io

    import pikepdf

    pdf = pikepdf.new()
    for contenu in (b"page 1", texte):
        pdf.add_blank_page(page_size=(595, 842))
        page = pdf.pages[-1]
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica)))
        page.Contents = pdf.make_stream(b"BT /F1 12 Tf 72 700 Td (" + contenu + b") Tj ET")
    pdf.Root.AcroForm = pdf.make_indirect(pikepdf.Dictionary(Fields=pikepdf.Array([
        pdf.make_indirect(pikepdf.Dictionary(FT=pikepdf.Name.Tx, T=pikepdf.String("nom"),
                                             V=pikepdf.String(valeur)))])))
    with pdf.open_outline() as plan:
        plan.root.append(pikepdf.OutlineItem(signet.decode(), 0))
    tampon = io.BytesIO()
    pdf.save(tampon)
    return tampon.getvalue()


ORIGINAL = _document(b"Montant : 500 000 F")


@pytest.mark.parametrize("livre, ecart", [
    (_document(b"Montant : 800 000 F"), "texte page 2"),
    (_document(b"Montant : 500 000 F", valeur=b"B"), "formulaire"),
    (_document(b"Montant : 500 000 F", signet=b"T"), "signets"),
])
def test_un_chiffre_change_part_en_revue(livre, ecart, monkeypatch, sans_fork):
    """Traitement saboté à la dernière écriture : les autres contrôles l'acceptent."""
    from app.moteur import desarmement
    from test_attaques import _rapport

    vrai = desarmement.desarmer_fichier

    def sabote(chemin):
        chemin.write_bytes(livre)
        return vrai(chemin)

    sain = _rapport(_envoyer(ORIGINAL))
    assert (sain["decision"], sain["controles"]["contenu"]) == ("PROCESSED", "PASSED")
    assert sain["controles"]["contenu_caracteres_compares"] > 20
    monkeypatch.setattr(desarmement, "desarmer_fichier", sabote)
    rapport = _rapport(_envoyer(ORIGINAL))
    assert [m["code"] for m in rapport["motifs"]] == ["CONTENU_DIFFERENT"]
    assert any(ecart in a for a in rapport["avertissements"])


MONTANT, CHANGE = b"500 000 F", b"800 000 F"


def _formulaire(valeur=MONTANT, apparence=MONTANT, note=MONTANT, riche=MONTANT, choix=MONTANT,
                flux=True) -> bytes:
    """Un champ dont la valeur est un flux, son apparence, et une note à l'écran."""
    import io

    import pikepdf

    N = pikepdf.Name
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    police = pikepdf.Dictionary(F1=pikepdf.Dictionary(
        Type=N.Font, Subtype=N.Type1, BaseFont=N.Helvetica))

    def dessin(texte):
        forme = pdf.make_stream(b"BT /F1 12 Tf 2 5 Td (" + texte + b") Tj ET")
        forme.Type, forme.Subtype, forme.BBox = N.XObject, N.Form, [0, 0, 200, 20]
        forme.Resources = pikepdf.Dictionary(Font=police)
        return pikepdf.Dictionary(N=forme)

    def texte(contenu):
        return pdf.make_stream(contenu) if flux else pikepdf.String(contenu.decode())

    champ = pdf.make_indirect(pikepdf.Dictionary(
        Type=N.Annot, Subtype=N.Widget, FT=N.Tx, T=pikepdf.String("montant"), F=4,
        Rect=[72, 700, 272, 720], V=texte(valeur), RV=texte(riche), AP=dessin(apparence)))
    liste = pdf.make_indirect(pikepdf.Dictionary(
        FT=N.Ch, T=pikepdf.String("liste"), V=pikepdf.String("a"),
        Opt=[[pikepdf.String("a"), pikepdf.String(choix.decode())]]))
    page.Annots = pdf.make_indirect(pikepdf.Array([champ, pdf.make_indirect(pikepdf.Dictionary(
        Type=N.Annot, Subtype=N.FreeText, F=4, Rect=[72, 600, 272, 620],
        Contents=pikepdf.String("note"), AP=dessin(note)))]))
    pdf.Root.AcroForm = pdf.make_indirect(pikepdf.Dictionary(Fields=[champ, liste]))
    tampon = io.BytesIO()
    pdf.save(tampon)
    return tampon.getvalue()


@pytest.mark.parametrize("flux", [True, False])
@pytest.mark.parametrize("champ, ecart", [
    ("valeur", "formulaire"), ("riche", "formulaire"), ("choix", "formulaire"),
    ("apparence", "texte page 1"), ("note", "texte page 1")])
def test_un_montant_de_formulaire_change_est_vu(champ, ecart, flux, tmp_path):
    """Déjà vu : seule la description d'un flux était comparée, pas ce qu'il
    contient, et le texte affiché par un champ n'était pas lu du tout."""
    from app.moteur import contenu

    avant, apres = tmp_path / "avant.pdf", tmp_path / "apres.pdf"
    avant.write_bytes(_formulaire(flux=flux))
    apres.write_bytes(_formulaire(flux=flux))
    assert contenu.comparer(avant, apres)["ecarts"] == []
    apres.write_bytes(_formulaire(flux=flux, **{champ: CHANGE}))
    assert contenu.comparer(avant, apres)["ecarts"] == [ecart]


@pytest.mark.parametrize("change", [{"valeur": CHANGE}, {"apparence": CHANGE}])
def test_un_montant_de_formulaire_change_part_en_revue(change, monkeypatch, sans_fork):
    from app.moteur import desarmement

    vrai = desarmement.desarmer_fichier

    def sabote(chemin):
        chemin.write_bytes(_formulaire(**change))
        return vrai(chemin)

    for profil in PROFILS:  # sans sabotage : aucune fausse alerte
        assert _rapport(_envoyer(_formulaire(), profil=profil))["controles"]["contenu"] in (
            "PASSED", "IDENTICAL")
    monkeypatch.setattr(desarmement, "desarmer_fichier", sabote)
    assert [m["code"] for m in _rapport(_envoyer(_formulaire()))["motifs"]] == ["CONTENU_DIFFERENT"]


def _annotation(pdf, type_, texte):
    """Une annotation qui affiche `texte`."""
    import pikepdf

    N = pikepdf.Name
    forme = pdf.make_stream(b"BT /F1 12 Tf 2 5 Td (" + texte + b") Tj ET")
    forme.Type, forme.Subtype, forme.BBox = N.XObject, N.Form, [0, 0, 200, 20]
    forme.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pikepdf.Dictionary(
        Type=N.Font, Subtype=N.Type1, BaseFont=N.Helvetica)))
    return pdf.make_indirect(pikepdf.Dictionary(
        Type=N.Annot, Subtype=N(type_), F=4, Rect=[72, 600, 272, 620],
        AP=pikepdf.Dictionary(N=forme)))


def _herite(*montants) -> bytes:
    """Pages annotées dont le montant est dans une ressource portée par /Pages."""
    import io

    import pikepdf

    N = pikepdf.Name
    pdf = pikepdf.new()
    formes = pikepdf.Dictionary()
    for n, montant in enumerate(montants):
        page = pdf.add_blank_page(page_size=(595, 842))
        formes[f"/X{n}"] = _annotation(pdf, "/Stamp", b"Montant " + montant).AP.N
        page.Contents = pdf.make_stream(b"q 1 0 0 1 72 700 cm /X%d Do Q" % n)
        page.Annots = pikepdf.Array([_annotation(pdf, "/FreeText", b"NOTE%d" % n)])
        del page.obj["/Resources"]
    pdf.Root.Pages.Resources = pikepdf.Dictionary(XObject=formes)
    tampon = io.BytesIO()
    pdf.save(tampon)
    return tampon.getvalue()


def test_ressources_heritees_ni_fausse_alerte_ni_ecart_manque(tmp_path):
    """Déjà vu : fondre les annotations faisait perdre à la page les ressources
    héritées, donc son texte. Un document inchangé partait en revue."""
    from app.moteur import contenu

    original = _herite(MONTANT, MONTANT)
    for profil in PROFILS:
        controles = _rapport(_envoyer(original, profil=profil))["controles"]
        assert controles["contenu"] == "PASSED", profil
        assert controles["contenu_caracteres_compares"] >= 2 * len("Montant 500 000 F NOTE0")
    avant, apres = tmp_path / "avant.pdf", tmp_path / "apres.pdf"
    avant.write_bytes(original)
    apres.write_bytes(_herite(MONTANT, CHANGE))
    assert contenu.comparer(avant, apres)["ecarts"] == ["texte page 2"]


def _repete(montant=MONTANT, annotee=True, heritage=True, tableau=False, imbrique=False) -> bytes:
    """Trois pages, dont la première figure deux fois dans l'arbre."""
    import io

    import pikepdf

    pdf = pikepdf.open(io.BytesIO(_herite(montant, MONTANT)))
    racine = pdf.Root.Pages
    # pikepdf recopie l'héritage sur les pages dès l'ouverture : on le rétablit.
    ressources = racine.Kids[0].Resources
    if heritage:
        racine.Resources = ressources
    for page in racine.Kids:
        if not annotee:
            del page["/Annots"]
        if heritage:
            del page["/Resources"]
        if tableau:  # un tableau de contenus partagé par les deux répétitions
            page.Contents = pdf.make_indirect(pikepdf.Array([page.Contents]))
    premiere, seconde = racine.Kids
    if imbrique:
        fin = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Pages, Count=2, Kids=[seconde, premiere], Parent=racine))
        racine.Kids = pikepdf.Array([premiere, fin])
    else:
        racine.Kids = pikepdf.Array([premiere, seconde, premiere])
    racine.Count = 3
    if tableau:
        racine.Kids = pdf.make_indirect(racine.Kids)
    tampon = io.BytesIO()
    pdf.save(tampon)
    return tampon.getvalue()


@pytest.mark.parametrize("options", [
    {c: bool(n >> i & 1) for i, c in enumerate(("annotee", "heritage", "tableau", "imbrique"))}
    for n in range(16)], ids=lambda o: "-".join(c for c, oui in o.items() if oui) or "simple")
def test_page_repetee_n_est_pas_un_cycle(options, tmp_path):
    """Déjà vu : une page présente deux fois passait pour un cycle, et le
    document sain partait en revue. Fondue deux fois, elle donnait un faux écart."""
    from app.moteur import contenu
    from app.worker import enfant

    avant, apres = tmp_path / "avant.pdf", tmp_path / "apres.pdf"
    avant.write_bytes(_repete(**options))
    from pypdf import PdfReader

    noeuds = PdfReader(avant).trailer["/Root"]["/Pages"]["/Kids"]  # le cas testé est le bon
    assert ("/Resources" in noeuds[0].get_object()) != options["heritage"]
    assert options["imbrique"] or noeuds[0] == noeuds[2]
    for desarmer in (True, False):
        rapport = enfant._traiter("compresser", avant, apres, False, None, desarmer)
        assert (rapport.pages, rapport.controles["contenu"]) == (3, "PASSED"), rapport.avertissements
        assert contenu.comparer(avant, apres)["ecarts"] == []
    apres.write_bytes(_repete(CHANGE, **options))
    assert contenu.comparer(avant, apres)["ecarts"] == ["texte page 1", "texte page 3"]


def test_contenus_partages_par_deux_pages_distinctes(tmp_path):
    """Le texte fondu dans une page apparaissait aussi dans l'autre."""
    import pikepdf

    from app.moteur import contenu
    from app.worker import enfant

    avant, apres = tmp_path / "avant.pdf", tmp_path / "apres.pdf"
    avant.write_bytes(_herite(MONTANT, MONTANT))
    with pikepdf.open(avant, allow_overwriting_input=True) as pdf:
        un, deux = pdf.Root.Pages.Kids
        un.Contents = deux.Contents = pdf.make_indirect(pikepdf.Array([un.Contents]))
        pdf.save(avant)
    fondus = [fondu for _, fondu in contenu._textes(avant)]
    assert ["NOTE0" in t for t in fondus] == [True, False]
    assert ["NOTE1" in t for t in fondus] == [False, True]
    for desarmer in (True, False):
        rapport = enfant._traiter("compresser", avant, apres, False, None, desarmer)
        assert rapport.controles["contenu"] == "PASSED"


def test_vrai_cycle_de_pages_non_compare(tmp_path):
    import pikepdf

    from app.moteur import contenu

    chemin = tmp_path / "cycle.pdf"
    chemin.write_bytes(_herite(MONTANT))
    with pikepdf.open(chemin, allow_overwriting_input=True) as pdf:
        pdf.Root.Pages.Kids.append(pdf.Root.Pages)
        pdf.save(chemin)
    with pytest.raises(ValueError, match="cyclique"):
        contenu._sans_heritage(chemin)


@pytest.mark.parametrize("type_", ["/FileAttachment", "/Screen", "/Movie", "/RichMedia"])
@pytest.mark.parametrize("texte, codes", [(b"Montant 5", ["CONTENU_DIFFERENT"]), (b"", [])])
def test_annotation_retiree_avec_son_texte_part_en_revue(type_, texte, codes):
    """Voulu : le désarmement a retiré un élément, et du texte visible avec."""
    import io

    import pikepdf

    pdf = pikepdf.open(io.BytesIO(ORIGINAL))
    pdf.pages[0].Annots = pikepdf.Array([_annotation(pdf, type_, texte)])
    tampon = io.BytesIO()
    pdf.save(tampon)
    rapport = _rapport(_envoyer(tampon.getvalue()))
    assert rapport["desarmement"]["verdict"] == "SANITIZED"
    assert [m["code"] for m in rapport["motifs"]] == codes


@pytest.fixture
def sans_fork(monkeypatch):
    """Le worker n'a qu'un fil d'exécution, pytest plusieurs : macOS y interdit
    de charger pdfium après un `fork`. Ici, tout se passe dans ce processus."""
    from app.moteur import contenu, rendu

    for module in (contenu, rendu):
        monkeypatch.setattr(module, "executer", lambda mesure, arguments, _: mesure(*arguments))
    monkeypatch.setattr(transport, "executer", _dans_ce_processus)


def _dans_ce_processus(operation, entree, sortie, pdfa, taille_cible, desarmer):
    from app.worker import enfant

    rapport = enfant._traiter(operation, entree, sortie, pdfa, taille_cible, desarmer)
    return {"statut": "ok", "rapport": rapport.resume()}


def test_comparaison_impossible_part_en_revue(monkeypatch, sans_fork):
    from app.moteur import contenu

    monkeypatch.setattr(contenu, "comparer_livrable", lambda *_: None)
    assert [m["code"] for m in _rapport(_envoyer(ORIGINAL))["motifs"]] == ["CONTENU_NON_VERIFIE"]


# --- pièces simultanées, pièces retraitées ----------------------

def _constats(reponse) -> dict:
    """Le rapport sans ce qui varie d'un passage à l'autre, même seul : durée,
    identifiant, et quelques octets d'écriture du PDF."""
    variables = ("requete_id", "duree_s", "timings_ms", "empreintes", "taille_apres", "gain_pct")
    return {c: v for c, v in _rapport(reponse).items() if c not in variables}


def test_les_pieces_simultanees_ne_s_influencent_pas(scan_200dpi, pdf_signe):
    from concurrent.futures import ThreadPoolExecutor

    import pypdfium2

    pieces = [_document(b"Client numero %d" % n) for n in range(4)]
    pieces += [scan_200dpi.read_bytes(), pdf_signe.read_bytes()]
    seules = [_constats(_envoyer(p)) for p in pieces]
    with ThreadPoolExecutor(4) as groupe:
        ensemble = list(groupe.map(_envoyer, pieces * 2))
    for i, reponse in enumerate(ensemble):
        n = i % len(pieces)
        assert _constats(reponse) == seules[n]
        if n < 4:  # chacun repart avec SA pièce
            texte = pypdfium2.PdfDocument(reponse.content)[1].get_textpage().get_text_range()
            assert texte == f"Client numero {n}"


@pytest.mark.parametrize("profil", PROFILS)
def test_retraiter_ne_degrade_pas(profil, scan_200dpi, tmp_path):
    from app.moteur import rendu

    passages = [_envoyer(scan_200dpi.read_bytes(), profil=profil)]
    for _ in range(2):
        passages.append(_envoyer(passages[-1].content, profil=profil))
    fichiers = []
    for i, reponse in enumerate(passages):
        fichiers.append(tmp_path / f"{i}.pdf")
        fichiers[-1].write_bytes(reponse.content)
    rapports = [_rapport(r) for r in passages]
    assert rapports[0]["transformations"][0]["statut"] == "APPLIED"
    for rapport, fichier in zip(rapports[1:], fichiers[1:]):
        assert rapport["transformations"][0]["statut"] == "NOT_RETAINED"  # plus de recompression
        assert rapport["dpi_final"] == rapports[0]["dpi_final"]
        assert rapport["decision"] == rapports[0]["decision"]
        assert rendu.pire_ecart(fichiers[0], fichier)["ecart_tuile"] < 1


def test_rapport_impossible_a_raccourcir_n_est_pas_envoye(modele_rapport):
    with pytest.raises(ValueError, match="impossible à raccourcir"):
        entete.encoder({**modele_rapport, "action": "x" * 3000})


def test_rapport_trop_gros_donne_une_erreur_nette(monkeypatch):
    monkeypatch.setattr(entete, "RAPPORT_MAX_OCTETS", 100)
    client = TestClient(application.app, raise_server_exceptions=False)
    reponse = client.post("/v1/normaliser", files={"fichier": ("a.pdf", ORIGINAL)})
    assert (reponse.status_code, reponse.json()["code"]) == (500, "ERREUR_INTERNE")
