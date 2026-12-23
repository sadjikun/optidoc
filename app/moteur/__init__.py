"""Le traitement des documents. Ne s'exécute que dans le processus confiné.

Pose le plafond de pixels de Pillow : importer n'importe quel module du moteur
passe par ici, aucun décodage ne peut donc précéder ce garde-fou."""

from PIL import Image

from ..commun import limites

Image.MAX_IMAGE_PIXELS = limites.LIMITE_PIXELS
