"""Tests du pont natif : cadrage des messages, relais TCP, DNS.

Les connexions visent un serveur d'écho local (127.0.0.1, port éphémère) : la
suite ne sort jamais sur le réseau, et la résolution DNS est injectée.
"""

from __future__ import annotations

import asyncio
import base64
import socket
import struct
from collections.abc import AsyncIterator
from typing import Any

import pytest

from dsup import __version__, bridge
from dsup.bridge import Bridge, BridgeError, encode_message, read_message

# ------------------------------------------------------------------ outils


class _Canal:
    """Côté extension : ce que le pont envoie, dans l'ordre."""

    def __init__(self) -> None:
        self.messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def send(self, message: dict[str, Any]) -> None:
        await self.messages.put(message)

    async def attendre(self, kind: str, timeout: float = 2.0) -> dict[str, Any]:
        """Prochain message de ce type ; les autres sont des erreurs de test."""
        message = await asyncio.wait_for(self.messages.get(), timeout)
        assert message["t"] == kind, message
        return message

    async def silence(self, delay: float = 0.15) -> None:
        await asyncio.sleep(delay)
        assert self.messages.empty(), self.messages.get_nowait()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class _Echo:
    """Serveur TCP local qui renvoie ce qu'il reçoit, ou rien si muet."""

    def __init__(self) -> None:
        self.port = 0
        self.recu = bytearray()
        self.fin_recue = asyncio.Event()
        self.clients: list[asyncio.StreamWriter] = []
        self.muet = False
        self._server: asyncio.Server | None = None

    async def __aenter__(self) -> _Echo:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        for writer in self.clients:
            writer.close()
        self._server.close()
        await self._server.wait_closed()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.clients.append(writer)
        while chunk := await reader.read(65536):
            self.recu += chunk
            if not self.muet:
                writer.write(chunk)
                await writer.drain()
        self.fin_recue.set()
        writer.close()


@pytest.fixture
async def canal() -> AsyncIterator[_Canal]:
    yield _Canal()


async def _resolveur_factice(name: str) -> list[str]:
    table = {"prod.example": ["10.0.0.4", "10.0.0.5"], "vide.example": []}
    if name == "panne.example":
        raise OSError("résolveur indisponible")
    if name not in table:
        raise socket.gaierror(socket.EAI_NONAME, "inconnu")
    return table[name]


# ------------------------------------------------------------------ cadrage


async def test_cadre_aller_retour() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(encode_message({"t": "hello", "x": "é"}))
    reader.feed_eof()
    assert await read_message(reader) == {"t": "hello", "x": "é"}
    assert await read_message(reader) is None


def test_cadre_longueur_en_ordre_natif() -> None:
    frame = encode_message({"t": "hello"})
    (length,) = struct.unpack("=I", frame[:4])
    assert frame[4:] == b'{"t":"hello"}'
    assert length == len(frame) - 4


async def test_entete_tronque() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(b"\x05\x00")
    reader.feed_eof()
    with pytest.raises(BridgeError):
        await read_message(reader)


async def test_message_tronque() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(struct.pack("=I", 10) + b"{}")
    reader.feed_eof()
    with pytest.raises(BridgeError):
        await read_message(reader)


async def test_message_trop_gros() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(struct.pack("=I", 1 << 30))
    with pytest.raises(BridgeError):
        await read_message(reader)


async def test_message_qui_n_est_pas_un_objet() -> None:
    reader = asyncio.StreamReader()
    payload = b"[1, 2]"
    reader.feed_data(struct.pack("=I", len(payload)) + payload)
    with pytest.raises(BridgeError):
        await read_message(reader)


# ------------------------------------------------------------------ dialogue


async def test_hello_donne_la_version(canal: _Canal) -> None:
    pont = Bridge(canal.send)
    await pont.handle({"t": "hello"})
    assert await canal.attendre("hello") == {"t": "hello", "version": __version__}


async def test_lookup(canal: _Canal) -> None:
    pont = Bridge(canal.send, resolver=_resolveur_factice)
    await pont.handle({"t": "lookup", "id": 7, "name": "prod.example"})
    assert await canal.attendre("lookup") == {
        "t": "lookup",
        "id": 7,
        "addrs": ["10.0.0.4", "10.0.0.5"],
    }


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("inconnu.example", "ENOTFOUND"),
        ("vide.example", "ENOTFOUND"),
        ("panne.example", "SERVFAIL"),
    ],
)
async def test_lookup_en_echec(canal: _Canal, name: str, code: str) -> None:
    pont = Bridge(canal.send, resolver=_resolveur_factice)
    await pont.handle({"t": "lookup", "id": 1, "name": name})
    assert (await canal.attendre("lookup"))["error"] == code


async def test_resolution_ipv4_reelle_de_localhost() -> None:
    assert "127.0.0.1" in await bridge.resolve_ipv4("localhost")


async def test_relais_aller_retour(canal: _Canal) -> None:
    async with _Echo() as echo:
        pont = Bridge(canal.send)
        await pont.handle({"t": "connect", "id": 1, "host": "127.0.0.1", "port": echo.port})
        await canal.attendre("connected")

        await pont.handle({"t": "data", "id": 1, "d": _b64(b"bonjour")})
        assert await canal.attendre("sent") == {"t": "sent", "id": 1, "n": 7}
        recu = await canal.attendre("data")
        assert base64.b64decode(recu["d"]) == b"bonjour"
        await pont.close()


async def test_demi_fermeture_puis_fin(canal: _Canal) -> None:
    """Le FIN de l'invité atteint le serveur après les octets qui le précèdent.

    Le serveur d'écho ferme dès qu'il voit la fin : le pont annonce alors
    `end`, puis `closed` sans erreur, les deux sens étant clos.
    """
    async with _Echo() as echo:
        echo.muet = True
        pont = Bridge(canal.send)
        await pont.handle({"t": "connect", "id": 3, "host": "127.0.0.1", "port": echo.port})
        await canal.attendre("connected")
        await pont.handle({"t": "data", "id": 3, "d": _b64(b"abc")})
        await pont.handle({"t": "end", "id": 3})
        await canal.attendre("sent")
        await asyncio.wait_for(echo.fin_recue.wait(), 2)
        assert bytes(echo.recu) == b"abc"
        await canal.attendre("end")
        assert await canal.attendre("closed") == {"t": "closed", "id": 3}


async def test_fin_cote_serveur_laisse_l_invite_ecrire(canal: _Canal) -> None:
    """Un `end` du serveur ne ferme que son sens : l'invité écrit encore."""
    recu = bytearray()
    fini = asyncio.Event()

    async def serveur(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write_eof()
        while chunk := await reader.read(1024):
            recu.extend(chunk)
        fini.set()
        writer.close()

    server = await asyncio.start_server(serveur, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        pont = Bridge(canal.send)
        await pont.handle({"t": "connect", "id": 4, "host": "127.0.0.1", "port": port})
        await canal.attendre("connected")
        await canal.attendre("end")
        await pont.handle({"t": "data", "id": 4, "d": _b64(b"encore")})
        await canal.attendre("sent")
        await pont.handle({"t": "end", "id": 4})
        await asyncio.wait_for(fini.wait(), 2)
        assert bytes(recu) == b"encore"
        assert await canal.attendre("closed") == {"t": "closed", "id": 4}
    finally:
        server.close()
        await server.wait_closed()


async def test_connexion_refusee(canal: _Canal) -> None:
    with socket.socket() as libre:
        libre.bind(("127.0.0.1", 0))
        port = libre.getsockname()[1]
    pont = Bridge(canal.send)
    await pont.handle({"t": "connect", "id": 9, "host": "127.0.0.1", "port": port})
    closed = await canal.attendre("closed")
    assert closed["id"] == 9
    assert closed["code"] == "ECONNREFUSED"


async def test_close_n_emet_plus_rien(canal: _Canal) -> None:
    async with _Echo() as echo:
        pont = Bridge(canal.send)
        await pont.handle({"t": "connect", "id": 2, "host": "127.0.0.1", "port": echo.port})
        await canal.attendre("connected")
        await pont.handle({"t": "close", "id": 2})
        await asyncio.wait_for(echo.fin_recue.wait(), 2)
        # Données tardives pour une connexion fermée : ignorées, sans écho.
        await pont.handle({"t": "data", "id": 2, "d": _b64(b"x")})
        await canal.silence()


async def test_pause_retient_les_donnees(canal: _Canal) -> None:
    async with _Echo() as echo:
        pont = Bridge(canal.send)
        await pont.handle({"t": "connect", "id": 5, "host": "127.0.0.1", "port": echo.port})
        await canal.attendre("connected")
        await pont.handle({"t": "pause", "id": 5})
        await pont.handle({"t": "data", "id": 5, "d": _b64(b"ping")})
        await canal.attendre("sent")
        await canal.silence()
        await pont.handle({"t": "resume", "id": 5})
        assert base64.b64decode((await canal.attendre("data"))["d"]) == b"ping"
        await pont.close()


async def test_message_pour_connexion_inconnue_ignore(canal: _Canal) -> None:
    pont = Bridge(canal.send)
    await pont.handle({"t": "data", "id": 404, "d": _b64(b"x")})
    await pont.handle({"t": "end", "id": 404})
    await canal.silence(0.05)


# ------------------------------------------------------------------ boucle


async def test_serve_jusqu_a_la_fermeture_du_canal() -> None:
    async with _Echo() as echo:
        reader = asyncio.StreamReader()
        sortie = bytearray()

        async def write(frame: bytes) -> None:
            sortie.extend(frame)

        reader.feed_data(encode_message({"t": "hello"}))
        reader.feed_data(
            encode_message({"t": "connect", "id": 1, "host": "127.0.0.1", "port": echo.port})
        )
        tache = asyncio.ensure_future(bridge.serve(reader, write))
        await asyncio.sleep(0.2)
        # Chrome ferme le canal : le pont ferme les connexions et rend la main.
        reader.feed_eof()
        await asyncio.wait_for(tache, 2)
        await asyncio.wait_for(echo.fin_recue.wait(), 2)

        lecteur = asyncio.StreamReader()
        lecteur.feed_data(bytes(sortie))
        lecteur.feed_eof()
        recus = []
        while (message := await read_message(lecteur)) is not None:
            recus.append(message["t"])
        assert recus == ["hello", "connected"]


# ------------------------------------------------------------------ main


def test_main_refuse_une_autre_extension() -> None:
    assert bridge.main(["chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/"]) == 1


def test_main_refuse_un_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert bridge.main([bridge.allowed_origin()]) == 2


def test_le_pont_met_l_extension_a_jour(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dsup import web

    monkeypatch.setattr(web, "refresh", lambda: ["guest/dsup.tar.gz"])
    bridge.refresh_extension()
    assert "guest/dsup.tar.gz" in capsys.readouterr().err


def test_un_echec_de_mise_a_jour_n_arrete_pas_le_pont(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dsup import web

    def panne() -> list[str]:
        raise PermissionError("lecture seule")

    monkeypatch.setattr(web, "refresh", panne)
    bridge.refresh_extension()  # ne lève pas
    assert "lecture seule" in capsys.readouterr().err


def test_origine_autorisee() -> None:
    assert bridge.allowed_origin() == f"chrome-extension://{bridge.EXTENSION_ID}/"
