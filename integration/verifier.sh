#!/usr/bin/env bash
# Vérifie que les exemples d'intégration fonctionnent contre un OptiDoc qui
# tourne (par défaut la pile compose sur localhost:8127). Exécuté en CI : les
# exemples de la doc ne peuvent pas mentir.
#   ./integration/verifier.sh            (pile déjà lancée)
# Dépendances : bash, curl, python3 avec Pillow + httpx ; node 18+ et java 11+ (optionnels).
set -euo pipefail
cd "$(dirname "$0")/exemples"
export OPTIDOC_URL="${OPTIDOC_URL:-http://localhost:8127}"
PYTHON="${PYTHON:-python3}"
travail=$(mktemp -d); trap 'rm -rf "$travail"' EXIT

# Échantillons synthétiques (jamais de vraie pièce) : photo bruitée + scan PDF
"$PYTHON" - "$travail" <<'PY'
import io, random, sys
from pathlib import Path
from PIL import Image
dossier = Path(sys.argv[1])
random.seed(7)
petite = Image.frombytes("RGB", (300, 400), bytes(random.randrange(256) for _ in range(300 * 400 * 3)))
photo = petite.resize((2400, 3200))
photo.save(dossier / "photo.jpg", "JPEG", quality=95)
photo.save(dossier / "scan.pdf", "PDF", resolution=300)
(dossier / "note.docx").write_bytes(b"PK\x03\x04 pas un document pris en charge")
PY

echec=0
verifier() {  # nom attendu commande...
  local nom="$1" attendu="$2"; shift 2
  set +e; "$@" >"$travail/sortie.log" 2>&1; local code=$?; set -e
  if [[ " $attendu " == *" $code "* ]]; then echo "OK    $nom (code $code)"
  else echo "ÉCHEC $nom : code $code, attendu $attendu"; cat "$travail/sortie.log"; echec=1; fi
}
est_pdf() { head -c 5 "$1" | grep -q '%PDF-'; }

# 0 = PROCESSED, 10 = REVIEW_REQUIRED (archivage : PDF/A déclaré, non certifié)
verifier "curl   kyc photo"        "0 10" ./normaliser.sh "$travail/photo.jpg" kyc
est_pdf "$travail/photo_optidoc.pdf" || { echo "ÉCHEC curl : sortie non PDF"; echec=1; }
verifier "curl   archivage scan"   "10"   ./normaliser.sh "$travail/scan.pdf" archivage
verifier "curl   format refusé"    "1"    ./normaliser.sh "$travail/note.docx"
grep -q '"code":"FORMAT_NON_PRIS_EN_CHARGE"' "$travail/sortie.log" || { echo "ÉCHEC curl : code d'erreur absent"; echec=1; }

rm -f "$travail"/*_optidoc.pdf
verifier "python kyc scan"         "0 10" "$PYTHON" client.py "$travail/scan.pdf"
est_pdf "$travail/scan_optidoc.pdf" || { echo "ÉCHEC python : sortie non PDF"; echec=1; }
verifier "python format refusé"    "1"    "$PYTHON" client.py "$travail/note.docx"
grep -q "FORMAT_NON_PRIS_EN_CHARGE" "$travail/sortie.log" || { echo "ÉCHEC python : code d'erreur absent"; echec=1; }

if command -v node >/dev/null; then
  rm -f "$travail"/*_optidoc.pdf
  verifier "node   archivage scan"   "10"   node normaliser.mjs "$travail/scan.pdf" archivage
  est_pdf "$travail/scan_optidoc.pdf" || { echo "ÉCHEC node : sortie non PDF"; echec=1; }
  verifier "node   format refusé"    "1"    node normaliser.mjs "$travail/note.docx"
  grep -q "FORMAT_NON_PRIS_EN_CHARGE" "$travail/sortie.log" || { echo "ÉCHEC node : code d'erreur absent"; echec=1; }
else
  echo "SAUTÉ node (binaire absent)"
fi

if command -v java >/dev/null; then
  rm -f "$travail"/*_optidoc.pdf
  verifier "java   messagerie photo" "0 10" java Normaliser.java "$travail/photo.jpg" messagerie
  est_pdf "$travail/photo_optidoc.pdf" || { echo "ÉCHEC java : sortie non PDF"; echec=1; }
  verifier "java   format refusé"    "1"    java Normaliser.java "$travail/note.docx"
else
  echo "SAUTÉ java (binaire absent)"
fi

# Le contrat servi est bien le contrat publié
curl -sf "$OPTIDOC_URL/openapi.json" | "$PYTHON" -c '
import json, sys
servi = json.load(sys.stdin)
fige = json.load(open("../openapi.json"))
sys.exit(0 if servi == fige else "contrat servi != integration/openapi.json")' \
  && echo "OK    contrat servi = integration/openapi.json" || echec=1

exit $echec
