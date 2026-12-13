"""Vérification du mode navigateur installé (scripts/check_extension.py)."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

from conftest import script

from dsup import __version__, bridge, web

check_extension = script("check_extension")


def _fichiers(root: Path, fichiers: dict[str, str]) -> Path:
    for nom, contenu in fichiers.items():
        chemin = root / nom
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_text(contenu)
    return root


def test_references_absentes_signalees(tmp_path: Path) -> None:
    root = _fichiers(
        tmp_path,
        {
            "manifest.json": json.dumps(
                {"icons": {"16": "icons/16.png"}, "action": {"default_popup": "popup.html"}}
            ),
            "popup.html": (
                '<link href="https://exemple.org/x.css"><link href="popup.css">'
                '<script src="popup.js"></script><img src="nope.png">'
            ),
            "popup.css": "",
            "popup.js": 'import { a } from "./lib/a.js";\nconst b = await import("./absent.mjs");\n',
            "lib/a.js": (
                'import "react";\n'  # spécificateur nu : pas un fichier
                'export { c } from "../../dehors.js";\n'
                'const w = new URL("./w.wasm", import.meta.url);\n'
                'const d = await fetch("data/x.bin?v=2");\n'
                'const e = await fetch("https://exemple.org/api");\n'
            ),
        },
    )
    assert check_extension.missing(root, {"lib/w.wasm"}) == [
        "lib/a.js → ../dehors.js : hors de l'extension",
        "lib/a.js → data/x.bin : absent",
        "manifest.json → icons/16.png : absent",
        "popup.html → nope.png : absent",
        "popup.js → absent.mjs : absent",
    ]


def test_l_extension_assemblee_ne_reference_que_des_fichiers_installes(tmp_path: Path) -> None:
    """Ce que dsup écrit, plus un fichier vide à chaque destination des
    téléchargements : aucune référence de l'extension ne doit rester sans
    fichier. (La CI refait la vérification sur la roue installée, avec les
    vrais téléchargements, dont les imports internes d'unkernel.)"""
    for relatif, contenu in web.extension_files().items():
        chemin = tmp_path / relatif
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_bytes(contenu)
    for artifact in web.ARTIFACTS:
        for _, dest in artifact.files:
            (tmp_path / dest).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / dest).touch()
        if artifact.dest:
            (tmp_path / artifact.dest).touch()
    assert check_extension.missing(tmp_path, web.UNKERNEL_LEFT_OUT) == []
    assert ("term.js", "wheel.js") in check_extension.references(tmp_path)


def test_identifiant_tire_de_la_cle() -> None:
    manifeste = json.loads((Path(web.__file__).parent / "extension" / "manifest.json").read_text())
    assert check_extension.extension_id(manifeste["key"]) == bridge.EXTENSION_ID


def _lanceur(tmp_path: Path) -> Path:
    """Comme celui de dsup --install-web, dans un dossier jetable."""
    lanceur = tmp_path / "dsup-bridge"
    lanceur.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m dsup.bridge "$@"\n')
    lanceur.chmod(0o755)
    return lanceur


def test_le_pont_repond_comme_a_chrome(tmp_path: Path) -> None:
    # HOME vide : le pont ne doit pas toucher à une vraie installation.
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    reponse, stderr, code = check_extension.bridge_hello(
        _lanceur(tmp_path), bridge.allowed_origin(), env=env
    )
    assert reponse == {"t": "hello", "version": __version__}, stderr
    assert code == 0
    assert "mise à jour" not in stderr


def test_le_pont_refuse_une_autre_origine(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    reponse, stderr, code = check_extension.bridge_hello(
        _lanceur(tmp_path),
        "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/",
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
    )
    assert reponse is None
    assert code == 1
    assert "origine refusée" in stderr
