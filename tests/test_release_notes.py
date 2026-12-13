"""Notes de release tirées du CHANGELOG (scripts/release_notes.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

from dsup import __version__

ROOT = Path(__file__).resolve().parent.parent


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "release_notes", ROOT / "scripts" / "release_notes.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_notes = _module()

EXEMPLE = """\
# Journal

## [Non publié]

## [1.2.0] — 2026-12-12

### Ajouté

- Premier élément, coupé
  sur deux lignes.
- Second élément.

Un paragraphe coupé
en deux.

```sh
dsup --install-web
pipx upgrade dsup
```

## [1.1.0] — 2026-12-01

### Corrigé

- Ancien.

[Non publié]: https://example.org/compare/v1.2.0...HEAD
"""


def test_lignes_coupees_recollees() -> None:
    assert release_notes.notes(EXEMPLE, "1.2.0") == (
        "### Ajouté\n"
        "\n"
        "- Premier élément, coupé sur deux lignes.\n"
        "- Second élément.\n"
        "\n"
        "Un paragraphe coupé en deux.\n"
        "\n"
        "```sh\n"
        "dsup --install-web\n"
        "pipx upgrade dsup\n"
        "```\n"
    )


def test_derniere_section_s_arrete_aux_liens() -> None:
    assert release_notes.notes(EXEMPLE, "1.1.0") == "### Corrigé\n\n- Ancien.\n"


def test_version_absente() -> None:
    assert release_notes.notes(EXEMPLE, "9.9.9") == ""
    assert release_notes.notes(EXEMPLE, "1.2") == ""  # pas un préfixe de 1.2.0


def test_le_changelog_a_des_notes_pour_la_version_du_paquet() -> None:
    """Le workflow de publication en tire la release GitHub : une section
    oubliée doit se voir ici, pas une fois le paquet déjà sur PyPI."""
    texte = release_notes.notes((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), __version__)
    assert texte.startswith("### ")
    # Plus aucune ligne de continuation : chaque élément tient sur une ligne.
    assert not [ligne for ligne in texte.splitlines() if ligne.startswith("  ")]
