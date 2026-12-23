# OptiDoc

**Préparer les fichiers reçus et protéger les systèmes qui les ouvrent et les stockent.**

Photos, PDF, pièces jointes : nos systèmes reçoivent chaque jour des fichiers venus de l'extérieur. Souvent, ils sont enregistrés tels quels, avant que quiconque les ait ouverts ou contrôlés. Chaque fichier devient alors une porte d'entrée possible dans le système.

OptiDoc se place entre la réception d'un fichier et son enregistrement. Il reçoit une image ou un PDF, et rend un PDF allégé et contrôlé, avec un rapport qui dit si la pièce peut être enregistrée ou si une personne doit la regarder. Vous pouvez y relier le portail d'une application, ou l'appeler par API depuis n'importe quel système.

> **Pour qui ?** OptiDoc a d'abord été pensé pour les banques et les systèmes critiques. Il convient aussi à toute application qui reçoit des fichiers de formats variés. Aujourd'hui, il accepte les PDF et les images JPG, PNG et HEIC.

![Le parcours d'une pièce : réception, conversion, désarmement, contrôle, puis trois issues possibles](docs/schemas/parcours.png)

[Intégrer](docs/integration.md) · [Installer](docs/deploiement.md) · [Examiner la sécurité](docs/menaces_for_rssi.html) · [Avec un agent IA](#avec-un-agent-ia)

## Que faire de la pièce reçue ?

Pour chaque fichier traité, OptiDoc rend un PDF, un compte rendu et une indication sur la suite. Voici trois exemples avec le profil **pièce client** (`kyc`).

| Situation | Réponse | Suite à donner |
|---|---|---|
| La photo a été convertie et les contrôles ont réussi. | `PROCESSED` | Transmettre le PDF au dossier client. |
| Le document porte une signature que le service a détectée. Le modifier risquerait de l’invalider. | `REVIEW_REQUIRED` | Examiner le motif et appliquer votre procédure avant de classer l’original. |
| Le PDF est illisible et ne peut pas être réparé. | Erreur avec motif, sans PDF | Demander une autre copie. |

Ces indications portent sur le fichier. Elles ne prouvent ni l’identité du client ni l’authenticité du justificatif.

## Comment OptiDoc protège-t-il les documents et vos systèmes ?

- **Pendant la lecture.** Dans le déploiement Docker Compose fourni, le programme qui ouvre les pièces travaille à l’écart de votre réseau. Les traitements ont des dossiers séparés.
- **Avant la livraison.** Pour une pièce client non signée, OptiDoc retire notamment les scripts et pièces jointes ciblés. Un autre lecteur contrôle le résultat. Si la comparaison visuelle ne couvre qu’une partie des pages, une personne doit examiner la pièce.
- **Après la livraison.** Le service supprime les fichiers temporaires. Il garde dans les journaux des informations techniques, dont les empreintes numériques qui permettent de comparer l’entrée et la sortie. Vous gérez l’accès et la conservation de ces journaux.

![L'architecture : l'API a le réseau mais n'ouvre aucun document ; le worker ouvre les documents mais n'a pas de réseau](docs/schemas/architecture.png)

Pour un fichier externe, choisissez **pièce client** ou **archivage**. Les autres profils sont réservés aux documents de confiance. [Voir les limites des contrôles](docs/menaces_for_rssi.html).

## Essayer

Il faut Docker avec Compose v2.

```bash
docker compose up -d --build --wait
./integration/exemples/normaliser.sh ma-piece.jpg kyc
```

Le PDF est écrit à côté de l'original (`ma-piece_optidoc.pdf`) et le rapport s'affiche.
Pour essayer à la souris, ouvrez <http://127.0.0.1:8127/>. La documentation interactive de l'API
est sur <http://127.0.0.1:8127/docs>.

Le service de traitement (worker) refuse de démarrer ? Votre noyau Linux n'offre sans doute pas l'isolation demandée :
voir [Landlock](docs/deploiement.md#landlock).

## Appeler l'API

Un seul appel suffit :

```bash
curl -F "fichier=@ma-piece.jpg" -D entetes.txt -o sortie.pdf \
     "http://127.0.0.1:8127/v1/normaliser?profil=kyc"
```

Le corps de la réponse est le PDF. Le rapport est dans l'en-tête `X-OptiDoc-Rapport`. Extrait :

```json
{
  "decision": "PROCESSED",
  "motifs": [],
  "taille_avant": 3386015,
  "taille_apres": 378494,
  "desarmement": {"applique": true, "verdict": "CLEAN", "retire": []}
}
```

Basez votre traitement sur `decision` :

- `PROCESSED` : les contrôles demandés pour ce profil ont réussi ;
- `REVIEW_REQUIRED` : le PDF est livré, mais un humain doit le regarder. `motifs` dit pourquoi.

### Choisir un profil

| Profil | Pour | Compresse | Retire le contenu actif | PDF/A |
|---|---|:---:|:---:|:---:|
| `kyc` (défaut) | une pièce justificative reçue | ✓ | ✓ | |
| `archivage` | préparer un PDF pour archivage | ✓ | ✓ | ✓ si possible |
| `optimisation` | alléger un document de confiance | ✓ | | |
| `messagerie` | une pièce jointe, 10 Mo visés | ✓ | | |

> ⚠ **Un document venu de l'extérieur ? Prenez `kyc` ou `archivage`.** Les deux autres profils
> laissent passer le JavaScript et les actions automatiques, même avec `PROCESSED`.

Dans cette version, `archivage` demande toujours une revue humaine
([pourquoi](docs/integration.md#motifs-de-revue)).

## Ce qu'OptiDoc ne fait pas

- **Ce n’est pas un système de gestion électronique des documents (GED)** : il ne classe pas vos pièces et ne les archive pas.
- **Ce n'est pas un antivirus** : il retire le contenu actif connu des PDF, il ne détecte pas
  tous les fichiers malveillants. Vous pouvez lui brancher ClamAV.
- **Un PDF signé est rendu intact** : le modifier casserait la signature. Le rapport dit qui annonce
  l'avoir signé, sans vérifier que la signature est authentique. Avec `kyc` et
  `archivage`, il part en revue, et le rapport signale s'il contient du code actif.

## Aller plus loin

| Vous voulez… | Lisez |
|---|---|
| Brancher votre application : rapport, erreurs, réessais | [Guide d'intégration](docs/integration.md) |
| Voir un client complet | [curl](integration/exemples/normaliser.sh) · [Python](integration/exemples/client.py) · [Java](integration/exemples/Normaliser.java) · [Node.js](integration/exemples/normaliser.mjs) |
| Générer un client | [`openapi.json`](integration/openapi.json) |
| Installer, configurer, surveiller | [Guide de déploiement](docs/deploiement.md) |
| Examiner la sécurité | [Dossier sécurité](docs/menaces_for_rssi.html) (à ouvrir dans un navigateur) |

## Avec un agent IA

[`AGENTS.md`](AGENTS.md) résume le projet pour un agent : trajet d'une pièce, fichiers à lire, commandes, règles à respecter. Claude Code le charge tout seul depuis le dossier du projet. Avec un autre outil, commencez par :

> Lis `AGENTS.md`, puis explique-moi ce que fait OptiDoc et comment y relier mon application.

## Développer

Il faut Python 3.13 et `qpdf`.

```bash
python3.13 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest
.venv/bin/uvicorn app.api.application:app --reload    # http://127.0.0.1:8000
```

| Dossier | Contenu |
|---|---|
| `app/api` | Reçoit les requêtes. N'ouvre jamais un document |
| `app/worker` | Isole le traitement de chaque fichier |
| `app/moteur` | Compresse, convertit, retire le contenu actif, met en PDF/A |
| `app/commun` | Contrat, codes d'erreur, limites |
| `app/outils` | Mesure sur un dossier, export du contrat |

Les règles à respecter pour modifier le code sont dans [`AGENTS.md`](AGENTS.md).

Licence : [Apache-2.0](LICENSE). Les bibliothèques installées gardent la leur : en particulier,
la version compilée de `pillow-heif` (lecture des photos HEIC) est sous GPLv2. À prendre en compte avant de redistribuer l'image Docker.
