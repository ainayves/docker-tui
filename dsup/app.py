"""Application Textual : boucle de rafraîchissement, écrans, actions.

L'interface ne bloque jamais : tous les appels docker-py passent par
`asyncio.to_thread` (liste, stats, inspect, actions) ou par un thread
lecteur dédié (flux de logs). Le daemon injoignable bascule l'écran en état
dégradé avec un nouvel essai automatique toutes les 5 secondes.
"""

from __future__ import annotations

import asyncio
import math
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Literal, cast

from rich.cells import cell_len
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.message import Message
from textual.screen import Screen
from textual.timer import Timer

from dsup import clipboard, theme
from dsup.docker import (
    NAME_WORD_SEPARATORS,
    ContainerGone,
    ContainerInfo,
    DockerError,
    DockerGateway,
    context_label_from_env,
    filter_containers,
    sort_containers,
)
from dsup.stats import ContainerStats, StatsCollector
from dsup.widgets import Piece
from dsup.widgets.container_table import ContainerTable, message_placeholder
from dsup.widgets.detail_card import DetailCard
from dsup.widgets.log_view import COLUMN_STEP, LogBuffer, LogView
from dsup.widgets.status_bar import BottomBar, TopBar

RETRY_DELAY_S = 5.0
LOG_TAIL = 500
# Écran détail : relevé du tampon de logs. À l'ouverture, l'historique
# (LOG_TAIL lignes) est chargé sans rendu intermédiaire, puis affiché d'un
# coup, déjà en bas ; ensuite, au plus un rendu par LOG_RENDER_EVERY_S.
LOG_POLL_S = 0.1
LOG_RENDER_EVERY_S = 0.25
LOG_LOADING_MAX_S = 1.5
# L'historique est réputé complet après ce nombre de relevés de suite sans
# ligne nouvelle. Un seul ne suffit pas : un lecteur calé un instant (machine
# chargée, onglet du navigateur) passait pour la fin de l'historique, d'où un
# rendu partiel puis un défilement — exactement ce que le chargement évite.
LOG_QUIET_POLLS = 2
DETAIL_SCREEN = "detail"
FLASH_DURATION_S = 4.0
COPY_FLASH_S = 2.5
# Les relevés stats/inspect reviennent un par conteneur : on les regroupe
# pour ne redessiner qu'une fois par rafale.
ENRICH_COALESCE_S = 0.1

ConnState = Literal["connecting", "ok", "down"]

# Écran principal : les lettres tapées filtrent la liste aussitôt, si bien
# que les actions sont toutes sur Ctrl — taper un nom ne doit jamais pouvoir
# redémarrer ou supprimer un conteneur. Textual coupe IXON : ^S arrive bien.
# Toutes demandent confirmation, par ↵ et non par une lettre : après un Ctrl
# accidentel, continuer à taper un nom (« yves… ») annule au lieu de valider.
_ACTIONS = {
    "ctrl+s": "stop",
    "ctrl+r": "restart",
    "ctrl+k": "kill",
    "ctrl+d": "rm",
    "ctrl+u": "start",
}
_REFRESH_KEY = "ctrl+l"
_NAV_KEYS = ("down", "up", "pagedown", "pageup", "home", "end")

_MAIN_KEYS: list[tuple[str, str]] = [
    ("↑↓", "nav"),
    ("↵", "détail"),
    ("a-z", "filtre"),
    ("^S", "stop"),
    ("^R", "rest."),
    ("^K", "kill"),
    ("^D", "rm"),
    ("?", "aide"),
]
_HELP_KEYS: list[tuple[str, str]] = [
    ("^U", "start"),
    ("^L", "rafraîchir"),
    ("Home/End", "début/fin"),
    ("Esc", "efface le filtre / quitte"),
]
_DOWN_KEYS: list[tuple[str, str]] = [("^L", "réessayer"), ("Esc", "quitter")]
_LOGS_KEYS: list[tuple[str, str]] = [
    ("↑↓←→ PgUp", "défiler"),
    ("/", "chercher"),
    ("f", "suivi"),
    ("w", "wrap"),
    ("v", "copier"),
    ("↵/q", "retour"),
]
_SELECT_KEYS: list[tuple[str, str]] = [
    ("↑↓ g/G", "étendre"),
    ("a", "tout"),
    ("y/↵", "copier"),
    ("Esc", "annuler"),
]


class LogStreamer:
    """Consomme un flux de logs dans un thread et alimente un LogBuffer.

    Il ne prévient l'interface qu'à la fin du flux : c'est l'écran qui relève
    le tampon à son rythme (voir LogsScreen._poll_lines), pour que le rendu ne
    suive jamais le débit d'un conteneur bavard.
    """

    def __init__(
        self,
        app: App[None],
        gateway: DockerGateway,
        container_id: str,
        buffer: LogBuffer,
        on_end: Callable[[str | None], None],
        tail: int,
    ) -> None:
        self._app = app
        self._gateway = gateway
        self._container_id = container_id
        self._buffer = buffer
        self._on_end = on_end
        self._tail = tail
        self._stop = threading.Event()
        self._stream: object | None = None
        self._thread = threading.Thread(
            target=self._run, daemon=True, name=f"dsup-logs-{container_id[:12]}"
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        stream = self._stream
        close = getattr(stream, "close", None)
        if callable(close):
            close()

    def _run(self) -> None:
        error: str | None = None
        try:
            stream = self._gateway.stream_logs(self._container_id, tail=self._tail)
            self._stream = stream
            for chunk in stream:
                if self._stop.is_set():
                    return
                self._buffer.feed(chunk)
        except DockerError as err:
            error = str(err)
        if not self._stop.is_set():
            final_error = error
            self._notify(lambda: self._on_end(final_error))

    def _notify(self, callback: Callable[[], None]) -> None:
        if self._stop.is_set():
            return
        try:
            self._app.call_from_thread(callback)
        except RuntimeError:
            pass  # application déjà fermée


class DsupApp(App[None]):
    """Superviseur : un écran principal, un sous-écran détail, rien d'autre."""

    TITLE = "dsup"
    CSS = """
    Screen { background: ansi_default; color: ansi_default; }
    """
    BINDINGS = [Binding("ctrl+c", "quit", "quitter", show=False, priority=True)]

    def __init__(
        self,
        gateway_factory: Callable[[], DockerGateway],
        *,
        refresh: float = 2.0,
        show_all: bool = False,
        initial_filter: str = "",
        gateway: DockerGateway | None = None,
    ) -> None:
        super().__init__()
        self._gateway_factory = gateway_factory
        # Passerelle déjà ouverte par la CLI avant que le terminal ne bascule
        # (voir cli.main) : `_poll_loop` la réutilise au lieu d'appeler la
        # fabrique, ce qui évite d'authentifier SSH sous l'interface. None
        # reste le cas normal, la fabrique prend alors le relais.
        self.gateway: DockerGateway | None = gateway
        self.refresh_seconds = max(0.5, refresh)
        self.show_all = show_all
        self.filter_text = initial_filter
        self.context = gateway.context_label() if gateway else context_label_from_env()
        self.containers: dict[str, ContainerInfo] = {}
        self.stats: dict[str, ContainerStats] = {}
        self.pending: dict[str, str] = {}
        self.conn_state: ConnState = "connecting"
        self.conn_error: DockerError | None = None
        self.spinner_frame = 0
        self._collector = StatsCollector()
        self._inspected: set[tuple[str, str]] = set()
        self._to_inspect: list[str] = []
        self._wake = asyncio.Event()
        self._retry_at = 0.0
        self._refresh_timer: Timer | None = None

    # ------------------------------------------------------------ cycle de vie

    def on_mount(self) -> None:
        try:
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, self.exit)
        except (NotImplementedError, RuntimeError):
            pass  # plateforme sans add_signal_handler (Windows)
        self.push_screen(MainScreen())
        self.run_worker(self._poll_loop(), group="poll", exclusive=True)
        self.set_interval(0.12, self._tick_spinner)

    def on_unmount(self) -> None:
        gateway, self.gateway = self.gateway, None
        if gateway is not None:
            threading.Thread(target=gateway.close, daemon=True).start()

    # ------------------------------------------------------------- collecte

    async def _poll_loop(self) -> None:
        while True:
            gateway = self.gateway
            if gateway is None:
                self._set_connection("connecting", None)
                try:
                    gateway = await asyncio.to_thread(self._gateway_factory)
                except DockerError as err:
                    self._set_connection("down", err)
                    await self._wait(RETRY_DELAY_S)
                    continue
                self.gateway = gateway
                self.context = gateway.context_label()
            try:
                infos = await asyncio.to_thread(
                    gateway.list_containers, self.show_all
                )
            except DockerError as err:
                self._set_connection("down", err)
                self._drop_gateway()
                await self._wait(RETRY_DELAY_S)
                continue
            self._apply_listing(infos)
            self._set_connection("ok", None)
            self.run_worker(self._enrich_cycle(), group="enrich", exclusive=True)
            await self._wait(self.refresh_seconds)

    async def _wait(self, seconds: float) -> None:
        self._retry_at = time.monotonic() + seconds
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    def request_refresh(self) -> None:
        """Déclenché par ^L : relance immédiatement le cycle (ou la reconnexion)."""
        self._wake.set()

    @property
    def retry_remaining(self) -> float:
        return max(0.0, self._retry_at - time.monotonic())

    def _drop_gateway(self) -> None:
        gateway, self.gateway = self.gateway, None
        if gateway is not None:
            threading.Thread(target=gateway.close, daemon=True).start()

    def _set_connection(self, state: ConnState, error: DockerError | None) -> None:
        self.conn_state = state
        self.conn_error = error
        self._refresh_screens()

    def _apply_listing(self, infos: list[ContainerInfo]) -> None:
        fresh: dict[str, ContainerInfo] = {}
        to_inspect: list[str] = []
        for info in infos:
            old = self.containers.get(info.id)
            changed = old is None or old.status_raw != info.status_raw
            if old is not None and old.state is info.state:
                info = replace(
                    info,
                    started_at=old.started_at or info.started_at,
                    restart_policy=old.restart_policy or info.restart_policy,
                    restart_count=max(old.restart_count, info.restart_count),
                    health=info.health or old.health,
                )
            if changed or (info.id, info.state.value) not in self._inspected:
                to_inspect.append(info.id)
            fresh[info.id] = info
        self.containers = fresh
        self._to_inspect = to_inspect
        self.stats = {cid: s for cid, s in self.stats.items() if cid in fresh}
        self._collector.prune(set(fresh))
        self._inspected = {key for key in self._inspected if key[0] in fresh}
        self._refresh_screens()

    async def _enrich_cycle(self) -> None:
        """Stats et inspect en tâche de fond ; la liste est déjà affichée."""
        gateway = self.gateway
        if gateway is None:
            return
        stats_ids = [
            c.id
            for c in self.containers.values()
            if c.state.is_up and c.id not in self.pending
        ]
        inspect_ids = list(self._to_inspect)
        semaphore = asyncio.Semaphore(6)

        async def sample(container_id: str) -> None:
            async with semaphore:
                try:
                    reading = await asyncio.to_thread(
                        gateway.sample_stats, container_id
                    )
                except DockerError:
                    return
            if container_id in self.containers:
                self.stats[container_id] = self._collector.update(reading)
                self._refresh_soon()

        async def enrich(container_id: str) -> None:
            async with semaphore:
                try:
                    info = await asyncio.to_thread(gateway.inspect, container_id)
                except DockerError:
                    return
            current = self.containers.get(container_id)
            if current is not None:
                # inspect donne State.Status (« running ») là où la liste donne
                # Status (« Up 3 days ») : garder celui de la liste, sinon le
                # cycle suivant croit tout changé et réinspecte tout.
                self.containers[container_id] = replace(info, status_raw=current.status_raw)
                self._inspected.add((container_id, info.state.value))
                self._refresh_soon()

        await asyncio.gather(
            *(sample(cid) for cid in stats_ids),
            *(enrich(cid) for cid in inspect_ids),
        )

    # -------------------------------------------------------------- actions

    def trigger_action(self, action: str, info: ContainerInfo) -> None:
        self.run_worker(
            self._perform_action(action, info),
            group=f"action-{info.id}",
            exclusive=True,
        )

    async def _perform_action(self, action: str, info: ContainerInfo) -> None:
        gateway = self.gateway
        if gateway is None:
            return
        methods: dict[str, Callable[[str], None]] = {
            "start": gateway.start,
            "stop": gateway.stop,
            "restart": gateway.restart,
            "kill": gateway.kill,
            "rm": gateway.remove,
        }
        self.pending[info.id] = action
        self._refresh_screens()
        try:
            await asyncio.to_thread(methods[action], info.id)
        except ContainerGone:
            pass
        except DockerError as err:
            self._flash_error(err)
        finally:
            self.pending.pop(info.id, None)
            self._inspected = {k for k in self._inspected if k[0] != info.id}
            self.request_refresh()

    # ----------------------------------------------------------------- vues

    def visible_rows(self) -> list[ContainerInfo]:
        return sort_containers(
            filter_containers(list(self.containers.values()), self.filter_text)
        )

    def counters(self) -> tuple[int, int, int]:
        up = stopped = error = 0
        for info in self.containers.values():
            if info.state.is_up:
                up += 1
            elif info.state.value == "error":
                error += 1
            else:
                stopped += 1
        return up, stopped, error

    def start_log_stream(
        self,
        container_id: str,
        buffer: LogBuffer,
        on_end: Callable[[str | None], None],
        tail: int,
    ) -> LogStreamer | None:
        gateway = self.gateway
        if gateway is None:
            return None
        streamer = LogStreamer(self, gateway, container_id, buffer, on_end, tail)
        streamer.start()
        return streamer

    def open_detail(self, info: ContainerInfo) -> None:
        """Ouvre l'écran détail. Il est créé une fois puis réutilisé : recréer
        ses widgets à chaque ouverture coûte deux fois plus (composition,
        styles, trois mises en page), ce qui se sent dans l'onglet du
        navigateur."""
        if self.is_screen_installed(DETAIL_SCREEN):
            cast(LogsScreen, self.get_screen(DETAIL_SCREEN)).show_container(info)
        else:
            self.install_screen(LogsScreen(info), name=DETAIL_SCREEN)
        self.push_screen(DETAIL_SCREEN)

    def _tick_spinner(self) -> None:
        if self.conn_state != "ok":
            self.spinner_frame += 1
            self._refresh_screens()

    def _refresh_soon(self) -> None:
        if self._refresh_timer is None:
            self._refresh_timer = self.set_timer(ENRICH_COALESCE_S, self._flush_refresh)

    def _flush_refresh(self) -> None:
        self._refresh_timer = None
        self._refresh_screens()

    def _refresh_screens(self) -> None:
        for screen in self.screen_stack:
            if isinstance(screen, MainScreen):
                screen.refresh_data()
            elif isinstance(screen, LogsScreen):
                screen.refresh_bars()

    def _flash_error(self, err: DockerError) -> None:
        for screen in self.screen_stack:
            if isinstance(screen, MainScreen):
                screen.flash_error(err)


def _is_name_char(char: str | None) -> bool:
    """Un caractère possible dans un nom de conteneur : il part dans le filtre."""
    return (
        char is not None
        and len(char) == 1
        and char.isascii()
        and (char.isalnum() or char in NAME_WORD_SEPARATORS)
    )


class MainScreen(Screen[None]):
    """Écran principal : la table et ses deux barres, rien d'autre.

    Aucun flux de logs ni fiche ici : la navigation ne fait que déplacer le
    curseur, ce qui la garde instantanée même dans l'onglet du navigateur.
    `↵` ouvre l'écran détail du conteneur sélectionné.
    """

    def __init__(self) -> None:
        super().__init__()
        self._mode: Literal["normal", "confirm", "help"] = "normal"
        self._confirm: tuple[str, ContainerInfo] | None = None
        self._flash_active = False
        self._flash_timer: Timer | None = None

    @property
    def dsup(self) -> DsupApp:
        return cast(DsupApp, self.app)

    def compose(self) -> ComposeResult:
        yield TopBar()
        yield ContainerTable()
        yield BottomBar()

    def on_mount(self) -> None:
        # Horloge des durées (UP, compte à rebours) : leur résolution est la
        # seconde, et seules les lignes qui changent sont redessinées.
        self.set_interval(1.0, self.refresh_data)
        self.refresh_data()

    def on_resize(self, event: events.Resize) -> None:
        self.refresh_data()

    # ---------------------------------------------------------------- rendu

    def refresh_data(self) -> None:
        if not self.is_mounted:
            return
        app = self.dsup
        table = self.query_one(ContainerTable)
        remote = app.context != "local"
        top_left: list[Piece] = [
            ("dsup", theme.S_BOLD),
            (" · ", theme.TEXT),
            (app.context, theme.S_BLUE if remote else theme.TEXT),
        ]
        if app.conn_state == "ok":
            count = len(app.containers)
            label = "conteneur" if count < 2 else "conteneurs"
            top_right: list[Piece] = [
                (f"maj. {app.refresh_seconds:g} s · {count} {label}", theme.S_FAINT)
            ]
            rows = app.visible_rows()
            widest = max((cell_len(c.name) for c in app.containers.values()), default=0)
            table.update_rows(rows, app.stats, app.pending, widest_name=widest)
            if rows:
                table.set_placeholder(None)
            elif app.filter_text:
                table.set_placeholder(
                    message_placeholder(
                        "◌",
                        theme.S_GREY,
                        "aucun conteneur ne correspond au filtre",
                        [f"filtre : {app.filter_text} · ⌫ corrige · Esc efface"],
                    )
                )
            else:
                lines = ["docker run -d IMAGE pour en lancer un — dsup le verra tout seul"]
                if not app.show_all:
                    lines.append("conteneurs arrêtés masqués · lance dsup --all pour les voir")
                table.set_placeholder(
                    message_placeholder("◌", theme.S_GREY, "aucun conteneur", lines)
                )
        elif app.conn_state == "connecting":
            top_right = [("—", theme.S_FAINT)]
            frame = theme.SPINNER[app.spinner_frame % len(theme.SPINNER)]
            table.set_placeholder(
                message_placeholder(
                    frame,
                    theme.S_ORANGE,
                    f"connexion à {app.context} …",
                    ["docker ping"],
                )
            )
        else:
            top_right = [("—", theme.S_FAINT)]
            err = app.conn_error
            lines = [str(err)] if err else []
            if err is not None and err.hint:
                lines.append(err.hint)
            remaining = max(1, math.ceil(app.retry_remaining))
            table.set_placeholder(
                message_placeholder(
                    "✖",
                    theme.S_RED,
                    "docker non joignable",
                    lines,
                    footer=f"nouvel essai auto dans {remaining} s · ^L réessayer maintenant",
                )
            )
        self.query_one(TopBar).set_content(top_left, top_right)
        self._update_bottom()

    def _counter_pieces(self) -> list[Piece]:
        up, stopped, error = self.dsup.counters()
        pieces: list[Piece] = [
            (f"● {up}", theme.S_GREEN),
            (" ", theme.TEXT),
            (f"◌ {stopped}", theme.S_FAINT),
        ]
        if error:
            pieces.append((" ", theme.TEXT))
            pieces.append((f"✖ {error}", theme.S_RED))
        return pieces

    def _update_bottom(self) -> None:
        if self._mode in ("confirm", "help") or self._flash_active:
            return
        bar = self.query_one(BottomBar)
        app = self.dsup
        if app.conn_state == "down":
            bar.show_keys(_DOWN_KEYS, right=self._counter_pieces())
            return
        if app.filter_text:
            shown, total = len(app.visible_rows()), len(app.containers)
            bar.show_prompt(
                "/",
                app.filter_text,
                right=[(f"{shown} sur {total} · Esc efface", theme.TEXT)],
            )
            return
        bar.show_keys(_MAIN_KEYS, right=self._counter_pieces())

    # -------------------------------------------------------------- clavier

    def on_key(self, event: events.Key) -> None:
        char = event.character
        key = event.key
        if self._mode == "confirm":
            self._handle_confirm(key)
            event.stop()
            return
        if self._mode == "help":
            self._mode = "normal"
            self._update_bottom()
            event.stop()
            return
        self._handle_normal_key(key, char, event)

    def _handle_confirm(self, key: str) -> None:
        """↵ lance l'action ; toute autre touche l'annule et s'arrête là."""
        confirm, self._confirm = self._confirm, None
        self._mode = "normal"
        if confirm is not None and key == "enter":
            action, info = confirm
            self.dsup.trigger_action(action, info)
        self._update_bottom()

    def _set_filter(self, text: str) -> None:
        """Nouveau filtre : la sélection revient sur la première ligne, pour
        que ↵ ouvre aussitôt le premier conteneur trouvé."""
        self.dsup.filter_text = text
        self.refresh_data()
        self.query_one(ContainerTable).select_first()

    def _handle_normal_key(
        self, key: str, char: str | None, event: events.Key
    ) -> None:
        app = self.dsup
        table = self.query_one(ContainerTable)
        if key in _NAV_KEYS:
            # Rien d'autre que le curseur ne change : la table repeint ses
            # deux lignes, sans passer par refresh_data (barres, filtre…).
            if key == "down":
                table.move(1)
            elif key == "up":
                table.move(-1)
            elif key == "pagedown":
                table.move(table.page)
            elif key == "pageup":
                table.move(-table.page)
            elif key == "home":
                table.select_first()
            else:
                table.select_last()
            event.stop()
            return
        if _is_name_char(char):
            assert char is not None
            self._set_filter(app.filter_text + char)
            event.stop()
            return
        if key == "backspace":
            if app.filter_text:
                self._set_filter(app.filter_text[:-1])
            event.stop()
            return
        if key == "escape":
            if app.filter_text:
                self._set_filter("")
            else:
                app.exit()
            event.stop()
            return
        if char == "/":
            pass  # l'ancienne touche du filtre : absorbée, on tape directement
        elif key == "enter":
            selected = table.selected
            if selected is not None and app.conn_state == "ok":
                app.open_detail(selected)
        elif key in _ACTIONS:
            selected = table.selected
            if selected is not None and app.conn_state == "ok":
                action = _ACTIONS[key]
                self._confirm = (action, selected)
                self._mode = "confirm"
                self._end_flash()
                self.query_one(BottomBar).show_confirm(action, selected.name)
        elif key == _REFRESH_KEY:
            app.request_refresh()
        elif char == "?":
            self._mode = "help"
            self.query_one(BottomBar).show_keys(_HELP_KEYS)
        else:
            return
        event.stop()
        if self._mode == "normal":
            self.refresh_data()

    # -------------------------------------------------------------- messages

    def flash_error(self, err: DockerError) -> None:
        if not self.is_mounted or self._mode == "confirm":
            return
        self._flash_active = True
        self.query_one(BottomBar).show_message(str(err), err.hint)
        if self._flash_timer is not None:
            self._flash_timer.stop()
        self._flash_timer = self.set_timer(FLASH_DURATION_S, self._end_flash)

    def _end_flash(self) -> None:
        self._flash_active = False
        if self._flash_timer is not None:
            self._flash_timer.stop()
            self._flash_timer = None
        self._update_bottom()


class _BarsDue(Message, bubble=False):
    """Barres à recomposer, après les événements déjà en file (voir
    LogView._Repaint pour le choix d'un message plutôt que call_later)."""


class LogsScreen(Screen[None]):
    """Sous-écran détail : fiche du conteneur, puis ses logs (suivi temps réel,
    recherche, wrap, copie).

    La sélection est faite par dsup lui-même, au clavier (`v`) ou en glissant
    la souris, jamais par le terminal : celui-ci ne verrait que l'écran
    visible, avec des lignes tronquées quand le wrap est coupé, et dsup garde
    la souris pour que la molette ne se change pas en flèches (voir cli.main).
    """

    def __init__(self, info: ContainerInfo) -> None:
        super().__init__()
        self._info = info
        self._buffer = LogBuffer(2000)
        self._streamer: LogStreamer | None = None
        self._mode: Literal["normal", "search"] = "normal"
        self._search_text = ""
        self._note: str | None = None
        self._flash_active = False
        self._flash_timer: Timer | None = None
        self._loading = False
        self._opened_at = 0.0
        self._polled_version = 0
        self._quiet_polls = 0
        self._shown_version = 0
        self._shown_at = 0.0
        self._bars_pending = False

    def show_container(self, info: ContainerInfo) -> None:
        """Prépare une nouvelle ouverture (l'écran est réutilisé, voir open_detail)."""
        self._info = info

    @property
    def dsup(self) -> DsupApp:
        return cast(DsupApp, self.app)

    def compose(self) -> ComposeResult:
        current = self.dsup.containers.get(self._info.id, self._info)
        yield TopBar()
        yield DetailCard(current, self.dsup.stats.get(current.id), self.app.size.width)
        yield LogView()
        yield BottomBar()

    def on_mount(self) -> None:
        self.set_interval(LOG_POLL_S, self._poll_lines)
        self.set_interval(1.0, self.refresh_bars)
        # « col N » suit le repeint de la vue, dans la même image.
        self.watch(self.query_one(LogView), "painted_column", self.refresh_bars, init=False)

    def on_screen_resume(self) -> None:
        """Chaque ouverture : tampon neuf, vue remise à zéro, nouveau flux."""
        self._stop_stream()
        self._end_flash_timer()
        self._buffer = LogBuffer(2000)
        self._mode = "normal"
        self._search_text = ""
        self._note = None
        self._polled_version = self._shown_version = 0
        self._quiet_polls = 0
        view = self.query_one(LogView)
        view.reset()
        view.attach(self._buffer)
        current = self.dsup.containers.get(self._info.id, self._info)
        self.query_one(DetailCard).set_data(current, self.dsup.stats.get(current.id))
        self._streamer = self.dsup.start_log_stream(
            self._info.id, self._buffer, self._on_end, LOG_TAIL
        )
        if self._streamer is None:
            self._note = "docker non joignable"
        self._loading = self._streamer is not None
        self._opened_at = time.monotonic()
        self.refresh_bars()

    def on_screen_suspend(self) -> None:
        self._stop_stream()
        self._end_flash_timer()
        self.query_one(LogView).end_selection()

    def on_unmount(self) -> None:
        self._stop_stream()

    def _stop_stream(self) -> None:
        if self._streamer is not None:
            self._streamer.stop()
            self._streamer = None
        self._loading = False

    def _end_flash_timer(self) -> None:
        self._flash_active = False
        if self._flash_timer is not None:
            self._flash_timer.stop()
            self._flash_timer = None

    def _poll_lines(self) -> None:
        """Relève le tampon. Pendant le chargement de l'historique, on attend
        qu'il soit complet (LOG_TAIL lignes, ou LOG_QUIET_POLLS relevés de
        suite sans rien de neuf) : un seul rendu, déjà en bas, au lieu d'un
        défilement à chaque morceau."""
        if not self.is_current:
            return
        version = self._buffer.version
        now = time.monotonic()
        if self._loading:
            if version != self._polled_version:
                self._polled_version = version
                self._quiet_polls = 0
            elif version:
                self._quiet_polls += 1
            waited = now - self._opened_at
            if (
                waited < LOG_LOADING_MAX_S
                and len(self._buffer) < LOG_TAIL
                and self._quiet_polls < LOG_QUIET_POLLS
            ):
                return
            self._loading = False
        elif version == self._shown_version or now - self._shown_at < LOG_RENDER_EVERY_S:
            return
        self._show_lines()

    def _show_lines(self) -> None:
        if not self.is_current:
            return
        self._shown_version = self._buffer.version
        self._shown_at = time.monotonic()
        self.query_one(LogView).on_new_lines()
        self.refresh_bars()

    def _on_end(self, error: str | None) -> None:
        self._note = error if error else "flux terminé"
        self._streamer = None
        self._loading = False
        self._show_lines()

    def refresh_bars(self) -> None:
        if not self.is_current:
            return
        app = self.dsup
        view = self.query_one(LogView)
        current = app.containers.get(self._info.id, self._info)
        self.query_one(DetailCard).set_data(current, app.stats.get(current.id))
        top_left: list[Piece] = [
            ("détail", theme.S_BOLD),
            (f" · {current.name} ", theme.TEXT),
            (f"· {current.image}", theme.S_GREY),
        ]
        top_right: list[Piece] = []
        if view.column:
            top_right.append((f"col {view.column + 1} · ", theme.S_FAINT))
        if self._note is not None:
            top_right.append((f"{self._note} · ", theme.S_FAINT))
        elif self._loading:
            top_right.append(("chargement… · ", theme.S_FAINT))
        elif view.follow:
            top_right.append(("suivi ● · ", theme.S_GREEN))
        else:
            top_right.append(("suivi ○ · ", theme.S_FAINT))
        count = len(self._buffer)
        top_right.append((f"{count} ligne{'s' if count > 1 else ''}", theme.S_FAINT))
        self.query_one(TopBar).set_content(top_left, top_right)

        if self._flash_active:
            return
        bar = self.query_one(BottomBar)
        if view.selecting:
            size = view.selection_size
            bar.show_keys(
                _SELECT_KEYS,
                right=[(f"{size} ligne{'s' if size > 1 else ''}", theme.TEXT)],
                prefix=[("sélection", theme.S_BLUE + theme.S_BOLD), ("  ", theme.TEXT)],
            )
            return
        state_text, state_style = theme.state_display(current.state, current.exit_code)
        right: list[Piece] = [
            (f"{current.name} · ", theme.TEXT),
            (state_text, state_style),
        ]
        if self._mode == "search":
            found = view.match_count
            prompt_right: list[Piece] = [
                (f"{found} résultat{'s' if found > 1 else ''}", theme.TEXT)
            ]
            bar.show_prompt("/", self._search_text, right=prompt_right)
            return
        keys = list(_LOGS_KEYS)
        if self._search_text:
            keys.insert(2, ("n/N", "suivant/préc."))
        bar.show_keys(keys, right=right)

    def _refresh_bars_soon(self) -> None:
        """refresh_bars au prochain tour de la file de l'écran : une rafale de
        touches ou de crans de molette ne recompose les barres qu'une fois."""
        if not self._bars_pending:
            self._bars_pending = self.post_message(_BarsDue())

    @on(_BarsDue)
    def _refresh_bars_now(self) -> None:
        self._bars_pending = False
        self.refresh_bars()

    def on_key(self, event: events.Key) -> None:
        view = self.query_one(LogView)
        char = event.character
        key = event.key
        if self._flash_active:
            self._end_flash()
        if view.selecting:
            self._handle_select_key(view, key, char)
            self._refresh_bars_soon()
            event.stop()
            return
        if self._mode == "search":
            if key == "escape":
                self._search_text = ""
                view.set_search("")
                self._mode = "normal"
            elif key == "enter":
                self._mode = "normal"
            elif key == "backspace":
                self._search_text = self._search_text[:-1]
                view.set_search(self._search_text)
            elif char and char.isprintable():
                self._search_text += char
                view.set_search(self._search_text)
            self.refresh_bars()
            event.stop()
            return
        if char == "j" or key == "down":
            view.scroll_by(1)
        elif char == "k" or key == "up":
            view.scroll_by(-1)
        elif char == "l" or key == "right":
            view.scroll_x_by(COLUMN_STEP)
        elif char == "h" or key == "left":
            view.scroll_x_by(-COLUMN_STEP)
        elif char == "0":
            view.scroll_x_to(0)
        elif char == "$":
            view.scroll_x_end()
        elif key == "pagedown":
            view.scroll_by(view.page)
        elif key == "pageup":
            view.scroll_by(-view.page)
        elif char == "g" or key == "home":
            view.goto_top()
        elif char == "G" or key == "end":
            view.goto_end()
        elif char == "f":
            view.toggle_follow()
        elif char == "w":
            view.toggle_wrap()
        elif char == "/":
            self._mode = "search"
        elif char == "n":
            view.next_match(1)
        elif char == "N":
            view.next_match(-1)
        elif char == "v":
            view.start_selection()
        elif key in ("enter", "escape") or char == "q":
            self.app.pop_screen()
            return
        else:
            return
        event.stop()
        self._refresh_bars_soon()

    # ------------------------------------------------------------- sélection

    def _handle_select_key(self, view: LogView, key: str, char: str | None) -> None:
        """Toutes les touches sont absorbées : rien ne quitte l'écran par mégarde."""
        if char == "j" or key == "down":
            view.move_cursor(1)
        elif char == "k" or key == "up":
            view.move_cursor(-1)
        elif char == "l" or key == "right":
            view.scroll_x_by(COLUMN_STEP)
        elif char == "h" or key == "left":
            view.scroll_x_by(-COLUMN_STEP)
        elif key == "pagedown":
            view.move_cursor(view.page)
        elif key == "pageup":
            view.move_cursor(-view.page)
        elif char == "g" or key == "home":
            view.cursor_to_start()
        elif char == "G" or key == "end":
            view.cursor_to_end()
        elif char == "a":
            view.select_all()
        elif char == "y" or key == "enter":
            text, lines = view.selected_text()
            view.end_selection()
            if lines:
                self._start_copy(text, lines, whole_lines=True)
        elif key == "escape" or char in ("v", "q"):
            view.end_selection()

    def on_log_view_selected(self, message: LogView.Selected) -> None:
        """Glisser à la souris terminé : copié dès le relâchement."""
        self._start_copy(message.text, message.lines, whole_lines=False)

    def on_log_view_changed(self, message: LogView.Changed) -> None:
        if self._flash_active and self.query_one(LogView).selecting:
            self._end_flash()
        else:
            self._refresh_bars_soon()

    def _start_copy(self, text: str, lines: int, *, whole_lines: bool) -> None:
        self.run_worker(
            self._copy(text, lines, whole_lines), group="copy", exclusive=True
        )

    async def _copy(self, text: str, lines: int, whole_lines: bool) -> None:
        native = await asyncio.to_thread(clipboard.copy_native, text)
        if not native:
            self.app.copy_to_clipboard(text)
        if whole_lines or lines > 1:
            count, unit = lines, "ligne"
            done = "copiée" if native else "envoyée"
        else:
            count, unit = len(text), "caractère"
            done = "copié" if native else "envoyé"
        plural = "s" if count > 1 else ""
        message = f"{count} {unit}{plural} {done}{plural}"
        if not native:
            # OSC 52 ne renvoie rien : on ne peut affirmer que l'envoi.
            message += " au terminal (OSC 52)"
        self._flash(message)

    def _flash(self, message: str) -> None:
        if not self.is_mounted:
            return
        self._flash_active = True
        self.query_one(BottomBar).show_info(message)
        if self._flash_timer is not None:
            self._flash_timer.stop()
        self._flash_timer = self.set_timer(COPY_FLASH_S, self._end_flash)

    def _end_flash(self) -> None:
        self._end_flash_timer()
        self.refresh_bars()
