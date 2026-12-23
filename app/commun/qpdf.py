"""Emplacement du binaire qpdf — utilisé par le moteur, vérifié par les sondes."""

import os
import shutil

QPDF = os.environ.get("OPTIDOC_QPDF") or shutil.which("qpdf") or "/opt/homebrew/bin/qpdf"
