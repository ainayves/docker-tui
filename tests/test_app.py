"""Tests de l'application Textual, pilotée avec le FakeGateway (aucun daemon)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import pytest
from conftest import FakeGateway, make_container

import dsup.app
from dsup import clipboard
from dsup.app import LOG_TAIL, DsupApp, LogsScreen, MainScreen
from dsup.docker import (
    ContainerInfo,
    ContainerState,
    DaemonUnreachable,
    DockerGateway,
    LogStream,
)
from dsup.stats import StatsReading
from dsup.widgets.container_table import ContainerTable
from dsup.widgets.detail_card import DetailCard
from dsup.widgets.log_view import COLUMN_STEP, LogView
from dsup.widgets.status_bar import BottomBar, TopBar


def fleet() -> list[ContainerInfo]:
    return [
        make_container(id="1" * 64, name="api", image="ghcr.io/acme/api:1.4"),
        make_container(
            id="2" * 64,
            name="cron",
            image="acme/cron:1.2",
            state=ContainerState.EXITED,
            exit_code=0,
        ),
        make_container(
            id="3" * 64,
            name="batch",
            image="acme/batch:0.9",
            state=ContainerState.ERROR,
            exit_code=137,
        ),
    ]


def build_app(gateway: FakeGateway) -> DsupApp:
    def factory() -> DockerGateway:
        return gateway

    return DsupApp(factory, refresh=60.0, show_all=True)


async def wait_for(condition: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = asyncio.get_event_loop().time() + timeout
    while not condition():
        if asyncio.get_event_loop().time() > deadline:
            raise AssertionError("condition jamais remplie")
        await asyncio.sleep(0.02)


async def test_liste_affichee_et_navigation() -> None:
    gateway = FakeGateway(containers=fleet())
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)
        table = app.screen.query_one(ContainerTable)
        selected = table.selected
        assert selected is not None and selected.name == "api"
        await pilot.press("down")
        selected = table.selected
        assert selected is not None and selected.name == "cron"
        await pilot.press("end")
        selected = table.selected
        assert selected is not None and selected.name == "batch"
        await pilot.press("up")
        selected = table.selected
        assert selected is not None and selected.name == "cron"
        await pilot.press("home")
        selected = table.selected
        assert selected is not None and selected.name == "api"


async def test_stop_demande_confirmation() -> None:
    gateway = FakeGateway(containers=fleet())
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.press("n")  # toute autre touche annule
        await pilot.pause()
        assert gateway.actions == []
        await pilot.press("ctrl+s")
        await pilot.press("enter")
        await wait_for(lambda: ("stop", "1" * 64) in gateway.actions)


async def test_y_ne_confirme_plus_et_n_entre_pas_dans_le_filtre() -> None:
    # ^S accidentel, puis on continue de taper un nom en « y » : annulé.
    gateway = FakeGateway(containers=fleet())
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        await pilot.press("ctrl+s", "y")
        await pilot.pause()
        assert app.filter_text == ""  # la touche qui annule ne fait rien d'autre
        await pilot.press("v", "e", "s")
        await pilot.pause()
        assert gateway.actions == [] and app.filter_text == "ves"


async def test_restart_demande_confirmation() -> None:
    gateway = FakeGateway(containers=fleet())
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        await pilot.press("ctrl+r")
        await pilot.pause()
        assert gateway.actions == []
        assert "restart api ?" in app.screen.query_one(BottomBar).render_line(0).text
        await pilot.press("enter")
        await wait_for(lambda: ("restart", "1" * 64) in gateway.actions)


async def test_filtre_incremental() -> None:
    gateway = FakeGateway(containers=fleet())
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        await pilot.press("/")  # l'ancienne touche : absorbée, sans effet
        await pilot.press("b", "a", "t")
        await pilot.pause()
        assert [c.name for c in app.visible_rows()] == ["batch"]
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.visible_rows()) == 3
        assert app.is_running  # Échap efface d'abord le filtre
        await pilot.press("escape")
        await pilot.pause()
        assert not app.is_running  # puis quitte


async def test_taper_une_lettre_filtre_aussitot() -> None:
    containers = [
        make_container(id="1" * 64, name="api-preprod", image="acme/api:1"),
        make_container(id="2" * 64, name="loki-recette", image="grafana/loki"),
        make_container(id="3" * 64, name="recette-web", image="acme/web:1"),
        make_container(id="4" * 64, name="redis", image="redis:7"),
    ]
    gateway = FakeGateway(containers=containers)
    app = build_app(gateway)
    async with app.run_test(size=(100, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 4)
        await pilot.pause()
        table = app.screen.query_one(ContainerTable)
        await pilot.press("down", "down")  # recette-web
        await pilot.press("r", "e")
        await pilot.pause()
        # Début du nom ou d'un mot : pas api-preprod (« p-re-prod »).
        assert [c.name for c in app.visible_rows()] == ["loki-recette", "recette-web", "redis"]
        selected = table.selected
        assert selected is not None and selected.name == "loki-recette"  # retour en tête
        bar = app.screen.query_one(BottomBar)
        assert "/re" in bar.render_line(0).text
        assert "3 sur 4" in bar.render_line(0).text
        await pilot.press("c")
        await pilot.pause()
        assert [c.name for c in app.visible_rows()] == ["loki-recette", "recette-web"]
        await pilot.press("backspace", "backspace")
        await pilot.pause()
        assert app.filter_text == "r"
        assert len(app.visible_rows()) == 3
        # Les lettres d'anciennes actions ne déclenchent plus rien.
        await pilot.press("escape", "s", "x", "d", "q", "R")
        await pilot.pause()
        assert gateway.actions == [] and app.is_running
        assert app.filter_text == "sxdqR"
        await pilot.press("escape", "w", "enter")  # « web » : un mot de recette-web
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, LogsScreen)  # ↵ ouvre la première trouvée
        assert screen._info.name == "recette-web"


async def test_actions_sur_ctrl() -> None:
    gateway = FakeGateway(containers=fleet())
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        for key in ("ctrl+k", "ctrl+d", "ctrl+u"):
            await pilot.press(key, "enter")
        await wait_for(lambda: len(gateway.actions) == 3)
        assert {action for action, _ in gateway.actions} == {"kill", "rm", "start"}


async def test_daemon_absent_puis_retour() -> None:
    gateway = FakeGateway(
        error=DaemonUnreachable(
            "/var/run/docker.sock : connexion refusée", hint="démarre le daemon"
        )
    )
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: app.conn_state == "down")
        assert app.conn_error is not None
        assert "connexion refusée" in str(app.conn_error)
        # Le daemon revient : ^L relance immédiatement le cycle.
        gateway.error = None
        gateway.containers = fleet()
        await pilot.press("ctrl+l")
        await wait_for(lambda: app.conn_state == "ok" and len(app.containers) == 3)


async def test_ecran_logs_aller_retour() -> None:
    gateway = FakeGateway(containers=fleet())
    gateway.log_lines["1" * 64] = [
        b"2026-08-07T10:41:52.000000000Z GET /health 200 1ms\n",
        b"2026-08-07T10:41:53.000000000Z WARN retry upstream\n",
    ]
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, LogsScreen)
        screen = app.screen
        await wait_for(lambda: len(screen._buffer) == 2)
        lines = screen._buffer.snapshot()
        assert lines[0].ts == "10:41:52"
        assert lines[1].level == 1  # WARN → orange
        await pilot.press("q")
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)


class CountingGateway(FakeGateway):
    """Compte les flux de logs ouverts."""

    def __init__(self, containers: list[ContainerInfo]) -> None:
        super().__init__(containers=containers)
        self.streams: list[str] = []

    def stream_logs(
        self, container_id: str, tail: int, timestamps: bool = True
    ) -> LogStream:
        self.streams.append(container_id)
        return super().stream_logs(container_id, tail, timestamps)


async def test_naviguer_n_ouvre_aucun_flux_meme_en_grand_terminal() -> None:
    gateway = CountingGateway(fleet())
    app = build_app(gateway)
    async with app.run_test(size=(180, 40)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        for key in ("down", "down", "up", "down"):
            await pilot.press(key)
            await asyncio.sleep(0.4)  # le curseur se pose sur chaque ligne
        assert gateway.streams == []
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, LogsScreen)
        await wait_for(lambda: len(gateway.streams) == 1)


def _spy_refresh(
    monkeypatch: pytest.MonkeyPatch, widget: Any
) -> list[tuple[Any, ...]]:
    """Note chaque refresh() du widget : () = tout, sinon les régions."""
    calls: list[tuple[Any, ...]] = []
    original = widget.refresh

    def spy(*regions: Any, **kwargs: Any) -> Any:
        calls.append(regions)
        return original(*regions, **kwargs)

    monkeypatch.setattr(widget, "refresh", spy)
    return calls


async def test_repeint_partiel_couvre_toutes_les_lignes_changees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    containers = [
        make_container(id=f"{i:064d}", name=f"svc-{i:02d}", image=f"acme/svc:{i}")
        for i in range(30)
    ]
    app = build_app(FakeGateway(containers=containers))
    async with app.run_test(size=(100, 16)) as pilot:  # 13 lignes visibles : ça défile
        await wait_for(lambda: len(app.containers) == 30)
        await pilot.pause()
        table = app.screen.query_one(ContainerTable)
        calls = _spy_refresh(monkeypatch, table)

        def screen() -> list[tuple[Any, ...]]:
            return [tuple(table.render_line(y)) for y in range(table.size.height)]

        keys = ["down"] * 5 + ["up"] * 2 + ["down"] * 15 + ["end", "home"] + ["down", "up"]
        for key in keys:
            before = screen()
            calls.clear()
            await pilot.press(key)
            await pilot.pause()
            after = screen()
            changed = {y for y, (a, b) in enumerate(zip(before, after)) if a != b}
            assert changed, key  # le curseur a bougé : au moins deux lignes
            if any(regions == () for regions in calls):
                continue  # repeint complet : tout est couvert
            repainted = {region.y for regions in calls for region in regions}
            assert changed <= repainted, (key, changed, repainted)

        # Curseur au milieu, sans défilement : deux lignes et pas une de plus.
        await pilot.press("home", "down", "down")
        await pilot.pause()
        calls.clear()
        await pilot.press("down")
        await pilot.pause()
        assert len(calls) == 1 and len(calls[0]) == 2


async def test_rafraichissement_sans_changement_ne_repeint_rien(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = build_app(FakeGateway(containers=fleet()))
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, MainScreen)
        spied = [
            _spy_refresh(monkeypatch, widget)
            for widget in (
                screen.query_one(ContainerTable),
                screen.query_one(TopBar),
                screen.query_one(BottomBar),
            )
        ]
        screen.refresh_data()
        screen.refresh_data()
        assert spied == [[], [], []]


async def test_redimensionnement_tardif_ne_reporte_aucun_repeint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # En CI, le Resize du tableau arrivait parfois après le dernier relevé :
    # le rafraîchissement suivant, sans aucun changement, repeignait tout.
    app = build_app(FakeGateway(containers=fleet()))
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, MainScreen)
        table = screen.query_one(ContainerTable)
        table.on_resize()
        calls = _spy_refresh(monkeypatch, table)
        screen.refresh_data()
        assert calls == []


async def test_ecran_detail_affiche_la_fiche() -> None:
    gateway = FakeGateway(containers=fleet())
    gateway.readings["1" * 64] = StatsReading("1" * 64, None, None, 96 * 2**20, 2**30)
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await wait_for(lambda: "1" * 64 in app.stats)
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, LogsScreen)
        card = screen.query_one(DetailCard)
        text = " ".join(card.render_line(y).text for y in range(card.size.height))
        assert "id 111111111111" in text
        assert "ports 8080" in text
        assert "ram 96M / 1.0G" in text
        assert "─" in card.render_line(card.size.height - 1).text


class DockerLikeGateway(FakeGateway):
    """Comme Docker : inspect renvoie State.Status (« running »), pas Status."""

    def __init__(self, containers: list[ContainerInfo]) -> None:
        super().__init__(containers=containers)
        self.inspected: list[str] = []

    def inspect(self, container_id: str) -> ContainerInfo:
        self.inspected.append(container_id)
        info = super().inspect(container_id)
        return replace(info, status_raw=info.state.value)


async def test_inspect_une_seule_fois_par_conteneur_stable() -> None:
    gateway = DockerLikeGateway(fleet())
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(gateway.inspected) == 3)
        for _ in range(3):
            listed = len(app.containers)
            app.request_refresh()
            await asyncio.sleep(0.2)
            await pilot.pause()
            assert len(app.containers) == listed
        assert sorted(gateway.inspected) == sorted(c.id for c in fleet())
        # Un vrai changement d'état, lui, déclenche bien un nouvel inspect.
        gateway.containers[0] = replace(gateway.containers[0], status_raw="Up 1 second")
        app.request_refresh()
        await wait_for(lambda: len(gateway.inspected) == 4)


class SlowGateway(FakeGateway):
    """Historique livré ligne à ligne, lentement, comme dans l'onglet du navigateur."""

    def stream_logs(
        self, container_id: str, tail: int, timestamps: bool = True
    ) -> LogStream:
        lines = list(self.log_lines.get(container_id, []))

        def trickle() -> Iterator[bytes]:
            for line in lines:
                time.sleep(0.001)
                yield line

        return LogStream(trickle())


async def test_ouverture_un_seul_rendu_deja_en_bas(monkeypatch: pytest.MonkeyPatch) -> None:
    # Le plafond de chargement (1,5 s) n'est pas l'objet du test : sur les
    # runners macOS, sleep(0.001) dure 4 à 5 ms et l'historique lent mettait
    # plus de 1,5 s à arriver — rendu partiel au plafond, test rouge.
    monkeypatch.setattr(dsup.app, "LOG_LOADING_MAX_S", 30.0)
    gateway = SlowGateway(containers=fleet())
    gateway.log_lines["1" * 64] = [f"ligne {i}\n".encode() for i in range(LOG_TAIL)]
    renders: list[int] = []
    original = LogView.on_new_lines

    def counting(view: LogView) -> None:
        renders.append(len(view._buffer or ()))
        original(view)

    monkeypatch.setattr(LogView, "on_new_lines", counting)
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        await pilot.press("enter")
        screen = app.screen
        assert isinstance(screen, LogsScreen)
        await wait_for(lambda: not screen._loading, timeout=15.0)
        await pilot.pause()
        # Un seul rendu, l'historique complet : pas de défilement pendant le chargement.
        assert renders == [LOG_TAIL]
        view = screen.query_one(LogView)
        assert view.render_line(view.size.height - 1).text.strip() == f"ligne {LOG_TAIL - 1}"


class StallingGateway(FakeGateway):
    """Livre l'historique puis se tait, flux ouvert, comme `docker logs -f`."""

    def __init__(self, containers: list[ContainerInfo]) -> None:
        super().__init__(containers=containers)
        self.release = threading.Event()

    def stream_logs(
        self, container_id: str, tail: int, timestamps: bool = True
    ) -> LogStream:
        lines = list(self.log_lines.get(container_id, []))

        def follow() -> Iterator[bytes]:
            yield from lines
            self.release.wait(5)

        return LogStream(follow())


async def test_un_seul_releve_vide_ne_clot_pas_le_chargement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Relevés faits à la main : aucune dépendance à la vitesse de la machine.
    monkeypatch.setattr(dsup.app, "LOG_POLL_S", 3600.0)
    monkeypatch.setattr(dsup.app, "LOG_LOADING_MAX_S", 3600.0)
    gateway = StallingGateway(fleet())
    gateway.log_lines["1" * 64] = [f"ligne {i}\n".encode() for i in range(10)]
    app = build_app(gateway)
    try:
        async with app.run_test(size=(80, 24)) as pilot:
            await wait_for(lambda: len(app.containers) == 3)
            await pilot.pause()
            await pilot.press("enter")
            screen = app.screen
            assert isinstance(screen, LogsScreen)
            await wait_for(lambda: len(screen._buffer) == 10)
            screen._poll_lines()  # des lignes sont arrivées
            screen._poll_lines()  # un relevé vide : peut-être un simple calage
            assert screen._loading
            screen._poll_lines()  # deux de suite : l'historique est complet
            assert not screen._loading
    finally:
        gateway.release.set()


async def test_touches_de_page_dans_la_liste_et_les_logs() -> None:
    containers = [
        make_container(id=f"{i:064d}", name=f"svc-{i:02d}", image=f"acme/svc:{i}")
        for i in range(40)
    ]
    gateway = FakeGateway(containers=containers)
    gateway.log_lines[containers[0].id] = [f"l{i}\n".encode() for i in range(200)]
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 40)
        await pilot.pause()
        table = app.screen.query_one(ContainerTable)
        await pilot.press("pagedown")
        selected = table.selected
        assert selected is not None and selected.name == f"svc-{table.page:02d}"
        await pilot.press("end")
        selected = table.selected
        assert selected is not None and selected.name == "svc-39"
        await pilot.press("home")
        selected = table.selected
        assert selected is not None and selected.name == "svc-00"

        await pilot.press("enter")
        screen = app.screen
        assert isinstance(screen, LogsScreen)
        await wait_for(lambda: len(screen._buffer) == 200 and not screen._loading)
        await pilot.pause()
        view = screen.query_one(LogView)
        bottom = view.size.height - 1
        assert view.render_line(bottom).text.strip() == "l199"
        await pilot.press("pageup")
        assert view.render_line(bottom).text.strip() == f"l{199 - view.page}"
        await pilot.press("end")
        assert view.render_line(bottom).text.strip() == "l199"


async def test_fleches_laterales_decalent_les_logs() -> None:
    gateway = FakeGateway(containers=fleet())
    gateway.log_lines["1" * 64] = [
        b"2026-08-07T10:41:51.000000000Z " + b"0123456789" * 20 + b"\n",
        b"2026-08-07T10:41:52.000000000Z court\n",
    ]
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _ecran_logs(pilot, app, 2)
        view = screen.query_one(LogView)
        top = screen.query_one(TopBar)
        assert "col" not in top.render_line(0).text
        await pilot.press("right", "right", "l")
        assert view.column == 3 * COLUMN_STEP
        assert f"col {3 * COLUMN_STEP + 1}" in top.render_line(0).text
        await pilot.press("left", "h")
        assert view.column == COLUMN_STEP
        await pilot.press("$")
        assert view.column == 9 + 200 - 80  # « hh:mm:ss » + texte, moins l'écran
        await pilot.press("0")
        assert view.column == 0
        assert "col" not in top.render_line(0).text
        await pilot.press("w", "right")  # en wrap, tout tient : sans effet
        assert view.column == 0


async def test_colonne_en_haut_suit_le_repeint_de_la_vue() -> None:
    """La molette passe par la vue, pas par l'écran : « col N » suit son
    repeint (painted_column), sans attendre un message de plus, qui coûterait
    une deuxième image à chaque cran."""
    gateway = FakeGateway(containers=fleet())
    gateway.log_lines["1" * 64] = [
        b"2026-08-07T10:41:51.000000000Z " + b"0123456789" * 20 + b"\n",
    ]
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _ecran_logs(pilot, app, 1)
        view = screen.query_one(LogView)
        top = screen.query_one(TopBar)
        view.scroll_x_by(5)  # ni touche ni message Changed
        await pilot.pause()
        assert view.painted_column == 5
        assert "col 6" in top.render_line(0).text


async def test_ecran_detail_reutilise_et_remis_a_zero() -> None:
    gateway = CountingGateway(fleet())
    gateway.log_lines["1" * 64] = [f"api {i}\n".encode() for i in range(50)]
    gateway.log_lines["2" * 64] = [b"cron seul\n"]
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        await pilot.press("enter")
        first = app.screen
        assert isinstance(first, LogsScreen)
        await wait_for(lambda: len(first._buffer) == 50 and not first._loading)
        await pilot.press("/", "a", "p", "i", "enter", "k", "k")  # recherche, remonte
        view = first.query_one(LogView)
        assert view.follow is False and view.match_count == 50
        await pilot.press("q")
        await pilot.pause()

        await pilot.press("down", "enter")  # cron
        screen = app.screen
        assert screen is first  # même instance, pas de nouvelle composition
        await wait_for(lambda: len(screen._buffer) == 1 and not screen._loading)
        await pilot.pause()
        assert [line.text for line in screen._buffer.snapshot()] == ["cron seul"]
        assert view.follow is True and view.match_count == 0 and view.wrap is False
        card = screen.query_one(DetailCard)
        assert "id 222222222222" in card.render_line(0).text
        assert gateway.streams == ["1" * 64, "2" * 64]


async def test_selection_stable_quand_un_conteneur_disparait() -> None:
    gateway = FakeGateway(containers=fleet())
    app = build_app(gateway)
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: len(app.containers) == 3)
        await pilot.pause()
        await pilot.press("down")  # sélectionne cron (index 1)
        gateway.containers = [c for c in gateway.containers if c.name != "cron"]
        app.request_refresh()
        await wait_for(lambda: len(app.containers) == 2)
        await pilot.pause()
        table = app.screen.query_one(ContainerTable)
        selected = table.selected
        assert selected is not None and selected.name == "batch"


async def _ecran_logs(pilot: Any, app: DsupApp, nombre: int) -> LogsScreen:
    await wait_for(lambda: len(app.containers) == 3)
    await pilot.pause()
    await pilot.press("enter")
    await pilot.pause()
    screen = app.screen
    assert isinstance(screen, LogsScreen)
    await wait_for(lambda: len(screen._buffer) == nombre)
    await pilot.pause()
    return screen


def _capture(copies: list[str]) -> Callable[[str], bool]:
    """Remplace l'outil natif : garde le texte, annonce une copie réussie."""

    def copie(text: str) -> bool:
        copies.append(text)
        return True

    return copie


def _gateway_bavard() -> FakeGateway:
    gateway = FakeGateway(containers=fleet())
    gateway.log_lines["1" * 64] = [
        b"2026-08-07T10:41:51.000000000Z boot\n",
        b"2026-08-07T10:41:52.000000000Z GET /health 200 1ms\n",
        b"2026-08-07T10:41:53.000000000Z WARN retry upstream\n",
    ]
    return gateway


async def test_logs_copie_des_lignes_selectionnees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copies: list[str] = []
    monkeypatch.setattr(clipboard, "copy_native", _capture(copies))
    app = build_app(_gateway_bavard())
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _ecran_logs(pilot, app, 3)
        await pilot.press("v", "k", "y")
        await wait_for(lambda: bool(copies))
        assert copies == [
            "10:41:52 GET /health 200 1ms\n10:41:53 WARN retry upstream"
        ]
        assert screen._mode == "normal"
        assert isinstance(app.screen, LogsScreen)  # y n'a pas quitté l'écran


async def test_logs_copie_tout_le_tampon(monkeypatch: pytest.MonkeyPatch) -> None:
    copies: list[str] = []
    monkeypatch.setattr(clipboard, "copy_native", _capture(copies))
    app = build_app(_gateway_bavard())
    async with app.run_test(size=(80, 24)) as pilot:
        await _ecran_logs(pilot, app, 3)
        await pilot.press("v", "a", "enter")
        await wait_for(lambda: bool(copies))
        assert copies[0].splitlines()[0] == "10:41:51 boot"
        assert len(copies[0].splitlines()) == 3


async def test_logs_repli_osc52_sans_outil_natif(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(clipboard, "copy_native", lambda text: False)
    app = build_app(_gateway_bavard())
    async with app.run_test(size=(80, 24)) as pilot:
        await _ecran_logs(pilot, app, 3)
        await pilot.press("v", "y")
        await wait_for(lambda: app.clipboard == "10:41:53 WARN retry upstream")


async def test_logs_echap_annule_la_selection_sans_quitter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copies: list[str] = []
    monkeypatch.setattr(clipboard, "copy_native", _capture(copies))
    app = build_app(_gateway_bavard())
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _ecran_logs(pilot, app, 3)
        await pilot.press("v", "escape")
        await pilot.pause()
        assert screen._mode == "normal"
        assert isinstance(app.screen, LogsScreen)
        assert copies == []
        await pilot.press("escape")  # hors sélection, Échap ramène à la liste
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)


async def test_logs_glisser_a_la_souris_copie_au_relachement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copies: list[str] = []
    monkeypatch.setattr(clipboard, "copy_native", _capture(copies))
    app = build_app(_gateway_bavard())
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _ecran_logs(pilot, app, 3)
        view = screen.query_one(LogView)
        # « 10:41:52 GET /health… » : de « GET » (col. 9) à « /health » inclus.
        await pilot.mouse_down(view, offset=(9, 1))
        await pilot.hover(view, offset=(19, 1))
        await pilot.mouse_up(view, offset=(19, 1))
        await wait_for(lambda: bool(copies))
        assert copies == ["GET /health"]
        assert isinstance(app.screen, LogsScreen)


async def test_nom_long_jamais_colle_a_l_image() -> None:
    long_name = "rousseau-preprod-mailpit"
    containers = [
        make_container(id="1" * 64, name=long_name, image="axllent/mailpit"),
        make_container(id="2" * 64, name="api", image="ghcr.io/acme/api:1.4"),
    ]
    for width, entier in ((80, False), (120, True)):
        app = build_app(FakeGateway(containers=containers))
        async with app.run_test(size=(width, 12)) as pilot:
            await wait_for(lambda: len(app.containers) == 2)
            await pilot.pause()
            table = app.screen.query_one(ContainerTable)
            ligne = table.render_line(2).text  # en-tête, api, puis le nom long
            # Assez de place : le nom entier ; sinon tronqué. Toujours séparé.
            assert (long_name in ligne) is entier, ligne
            assert "  axllent/mailpit" in ligne, ligne


async def test_colonnes_stables_pendant_le_filtre() -> None:
    containers = [
        make_container(id="1" * 64, name="marketing-riester-data", image="acme/m:1"),
        make_container(id="2" * 64, name="api", image="acme/api:1"),
    ]
    app = build_app(FakeGateway(containers=containers))
    async with app.run_test(size=(120, 12)) as pilot:
        await wait_for(lambda: len(app.containers) == 2)
        await pilot.pause()
        table = app.screen.query_one(ContainerTable)
        en_tete = table.render_line(0).text
        await pilot.press("/", "a", "p", "i")
        await pilot.pause()
        assert [c.name for c in app.visible_rows()] == ["api"]
        # Le long nom est masqué, mais l'IMAGE reste à sa place.
        assert table.render_line(0).text == en_tete
