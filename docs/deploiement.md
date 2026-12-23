# Guide de déploiement

Pour installer OptiDoc, le configurer et le surveiller. Pour une vue d'ensemble, commencez par
le [README](../README.md).

- [Topologie](#topologie)
- [Landlock](#landlock)
- [Exploitation](#exploitation)
- [Configuration](#configuration)

## Premier essai sur une machine de test

Depuis la racine du projet, avec Docker Compose v2 et un hôte Linux compatible :

```bash
docker compose up -d --build --wait
docker compose ps
curl -fsS http://127.0.0.1:8127/health/ready
```

Attendez une réponse indiquant `transport: uds` et `isolation: landlock`. Ouvrez ensuite <http://127.0.0.1:8127/> et déposez une photo fictive. Vérifiez le PDF, le rapport et la décision. Ce premier essai ne valide pas la capacité sous charge.

| Symptôme | Première vérification |
|---|---|
| Le service de traitement ne démarre pas | Consultez `docker compose logs worker` et la section Landlock. Ne retirez pas les protections pour faire passer la sonde. |
| Le processus répond mais la disponibilité renvoie 503 | Vérifiez le canal local, l’isolation demandée et la connexion à l’antivirus si configuré. |
| Les envois échouent sous charge | Distinguez un fichier trop gros (413) d’une capacité momentanément insuffisante (503 avec `Retry-After`). Comparez `optidoc_reception_bytes` au budget par processus, et `optidoc_waiting` au nombre de pièces permis en attente. |
| Des fichiers restent dans le volume d’échange | `optidoc_request_directories` (sur `/metrics`) compte les dossiers présents. Sans pièce en cours (`optidoc_active` à 0), il doit valoir 0. Sinon, cherchez « Purge incomplète » dans les journaux ; un redémarrage de l’API fait le ménage. |

Avant d’ouvrir l’accès aux applications, configurez la clé, le chiffrement des échanges et les limites de débit. Définissez les accès aux journaux et vérifiez la suppression des fichiers après une interruption. [Liste de contrôle sécurité](menaces_for_rssi.html).

## Topologie

`docker-compose.yml` est **la** configuration de production. C'est la seule où le programme qui ouvre les fichiers (worker) est isolé du réseau de la banque.

```
client ──HTTP──▶ api (FastAPI, ne décode pas les pages) ──socket Unix (volume spool)──▶ worker
                                                                   network_mode: none,
                                                                   read-only, cap_drop ALL,
                                                                   Landlock par requête
```

- **Image unique** : python:3.13-slim épinglée par empreinte, dépendances installées avec
  vérification des empreintes (`--require-hashes`).
- **Exposition** : l'API écoute sur `127.0.0.1:8127` par défaut. Placez votre reverse proxy
  (TLS, limitation de débit) devant, et prévoyez une taille de corps ≥ `OPTIDOC_TAILLE_MAX_MO`.

## Landlock

> Landlock va avec un filtre d'appels système (seccomp) posé au même moment : le programme qui ouvre
> le fichier ne peut créer aucun socket. Le contrôle de démarrage vérifie les deux.

Landlock est la fonction du noyau Linux (5.13 ou plus) qui limite chaque traitement au dossier
de sa requête.

- Le worker vérifie au démarrage que le noyau applique cette isolation. Sinon il **refuse de
  démarrer** (code 3, message explicite) plutôt que de tourner sans confinement.
- Pour contrôler un hôte : `/health/ready` doit répondre `"isolation": "landlock"`.
- Uniquement pour un diagnostic en environnement isolé, sans données réelles, les réglages à modifier dans le fichier Compose sont : `OPTIDOC_LANDLOCK=0` sur le worker **et**
  `OPTIDOC_ISOLATION_EXIGEE=0` sur l'API, sinon elle refuse tout document (voir
  [Configuration](#configuration)).

## Exploitation

| Point | Rôle |
|---|---|
| `GET /health/live` | Le processus répond (sans authentification) |
| `GET /health/ready` | Capable de **traiter** : worker joignable, isolation prouvée, antivirus joignable s'il est configuré (sans authentification) |
| `GET /metrics` | Compteurs Prometheus. Ils sont par processus : avec plusieurs workers uvicorn, agréger côté Prometheus |
| Journal `optidoc.audit` | Une ligne par pièce : `requete`, empreintes, tailles, décision, désarmement. **Ni contenu ni nom de fichier** (un nom de pièce KYC porte souvent le nom du client) |
| Journal `optidoc.erreur` | Incidents, rattachés au `requete_id` donné au client |

## Configuration

Réglez ces variables dans l'environnement ou dans un fichier `.env` à côté de
`docker-compose.yml`, puis relancez `docker compose up -d`. `GET /v1/info` affiche les limites
en vigueur.

| Variable | Défaut | Rôle |
|---|---|---|
| `OPTIDOC_API_KEY` | *(vide)* | Clé exigée dans `X-API-Key` (hors `/health/*`). Vide = **aucune authentification** (avertissement au démarrage) ; seuls les envois faits par la page d'un autre site web sont alors refusés. À définir dès que le service est joignable par d'autres. L'UI web demande la clé à l'utilisateur et la garde le temps de l'onglet |
| `OPTIDOC_BIND` / `OPTIDOC_PORT` | `127.0.0.1` / `8127` | Adresse d'écoute publiée par compose |
| `OPTIDOC_IMAGE` | `optidoc:<version>` | Image utilisée par compose |
| `OPTIDOC_MEMOIRE_MAX_MO` | `3072` (compose), `4096` sinon | Plafond mémoire d'un document (RLIMIT_AS). À garder sous `OPTIDOC_WORKER_MEMOIRE` |
| `OPTIDOC_WORKER_MEMOIRE` | `4g` | Mémoire du conteneur worker (compose). Mesuré : moins de 640 Mo pour un document courant, 2,1 Go au pire. Au-delà, le document en cours est tué (500), le service continue. À fixer sous la mémoire de l'hôte |
| `OPTIDOC_API_MEMOIRE` / `OPTIDOC_API_TMP` | `1536m` / `1g` | Mémoire du conteneur API, et part réservée aux envois en cours de réception (compose) |
| `OPTIDOC_CLAMAV` | *(vide)* | `hôte:port` d'un clamd pour un scan avant traitement. Vide = pas de scan. Si clamd est configuré mais injoignable : 503 (fail-closed) |
| `OPTIDOC_TAILLE_MAX_MO` | `100` | Taille maximale d'un fichier reçu (413 au-delà) |
| `OPTIDOC_RECEPTION_MAX_MO` | `900` | Total des envois présents en même temps, en attente compris. Au-delà : 503 avec `Retry-After`, avant de remplir `/tmp`. À garder sous `OPTIDOC_API_TMP`, et au-dessus de `OPTIDOC_TAILLE_MAX_MO` (sinon l'API refuse de démarrer). Vaut pour un processus : avec plusieurs processus uvicorn, divisez-le. Environ 60 fichiers de 15 Mo |
| `OPTIDOC_MAX_PAGES` | `3000` | Pages maximales d'un PDF |
| `OPTIDOC_MAX_PIXELS` | `150000000` | Pixels maximaux d'une image décodée (bombe de décompression) |
| `OPTIDOC_DELAI_WORKER_S` | `300` | Délai mur d'un traitement (le worker est tué au-delà) |
| `OPTIDOC_CONCURRENCE_MAX` | `4` | Traitements simultanés. Au-delà, l'API met les pièces en attente, un temps et un nombre bornés ; un worker saturé répond 503 avec `Retry-After` |
| `OPTIDOC_ATTENTE_MAX_S` | `60` | Attente maximale d'un traitement libre. Au-delà : 503 avec `Retry-After` |
| `OPTIDOC_ATTENTE_MAX_PIECES` | `100` | Pièces en attente d'un traitement. Au-delà : 503 avec `Retry-After`. Vaut pour un processus |
| `OPTIDOC_TRANSFERT_MAX_S` | `600` | Durée maximale d'un envoi, et d'une réponse. Au-delà, l'envoi est refusé (408) ou la réponse coupée. 60 s sans aucun octet suffisent aussi. À augmenter si de gros fichiers passent par des liaisons lentes : 100 Mo en 600 s demandent environ 170 Ko/s |
| `OPTIDOC_CPU_MAX_S` | `300` | Plafond CPU d'un worker (RLIMIT_CPU) |
| `OPTIDOC_SORTIE_MAX_MO` | `500` | Taille maximale d'un fichier écrit par le worker |
| `OPTIDOC_CLAMAV_DELAI_S` | `30` | Délai pour envoyer le fichier à clamd, puis autant pour sa réponse |
| `OPTIDOC_PIKEPDF_QUALITE` | `40` | Qualité JPEG de la recompression |

Une valeur invalide (`abc`, `0`) arrête le démarrage avec un message : elle n'est jamais ignorée.

Certains réglages vont ensemble :

- pour accepter des fichiers plus gros, ou plus d'envois à la fois, augmentez aussi
  `OPTIDOC_RECEPTION_MAX_MO`, `OPTIDOC_API_TMP`, où les envois sont reçus, et `OPTIDOC_API_MEMOIRE`, qui la contient ;
- pour un délai de plus de 300 s, augmentez aussi `OPTIDOC_CPU_MAX_S`.

### Réglages fixés par compose

Ceux-ci ne se changent pas par `.env`. Pour les modifier en connaissance de cause, passez par un
fichier `docker-compose.override.yml`, que compose lit tout seul :

```yaml
services:
  worker:
    environment: { OPTIDOC_LANDLOCK: "0" }
  api:
    environment: { OPTIDOC_ISOLATION_EXIGEE: "0" }
```

| Variable | Défaut | Rôle |
|---|---|---|
| `OPTIDOC_LANDLOCK` | `1` (compose) | Confinement Landlock du worker. Exigé : démarrage refusé si le noyau ne l'applique pas |
| `OPTIDOC_ISOLATION_EXIGEE` | `1` (compose) | L'API refuse de traiter (503) si le worker n'annonce pas l'isolation Landlock. Évite qu'une erreur d'installation la désactive sans que personne ne le voie. Ne protège pas d'un worker piraté, qui pourrait mentir |
| `OPTIDOC_WORKER_SOCKET` / `OPTIDOC_SPOOL` | posées par compose | Socket Unix et volume d'échange API ↔ worker (ne pas modifier) |
| `OPTIDOC_QPDF` | `qpdf` du PATH | Chemin du binaire qpdf |
