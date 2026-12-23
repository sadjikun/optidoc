# Guide d'intégration

Pour brancher votre application sur OptiDoc. Pour une vue d'ensemble, commencez par le
[README](../README.md). La référence machine est [`openapi.json`](../integration/openapi.json) ;
sur un service lancé, `/docs` permet de la lire et d'essayer les appels dans le navigateur.

- [Un seul appel](#un-seul-appel)
- [La réponse](#la-réponse)
- [Motifs de revue](#motifs-de-revue)
- [Autres champs du rapport](#autres-champs-du-rapport)
- [Les erreurs](#les-erreurs)
- [Bonnes pratiques client](#bonnes-pratiques-client)
- [Exemples prêts à l'emploi](#exemples-prêts-à-lemploi)
- [Versions et compatibilité](#versions-et-compatibilité)

## Du dépôt au classement : exemple d’un portail client

1. Un client envoie une photo. Transmettez-la avec le profil `kyc` et un identifiant technique sans donnée personnelle.
2. Vérifiez le statut HTTP. En cas d’erreur, lisez le code de l’erreur : ne sauvegardez pas la réponse comme un PDF.
3. Sur succès, lisez le rapport **avant** de classer le document. Avec `PROCESSED`, poursuivez le parcours prévu. Avec `REVIEW_REQUIRED`, affichez les motifs et dirigez le fichier vers l’équipe habilitée.
4. Si le rapport manque, est illisible ou contient une décision inconnue, suspendez le classement automatique. Un HTTP 200 indique qu’un fichier est disponible, pas qu’il est approuvé.

Exemple : une pièce signée peut revenir inchangée avec un HTTP 200. Le motif `DOCUMENT_SIGNE_NON_DESARME` signifie que le service n’a pas retiré les contenus actifs pour préserver les octets signés. Il ne valide pas la signature.

## Un seul appel

```
POST /v1/normaliser?profil=kyc
Content-Type: multipart/form-data   (champ « fichier »)
X-Request-ID: <votre identifiant de dossier/pièce>   (optionnel, recommandé)
X-API-Key: <clé>                                     (si le serveur l'exige)
```

| Profil | Compression | Désarmement | PDF/A | Usage |
|---|---|---|---|---|
| `kyc` (défaut) | oui | **oui** | non | Pièce justificative qui entre dans le SI |
| `archivage` | oui | **oui** | **oui** : PDF/A-2b (PDF ou image), si le document le permet | Versement GED/SAE |
| `optimisation` | oui | **non** | non | Réduire la taille d'un document de confiance |
| `messagerie` | oui, avec garde-fou à 10 Mo | **non** | non | Pièce jointe de mail |

> ⚠ **Sans désarmement, le contenu actif passe.** Avec `optimisation` et `messagerie`, un PDF
> qui porte du JavaScript ou une action à l'ouverture la garde, et la décision vaut quand même
> `PROCESSED` (`desarmement: null` dans le rapport). Pour tout document d'origine externe qui
> entre dans le SI, utilisez `kyc` ou `archivage`.

- **Formats acceptés** : `.pdf`, `.jpg`, `.jpeg`, `.png`, `.heic`, `.heif`. L'extension du
  nom de fichier est lue sans tenir compte de la casse (`SCAN.PDF` est accepté).
- **Profil** : en minuscules exactement (`KYC` → 422 `PARAMETRE_INVALIDE`).
- **Plafonds** (taille, pages, pixels, délai) : annoncés par `GET /v1/info`. Contrôlez-les
  avant l'envoi pour éviter un aller-retour inutile.

## La réponse

**200** : le corps **est le PDF** (`application/pdf`). Le **rapport** est un JSON dans
l'en-tête `X-OptiDoc-Rapport`, au schéma `RapportV1`.
- Les caractères non ASCII y sont échappés (`\u00e9`) : n'importe quel parseur JSON les décode.
- Taille : 2,8 Ko au plus, pour que tous les en-têtes de la réponse tiennent sous 4 Ko, la limite
  par défaut de certains proxys. Au-delà, les libellés et les listes sont raccourcis et `tronque` vaut
  `true`. Les codes, les contrôles et les empreintes ne sont jamais raccourcis.

```json
{
  "schema_version": "1.1",
  "requete_id": "dossier-881:piece.3",
  "fichier": "cni_recto.jpg",
  "decision": "REVIEW_REQUIRED",
  "motifs": [{"code": "PDFA_NON_CERTIFIE", "libelle": "PDF/A déclaré, conformité non certifiée pour ce fichier"}],
  "profil": "archivage",
  "taille_avant": 337179, "taille_apres": 142779, "gain_pct": 57.7,
  "empreintes": {"entree_sha256": "547b…", "sortie_sha256": "c008…"},
  "desarmement": {"applique": true, "verdict": "CLEAN", "retire": []},
  "controles": {"pagination": "PASSED", "pdfa": "DECLARED", "contenu_cible": "PASSED",
                "rendu": "PASSED", "rendu_pages_comparees": 1,
                "contenu": "PASSED", "contenu_caracteres_compares": 0},
  "transformations": [
    {"nom": "CONVERSION", "statut": "APPLIED", "methode": "PDF", "raison": null},
    {"nom": "COMPRESSION", "statut": "APPLIED", "methode": "DOWNSAMPLED", "raison": null},
    {"nom": "PDFA", "statut": "APPLIED", "methode": "PDFA_2B", "raison": null},
    {"nom": "DESARMEMENT", "statut": "APPLIED", "methode": null, "raison": null}
  ],
  "identique_original": false, "document_signe": false, "tronque": false,
  "avertissements": [], "action": "…", "pages": 1, "…": "…"
}
```

**Branchez votre traitement sur `decision`** :
- `PROCESSED` : le PDF a passé tout ce que le profil demande et peut être intégré tel quel.
  Cela ne veut pas dire « désarmé » : voir l'avertissement sur les profils ci-dessus ;
- `REVIEW_REQUIRED` : un humain doit regarder la pièce. Les raisons sont dans `motifs`,
  le PDF est quand même livré.

## Motifs de revue

| Code motif | Quand | Ce que vérifie le relecteur |
|---|---|---|
| `PDFA_NON_CERTIFIE` | **Toujours en `archivage`** quand le PDF/A est produit : OptiDoc pose le marqueur PDF/A mais ne fait pas valider chaque fichier par un validateur (veraPDF). Sur nos tests, scans et images passent veraPDF | Selon votre politique d'archivage : accepter le PDF/A déclaré, ou le faire valider par votre outil |
| `PDFA_NON_APPLIQUE` | `archivage` sur un document hors périmètre PDF/A (polices embarquées, signature) : un PDF normal est livré | Décider si un PDF non-PDF/A est acceptable pour ce versement |
| `DOCUMENT_SIGNE_NON_DESARME` | `kyc`/`archivage` sur un PDF signé : rendu intact, car désarmer invaliderait la signature | Faire examiner la pièce selon la procédure prévue pour les signatures |
| `CONTENU_ACTIF_CONSERVE` | Avec `DOCUMENT_SIGNE_NON_DESARME` : ce PDF signé contient un script, une action ou un fichier joint, laissé en place. Le détail est dans `desarmement.restant` | **Ne pas l'ouvrir sur un poste ordinaire.** Demander un exemplaire sans contenu actif, ou refuser la pièce |
| `DESARMEMENT_NON_VERIFIE` | La re-vérification du désarmement sur le PDF livré n'a pas abouti | Traiter la pièce comme non désarmée |
| `RENDU_DIFFERENT` | L'aspect du PDF livré s'écarte nettement de celui du PDF reçu. Peut aussi venir d'un élément visible retiré par le désarmement (vidéo, par exemple) | Comparer avec l'original, et garder l'original en cas de doute |
| `RENDU_NON_VERIFIE` | La comparaison visuelle n'a pas pu se faire. Le PDF est livré, sans cette garantie | Faire comparer le résultat dans un environnement de lecture adapté |
| `RENDU_PARTIEL` | `kyc`/`archivage` : aucun écart vu, mais une partie des pages seulement a été comparée (document de plus de 200 pages, ou très lent à afficher) | Parcourir le PDF livré |
| `CONTENU_DIFFERENT` | Le texte, une valeur de formulaire ou un signet du PDF livré n'est pas celui du PDF reçu. Peut aussi venir d'une vidéo ou d'une pièce jointe retirée par le désarmement, si elle affichait du texte : `desarmement.retire` la cite alors | Garder l'original, et comparer les montants, les dates et les noms |
| `CONTENU_NON_VERIFIE` | La comparaison du texte et des formulaires n'a pas abouti | Comparer le PDF livré avec l'original |
| `RAPPORT_INCOHERENT` | Deux informations du rapport se contredisent. Ne devrait pas arriver | Vérifier la pièce à la main, et prévenir l'exploitant |
| `CONTROLE_NON_EFFECTUE` | Un contrôle obligatoire n'a pas de résultat. Ne devrait pas arriver | Vérifier la pièce à la main, et prévenir l'exploitant |
| `TAILLE_AU_DELA_CIBLE` | `messagerie` : le PDF dépasse 10 Mo malgré la compression. Si même 100 dpi n'aurait pas suffi, c'est la version à 150 dpi qui est livrée, plus lisible | Envoyer autrement (lien, découpage) |
| `STRUCTURE_ABIMEE_SIGNE` | PDF signé à la structure abîmée, livré sans réparation (réparer casserait la signature) | Demander un nouvel exemplaire |

En pratique, **un flux `archivage` part donc toujours en revue** dans cette version : soit
`PDFA_NON_CERTIFIE`, soit `PDFA_NON_APPLIQUE`. Si votre politique accepte un PDF/A déclaré,
traitez `PDFA_NON_CERTIFIE` seul comme intégrable.

## Vérifier un rapport après coup

Avec le fichier envoyé, le PDF reçu et le rapport (la valeur de l'en-tête, dans un fichier), un
outil refait les constats et dit s'ils correspondent :

```bash
docker run --rm --network none -v "$PWD:/pieces:ro" optidoc:0.8.0 \
  python -m app.outils.verifier_rapport /pieces/original.jpg /pieces/recu.pdf /pieces/rapport.json
```

Code de sortie : `0` tout correspond, `1` au moins un écart constaté, `2` vérification impossible
(fichier illisible, profil inconnu, comparaison non aboutie). **`2` ne dit rien contre le rapport.**
Il refait les empreintes, les tailles, les pages, la signature, le contenu actif, la comparaison
avec l'original et la décision. Il affiche ce qu'il ne peut pas refaire (durées, étapes suivies).
Utilisez la même version d'OptiDoc que celle du traitement. Le rapport n'est pas signé : l'outil
prouve qu'il décrit bien ces deux fichiers, pas qui l'a produit.

## Autres champs du rapport

Le rapport porte aussi :
- les **empreintes SHA-256** de l'entrée et de la sortie (chaîne de preuve : quel fichier
  reçu a produit quel PDF) ;
- le **verdict de désarmement** : `CLEAN`, `SANITIZED` (avec la liste `retire`) ou
  `SKIPPED_SIGNED` ;
- `document_signe` : `true` si le PDF est signé, donc rendu tel quel. **Basez-vous sur ce champ**, pas
  sur `signatures`, qui peut être vide si la signature est illisible ;
- les **signatures** d'un document signé (`signatures`) : signataire,
  émetteur du certificat, date, raison, et `couvre_tout_le_fichier` (`false` si des ajouts ont suivi).
  **OptiDoc ne vérifie rien de tout cela**, un certificat peut être fabriqué. Montrez ces
  informations et `desarmement.restant` à la personne, et faites-lui confirmer avant de lui donner
  le fichier : c'est ce que fait la page web. Le nom du signataire est une donnée personnelle ;
  notre journal ne l'enregistre pas ;
- les **contrôles** faits sur le PDF livré. `structure: REPAIRED` signale un PDF abîmé
  qui a été réparé. Une clé absente de `controles` veut dire « contrôle sans objet pour ce
  profil » : lisez ces clés de façon tolérante ;
- la **comparaison visuelle** (`controles.rendu`) entre le PDF reçu et le PDF livré : `IDENTICAL`
  (mêmes octets), `PASSED` (toutes les pages), `PARTIAL` (une partie des pages, sans écart),
  `DIFFERENT` ou `UNAVAILABLE`. `rendu_pages_comparees` dit combien de
  pages ont été regardées, sur `pages` : toutes en général, 200 au plus sur un gros document. Pour
  une image, la référence est sa conversion en PDF ;
- la **comparaison du contenu** (`controles.contenu`) : le texte de toutes les pages, y compris
  celui qu'affichent les champs et les annotations, les valeurs du formulaire et les signets. `contenu_caracteres_compares` à `0` veut dire qu'il n'y avait pas de texte
  à comparer : sur un scan ou une photo, les chiffres sont des pixels et ce contrôle ne les lit pas ;
- les **transformations**, dans l'ordre, en codes stables : `APPLIED` (a réécrit le fichier),
  `NOT_RETAINED` (essayée, résultat écarté) ou `NOT_APPLIED` (demandée, mais pas possible).
  `action` dit la même chose en une phrase, à afficher seulement ;
- `identique_original` : `true` si le PDF livré est le fichier reçu, octet pour octet ;
- avec `kyc` et `archivage`, le PDF est **toujours réécrit**, même quand il n'y a rien à retirer :
  il ressort rarement identique à l'octet près (document signé, ou déjà préparé par OptiDoc) ;
- `gain_pct` peut être **négatif**. Le désarmement et la mise en PDF/A réécrivent le
  document : un petit PDF déjà optimal peut grossir de quelques centaines d'octets.

### Quand le contrat évolue

En version 1.x, nous pouvons ajouter des champs et des codes, jamais en retirer ni en changer le sens.
Ignorez donc ce que vous ne connaissez pas, et traitez un motif inconnu comme une demande de revue.
Le schéma 1.0 interdisait les champs inconnus : un client qui valide avec lui doit passer au schéma
actuel. Une rupture donnerait une version 2, sur une autre adresse.

## Les erreurs

Toute erreur est un `application/problem+json` (RFC 9457) avec un **`code` stable**.
Branchez-vous sur `code`, jamais sur `detail`. `detail` est un libellé lisible, qui peut
évoluer et citer la bibliothèque de décodage, mais qui ne contient jamais de chemin
interne du serveur.

```json
{"type": "urn:optidoc:erreur:PDF_CHIFFRE", "title": "PDF chiffré ou protégé par mot de passe",
 "status": 422, "detail": "PDF chiffré ou protégé par mot de passe : traitement refusé",
 "code": "PDF_CHIFFRE", "requete_id": "dossier-881:piece.3"}
```

| Code | HTTP | Que faire |
|---|---|---|
| `FORMAT_NON_PRIS_EN_CHARGE` | 400 | Format refusé : ne pas réessayer |
| `AUTHENTIFICATION_REQUISE` | 401 | Envoyer `X-API-Key` |
| `ORIGINE_REFUSEE` | 403 | Envoi fait par la page d'un autre site web, sur un serveur sans clé. Appeler OptiDoc depuis votre serveur, ou configurer une clé |
| `RESSOURCE_INTROUVABLE` | 404 | Vérifier l'URL |
| `METHODE_NON_AUTORISEE` | 405 | Vérifier la méthode HTTP |
| `ENVOI_INTERROMPU` | 408 | Plus rien reçu pendant 60 s au milieu de l'envoi, ou envoi de plus de 600 s : vérifier le réseau, puis renvoyer |
| `LIMITE_DEPASSEE` | 413 | Fichier trop gros (refusé pendant l'envoi), image trop grande, ou document trop lourd une fois décompressé (voir `/v1/info`) |
| `PARAMETRE_INVALIDE` | 422 | Requête mal formée (détail dans `erreurs`) |
| `DOCUMENT_ILLISIBLE` | 422 | Fichier corrompu, tronqué, ou d'un autre format que ceux acceptés (un PNG nommé `.pdf`, un TIFF ou un WebP nommé `.jpg`). Ces cas ne sont pas distingués : redemander le fichier |
| `PDF_CHIFFRE` | 422 | Demander la version sans mot de passe |
| `PLAFOND_PAGES` | 422 | Trop de pages (voir `/v1/info`) |
| `DESARMEMENT_IMPOSSIBLE` | 422 | Contenu actif impossible à retirer sûrement : pièce à traiter hors circuit |
| `CONTROLE_SORTIE_ECHOUE` | 422 | Le PDF produit n'a pas passé les contrôles : rien n'est livré |
| `DELAI_DEPASSE` | 422 | Fichier pathologique (trop complexe) |
| `ANTIVIRUS_REFUS` | 422 | Fichier refusé par l'antivirus |
| `DOCUMENT_REFUSE` | 422 | Autre refus motivé (voir `detail`) |
| `ERREUR_INTERNE` | 500 | Incident : transmettre `requete_id` à l'exploitant |
| `CAPACITE_ATTEINTE` | 503 | Saturé (traitements, attente ou envois en cours). Peut arriver avant, pendant ou jusqu'à 60 s après l'envoi : réessayer après `Retry-After` (en secondes) |
| `ANTIVIRUS_INDISPONIBLE` | 503 | Antivirus injoignable (posture fail-closed) : réessayer plus tard (pas de `Retry-After`) |
| `SERVICE_INDISPONIBLE` | 503 | Service non prêt : réessayer plus tard (pas de `Retry-After`) |

## Bonnes pratiques client

- **Corrélation** : envoyez `X-Request-ID`, 1 à 128 caractères parmi `A-Za-z0-9._:-`.
  - Il revient dans l'en-tête de réponse `X-Request-ID`, dans le rapport (`requete_id`),
    dans les erreurs et dans le journal d'audit. Sans lui, OptiDoc en génère un.
  - **Un identifiant hors format n'est pas refusé : il est remplacé par un identifiant
    généré.** Validez le format avant l'envoi, ou comparez l'en-tête reçu à celui envoyé.
- **Délai client** : réglez-le au-delà de l'attente et du traitement réunis
  (`limites.attente_max_s` + `limites.delai_max_s` dans `/v1/info`, 360 s par défaut), plus
  une minute si un antivirus est branché : par exemple 450 s. Dans nos
  essais, une pièce prend en général moins d'une seconde.
- **Transferts lents** : un envoi ou une lecture de réponse s'arrête après 60 s sans aucun
  octet, ou après 600 s au total (réglable). L'envoi reçoit alors un `408` ; une réponse est
  coupée. Lisez toute la réponse avant de traiter le PDF, et vérifiez `sortie_sha256`.
- **Déconnexion** : si le client coupe la connexion, le traitement en cours va à son terme,
  puis tout est purgé. Rien n'est conservé et il n'y a rien à annuler.
- **Réessais** : uniquement sur `503`, et une fois sur `408`. Pour `CAPACITE_ATTEINTE`, attendre `Retry-After`
  secondes. Pour les autres 503, attente croissante (par exemple 5, 15, 30 s). Au plus
  cinq essais. Ne réessayez jamais un autre `4xx`.
- **Idempotence** : réessayer est sans effet de bord, puisque rien n'est conservé côté
  serveur. Le PDF produit peut toutefois différer octet pour octet d'un appel à l'autre
  (constaté avec le profil `archivage`). Ne dédupliquez donc pas sur
  `sortie_sha256`, mais sur `entree_sha256` et le profil.

## Exemples prêts à l'emploi

| Langage | Fichier | Lancer |
|---|---|---|
| shell + curl | [`integration/exemples/normaliser.sh`](../integration/exemples/normaliser.sh) | `./normaliser.sh piece.pdf archivage` |
| Python | [`integration/exemples/client.py`](../integration/exemples/client.py) | `python client.py piece.jpg --profil kyc` |
| Java 11+ | [`integration/exemples/Normaliser.java`](../integration/exemples/Normaliser.java) | `java Normaliser.java piece.heic` |
| Node.js 18+ | [`integration/exemples/normaliser.mjs`](../integration/exemples/normaliser.mjs) | `node normaliser.mjs piece.png archivage` |

Ces exemples sont exécutés en CI contre la pile compose
([`integration/verifier.sh`](../integration/verifier.sh)) : s'ils sont dans le dépôt, ils marchent.

Pour générer un client typé, utilisez [`integration/openapi.json`](../integration/openapi.json)
(OpenAPI 3.1) avec votre outil habituel (openapi-generator, NSwag…).

## Versions et compatibilité

- La route `/v1/…` et le rapport `schema_version` 1.x sont **stables**. Les ajouts de champs
  optionnels, de codes d'erreur ou de codes de motif sont compatibles : votre client doit
  ignorer les champs inconnus et traiter un code inconnu comme sa famille HTTP.
- Retirer ou renommer quoi que ce soit = nouvelle route `/v2/…`. `/v1` reste servie.
- Le contrat est figé dans `integration/openapi.json`. Un test échoue si l'API s'en écarte
  sans mise à jour délibérée.
- `/compresser`, `/convertir` et `/sante` sont des routes historiques, **dépréciées** :
  utilisez `/v1/normaliser`, `/v1/info` et `/health/ready`. Leurs réponses portent les
  en-têtes `Deprecation` (RFC 9745) et `Link: <…>; rel="successor-version"`.
