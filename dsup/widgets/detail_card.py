"""Fiche du conteneur, en tête de l'écran détail, au-dessus des logs."""

from __future__ import annotations

from datetime import datetime, timezone

from rich.cells import cell_len
from textual.strip import Strip
from textual.widget import Widget

from dsup import theme
from dsup.docker import ContainerInfo
from dsup.stats import ContainerStats
from dsup.widgets import Piece, format_ago, format_bytes, format_cpu, strip_from

_GAP = "   "


def card_fields(
    info: ContainerInfo, stats: ContainerStats | None
) -> list[list[Piece]]:
    """Un champ = libellé gris + valeur ; seuls les champs connus apparaissent."""
    fields: list[list[Piece]] = []

    def field(label: str, value: Piece) -> None:
        fields.append([(f"{label} ", theme.S_GREY), value])

    field("id", (info.id[:12], theme.TEXT))
    if info.created_at is not None:
        age = (datetime.now(timezone.utc) - info.created_at).total_seconds()
        created = info.created_at.astimezone().strftime("%d-%m %H:%M")
        field("créé", (f"{created} ({format_ago(age)})", theme.TEXT))
    if info.restart_policy:
        field("restart", (info.restart_policy, theme.TEXT))
    if info.health:
        field("santé", theme.health_display(info.health))
    field("ports", (",".join(info.ports) if info.ports else "—", theme.TEXT))
    if info.state.is_up and stats is not None:
        if stats.cpu_percent is not None:
            field("cpu", (format_cpu(stats.cpu_percent), theme.TEXT))
        if stats.mem_used_bytes is not None:
            ram = format_bytes(stats.mem_used_bytes)
            if stats.mem_limit_bytes:
                ram += f" / {format_bytes(stats.mem_limit_bytes)}"
            field("ram", (ram, theme.TEXT))
    return fields


def wrap_fields(fields: list[list[Piece]], width: int) -> list[list[Piece]]:
    """Range les champs en lignes sans jamais couper un champ en deux."""
    lines: list[list[Piece]] = []
    current: list[Piece] = []
    used = 0
    for pieces in fields:
        size = sum(cell_len(text) for text, _ in pieces)
        if current and used + len(_GAP) + size > width:
            lines.append(current)
            current, used = [], 0
        lead = _GAP if current else " "
        current.append((lead, theme.TEXT))
        current.extend(pieces)
        used += len(lead) + size
    if current:
        lines.append(current)
    return lines


class DetailCard(Widget):
    """Fiche sur une ou deux lignes, puis un filet ; la hauteur suit le contenu.

    Un changement de hauteur relance la mise en page de tout l'écran, ce qui
    coûte cher dans l'onglet du navigateur : la fiche naît déjà à la bonne
    hauteur (largeur du terminal, qu'elle occupe en entier) et n'y touche
    ensuite que si le nombre de lignes change vraiment.
    """

    DEFAULT_CSS = "DetailCard { height: 2; }"

    def __init__(self, info: ContainerInfo, stats: ContainerStats | None, width: int) -> None:
        super().__init__()
        self._fields = card_fields(info, stats)
        self._lines = wrap_fields(self._fields, max(1, width))
        self._height = len(self._lines) + 1
        self.styles.height = self._height

    def set_data(self, info: ContainerInfo, stats: ContainerStats | None) -> None:
        fields = card_fields(info, stats)
        if fields == self._fields:
            return  # rien de neuf : pas de rendu inutile
        self._fields = fields
        self._layout()

    def on_resize(self) -> None:
        self._layout()

    def _layout(self) -> None:
        lines = wrap_fields(self._fields, max(1, self.size.width))
        if lines == self._lines:
            return
        self._lines = lines
        if len(lines) + 1 != self._height:
            self._height = len(lines) + 1
            self.styles.height = self._height
        self.refresh()

    def render_line(self, y: int) -> Strip:
        width = max(1, self.size.width)
        if y < len(self._lines):
            return strip_from(self._lines[y], width)
        return strip_from([("─" * width, theme.S_DIM)], width)
