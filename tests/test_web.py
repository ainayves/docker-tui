"""Tests de l'installation du mode navigateur.

Aucun téléchargement : les artefacts sont fabriqués dans un dossier
temporaire et `fetch` les y copie. Le dossier personnel est isolé, si bien
qu'aucun test n'écrit dans le vrai ~/.dsup ni dans les dossiers de Chrome.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.error
from importlib import resources
from pathlib import Path

import pytest

from dsup import __version__, bridge, web
from dsup.web import Artifact, WebInstallError


@pytest.fixture(autouse=True)
def _maison_isolee(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return home


def _tgz(path: Path, members: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _Depot:
    """Faux serveur de téléchargement : URL → fichier local, avec compteur."""

    def __init__(self) -> None:
        self.fichiers: dict[str, Path] = {}
        self.appels: list[str] = []
        self.panne = False

    def __call__(self, url: str, dest: Path) -> None:
        self.appels.append(url)
        if self.panne:
            raise urllib.error.URLError("réseau coupé")
        shutil.copyfile(self.fichiers[url], dest)


@pytest.fixture
def depot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Depot:
    """Deux artefacts : une archive npm et une image brute."""
    sources = tmp_path / "sources"
    sources.mkdir()
    archive = _tgz(
        sources / "lib.tgz",
        {"package/dist/web.mjs": b"export {};", "package/LICENSE": b"MIT"},
    )
    image = sources / "alpine.erofs"
    image.write_bytes(b"\0" * 1024)
    depot = _Depot()
    depot.fichiers = {"https://x/lib.tgz": archive, "https://x/alpine.erofs": image}
    monkeypatch.setattr(
        web,
        "ARTIFACTS",
        (
            Artifact(
                name="lib.tgz",
                url="https://x/lib.tgz",
                sha256=_sha(archive),
                files=(
                    ("package/dist/web.mjs", "vendor/lib/web.mjs"),
                    ("package/LICENSE", "vendor/lib/LICENSE"),
                ),
            ),
            Artifact(
                name="alpine.erofs",
                url="https://x/alpine.erofs",
                sha256=_sha(image),
                dest="vendor/alpine.erofs",
            ),
        ),
    )
    return depot


def _premier_navigateur() -> web.Browser:
    return web.browsers()[0]


# ------------------------------------------------------------------ installation


def test_installation_complete(depot: _Depot) -> None:
    _premier_navigateur().config_dir.mkdir(parents=True)
    rapport = web.install(fetch=depot, log=lambda _: None)

    ext = web.extension_dir()
    assert rapport.extension == ext
    assert rapport.downloaded is True
    assert rapport.browsers == [_premier_navigateur().name]

    # Sources de l'extension, avec la version de dsup dans le manifeste.
    manifeste = json.loads((ext / "manifest.json").read_text())
    assert manifeste["version"] == web.manifest_version(__version__)
    assert manifeste["version_name"] == __version__
    for nom in ("popup.html", "popup.js", "term.html", "term.js", "bridge.js", "icons/128.png"):
        assert (ext / nom).is_file(), nom
    assert json.loads((ext / "config.json").read_text())["dsup_version"] == __version__

    # Fichiers tirés des artefacts.
    assert (ext / "vendor/lib/web.mjs").read_bytes() == b"export {};"
    assert (ext / "vendor/alpine.erofs").stat().st_size == 1024

    # Le code de dsup pour l'invité.
    with tarfile.open(ext / "guest" / "dsup.tar.gz") as archive:
        noms = archive.getnames()
    assert "dsup/__main__.py" in noms
    assert "dsup/tunnel.py" in noms
    assert not any(n.startswith("dsup/extension") for n in noms)


def test_pont_enregistre_pour_l_extension(depot: _Depot) -> None:
    navigateur = _premier_navigateur()
    navigateur.config_dir.mkdir(parents=True)
    web.install(fetch=depot, log=lambda _: None)

    lanceur = web.bridge_launcher()
    assert os.access(lanceur, os.X_OK)
    contenu = lanceur.read_text()
    assert contenu.startswith("#!/bin/sh\n")
    assert sys.executable in contenu
    assert "-m dsup.bridge" in contenu

    manifeste = json.loads(
        (navigateur.manifest_dir / f"{bridge.HOST_NAME}.json").read_text()
    )
    assert manifeste["name"] == bridge.HOST_NAME
    assert manifeste["type"] == "stdio"
    assert manifeste["path"] == str(lanceur)
    assert manifeste["allowed_origins"] == [f"chrome-extension://{bridge.EXTENSION_ID}/"]


def test_droits_du_dossier_dsup(depot: _Depot) -> None:
    web.install(fetch=depot, log=lambda _: None)
    assert (Path.home() / ".dsup").stat().st_mode & 0o777 == 0o700


def test_sans_navigateur_detecte_chrome_par_defaut(depot: _Depot) -> None:
    rapport = web.install(fetch=depot, log=lambda _: None)
    chrome = _premier_navigateur()
    assert rapport.browsers == [chrome.name]
    assert (chrome.manifest_dir / f"{bridge.HOST_NAME}.json").is_file()


def test_seuls_les_navigateurs_presents(depot: _Depot) -> None:
    tous = web.browsers()
    tous[1].config_dir.mkdir(parents=True)
    rapport = web.install(fetch=depot, log=lambda _: None)
    assert rapport.browsers == [tous[1].name]
    assert not tous[0].manifest_dir.exists()


def test_cache_evite_le_retelechargement(depot: _Depot) -> None:
    web.install(fetch=depot, log=lambda _: None)
    assert len(depot.appels) == 2
    rapport = web.install(fetch=depot, log=lambda _: None)
    assert len(depot.appels) == 2
    assert rapport.downloaded is False


def test_reinstallation_remplace_l_extension(depot: _Depot) -> None:
    web.install(fetch=depot, log=lambda _: None)
    residu = web.extension_dir() / "ancien.js"
    residu.write_text("//")
    web.install(fetch=depot, log=lambda _: None)
    assert not residu.exists()
    assert (web.extension_dir() / "manifest.json").exists()
    assert not (web.web_dir() / "extension.new").exists()
    assert not (web.web_dir() / "extension.old").exists()


def test_empreinte_fausse_rejetee(depot: _Depot) -> None:
    depot.fichiers["https://x/alpine.erofs"].write_bytes(b"altere")
    with pytest.raises(WebInstallError, match="empreinte"):
        web.install(fetch=depot, log=lambda _: None)
    # Rien n'est servi à Chrome, rien de douteux ne reste en cache.
    assert not web.extension_dir().exists()
    assert not (web.web_dir() / "cache" / "alpine.erofs").exists()
    assert not list((web.web_dir() / "cache").glob(".part-*"))


def test_cache_altere_retelecharge(depot: _Depot) -> None:
    web.install(fetch=depot, log=lambda _: None)
    (web.web_dir() / "cache" / "lib.tgz").write_bytes(b"abime")
    web.install(fetch=depot, log=lambda _: None)
    assert depot.appels.count("https://x/lib.tgz") == 2


def test_reseau_coupe(depot: _Depot) -> None:
    depot.panne = True
    with pytest.raises(WebInstallError) as err:
        web.install(fetch=depot, log=lambda _: None)
    assert "téléchargement impossible" in str(err.value)
    assert "connexion" in err.value.hint


def test_membre_absent_de_l_archive(depot: _Depot, monkeypatch: pytest.MonkeyPatch) -> None:
    artefact = web.ARTIFACTS[0]
    monkeypatch.setattr(
        web,
        "ARTIFACTS",
        (
            Artifact(
                name=artefact.name,
                url=artefact.url,
                sha256=artefact.sha256,
                files=(("package/absent.mjs", "vendor/absent.mjs"),),
            ),
        ),
    )
    with pytest.raises(WebInstallError, match="absent.mjs"):
        web.install(fetch=depot, log=lambda _: None)


def test_windows_refuse(monkeypatch: pytest.MonkeyPatch, depot: _Depot) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(WebInstallError, match="Windows"):
        web.install(fetch=depot, log=lambda _: None)


# ------------------------------------------------------------------ désinstallation


def test_desinstallation(depot: _Depot) -> None:
    navigateur = _premier_navigateur()
    navigateur.config_dir.mkdir(parents=True)
    web.install(fetch=depot, log=lambda _: None)

    retires = web.uninstall()
    assert navigateur.manifest_dir / f"{bridge.HOST_NAME}.json" in retires
    assert web.web_dir() in retires
    assert not web.web_dir().exists()
    # Le reste de ~/.dsup (sockets des tunnels) n'est pas touché.
    assert (Path.home() / ".dsup").is_dir()
    assert web.uninstall() == []


# ------------------------------------------------------------------ mise à jour


def test_archive_reproductible() -> None:
    # Mêmes octets d'un appel à l'autre : refresh() ne réécrit que le changé.
    assert web.guest_archive() == web.guest_archive()
    with tarfile.open(fileobj=io.BytesIO(web.guest_archive())) as archive:
        membres = archive.getmembers()
    assert {m.mtime for m in membres} == {web._ARCHIVE_MTIME}
    assert {(m.uid, m.gid, m.mode) for m in membres} == {(0, 0, 0o644)}


def test_refresh_sans_installation_ne_fait_rien() -> None:
    # Installer télécharge et touche à Chrome : jamais sans --install-web.
    assert web.refresh() == []
    assert not web.web_dir().exists()


def test_refresh_apres_installation_rien_a_reecrire(depot: _Depot) -> None:
    web.install(fetch=depot, log=lambda _: None)
    assert web.refresh() == []


def test_refresh_rattrape_une_mise_a_jour_de_dsup(depot: _Depot) -> None:
    web.install(fetch=depot, log=lambda _: None)
    ext = web.extension_dir()
    # L'extension d'une version précédente : autre code, autre version.
    (ext / "guest" / "dsup.tar.gz").write_bytes(b"ancien dsup")
    (ext / "term.js").write_text("// ancien")
    config = json.loads((ext / "config.json").read_text())
    config["dsup_version"] = "0.0.1"
    (ext / "config.json").write_text(json.dumps(config))

    reecrits = web.refresh()

    assert reecrits == ["term.js", "guest/dsup.tar.gz", "config.json"]
    attendus = web.extension_files()
    for nom in reecrits:
        assert (ext / nom).read_bytes() == attendus[nom], nom
    assert json.loads((ext / "config.json").read_text())["dsup_version"] == __version__
    # Les téléchargements ne bougent pas, aucun fichier temporaire ne traîne.
    assert (ext / "vendor/lib/web.mjs").read_bytes() == b"export {};"
    assert not list(ext.rglob(".part-*"))
    assert web.refresh() == []


def test_refresh_laisse_une_autre_version_d_unkernel_a_install(depot: _Depot) -> None:
    web.install(fetch=depot, log=lambda _: None)
    ext = web.extension_dir()
    config = json.loads((ext / "config.json").read_text())
    config["unkernel_version"] = "0.0.0-ancien"
    (ext / "config.json").write_text(json.dumps(config))
    (ext / "term.js").write_text("// ancien")
    # Il faudrait télécharger : refresh() s'abstient, l'onglet le signale.
    assert web.refresh() == []
    assert (ext / "term.js").read_text() == "// ancien"


# ------------------------------------------------------------------ détails


@pytest.mark.parametrize(
    ("version", "attendu"),
    [
        ("0.2.0", "0.2.0"),
        ("0.2.0rc1", "0.2.0"),
        ("1.10", "1.10"),
        ("1.2.3.4.5", "1.2.3.4"),
        ("2.0.dev3", "2.0"),
        ("dev", "0"),
    ],
)
def test_version_du_manifeste(version: str, attendu: str) -> None:
    assert web.manifest_version(version) == attendu


@pytest.mark.parametrize("plateforme", ["darwin", "linux"])
def test_dossiers_des_navigateurs(plateforme: str, tmp_path: Path) -> None:
    dossiers = web.browsers(home=tmp_path, platform=plateforme)
    assert dossiers[0].name == "Chrome"
    assert all(d.manifest_dir.name == "NativeMessagingHosts" for d in dossiers)
    if plateforme == "darwin":
        assert dossiers[0].config_dir == (
            tmp_path / "Library" / "Application Support" / "Google" / "Chrome"
        )


# ------------------------------------------------------------------ cohérence


def _extension(nom: str) -> str:
    return (resources.files("dsup") / "extension" / nom).read_text(encoding="utf-8")


def test_la_cle_du_manifeste_donne_l_identifiant_du_pont() -> None:
    """Chrome dérive l'identifiant de la clé : SHA-256, 32 chiffres en a–p.

    Une clé changée sans mettre à jour EXTENSION_ID donnerait une extension
    que le pont refuse, sans autre symptôme qu'un « pont absent ».
    """
    cle = json.loads(_extension("manifest.json"))["key"]
    empreinte = hashlib.sha256(base64.b64decode(cle)).hexdigest()[:32]
    identifiant = "".join(chr(ord("a") + int(c, 16)) for c in empreinte)
    assert identifiant == bridge.EXTENSION_ID


def test_meme_nom_de_pont_des_deux_cotes() -> None:
    assert f'HOST_NAME = "{bridge.HOST_NAME}"' in _extension("bridge.js")


def test_le_manifeste_autorise_le_wasm_et_la_messagerie_native() -> None:
    manifeste = json.loads(_extension("manifest.json"))
    assert "nativeMessaging" in manifeste["permissions"]
    assert "'wasm-unsafe-eval'" in manifeste["content_security_policy"]["extension_pages"]


def test_l_onglet_importe_les_fichiers_installes() -> None:
    """Chaque chemin vendor/ importé par l'onglet est produit par l'installation."""
    produits = {dest for a in web.ARTIFACTS for _, dest in a.files} | {
        a.dest for a in web.ARTIFACTS if a.dest
    }
    for chemin in (
        "vendor/unkernel/web.mjs",
        "vendor/xterm/xterm.mjs",
        "vendor/xterm/addon-fit.mjs",
        "vendor/xterm/addon-webgl.mjs",
        "vendor/xterm/xterm.css",
        "vendor/alpine.erofs",
    ):
        assert chemin in produits, chemin
        assert chemin in _extension("term.js") + _extension("term.html"), chemin


def test_versions_de_l_onglet_relevees_pour_cette_alpine() -> None:
    """requirements-guest.txt fige ce que l'onglet installe par apk, et la CI
    rejoue la suite avec. Changer d'Alpine sans refaire le relevé, ou ajouter
    un paquet à l'invité sans le figer, la ferait tester un onglet qui
    n'existe pas."""
    racine = Path(__file__).resolve().parent.parent
    texte = (racine / "requirements-guest.txt").read_text(encoding="utf-8")
    entete = re.search(r"^# alpine: (\S+)\s+python: (\S+)$", texte, re.MULTILINE)
    assert entete is not None
    alpine, python = entete.groups()
    assert alpine == web.ALPINE_VERSION
    figes = set(re.findall(r"^([A-Za-z0-9_.-]+)==", texte, re.MULTILINE))
    bloc = re.search(r"const GUEST_PACKAGES = \[(.*?)\];", _extension("term.js"), re.DOTALL)
    assert bloc is not None
    pypi = {"py3-docker-py": "docker"}  # nom Alpine → nom PyPI, quand ils diffèrent
    for paquet in re.findall(r'"(py3-[^"]+)"', bloc.group(1)):
        assert pypi.get(paquet, paquet.removeprefix("py3-")) in figes, paquet
    ci = (racine / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert f'python: "{python}"' in ci
    assert "-c requirements-guest.txt" in ci


# ------------------------------------------- glisser latéral dans l'onglet


def _wheel(script: str) -> object:
    """Exécute `script` sous node avec wheel.js importé ; rend son `result`."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent : wheel.js n'est pas exécuté")
    module = Path(str(resources.files("dsup") / "extension" / "wheel.js")).as_uri()
    code = (
        "import { COLUMNS_PER_EVENT, ROWS_PER_EVENT, sgrWheel, sideSteps, upDownSteps }"
        f" from {json.dumps(module)};\n"
        f"const result = (() => {{ {script} }})();\n"
        "process.stdout.write(JSON.stringify(result));\n"
    )
    done = subprocess.run(
        [node, "--input-type=module", "-e", code],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(done.stdout)


def test_glisser_vertical_n_est_pas_lateral() -> None:
    assert _wheel(
        "return sideSteps({deltaX: 3, deltaY: -40, deltaMode: 0, shiftKey: false}, 8, 80, 0);"
    ) is None


def test_glisser_vertical_suit_le_doigt() -> None:
    # Cellule de 16 px : un événement (3 lignes de dsup) tous les 48 px. Les
    # petits mouvements s'additionnent au lieu d'être atténués, et un grand
    # en envoie plusieurs d'un coup.
    assert _wheel(
        "return [5, 20, 30, -10, 400].reduce((acc, dy) => {"
        " const r = upDownSteps({deltaY: dy, deltaMode: 0}, 16, 40, acc.rest);"
        " acc.steps.push(r.steps); acc.rest = r.rest; return acc;"
        "}, {steps: [], rest: 0});"
    ) == {"steps": [0, 0, 1, 0, 8], "rest": 16}


def test_molette_crantee_verticale() -> None:
    # deltaMode 1 : en lignes ; 3 lignes font un événement. deltaMode 2 : en
    # pages de 40 lignes.
    assert _wheel(
        "return [upDownSteps({deltaY: -3, deltaMode: 1}, 16, 40, 0),"
        " upDownSteps({deltaY: 1, deltaMode: 2}, 16, 40, 0)];"
    ) == [{"steps": -1, "rest": 0}, {"steps": 13, "rest": 16}]


def test_glisser_lateral_un_evenement_toutes_les_quatre_cellules() -> None:
    # Cellule de 8 px : un événement tous les 32 px, le reste est gardé.
    assert _wheel(
        "return [70, 30].reduce((acc, dx) => {"
        " const r = sideSteps({deltaX: dx, deltaY: 2, deltaMode: 0, shiftKey: false},"
        " 8, 80, acc.rest); acc.steps.push(r.steps); acc.rest = r.rest; return acc;"
        "}, {steps: [], rest: 0});"
    ) == {"steps": [2, 1], "rest": 4}


def test_changement_de_sens_oublie_le_reste() -> None:
    assert _wheel(
        "return sideSteps({deltaX: -40, deltaY: 0, deltaMode: 0, shiftKey: false}, 8, 80, 30);"
    ) == {"steps": -1, "rest": -8}


def test_shift_molette_verticale_va_de_cote() -> None:
    # Molette crantée (lignes) : 3 lignes = 3 cellules, pas encore un
    # événement ; 4 lignes, si.
    assert _wheel(
        "const e = (dy) => ({deltaX: 0, deltaY: dy, deltaMode: 1, shiftKey: true});"
        "return [sideSteps(e(3), 8, 80, 0), sideSteps(e(4), 8, 80, 0)];"
    ) == [{"steps": 0, "rest": 24}, {"steps": 1, "rest": 0}]


def test_lancer_tres_rapide_borne() -> None:
    assert _wheel(
        "return sideSteps({deltaX: 1e6, deltaY: 0, deltaMode: 0, shiftKey: false}, 8, 80, 0);"
    ) == {"steps": 32, "rest": 0}


def test_sequences_sgr_lues_par_textual_comme_molette() -> None:
    """Ce que l'onglet envoie, relu par l'analyseur de Textual lui-même."""
    from textual import events
    from textual._xterm_parser import XTermParser

    sequences = _wheel(
        'return [sgrWheel("x", 2, 10, 5), sgrWheel("x", -1, 1, 1),'
        ' sgrWheel("y", 1, 1, 1), sgrWheel("y", -1, 1, 1)];'
    )
    assert isinstance(sequences, list)
    parser = XTermParser()
    lus = [event for sequence in sequences for event in parser.feed(sequence)]
    assert [type(event) for event in lus] == [
        events.MouseScrollRight,
        events.MouseScrollRight,
        events.MouseScrollLeft,
        events.MouseScrollDown,
        events.MouseScrollUp,
    ]
    premier = lus[0]
    assert isinstance(premier, events.MouseScrollRight)
    assert (premier.x, premier.y) == (9, 4)  # SGR compte à partir de 1, Textual de 0


def test_meme_pas_des_deux_cotes() -> None:
    """Un événement par COLUMNS_PER_EVENT cellules de glisser (ROWS_PER_EVENT
    en vertical), et dsup décale d'autant : le texte suit le doigt."""
    from dsup.widgets.log_view import WHEEL_COLUMNS, WHEEL_ROWS

    assert _wheel("return [COLUMNS_PER_EVENT, ROWS_PER_EVENT];") == [WHEEL_COLUMNS, WHEEL_ROWS]
