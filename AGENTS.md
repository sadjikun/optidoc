# OptiDoc, pour un agent IA

Lis cette page en premier. Elle suffit pour expliquer le projet et trouver le bon fichier.

## En trois phrases

OptiDoc se place entre la réception d'un fichier et son enregistrement dans un système.
Il reçoit un PDF ou une image (JPG, PNG, HEIC), et rend un PDF allégé et contrôlé, sans contenu actif connu avec les profils `kyc` et `archivage`.
Un rapport dit si la pièce peut être enregistrée (`PROCESSED`) ou si une personne doit la regarder (`REVIEW_REQUIRED`).

Ce n'est ni une GED, ni un antivirus. Il n'accepte pas Word ni Excel.

## Le trajet d'une pièce

À lire dans cet ordre pour comprendre le code :

| Étape | Fichier |
|---|---|
| 1. La requête arrive | `app/api/routes/v1.py` |
| 2. Dépôt, traitement, rapport, réponse | `app/api/traitement.py` |
| 3. Envoi au worker isolé | `app/api/transport.py`, `app/worker/superviseur.py`, `app/worker/lanceur.py` |
| 4. Le document est ouvert, dans un processus jetable | `app/worker/enfant.py` |
| 5. Conversion et compression | `app/moteur/conversion.py`, `app/moteur/compression.py` |
| 6. Retrait du contenu actif, puis contrôle indépendant | `app/moteur/desarmement.py`, `app/moteur/controle_actif.py` |
| 7. Comparaison avec l'original | `app/moteur/rendu.py` (aspect), `app/moteur/contenu.py` (texte, formulaires, signets) |
| 8. Décision | `app/api/decision.py`, `app/api/coherence.py` |

Schémas : `docs/schemas/parcours.png` et `docs/schemas/architecture.png`.

## Où trouver la réponse

| Question | Fichier |
|---|---|
| Comment appeler l'API, lire le rapport, gérer les erreurs ? | `docs/integration.md` |
| Un client complet à copier ? | `integration/exemples/` (curl, Python, Node.js, Java) |
| Le contrat exact ? | `integration/openapi.json`, `app/commun/contrat.py` |
| Que veut dire ce code d'erreur ou ce motif ? | `app/commun/erreurs.py`, expliqué dans `docs/integration.md` |
| Comment installer et régler le service ? | `docs/deploiement.md`, `docker-compose.yml` |
| Un rapport décrit-il vraiment ces deux fichiers ? | `app/outils/verifier_rapport.py` |
| Que protège-t-il, et que laisse-t-il passer ? | `docs/menaces_for_rssi.html` |

## Commandes

```bash
docker compose up -d --build --wait                      # le service complet, avec isolation
./integration/exemples/normaliser.sh piece.jpg kyc       # traiter une pièce

python3.13 -m venv .venv                                 # développer (il faut aussi qpdf)
.venv/bin/pip install --require-hashes -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest
.venv/bin/uvicorn app.api.application:app --reload       # sans isolation : développement seulement
```

## Règles à ne pas casser

1. **L'API n'ouvre jamais un document.** Seul `app/worker/enfant.py` charge le moteur et les décodeurs (`tests/test_frontieres.py`).
2. **Rien n'est conservé.** Les fichiers sont supprimés après la réponse. Les journaux n'ont ni contenu ni nom de fichier.
3. **Un PDF signé ressort identique**, à l'octet près.
4. **Un contrôle absent ou impossible n'est jamais une réussite** : la pièce part en revue.
5. **`controle_actif.py` ne partage aucun code avec `desarmement.py`** : sinon il aurait les mêmes oublis.
6. **Le contrat v1 est figé.** On peut ajouter un champ facultatif ou un code, jamais en retirer ni en renommer.
7. **Aucun document réel dans le dépôt.** Les tests fabriquent leurs fichiers.

## Modifier le contrat ou un motif

1. Modifier `app/commun/contrat.py` ou `app/commun/erreurs.py`, puis `app/api/decision.py` si la décision change.
2. Régénérer : `.venv/bin/python -m app.outils.contrat_export > integration/openapi.json`
3. Expliquer le nouveau code dans `docs/integration.md` (un test le vérifie).
4. Lancer les tests, puis `./integration/verifier.sh` avec le service démarré.

Un refus de document se lève avec `Refus(message, CODE)`, jamais avec un `ValueError` nu.

## Conventions

- Code, commentaires et documentation en français.
- Dépendances : modifier les fichiers `.in`, puis régénérer les `.txt` avec `pip-compile` (commande en tête de `requirements.in`).
