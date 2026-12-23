# OptiDoc — image stateless : moteur de compression + API REST.
# L'image n'embarque AUCUN document ; les fichiers ne font que transiter
# par /tmp et sont purgés après chaque requête.
# Image de base épinglée par empreinte (index multi-arch : arm64 + amd64)
# — fige Python 3.13.18 / Debian 13 trixie, donc aussi la version de qpdf
# disponible. Mettre à jour = décision explicite : docker pull, relever
# l'empreinte (docker inspect --format '{{index .RepoDigests 0}}'), rejouer pytest
# + smoke compose.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# qpdf : optimisation sans perte. La passe images (pikepdf + Pillow)
# vient de requirements.txt.
RUN apt-get update \
    && apt-get install -y --no-install-recommends qpdf \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/optidoc

COPY requirements.txt .
# Lock exact + empreintes (compilé depuis requirements.in par pip-compile) :
# l'image embarque les versions testées, et un paquet altéré est refusé.
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements.txt

COPY app ./app

RUN useradd --system --create-home optidoc
# Point de montage du volume partagé, possédé par l'utilisateur du service : un
# volume nommé vide hérite du propriétaire du répertoire de l'image à l'init,
# donc le worker non-root peut y binder le socket et écrire.
RUN mkdir -p /spool && chown optidoc:optidoc /spool
USER optidoc

EXPOSE 8000
# Arrêt : 6 s laissées aux pièces en cours, puis purge. Sans cette borne, un appelant
# qui ne lit pas sa réponse bloque l'arrêt, et Docker tue le service avant la purge.
CMD ["uvicorn", "app.api.application:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "6"]
