from unittest.mock import patch
from app.moteur import images
from app.moteur.compression import compresser


def test_cartographie_unique_par_document(scan_200dpi, tmp_path):
    with patch.object(images, "_placements_par_page", wraps=images._placements_par_page) as parcours:
        for i in range(2):
            rapport = compresser(scan_200dpi, tmp_path / f"{i}.pdf", 0.001)
            assert any("inatteignable" in a for a in rapport.avertissements)
            assert parcours.call_count == i + 1
