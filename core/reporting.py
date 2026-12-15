"""Pure helpers shared by the PDF reporting UI and tests."""

from __future__ import annotations

import os

from .path_manager import PathManager


def resolve_report_path(base_dir: str, stem: str = "map_report") -> str:
    """Return a writable PDF path without replacing an existing report."""
    os.makedirs(base_dir, exist_ok=True)
    clean_stem = PathManager.sanitize_filename(stem)
    candidate = os.path.join(base_dir, clean_stem + ".pdf")
    index = 1
    while os.path.exists(candidate):
        candidate = os.path.join(base_dir, "{}_{}.pdf".format(clean_stem, index))
        index += 1
    return candidate