"""Vérifie le mode navigateur tel qu'installé, comme Chrome le verra.

Les tests tournent sur le dépôt ; l'utilisateur, lui, reçoit la roue publiée.
La CI construit donc la roue, l'installe dans un environnement vierge, lance
`dsup --install-web` (vrais téléchargements), puis ce script avec le Python de
cet environnement. Un fichier oublié dans la roue, une référence cassée ou un
pont qui ne démarre pas s'y voient avant publication.

Vérifié :
- chaque fichier que l'extension référence existe : manifeste, pages HTML,
  imports, `new URL` et `fetch` des modules, unkernel et xterm.js compris ;
- le manifeste installé est à la version du paquet, et sa clé donne
  l'identifiant d'extension qu'attend le pont ;
- le pont est déclaré aux navigateurs, vers un lanceur exécutable, pour la
  seule origine de l'extension ;
- lancé comme Chrome le lance, ce lanceur répond au `hello` avec la version
  installée, sans réécrire l'extension qu'on vient d'installer.

Usage : python scripts/check_extension.py   (code 1 au moindre écart)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import posixpath
import re
import struct
import subprocess
import sys
from collections.abc import Collection, Iterator, Mapping
from pathlib import Path
from typing import Any

# Une adresse hors de l'extension : schéma (https:, data:, chrome:), //hôte, #ancre.
_EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|#)", re.IGNORECASE)
_HTML = re.compile(r"""\b(?:src|href)\s*=\s*["']([^"']+)["']""")
# Modules : relatifs au fichier qui les importe.
_MODULE = (
    re.compile(r"""\bfrom\s*["']([^"']+)["']"""),
    re.compile(r"""\bimport\s*\(?\s*["']([^"']+)["']"""),
    re.compile(r"""\bnew\s+URL\(\s*["']([^"']+)["']\s*,\s*import\.meta\.url"""),
)
# fetch : relatif à la page, et toutes les pages sont à la racine.
_FETCH = re.compile(r"""\bfetch\(\s*["']([^"']+)["']""")


def _manifest_paths(manifest: Mapping[str, Any]) -> Iterator[str]:
    def icons(value: object) -> Iterator[str]:
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            yield from (v for v in value.values() if isinstance(v, str))

    yield from icons(manifest.get("icons"))
    for key in ("action", "browser_action", "page_action"):
        section = manifest.get(key) or {}
        yield from icons(section.get("default_icon"))
        if isinstance(section.get("default_popup"), str):
            yield section["default_popup"]
    for key in ("options_page", "devtools_page"):
        if isinstance(manifest.get(key), str):
            yield manifest[key]
    for key, field in (("background", "service_worker"), ("options_ui", "page"), ("side_panel", "default_path")):
        value = (manifest.get(key) or {}).get(field)
        if isinstance(value, str):
            yield value
    for script in manifest.get("content_scripts") or []:
        yield from script.get("js") or []
        yield from script.get("css") or []


def references(root: Path) -> list[tuple[str, str]]:
    """(fichier, chemin référencé, relatif à la racine) pour toute l'extension.

    Les adresses externes sont ignorées ; un chemin qui sort de l'extension
    garde son `../` de tête, pour être signalé.
    """

    def resolve(base: str, ref: str) -> str | None:
        ref = ref.split("#", 1)[0].split("?", 1)[0]
        if not ref or _EXTERNAL.match(ref):
            return None
        joined = ref.lstrip("/") if ref.startswith("/") else posixpath.join(base, ref)
        return posixpath.normpath(joined)

    found: list[tuple[str, str]] = []
    manifest_file = root / "manifest.json"
    if manifest_file.is_file():
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        for ref in _manifest_paths(manifest):
            if (path := resolve("", ref)) is not None:
                found.append(("manifest.json", path))
    for file in sorted(root.rglob("*")):
        if file.suffix not in {".html", ".js", ".mjs"} or not file.is_file():
            continue
        name = file.relative_to(root).as_posix()
        base = posixpath.dirname(name)
        text = file.read_text(encoding="utf-8", errors="replace")
        refs: list[tuple[str, str]] = []
        if file.suffix == ".html":
            refs += [(base, m) for m in _HTML.findall(text)]
        else:
            for pattern in _MODULE:
                # Un spécificateur nu (« react ») ne vise pas un fichier : le
                # code minifié en contient dans ses chaînes.
                refs += [(base, m) for m in pattern.findall(text) if m.startswith((".", "/"))]
            refs += [("", m) for m in _FETCH.findall(text)]
        for ref_base, ref in refs:
            if (path := resolve(ref_base, ref)) is not None:
                found.append((name, path))
    return found


def missing(root: Path, left_out: Collection[str] = ()) -> list[str]:
    """Références qui ne mènent à aucun fichier de l'extension."""
    problems: set[str] = set()
    for name, path in references(root):
        if path.startswith("../"):
            problems.add(f"{name} → {path} : hors de l'extension")
        elif path not in left_out and not (root / path).is_file():
            problems.add(f"{name} → {path} : absent")
    return sorted(problems)


def extension_id(key: str) -> str:
    """Identifiant que Chrome donne à une extension, d'après la clé de son manifeste."""
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def bridge_hello(
    launcher: Path, origin: str, *, env: Mapping[str, str] | None = None, timeout: float = 60
) -> tuple[dict[str, Any] | None, str, int]:
    """Lance le pont comme Chrome (origine en argument, messages cadrés sur
    stdin), lui envoie `hello`, puis ferme le canal.

    Rend la réponse (None s'il n'y en a pas), sa sortie d'erreur et son code.
    """
    payload = json.dumps({"t": "hello"}).encode()
    done = subprocess.run(
        [str(launcher), origin],
        input=struct.pack("=I", len(payload)) + payload,
        capture_output=True,
        cwd=launcher.parent,
        env=None if env is None else dict(env),
        timeout=timeout,
        check=False,
    )
    reply: dict[str, Any] | None = None
    if len(done.stdout) >= 4:
        (length,) = struct.unpack("=I", done.stdout[:4])
        reply = json.loads(done.stdout[4 : 4 + length])
    return reply, done.stderr.decode(errors="replace"), done.returncode


def main() -> int:
    from dsup import __version__, bridge, web

    problems: list[str] = []

    def check(ok: bool, label: str, detail: str = "") -> None:
        print(f"{'✓' if ok else '✗'} {label}{'' if ok or not detail else f' : {detail}'}")
        if not ok:
            problems.append(label)

    root = web.extension_dir()
    print(f"dsup {__version__}, extension dans {root}")
    if not root.is_dir():
        check(False, "extension installée", "lancer d'abord dsup --install-web")
        return 1

    config = json.loads((root / "config.json").read_text(encoding="utf-8"))
    check(config.get("dsup_version") == __version__, "config.json à la version du paquet", str(config))
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    check(
        manifest.get("version_name") == __version__,
        "manifeste à la version du paquet",
        str(manifest.get("version_name")),
    )
    check(
        extension_id(str(manifest.get("key", ""))) == bridge.EXTENSION_ID,
        "la clé du manifeste donne l'identifiant attendu par le pont",
    )

    absent = missing(root, web.UNKERNEL_LEFT_OUT)
    check(not absent, f"{len(references(root))} références, toutes vers un fichier présent")
    for line in absent:
        print(f"    {line}")

    hosts = [b for b in web.browsers() if (b.manifest_dir / f"{bridge.HOST_NAME}.json").is_file()]
    check(bool(hosts), "pont déclaré à au moins un navigateur")
    for browser in hosts:
        native = json.loads((browser.manifest_dir / f"{bridge.HOST_NAME}.json").read_text())
        path = Path(native.get("path", ""))
        check(
            path.is_file() and os.access(path, os.X_OK),
            f"{browser.name} : lanceur exécutable",
            str(path),
        )
        check(
            native.get("allowed_origins") == [bridge.allowed_origin()],
            f"{browser.name} : seule l'extension dsup peut lancer le pont",
            str(native.get("allowed_origins")),
        )

    reply, stderr, code = bridge_hello(web.bridge_launcher(), bridge.allowed_origin())
    check(
        reply == {"t": "hello", "version": __version__},
        "le pont, lancé comme par Chrome, répond à hello",
        f"réponse {reply}, code {code}, stderr {stderr.strip()!r}",
    )
    # « extension mise à jour » ou « extension non mise à jour » : dans les
    # deux cas, refresh() ne voit pas ce qu'install() vient d'écrire.
    check(
        "mise à jour" not in stderr,
        "le pont trouve l'extension à jour, rien à réécrire",
        stderr.strip(),
    )

    if problems:
        print(f"\n{len(problems)} écart(s)")
        return 1
    print("\nextension et pont conformes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
