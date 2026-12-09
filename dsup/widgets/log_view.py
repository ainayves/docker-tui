"""Panneau de logs : tampon circulaire borné, suivi, recherche, wrap, sélection."""

from __future__ import annotations

import re
import threading
from bisect import bisect_left
from collections import deque
from typing import NamedTuple

from rich.style import Style
from textual import events
from textual.geometry import Region
from textual.message import Message
from textual.strip import Strip
from textual.timer import Timer
from textual.widget import Widget

from dsup import theme
from dsup.widgets import Piece, strip_from

LEVEL_NORMAL = 0
LEVEL_WARN = 1
LEVEL_ERROR = 2

WHEEL_ROWS = 3
DRAG_SCROLL_S = 0.05

_TS_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T(\d{2}:\d{2}:\d{2})\S*)\s")
_WARN_RE = re.compile(r"(?i)\bwarn(ing)?\b")
_ERROR_RE = re.compile(r"(?i)\b(error|err|fatal|panic|critical)\b|\s5\d{2}\s")

_LEVEL_STYLES: tuple[Style, ...] = (theme.TEXT, theme.S_ORANGE, theme.S_RED)

# Position dans le tampon : (numéro absolu de ligne, colonne dans le texte affiché).
Position = tuple[int, int]


class LogLine(NamedTuple):
    """Une ligne décodée : horodatage court, texte, niveau de gravité."""

    ts: str
    text: str
    level: int


class _Row(NamedTuple):
    """Tout ce dont dépend une ligne de l'écran ; None pour une ligne « ~ ».

    Deux rendus de même clé sont identiques : c'est ce qui permet de ne
    repeindre que les lignes qui changent et de réutiliser les autres.
    """

    line: int  # numéro absolu dans le tampon
    start: int
    end: int
    selected: tuple[int, int] | None
    pad: bool
    is_cursor: bool
    query: str


_Frame = tuple[list[tuple[int, int, int]], int, tuple[int, int, int, int] | None]


def _classify(text: str) -> int:
    if _ERROR_RE.search(text):
        return LEVEL_ERROR
    if _WARN_RE.search(text):
        return LEVEL_WARN
    return LEVEL_NORMAL


class LogBuffer:
    """Tampon circulaire borné, alimenté par morceaux bruts du flux Docker.

    `dropped` compte les lignes évincées depuis le début : la ligne d'indice
    i du tampon porte le numéro absolu `dropped + i`, qui ne bouge pas quand
    le tampon plein fait tourner ses indices.
    """

    def __init__(self, maxlen: int = 2000) -> None:
        self._lines: deque[LogLine] = deque(maxlen=maxlen)
        self._partial = b""
        # feed() tourne dans le thread lecteur : le verrou garantit qu'une
        # fenêtre lue côté interface associe le bon `dropped` à ses lignes.
        self._lock = threading.Lock()
        self.version = 0
        self.dropped = 0

    def feed(self, chunk: bytes) -> None:
        """Découpe le flux en lignes ; l'éventuel reste attend le prochain chunk."""
        data = self._partial + chunk
        parts = data.split(b"\n")
        self._partial = parts.pop()
        fresh: list[LogLine] = []
        for raw in parts:
            line = raw.decode("utf-8", errors="replace").rstrip("\r")
            ts = ""
            match = _TS_PREFIX_RE.match(line)
            if match is not None:
                ts = match.group(2)
                line = line[match.end() :]
            fresh.append(LogLine(ts, line, _classify(line)))
        if not fresh:
            return
        with self._lock:
            before = len(self._lines)
            self._lines.extend(fresh)
            self.dropped += before + len(fresh) - len(self._lines)
            self.version += 1

    def __len__(self) -> int:
        return len(self._lines)

    def snapshot(self) -> tuple[LogLine, ...]:
        with self._lock:
            return tuple(self._lines)

    def window(self) -> tuple[int, tuple[LogLine, ...]]:
        """Numéro absolu de la première ligne, et les lignes elles-mêmes."""
        with self._lock:
            return self.dropped, tuple(self._lines)


class LogView(Widget):
    """Affiche un LogBuffer ; défiler vers le haut coupe le suivi, G/f le reprennent.

    Deux façons de sélectionner, un seul état : au clavier (`start_selection`),
    des lignes entières entre une ancre et un curseur ; à la souris, un
    glisser au caractère près, copié au relâchement (message `Selected`).
    Ancre et curseur sont repérés par numéro absolu : la sélection reste sur
    le même texte quand de nouvelles lignes évincent les plus anciennes.
    L'affichage est figé tant qu'elle dure.

    Le rendu ne repeint que les lignes dont la clé (`_Row`) change, et garde
    les lignes déjà rendues : défiler d'une ligne n'en construit qu'une, et de
    nouveaux logs n'en repeignent aucune quand la vue est remontée. Dans
    l'onglet du navigateur, où Python tourne sur un processeur émulé, c'est la
    différence entre une vue qui suit le clavier et une qui traîne.
    """

    DEFAULT_CSS = "LogView { width: 1fr; height: 1fr; }"
    # La sélection de Textual ne sait rien de ce rendu ligne à ligne : la
    # nôtre la remplace.
    ALLOW_SELECT = False

    class Selected(Message):
        """Glisser terminé : texte à copier, nombre de lignes touchées."""

        def __init__(self, text: str, lines: int) -> None:
            super().__init__()
            self.text = text
            self.lines = lines

    class Changed(Message):
        """Suivi ou sélection modifiés à la souris : les barres sont à revoir."""

    def __init__(self) -> None:
        super().__init__()
        self._buffer: LogBuffer | None = None
        self.follow = True
        self.wrap = False
        self._offset = 0
        self._query = ""
        self._matches: list[int] = []
        self._match_pos = -1
        self._cache_key: tuple[int, int, bool] | None = None
        self._first = 0
        self._lines: tuple[LogLine, ...] = ()
        self._vrows: list[tuple[int, int, int]] = []
        self._anchor: Position | None = None
        self._cursor: Position = (0, 0)
        self._linewise = True
        self._frozen = False
        self._follow_before = False
        self._press: Position | None = None
        self._drag_x = 0
        self._drag_dir = 0
        self._drag_timer: Timer | None = None
        self._painted: list[_Row | None] | None = None
        self._strips: dict[_Row | None, Strip] = {}
        self._strips_width = 0

    # ------------------------------------------------------------- API écran

    def reset(self) -> None:
        """Retour à l'état d'une vue neuve : suivi, sans wrap, recherche ni sélection."""
        self._stop_drag_timer()
        self._press = None
        self._anchor = None
        self._frozen = False
        self.follow = True
        self.wrap = False
        self._offset = 0
        self._query = ""
        self._matches = []
        self._match_pos = -1

    def attach(self, buffer: LogBuffer) -> None:
        self._buffer = buffer
        self._cache_key = None
        self._first = buffer.dropped
        self._lines = ()
        self._vrows = []
        self._painted = None
        self.refresh()

    def on_new_lines(self) -> None:
        if self._query:
            self._matches = self._compute_matches()
        self._repaint()

    @property
    def page(self) -> int:
        """Une page : la hauteur visible moins une ligne de contexte."""
        return max(1, self.size.height - 1)

    def scroll_by(self, delta: int) -> None:
        rows = self._rows()
        current = self._current_offset(rows)
        self._offset = max(0, min(current + delta, self._max_offset(rows)))
        if delta < 0:
            self.follow = False
        self._repaint()

    def goto_top(self) -> None:
        self.follow = False
        self._offset = 0
        self._repaint()

    def goto_end(self) -> None:
        self.follow = True
        self._repaint()

    def toggle_follow(self) -> None:
        self.follow = not self.follow
        self._repaint()

    def toggle_wrap(self) -> None:
        self.wrap = not self.wrap
        self._repaint()

    @property
    def match_count(self) -> int:
        return len(self._matches)

    @property
    def match_position(self) -> int:
        return self._match_pos + 1 if self._match_pos >= 0 else 0

    def set_search(self, query: str) -> None:
        """Recherche incrémentale : surligne et saute au premier résultat visible."""
        self._query = query
        self._matches = self._compute_matches()
        self._match_pos = -1
        if query and self._matches:
            rows = self._rows()
            top_offset = self._current_offset(rows)
            top_line = rows[top_offset][0] if top_offset < len(rows) else 0
            self._match_pos = next(
                (i for i, li in enumerate(self._matches) if li >= top_line), 0
            )
            self._center_on(self._matches[self._match_pos])
        self._repaint()

    def next_match(self, direction: int) -> None:
        if not self._matches:
            return
        self._match_pos = (self._match_pos + direction) % len(self._matches)
        self._center_on(self._matches[self._match_pos])
        self._repaint()

    # ------------------------------------------------- sélection au clavier

    @property
    def selecting(self) -> bool:
        return self._anchor is not None

    @property
    def selection_size(self) -> int:
        span = self._selection_span()
        return 0 if span is None else span[2] - span[0] + 1

    def start_selection(self) -> bool:
        """Sélection de lignes, curseur sur le résultat courant ou la dernière
        ligne visible ; fige l'affichage. False si le tampon est vide."""
        rows = self._rows()
        if not rows:
            return False
        self.end_selection()
        offset = self._current_offset(rows)
        height = max(1, self.size.height)
        top_line = rows[offset][0]
        bottom_line = rows[min(offset + height, len(rows)) - 1][0]
        line = bottom_line
        if self._query and self._match_pos >= 0:
            match_line = self._matches[self._match_pos]
            if top_line <= match_line <= bottom_line:
                line = match_line
        self._freeze()
        self._linewise = True
        self._anchor = self._cursor = (self._first + line, 0)
        self._repaint()
        return True

    def move_cursor(self, delta: int) -> None:
        self._rows()
        self._set_cursor_line(self._cursor[0] + delta)

    def cursor_to_start(self) -> None:
        self._rows()
        self._set_cursor_line(self._first)

    def cursor_to_end(self) -> None:
        self._rows()
        self._set_cursor_line(self._first + len(self._lines) - 1)

    def select_all(self) -> None:
        self._rows()
        if self._anchor is None or not self._lines:
            return
        self._linewise = True
        self._anchor = (self._first, 0)
        self._set_cursor_line(self._first + len(self._lines) - 1)

    def selected_text(self) -> tuple[str, int]:
        """Texte sélectionné tel qu'affiché, lignes entières quel que soit le
        wrap ou la largeur ; et le nombre de lignes touchées."""
        self._rows()
        span = self._selection_span()
        if span is None:
            return "", 0
        low, low_col, high, high_col = span
        parts: list[str] = []
        for index in range(low, high + 1):
            text = _display(self._lines[index])
            start = low_col if index == low else 0
            end = high_col if index == high else len(text)
            parts.append(text[start:end])
        return "\n".join(parts), high - low + 1

    def end_selection(self) -> None:
        """Quitte la sélection et rend le suivi s'il était actif avant."""
        if self._anchor is None and not self._frozen:
            return
        self._anchor = None
        if self._frozen:
            self.follow = self._follow_before
            self._frozen = False
        self._repaint()

    def _freeze(self) -> None:
        """Fige l'affichage à sa position courante, suivi mis de côté."""
        if self._frozen:
            return
        rows = self._rows()
        self._follow_before = self.follow
        self._offset = self._current_offset(rows)
        self.follow = False
        self._frozen = True

    def _set_cursor_line(self, absolute: int) -> None:
        if self._anchor is None or not self._lines:
            return
        last = self._first + len(self._lines) - 1
        line = max(self._first, min(absolute, last))
        self._cursor = (line, self._cursor[1])
        self._ensure_visible(line - self._first)
        self._repaint()

    def _selection_span(self) -> tuple[int, int, int, int] | None:
        """(ligne, colonne) de début et de fin exclusive, en indices de
        self._lines ; None si rien n'est sélectionné ou si tout est évincé."""
        if self._anchor is None or not self._lines:
            return None
        start, end = sorted((self._anchor, self._cursor))
        low, low_col = start[0] - self._first, start[1]
        high, high_col = end[0] - self._first, end[1] + 1
        if high < 0:
            return None
        if low < 0:
            low, low_col = 0, 0
        high = min(high, len(self._lines) - 1)
        high_len = len(_display(self._lines[high]))
        if self._linewise:
            low_col, high_col = 0, high_len
        return low, low_col, high, min(high_col, high_len)

    # ---------------------------------------------------------------- souris

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button != 1:
            return
        position = self._position_at(event.x, event.y)
        if position is None:
            return
        self.end_selection()
        self._freeze()
        self._press = position
        self._drag_x = event.x
        self.capture_mouse()
        event.stop()
        self.post_message(self.Changed())

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._press is None:
            return
        height = max(1, self.size.height)
        self._drag_x = event.x
        # Hors du panneau, le défilement continue tant que la souris y reste.
        self._drag_dir = -1 if event.y < 0 else 1 if event.y >= height else 0
        if self._drag_dir and self._drag_timer is None:
            self._drag_timer = self.set_interval(DRAG_SCROLL_S, self._drag_scroll)
        elif not self._drag_dir:
            self._stop_drag_timer()
        self._drag_to(event.x, max(0, min(event.y, height - 1)))
        event.stop()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._press is None:
            return
        self._press = None
        self._stop_drag_timer()
        self.release_mouse()
        text, lines = self.selected_text()
        self.end_selection()
        event.stop()
        if lines:
            self.post_message(self.Selected(text, lines))
        self.post_message(self.Changed())

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        self.scroll_by(-WHEEL_ROWS)
        event.stop()
        self.post_message(self.Changed())

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        self.scroll_by(WHEEL_ROWS)
        event.stop()
        self.post_message(self.Changed())

    def _drag_to(self, x: int, y: int) -> None:
        position = self._position_at(x, y)
        if position is None or self._press is None:
            return
        if self._anchor is None:
            if position == self._press:
                return  # simple clic : rien à sélectionner
            self._linewise = False
            self._anchor = self._press
        if position != self._cursor:
            self._cursor = position
            self._repaint()
            self.post_message(self.Changed())

    def _drag_scroll(self) -> None:
        if self._press is None or not self._drag_dir:
            self._stop_drag_timer()
            return
        self.scroll_by(self._drag_dir)
        edge = 0 if self._drag_dir < 0 else max(1, self.size.height) - 1
        self._drag_to(self._drag_x, edge)

    def _stop_drag_timer(self) -> None:
        self._drag_dir = 0
        if self._drag_timer is not None:
            self._drag_timer.stop()
            self._drag_timer = None

    def _position_at(self, x: int, y: int) -> Position | None:
        """Caractère sous la souris ; au-delà du texte, la fin de la ligne."""
        rows = self._rows()
        if not rows:
            return None
        index = self._current_offset(rows) + y
        if index >= len(rows):
            last = len(self._lines) - 1
            return self._first + last, len(_display(self._lines[last]))
        line_index, start, _ = rows[max(0, index)]
        length = len(_display(self._lines[line_index]))
        return self._first + line_index, min(start + max(0, x), length)

    # ---------------------------------------------------------------- rendu

    def on_resize(self) -> None:
        self._painted = None  # Textual repeint tout après un redimensionnement

    def _frame(self) -> _Frame:
        rows = self._rows()
        return rows, self._current_offset(rows), self._selection_span()

    def _row_key(self, y: int, frame: _Frame) -> _Row | None:
        rows, offset, span = frame
        index = offset + y
        if index >= len(rows):
            return None
        line_index, start, end = rows[index]
        selected: tuple[int, int] | None = None
        pad = False
        if span is not None and span[0] <= line_index <= span[2]:
            low, low_col, high, high_col = span
            length = len(_display(self._lines[line_index]))
            selected = (
                low_col if line_index == low else 0,
                high_col if line_index == high else length,
            )
            # Le blanc après le texte figure le saut de ligne : inversé s'il
            # fait partie de la sélection.
            pad = end >= length and (self._linewise or line_index < high)
        is_cursor = (
            selected is not None
            and self._linewise
            and self._first + line_index == self._cursor[0]
        )
        return _Row(self._first + line_index, start, end, selected, pad, is_cursor, self._query)

    def _repaint(self) -> None:
        """Repeint les seules lignes dont la clé a changé depuis le dernier rendu."""
        frame = self._frame()
        keys = [self._row_key(y, frame) for y in range(self.size.height)]
        before, self._painted = self._painted, keys
        if before is None or len(before) != len(keys):
            self.refresh()
            return
        width = self.size.width
        changed = [
            Region(0, y, width, 1)
            for y, (old, new) in enumerate(zip(before, keys))
            if old != new
        ]
        if changed:
            self.refresh(*changed)

    def render_line(self, y: int) -> Strip:
        width = max(1, self.size.width)
        if width != self._strips_width:
            self._strips.clear()
            self._strips_width = width
        key = self._row_key(y, self._frame())
        strip = self._strips.get(key)
        if strip is not None:
            return strip
        if key is None:
            strip = strip_from([("~", theme.S_DIM)], width)
        else:
            strip = strip_from(
                self._slice_pieces(
                    key.line - self._first, key.start, key.end, key.selected, key.is_cursor
                ),
                width,
                pad_style=theme.REVERSE if key.pad else None,
            )
        if len(self._strips) > 4 * max(1, self.size.height):
            self._strips.clear()  # borne la mémoire ; l'écran courant se refait vite
        self._strips[key] = strip
        return strip

    def _current_offset(self, rows: list[tuple[int, int, int]]) -> int:
        max_offset = self._max_offset(rows)
        return max_offset if self.follow else min(self._offset, max_offset)

    def _max_offset(self, rows: list[tuple[int, int, int]]) -> int:
        return max(0, len(rows) - max(1, self.size.height))

    def _rows(self) -> list[tuple[int, int, int]]:
        buffer = self._buffer
        if buffer is None:
            return []
        width = max(1, self.size.width)
        key = (buffer.version, width, self.wrap)
        if key != self._cache_key:
            self._cache_key = key
            first, self._lines = buffer.window()
            evicted = first - self._first
            if evicted > 0 and not self.follow:
                # Le tampon plein a évincé des lignes en tête : sans ce
                # recalage, la vue figée glisserait d'autant vers le bas.
                gone = bisect_left(self._vrows, (evicted, -1, -1))
                self._offset = max(0, self._offset - gone)
            self._first = first
            vrows: list[tuple[int, int, int]] = []
            for i, line in enumerate(self._lines):
                length = len(_display(line))
                if not self.wrap or length <= width:
                    vrows.append((i, 0, max(length, 1)))
                else:
                    start = 0
                    while start < length:
                        vrows.append((i, start, min(start + width, length)))
                        start += width
            self._vrows = vrows
        return self._vrows

    def _slice_pieces(
        self,
        line_index: int,
        start: int,
        end: int,
        selected: tuple[int, int] | None = None,
        is_cursor: bool = False,
    ) -> list[Piece]:
        line = self._lines[line_index]
        display = _display(line)
        prefix = len(line.ts) + 1 if line.ts else 0
        level_style = _LEVEL_STYLES[line.level]
        highlights = self._match_ranges(display) if self._query else []
        boundaries = {start, end, min(max(prefix, start), end)}
        for a, b in [*highlights, *([selected] if selected else [])]:
            if a < end and b > start:
                boundaries.add(max(a, start))
                boundaries.add(min(b, end))
        cuts = sorted(boundaries)
        pieces: list[Piece] = []
        for a, b in zip(cuts, cuts[1:]):
            if a >= b:
                continue
            style = theme.S_GREY if a < prefix else level_style
            if is_cursor:
                style = style + theme.S_BOLD
            highlighted = any(ha <= a and b <= hb for ha, hb in highlights)
            in_selection = selected is not None and selected[0] <= a and b <= selected[1]
            # Vidéo inversée en « ou exclusif » : un résultat de recherche
            # reste repérable à l'intérieur d'une sélection, elle-même inversée.
            if highlighted != in_selection:
                style = style + theme.REVERSE
            pieces.append((display[a:b], style))
        return pieces or [("", theme.TEXT)]

    def _match_ranges(self, display: str) -> list[tuple[int, int]]:
        query = self._query.lower()
        if not query:
            return []
        lowered = display.lower()
        ranges: list[tuple[int, int]] = []
        position = 0
        while (found := lowered.find(query, position)) != -1:
            ranges.append((found, found + len(query)))
            position = found + len(query)
        return ranges

    def _compute_matches(self) -> list[int]:
        buffer = self._buffer
        query = self._query.lower()
        if buffer is None or not query:
            return []
        return [
            i
            for i, line in enumerate(buffer.snapshot())
            if query in _display(line).lower()
        ]

    def _center_on(self, line_index: int) -> None:
        rows = self._rows()
        height = max(1, self.size.height)
        row = next((i for i, (li, _, _) in enumerate(rows) if li == line_index), 0)
        self.follow = False
        self._offset = max(0, min(row - height // 2, self._max_offset(rows)))

    def _ensure_visible(self, line_index: int) -> None:
        """Défile au minimum pour que la ligne `line_index` soit à l'écran."""
        rows = self._rows()
        height = max(1, self.size.height)
        first_row = bisect_left(rows, (line_index, -1, -1))
        last_row = bisect_left(rows, (line_index + 1, -1, -1)) - 1
        offset = self._current_offset(rows)
        if first_row < offset:
            offset = first_row
        elif last_row >= offset + height:
            offset = min(first_row, last_row - height + 1)
        self.follow = False
        self._offset = max(0, min(offset, self._max_offset(rows)))


def _display(line: LogLine) -> str:
    return f"{line.ts} {line.text}" if line.ts else line.text
