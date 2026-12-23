"""Exporte le contrat OpenAPI figé : python -m app.outils.contrat_export > integration/openapi.json"""

import json
import os
import sys

os.environ.pop("OPTIDOC_API_KEY", None)  # le contrat ne dépend pas de la configuration

from ..api.application import app  # noqa: E402

json.dump(app.openapi(), sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
sys.stdout.write("\n")
