"""Notes d'une version du CHANGELOG, pour sa release GitHub.

Le CHANGELOG est coupé à 80 colonnes, pour se lire dans un éditeur. Or GitHub
affiche le corps d'une release en gardant chaque retour à la ligne : le texte
y sortirait en colonne étroite et hachée. Les lignes de continuation des
paragraphes et des éléments de liste sont donc recollées ; titres, lignes
vides et blocs de code restent tels quels.

Usage : python scripts/release_notes.py 0.3.0 [CHANGELOG.md] > notes.md
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# Début d'un nouveau bloc Markdown : titre, élément de liste, citation, tableau.
_BLOCK = re.compile(r"(#|[-*+] |\d+[.)] |>|\|)")
# Fin d'une section : la suivante, ou les liens de comparaison du bas.
_END = re.compile(r"## \[|\[[^]]+\]:")


def section(changelog: str, version: str) -> list[str]:
    """Lignes de la section `## [version]`, sans les lignes vides du bord."""
    lines: list[str] = []
    inside = False
    for line in changelog.splitlines():
        if not inside:
            inside = line.startswith(f"## [{version}]")
            continue
        if _END.match(line):
            break
        lines.append(line)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def unwrap(lines: list[str]) -> list[str]:
    """Recolle chaque ligne de continuation à la ligne qu'elle prolonge."""
    out: list[str] = []
    fence = False
    for line in lines:
        text = line.strip()
        if text.startswith("```"):
            fence = not fence
            out.append(line)
            continue
        previous = out[-1].strip() if out else ""
        joins = (
            not fence
            and text
            and previous
            and not _BLOCK.match(text)
            and not previous.startswith(("#", "```", "|"))
        )
        if joins:
            out[-1] = f"{out[-1].rstrip()} {text}"
        else:
            out.append(line)
    return out


def notes(changelog: str, version: str) -> str:
    """Notes prêtes pour GitHub ; chaîne vide si la version n'a pas de section."""
    lines = unwrap(section(changelog, version))
    return "\n".join(lines) + "\n" if lines else ""


def main(argv: list[str]) -> int:
    if len(argv) not in (1, 2):
        print("usage : release_notes.py VERSION [CHANGELOG.md]", file=sys.stderr)
        return 2
    version = argv[0]
    path = Path(argv[1] if len(argv) == 2 else "CHANGELOG.md")
    text = notes(path.read_text(encoding="utf-8"), version)
    if not text:
        print(f"aucune section [{version}] dans {path}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
