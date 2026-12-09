"""Mode navigateur : dsup dans un onglet Chrome, sans terminal.

`dsup --install-web` prépare trois choses sur la machine du développeur :

1. **unkernel** — Linux compilé en WebAssembly (pithings/unkernel) et son
   image Alpine. L'onglet démarre ce Linux, y installe Python et lance dsup,
   exactement comme dans un terminal.
2. **L'extension Chrome** — un bouton dans la barre d'outils : hôte,
   utilisateur, mot de passe SSH, et l'onglet s'ouvre. Elle est assemblée dans
   `~/.dsup/web/extension`, à charger une fois via « Charger l'extension non
   empaquetée ».
3. **Le pont natif** — `dsup.bridge`, que Chrome lance pour porter le TCP de
   l'invité (un navigateur n'ouvre pas de socket). Son manifeste est écrit
   dans le dossier NativeMessagingHosts de chaque navigateur Chromium présent.

Tout ce qui est téléchargé est épinglé : version exacte et empreinte SHA-256
écrites ici. Un fichier dont l'empreinte diffère est rejeté, jamais servi à
l'extension — le noyau tournerait avec les droits de la page, et l'archive de
paquets d'unkernel peut changer sous une même URL de registre en cas de
compromission.

Rien n'est exécuté avec des droits élevés, et rien n'est installé hors du
dossier personnel.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import shutil
import ssl
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from dsup import __version__, tunnel
from dsup.bridge import EXTENSION_ID, HOST_NAME

if sys.version_info >= (3, 11):
    from importlib.resources.abc import Traversable
else:  # pragma: no cover - Python 3.10
    from importlib.abc import Traversable

UNKERNEL_VERSION = "0.3.0-261208-e33fa0c"
ALPINE_VERSION = "3.24"

_NPM = "https://registry.npmjs.org"
_RELEASES = "https://github.com/pithings/unkernel/releases/download"

_DOWNLOAD_TIMEOUT_S = 60


class WebInstallError(Exception):
    """Installation du mode navigateur impossible, avec conseil de réparation."""

    def __init__(self, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.hint = hint


@dataclass(frozen=True)
class Artifact:
    """Un fichier à télécharger, son empreinte, et ce qu'on en garde.

    `files` associe un membre de l'archive (tgz npm) à son chemin dans
    l'extension ; vide, le fichier est copié tel quel vers `dest`.
    """

    name: str
    url: str
    sha256: str
    dest: str = ""
    files: tuple[tuple[str, str], ...] = ()


# La version web d'unkernel : son point d'entrée, les morceaux qu'il importe
# et le noyau. Les renderers GL et Vulkan (virgl, naga) ne servent pas à un
# terminal et restent dehors — 2 Mo de moins.
_UNKERNEL_FILES = (
    ("package/dist/web.mjs", "vendor/unkernel/web.mjs"),
    ("package/dist/unkernel.wasm", "vendor/unkernel/unkernel.wasm"),
    ("package/dist/_chunks/core.mjs", "vendor/unkernel/_chunks/core.mjs"),
    ("package/dist/_chunks/client.mjs", "vendor/unkernel/_chunks/client.mjs"),
    ("package/dist/_chunks/vk-host.mjs", "vendor/unkernel/_chunks/vk-host.mjs"),
    ("package/dist/_chunks/vk-shader.mjs", "vendor/unkernel/_chunks/vk-shader.mjs"),
    ("package/dist/_chunks/rolldown-runtime.mjs", "vendor/unkernel/_chunks/rolldown-runtime.mjs"),
    ("package/LICENSE", "vendor/unkernel/LICENSE"),
    ("package/LICENSE-MIT", "vendor/unkernel/LICENSE-MIT"),
    ("package/THIRD-PARTY.md", "vendor/unkernel/THIRD-PARTY.md"),
)

ARTIFACTS: tuple[Artifact, ...] = (
    Artifact(
        name=f"unkernel-{UNKERNEL_VERSION}.tgz",
        url=f"{_NPM}/unkernel/-/unkernel-{UNKERNEL_VERSION}.tgz",
        sha256="0b150f2c66cba963174b7a90ff82a08b4a1e536b022313e19a893f5f78a24926",
        files=_UNKERNEL_FILES,
    ),
    Artifact(
        name=f"alpine-{UNKERNEL_VERSION}.erofs",
        url=f"{_RELEASES}/v{UNKERNEL_VERSION}/alpine.erofs",
        sha256="dc82c43f120ba8e0ff9444dc80da489519c8e97fcd9c979b99630e12f297046a",
        dest="vendor/alpine.erofs",
    ),
    Artifact(
        name="xterm-6.0.0.tgz",
        url=f"{_NPM}/@xterm/xterm/-/xterm-6.0.0.tgz",
        sha256="908e66e04af6c8dc6b00dd3b54de088e2e81e5ed866284fd6c2fb3c2d1c7a3f6",
        files=(
            ("package/lib/xterm.mjs", "vendor/xterm/xterm.mjs"),
            ("package/css/xterm.css", "vendor/xterm/xterm.css"),
            ("package/LICENSE", "vendor/xterm/LICENSE"),
        ),
    ),
    Artifact(
        name="xterm-addon-fit-0.11.0.tgz",
        url=f"{_NPM}/@xterm/addon-fit/-/addon-fit-0.11.0.tgz",
        sha256="26003b4517a132b64e4ff228fd88a5fda3fff5e606c76093f6dcff772e9ecec0",
        files=(("package/lib/addon-fit.mjs", "vendor/xterm/addon-fit.mjs"),),
    ),
    # Rendu WebGL : chaque glyphe tient dans sa cellule. Le rendu DOM laisse
    # les symboles de dsup (●, ◌, ✖), pris dans une police de secours plus
    # large, pousser la fin de ligne hors de l'écran.
    Artifact(
        name="xterm-addon-webgl-0.19.0.tgz",
        url=f"{_NPM}/@xterm/addon-webgl/-/addon-webgl-0.19.0.tgz",
        sha256="b51c9ca08dfd1b35e1f1b833334497a9a8412110569b26e03cb6e1ab7341fb61",
        files=(("package/lib/addon-webgl.mjs", "vendor/xterm/addon-webgl.mjs"),),
    ),
)


# ------------------------------------------------------------------ chemins


def web_dir() -> Path:
    """Racine du mode navigateur : ~/.dsup/web."""
    return Path.home() / ".dsup" / "web"


def _ensure_web_dir() -> Path:
    # ~/.dsup tient aussi les sockets des tunnels, équivalentes à root sur les
    # serveurs : c'est tunnel.runtime_dir() qui le crée, avec ses droits 0700.
    tunnel.runtime_dir()
    root = web_dir()
    root.mkdir(exist_ok=True)
    return root


def extension_dir() -> Path:
    """Dossier à charger dans chrome://extensions."""
    return web_dir() / "extension"


def bridge_launcher() -> Path:
    """Exécutable que Chrome lance : il ne passe aucun argument propre."""
    return web_dir() / "dsup-bridge"


@dataclass(frozen=True)
class Browser:
    name: str
    # Dossier de profil du navigateur : sa présence dit qu'il est installé.
    config_dir: Path

    @property
    def manifest_dir(self) -> Path:
        return self.config_dir / "NativeMessagingHosts"


def browsers(home: Path | None = None, platform: str | None = None) -> list[Browser]:
    """Navigateurs Chromium connus, à leur emplacement pour cette plateforme."""
    home = Path.home() if home is None else home
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        support = home / "Library" / "Application Support"
        return [
            Browser("Chrome", support / "Google" / "Chrome"),
            Browser("Chrome Beta", support / "Google" / "Chrome Beta"),
            Browser("Chrome Canary", support / "Google" / "Chrome Canary"),
            Browser("Chromium", support / "Chromium"),
            Browser("Brave", support / "BraveSoftware" / "Brave-Browser"),
            Browser("Edge", support / "Microsoft Edge"),
            Browser("Vivaldi", support / "Vivaldi"),
            Browser("Arc", support / "Arc" / "User Data"),
        ]
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return [
        Browser("Chrome", config / "google-chrome"),
        Browser("Chrome Beta", config / "google-chrome-beta"),
        Browser("Chromium", config / "chromium"),
        Browser("Brave", config / "BraveSoftware" / "Brave-Browser"),
        Browser("Edge", config / "microsoft-edge"),
        Browser("Vivaldi", config / "vivaldi"),
    ]


def _targets() -> list[Browser]:
    """Navigateurs qui recevront le manifeste du pont.

    Ceux qui sont installés ; à défaut, Chrome — l'utilisateur l'installera
    peut-être ensuite, et le manifeste sera alors déjà en place.
    """
    known = browsers()
    present = [b for b in known if b.config_dir.is_dir()]
    return present or known[:1]


# ------------------------------------------------------------------ téléchargement

Fetch = Callable[[str, Path], None]


def _ssl_context() -> ssl.SSLContext:
    """Autorités du système, plus celles de certifi.

    Le Python de python.org sur macOS ne lit pas le trousseau du système tant
    que « Install Certificates.command » n'a pas tourné : sans certifi, tout
    téléchargement y échoue en CERTIFICATE_VERIFY_FAILED. certifi est
    toujours là (docker → requests → certifi). On l'*ajoute* au lieu de le
    substituer, pour garder les autorités d'entreprise du système.
    """
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:  # pragma: no cover - requests l'exige
        return context
    context.load_verify_locations(cafile=certifi.where())
    return context


def _fetch(url: str, dest: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": f"dsup/{__version__}"})
    with urllib.request.urlopen(
        request, timeout=_DOWNLOAD_TIMEOUT_S, context=_ssl_context()
    ) as response:
        with dest.open("wb") as out:
            shutil.copyfileobj(response, out, length=1024 * 1024)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _cached(artifact: Artifact, cache: Path, fetch: Fetch, log: Callable[[str], None]) -> Path:
    """Fichier vérifié dans le cache, téléchargé seulement s'il manque."""
    path = cache / artifact.name
    if path.exists() and _sha256(path) == artifact.sha256:
        return path
    log(f"  téléchargement de {artifact.name}…")
    fd, tmp_name = tempfile.mkstemp(dir=cache, prefix=".part-")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        try:
            fetch(artifact.url, tmp)
        except (urllib.error.URLError, OSError) as exc:
            raise WebInstallError(
                f"téléchargement impossible : {artifact.url} ({exc})",
                hint="vérifiez la connexion à internet, puis relancez dsup --install-web",
            ) from exc
        actual = _sha256(tmp)
        if actual != artifact.sha256:
            raise WebInstallError(
                f"empreinte inattendue pour {artifact.name} : {actual}",
                hint="fichier altéré en route ou à la source ; rien n'a été installé",
            )
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def _extract(artifact: Artifact, source: Path, root: Path) -> None:
    """Copie les fichiers retenus vers l'extension.

    Seuls les membres nommés dans `files` sont lus, et chacun est écrit à un
    chemin choisi ici : une archive piégée (`../`, liens) ne peut rien
    déposer ailleurs.
    """
    if not artifact.files:
        dest = root / artifact.dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        return
    with tarfile.open(source, "r:gz") as archive:
        for member_name, relative in artifact.files:
            try:
                member = archive.getmember(member_name)
            except KeyError as exc:
                raise WebInstallError(
                    f"{artifact.name} ne contient pas {member_name}"
                ) from exc
            stream = archive.extractfile(member) if member.isfile() else None
            if stream is None:
                raise WebInstallError(f"{member_name} n'est pas un fichier dans {artifact.name}")
            dest = root / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            with stream, dest.open("wb") as out:
                shutil.copyfileobj(stream, out)


# ------------------------------------------------------------------ assemblage


def _walk(node: Traversable, prefix: str = "") -> Iterator[tuple[str, Traversable]]:
    for child in node.iterdir():
        relative = f"{prefix}{child.name}"
        if child.is_dir():
            yield from _walk(child, relative + "/")
        else:
            yield relative, child


def manifest_version(version: str) -> str:
    """Version au format Chrome : 1 à 4 entiers. `0.2.0rc1` → `0.2.0`."""
    parts: list[str] = []
    for piece in version.split(".")[:4]:
        digits = ""
        for char in piece:
            if not char.isdigit():
                break
            digits += char
        if not digits:
            break
        parts.append(str(int(digits)))
        if digits != piece:
            break
    return ".".join(parts) or "0"


def _copy_extension_sources(root: Path) -> None:
    source = resources.files("dsup") / "extension"
    for relative, node in _walk(source):
        dest = root / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        if relative == "manifest.json":
            manifest = json.loads(node.read_text(encoding="utf-8"))
            manifest["version"] = manifest_version(__version__)
            manifest["version_name"] = __version__
            dest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
        else:
            dest.write_bytes(node.read_bytes())
    config = {"dsup_version": __version__, "unkernel_version": UNKERNEL_VERSION}
    (root / "config.json").write_text(json.dumps(config, indent=2) + "\n")


def guest_archive() -> bytes:
    """Le paquet dsup de cette machine, pour l'invité : .py et py.typed.

    L'onglet exécute ainsi la version installée ici, publiée ou non. Le
    dossier `extension/` reste dehors : l'invité n'en a que faire.
    """
    package = Path(__file__).resolve().parent
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in sorted(package.rglob("*")):
            relative = path.relative_to(package)
            if relative.parts[0] in {"extension", "__pycache__"} or "__pycache__" in relative.parts:
                continue
            if path.is_file() and (path.suffix == ".py" or path.name == "py.typed"):
                archive.add(path, arcname=str(Path("dsup") / relative), recursive=False)
    return buffer.getvalue()


# ------------------------------------------------------------------ pont natif


def _write_launcher() -> Path:
    """Script que Chrome exécute : le Python de ce dsup, module dsup.bridge.

    `sys.executable` désigne l'environnement de pipx (ou du venv) où dsup est
    installé : c'est lui qui a dsup dans son chemin d'import.
    """
    launcher = bridge_launcher()
    launcher.write_text(
        "#!/bin/sh\n"
        "# Écrit par dsup --install-web : Chrome lance ce pont pour l'extension dsup.\n"
        f"exec {shlex.quote(sys.executable)} -m dsup.bridge \"$@\"\n"
    )
    launcher.chmod(0o755)
    return launcher


def native_manifest(launcher: Path) -> dict[str, object]:
    return {
        "name": HOST_NAME,
        "description": "Pont réseau de dsup pour Linux dans le navigateur",
        "path": str(launcher),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{EXTENSION_ID}/"],
    }


def _register_bridge(launcher: Path) -> list[str]:
    manifest = json.dumps(native_manifest(launcher), indent=2) + "\n"
    registered: list[str] = []
    for browser in _targets():
        browser.manifest_dir.mkdir(parents=True, exist_ok=True)
        (browser.manifest_dir / f"{HOST_NAME}.json").write_text(manifest)
        registered.append(browser.name)
    return registered


# ------------------------------------------------------------------ API


@dataclass(frozen=True)
class InstallReport:
    extension: Path
    browsers: list[str]
    downloaded: bool


def install(*, fetch: Fetch = _fetch, log: Callable[[str], None] = print) -> InstallReport:
    """Installe ou met à jour le mode navigateur. Idempotent.

    Le cache garde les téléchargements vérifiés : relancer après une mise à
    jour de dsup ne retélécharge rien si unkernel n'a pas changé.
    """
    if sys.platform == "win32":
        raise WebInstallError(
            "le mode navigateur n'est pas disponible sous Windows",
            hint="dsup y est déjà non pris en charge : son tunnel repose sur une socket Unix",
        )
    root = _ensure_web_dir()
    cache = root / "cache"
    cache.mkdir(exist_ok=True)

    sources: list[tuple[Artifact, Path]] = []
    before = {p.name for p in cache.iterdir()}
    for artifact in ARTIFACTS:
        sources.append((artifact, _cached(artifact, cache, fetch, log)))
    downloaded = any(a.name not in before for a, _ in sources)

    # Assemblage dans un dossier voisin, puis échange : une extension à moitié
    # copiée ne doit jamais être celle que Chrome recharge.
    staging = root / "extension.new"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    _copy_extension_sources(staging)
    for artifact, path in sources:
        _extract(artifact, path, staging)
    guest = staging / "guest"
    guest.mkdir(exist_ok=True)
    (guest / "dsup.tar.gz").write_bytes(guest_archive())

    final = extension_dir()
    old = root / "extension.old"
    shutil.rmtree(old, ignore_errors=True)
    if final.exists():
        final.rename(old)
    staging.rename(final)
    shutil.rmtree(old, ignore_errors=True)

    registered = _register_bridge(_write_launcher())
    return InstallReport(extension=final, browsers=registered, downloaded=downloaded)


def uninstall() -> list[Path]:
    """Retire les manifestes du pont et ~/.dsup/web. Renvoie ce qui a été supprimé.

    L'extension elle-même reste dans Chrome jusqu'à ce qu'on l'y retire :
    aucun programme n'a le droit de le faire à la place de l'utilisateur.
    """
    removed: list[Path] = []
    for browser in browsers():
        manifest = browser.manifest_dir / f"{HOST_NAME}.json"
        if manifest.exists():
            manifest.unlink()
            removed.append(manifest)
    root = web_dir()
    if root.exists():
        shutil.rmtree(root)
        removed.append(root)
    return removed
