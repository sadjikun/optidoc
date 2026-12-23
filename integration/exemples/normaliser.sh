#!/usr/bin/env bash
# Normalise une pièce avec curl. Usage : ./normaliser.sh <fichier> [profil]
#   OPTIDOC_URL     (défaut http://localhost:8127)
#   OPTIDOC_API_KEY (si le serveur l'exige)
# Sortie : <fichier>_optidoc.pdf + rapport JSON sur stdout. Code retour :
#   0 = PROCESSED, 10 = REVIEW_REQUIRED, 1 = erreur (problem+json sur stderr).
set -euo pipefail
fichier="$1"; profil="${2:-kyc}"
url="${OPTIDOC_URL:-http://localhost:8127}"
sortie="${fichier%.*}_optidoc.pdf"
entetes=$(mktemp); corps=$(mktemp); trap 'rm -f "$entetes" "$corps"' EXIT

statut=$(curl -sS -o "$corps" -D "$entetes" -w '%{http_code}' \
  ${OPTIDOC_API_KEY:+-H "X-API-Key: $OPTIDOC_API_KEY"} \
  -H "X-Request-ID: ${REQUEST_ID:-$(uuidgen 2>/dev/null || date +%s%N)}" \
  -F "fichier=@${fichier}" "${url}/v1/normaliser?profil=${profil}")

if [ "$statut" != 200 ]; then
  cat "$corps" >&2; echo >&2        # {"code": "...", "detail": "...", "requete_id": "..."}
  exit 1
fi
mv "$corps" "$sortie"
# L'en-tête X-OptiDoc-Rapport porte le rapport JSON (non-ASCII échappé)
rapport=$(grep -i '^x-optidoc-rapport:' "$entetes" | cut -d' ' -f2- | tr -d '\r')
echo "$rapport"
case "$rapport" in *'"decision": "REVIEW_REQUIRED"'*) exit 10 ;; esac
