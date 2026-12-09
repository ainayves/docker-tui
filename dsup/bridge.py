"""Pont réseau de l'extension Chrome : le TCP que le navigateur n'a pas.

L'extension démarre Linux dans un onglet (unkernel : un noyau compilé en
WebAssembly) et y lance dsup. Ce Linux a sa pile TCP/IP, mais un navigateur ne
sait pas ouvrir de socket TCP : sans relais, `ssh` et `apk` n'iraient nulle
part. Ce module est ce relais, branché par la *messagerie native* de Chrome.

Pourquoi la messagerie native plutôt qu'un proxy WebSocket (Wisp, celui
qu'unkernel.dev utilise) :

1. Rien n'écoute. Chrome lance ce programme à l'ouverture de l'onglet et le
   tue à sa fermeture ; aucun port n'est ouvert, aucun démon ne tourne entre
   deux sessions.
2. Une seule extension peut l'appeler : celle dont l'identifiant figure dans
   le manifeste écrit par `dsup --install-web`. Une page web quelconque n'y a
   aucun accès, ce qui ne serait pas vrai d'un WebSocket sur localhost.
3. Aucun tiers. Le proxy public d'unkernel.dev refuse les autres origines, et
   en dépendre ferait transiter le trafic chez quelqu'un d'autre.

Le protocole suit celui de Chrome : chaque message est un objet JSON précédé
de sa longueur sur 4 octets, dans l'ordre natif de la machine. Par-dessus, un
petit dialogue calqué sur l'interface `NetBackend` d'unkernel :

    extension → pont : connect, data, end, close, pause, resume, lookup, hello
    pont → extension : connected, data, sent, end, closed, lookup, hello

Les octets voyagent en base64, faute de mieux dans du JSON. Chrome refuse
tout message de plus de 1 Mo venant d'un hôte natif : les lectures sont donc
découpées bien en dessous.

Le SSH reste chiffré de bout en bout, de l'invité jusqu'au serveur : ce pont
ne voit passer que des octets opaques, jamais le mot de passe.
"""

from __future__ import annotations

import asyncio
import base64
import errno
import json
import os
import socket
import struct
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from dsup import __version__

# Nom du pont pour Chrome : `chrome.runtime.connectNative(HOST_NAME)`.
HOST_NAME = "io.github.ainayves.dsup"

# Identifiant de l'extension, fixé par la clé publique de son manifeste
# (dsup/extension/manifest.json, champ `key`) : sans elle, Chrome dériverait
# l'identifiant du dossier chargé et le pont refuserait l'extension.
EXTENSION_ID = "hgiobjdnlbkknikaicafjekcloglbkca"

# Lecture d'une socket : 32 Kio deviennent ~44 Kio de base64, loin du plafond
# de 1 Mo que Chrome impose aux messages d'un hôte natif.
_CHUNK = 32 * 1024

# Un message de l'extension ne dépasse jamais ce que la pile réseau de
# l'invité envoie d'un coup ; au-delà, c'est un flux corrompu, pas une donnée.
_MAX_INCOMING = 16 * 1024 * 1024

# Établissement TCP seulement : un hôte injoignable doit finir en erreur
# visible plutôt qu'en attente infinie.
_CONNECT_TIMEOUT_S = 20.0

Resolver = Callable[[str], Awaitable[list[str]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


class BridgeError(Exception):
    """Flux de messagerie native illisible : on ne peut que s'arrêter."""


def encode_message(message: dict[str, Any]) -> bytes:
    """Cadre un message pour Chrome : longueur sur 4 octets, puis JSON UTF-8."""
    payload = json.dumps(message, separators=(",", ":")).encode()
    return struct.pack("=I", len(payload)) + payload


async def read_message(reader: asyncio.StreamReader) -> dict[str, Any] | None:
    """Lit un message cadré ; None quand Chrome a fermé le canal."""
    try:
        header = await reader.readexactly(4)
    except asyncio.IncompleteReadError as exc:
        if exc.partial:
            raise BridgeError("en-tête de message tronqué") from exc
        return None
    (length,) = struct.unpack("=I", header)
    if length > _MAX_INCOMING:
        raise BridgeError(f"message de {length} octets refusé")
    try:
        payload = await reader.readexactly(length)
    except asyncio.IncompleteReadError as exc:
        raise BridgeError("message tronqué") from exc
    message = json.loads(payload)
    if not isinstance(message, dict):
        raise BridgeError("message qui n'est pas un objet JSON")
    return message


async def resolve_ipv4(name: str) -> list[str]:
    """Adresses IPv4 d'un nom, dans l'ordre du résolveur, sans doublon.

    L'invité n'a pas d'IPv6 (limite d'unkernel) : lui en donner ferait
    échouer ses connexions au lieu de les accélérer.
    """
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(
        name, None, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    addresses: list[str] = []
    for *_, sockaddr in infos:
        address = str(sockaddr[0])
        if address not in addresses:
            addresses.append(address)
    return addresses


def _error_code(exc: BaseException) -> str:
    """Code POSIX d'une erreur réseau, que la pile de l'invité sait traduire."""
    if isinstance(exc, ConnectionRefusedError):
        return "ECONNREFUSED"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "ETIMEDOUT"
    if isinstance(exc, ConnectionResetError):
        return "ECONNRESET"
    if isinstance(exc, OSError) and exc.errno is not None:
        return errno.errorcode.get(exc.errno, "EIO")
    return "EIO"


# EAI_NONAME : le nom n'existe pas. EAI_NODATA (absent sur certaines
# plateformes) : il existe mais sans adresse IPv4. Les deux sont un NXDOMAIN
# pour l'invité ; le reste est une panne de résolution, donc SERVFAIL.
_NXDOMAIN = {
    code
    for code in (getattr(socket, "EAI_NONAME", None), getattr(socket, "EAI_NODATA", None))
    if code is not None
}


@dataclass
class _Connection:
    """Une connexion TCP de l'invité, vue du pont."""

    id: int
    host: str
    port: int
    # Ce qu'il reste à écrire vers le serveur, dans l'ordre d'arrivée. `None`
    # est la demi-fermeture (le FIN de l'invité), qui doit passer après les
    # données qui la précèdent.
    outgoing: asyncio.Queue[bytes | None] = field(default_factory=asyncio.Queue)
    # Levé par `pause` : la pile de l'invité n'arrive plus à suivre.
    flowing: asyncio.Event = field(default_factory=asyncio.Event)
    tasks: list[asyncio.Task[None]] = field(default_factory=list)
    writer: asyncio.StreamWriter | None = None
    # Les deux sens se ferment séparément (demi-fermeture TCP) : la connexion
    # n'est terminée que lorsque le serveur a fini d'envoyer *et* l'invité
    # aussi. Un sens clos seul laisse l'autre vivre — `ssh` ferme souvent
    # son envoi avant d'avoir tout reçu.
    inbound_done: bool = False
    outbound_done: bool = False
    closed: bool = False


class Bridge:
    """Session de relais : vit le temps d'un onglet, un canal natif."""

    def __init__(self, send: Send, *, resolver: Resolver = resolve_ipv4) -> None:
        self._send = send
        self._resolve = resolver
        self._connections: dict[int, _Connection] = {}
        self._background: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------ entrée

    async def handle(self, message: dict[str, Any]) -> None:
        """Traite un message de l'extension.

        Volontairement synchrone pour tout ce qui touche à l'ordre : une
        donnée est mise en file avant que le message suivant soit lu, si bien
        qu'un `end` ne peut jamais doubler les octets qui le précèdent.
        """
        kind = message.get("t")
        if kind == "hello":
            await self._send({"t": "hello", "version": __version__})
            return
        if kind == "lookup":
            self._spawn(self._lookup(int(message["id"]), str(message["name"])))
            return

        conn_id = int(message.get("id", 0))
        if kind == "connect":
            self._open(conn_id, str(message["host"]), int(message["port"]))
            return

        conn = self._connections.get(conn_id)
        if conn is None or conn.closed:
            # Message tardif pour une connexion déjà terminée : rien à faire.
            return
        if kind == "data":
            conn.outgoing.put_nowait(base64.b64decode(message["d"]))
        elif kind == "end":
            conn.outgoing.put_nowait(None)
        elif kind == "pause":
            conn.flowing.clear()
        elif kind == "resume":
            conn.flowing.set()
        elif kind == "close":
            # Abandon demandé par l'invité : aucun événement ne doit suivre.
            await self._finish(conn, None, notify=False)

    async def close(self) -> None:
        """Ferme tout : le canal natif est parti, plus personne n'écoute."""
        for conn in list(self._connections.values()):
            await self._finish(conn, None, notify=False)
        for task in list(self._background):
            task.cancel()

    # ------------------------------------------------------------ DNS

    async def _lookup(self, query_id: int, name: str) -> None:
        try:
            addresses = await self._resolve(name)
        except socket.gaierror as exc:
            code = "ENOTFOUND" if exc.errno in _NXDOMAIN else "SERVFAIL"
            await self._send({"t": "lookup", "id": query_id, "error": code})
            return
        except OSError:
            await self._send({"t": "lookup", "id": query_id, "error": "SERVFAIL"})
            return
        if not addresses:
            await self._send({"t": "lookup", "id": query_id, "error": "ENOTFOUND"})
            return
        await self._send({"t": "lookup", "id": query_id, "addrs": addresses})

    # ------------------------------------------------------------ TCP

    def _open(self, conn_id: int, host: str, port: int) -> None:
        conn = _Connection(conn_id, host, port)
        conn.flowing.set()
        self._connections[conn_id] = conn
        conn.tasks.append(self._spawn(self._run(conn)))

    async def _run(self, conn: _Connection) -> None:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(conn.host, conn.port),
                timeout=_CONNECT_TIMEOUT_S,
            )
        except (OSError, asyncio.TimeoutError) as exc:
            await self._finish(conn, exc)
            return
        if conn.closed:
            writer.close()
            return
        conn.writer = writer
        await self._send({"t": "connected", "id": conn.id})
        conn.tasks.append(self._spawn(self._pump_out(conn, writer)))
        await self._pump_in(conn, reader)

    async def _pump_in(self, conn: _Connection, reader: asyncio.StreamReader) -> None:
        """Serveur → invité, en respectant les pauses de l'invité."""
        try:
            while True:
                await conn.flowing.wait()
                chunk = await reader.read(_CHUNK)
                if not chunk:
                    break
                # Une pause arrivée pendant la lecture retient ce morceau :
                # l'invité l'a demandée, il ne doit plus rien recevoir. Plus
                # rien n'est lu entre-temps, donc TCP freine le serveur.
                await conn.flowing.wait()
                await self._send(
                    {"t": "data", "id": conn.id, "d": base64.b64encode(chunk).decode()}
                )
        except OSError as exc:
            await self._finish(conn, exc)
            return
        if conn.closed:
            return
        await self._send({"t": "end", "id": conn.id})
        conn.inbound_done = True
        if conn.outbound_done:
            await self._finish(conn, None)

    async def _pump_out(self, conn: _Connection, writer: asyncio.StreamWriter) -> None:
        """Invité → serveur, dans l'ordre, avec accusé de ce qui est parti."""
        try:
            while True:
                data = await conn.outgoing.get()
                if data is None:
                    if writer.can_write_eof():
                        writer.write_eof()
                    conn.outbound_done = True
                    if conn.inbound_done:
                        await self._finish(conn, None)
                    return
                writer.write(data)
                await writer.drain()
                await self._send({"t": "sent", "id": conn.id, "n": len(data)})
        except OSError as exc:
            await self._finish(conn, exc)

    async def _finish(
        self, conn: _Connection, error: BaseException | None, *, notify: bool = True
    ) -> None:
        if conn.closed:
            return
        conn.closed = True
        self._connections.pop(conn.id, None)
        if conn.writer is not None:
            conn.writer.close()
        current = asyncio.current_task()
        for task in conn.tasks:
            if task is not current:
                task.cancel()
        if notify:
            closed: dict[str, Any] = {"t": "closed", "id": conn.id}
            if error is not None:
                closed["error"] = str(error) or type(error).__name__
                closed["code"] = _error_code(error)
            await self._send(closed)

    def _spawn(self, coro: Awaitable[None]) -> asyncio.Task[None]:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._forget)
        return task

    def _forget(self, task: asyncio.Task[None]) -> None:
        self._background.discard(task)
        # Une tâche qui échoue parce que le canal natif vient de fermer n'a
        # plus personne à prévenir : son exception est lue pour qu'asyncio ne
        # la journalise pas comme « jamais récupérée ».
        if not task.cancelled():
            task.exception()



async def serve(reader: asyncio.StreamReader, write: Callable[[bytes], Awaitable[None]]) -> None:
    """Boucle principale : lit les messages jusqu'à la fermeture du canal."""
    lock = asyncio.Lock()

    async def send(message: dict[str, Any]) -> None:
        # Plusieurs connexions écrivent en même temps : sans verrou, deux
        # cadres pourraient s'entrelacer et Chrome couperait le canal.
        async with lock:
            await write(encode_message(message))

    bridge = Bridge(send)
    try:
        while True:
            message = await read_message(reader)
            if message is None:
                break
            await bridge.handle(message)
    finally:
        await bridge.close()


async def _serve_stdio() -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=_MAX_INCOMING + 4)
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
    )
    transport, protocol = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, sys.stdout.buffer
    )
    writer = asyncio.StreamWriter(transport, protocol, None, loop)

    async def write(frame: bytes) -> None:
        writer.write(frame)
        await writer.drain()

    await serve(reader, write)


def allowed_origin() -> str:
    """Seule origine acceptée : l'extension installée par dsup."""
    return f"chrome-extension://{EXTENSION_ID}/"


def refresh_extension() -> None:
    """Met l'extension au niveau du dsup installé (voir dsup.web.refresh).

    Le pont est le seul code de dsup que Chrome exécute, et il tourne avec le
    Python où dsup est installé : c'est donc ici qu'une mise à jour par pip
    rejoint l'extension, avant la réponse au premier `hello` — l'onglet charge
    ensuite la nouvelle archive. Un échec est signalé à Chrome (stderr, son
    journal) mais n'empêche jamais le pont de servir.
    """
    try:
        from dsup import web  # ici : web importe ce module

        written = web.refresh()
    except Exception as exc:  # tout échec : le réseau de l'onglet passe avant
        print(f"dsup-bridge : extension non mise à jour : {exc}", file=sys.stderr)
        return
    if written:
        print(
            f"dsup-bridge : extension mise à jour ({', '.join(written)})",
            file=sys.stderr,
        )


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée lancé par Chrome, jamais par un humain.

    Chrome passe l'origine de l'appelant en premier argument. Le manifeste
    natif la restreint déjà ; la revérifier ici ne coûte rien et protège
    d'un manifeste modifié à la main.
    """
    args = sys.argv[1:] if argv is None else argv
    if args and args[0].startswith("chrome-extension://") and args[0] != allowed_origin():
        print(f"dsup-bridge : origine refusée : {args[0]}", file=sys.stderr)
        return 1
    if sys.stdin.isatty():
        print(
            "dsup-bridge : ce programme est lancé par l'extension Chrome de dsup, "
            "pas à la main (dsup --install-web l'installe).",
            file=sys.stderr,
        )
        return 2
    refresh_extension()
    try:
        asyncio.run(_serve_stdio())
    except BridgeError as err:
        print(f"dsup-bridge : {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    # Chrome attend un binaire sans argument propre : le lanceur écrit par
    # dsup --install-web exécute `python -m dsup.bridge "$@"`.
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())
