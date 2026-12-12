"""Tests du tampon de logs et de la sélection de lignes dans LogView."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from textual import events
from textual.app import App, ComposeResult

from dsup.widgets.log_view import LogBuffer, LogView
from dsup.widgets.status_bar import BottomBar


def lignes(*textes: str) -> bytes:
    return "".join(f"{t}\n" for t in textes).encode()


class _Banc(App[None]):
    """Une LogView sur une barre d'une ligne, où l'on peut glisser hors du panneau."""

    def __init__(self, buffer: LogBuffer) -> None:
        super().__init__()
        self.buffer = buffer
        self.copies: list[tuple[str, int]] = []

    def compose(self) -> ComposeResult:
        yield LogView()
        yield BottomBar()

    def on_mount(self) -> None:
        self.query_one(LogView).attach(self.buffer)

    def on_log_view_selected(self, message: LogView.Selected) -> None:
        self.copies.append((message.text, message.lines))


# ------------------------------------------------------------------ tampon


def test_tampon_compte_les_lignes_evincees() -> None:
    buffer = LogBuffer(3)
    buffer.feed(lignes("a", "b"))
    assert buffer.dropped == 0
    buffer.feed(lignes("c", "d", "e"))
    assert buffer.dropped == 2
    first, kept = buffer.window()
    assert first == 2
    assert [line.text for line in kept] == ["c", "d", "e"]


def test_ligne_partielle_ne_change_pas_la_version() -> None:
    buffer = LogBuffer()
    buffer.feed(b"debut sans fin")
    assert buffer.version == 0 and len(buffer) == 0
    buffer.feed(b" de ligne\n")
    assert buffer.version == 1
    assert buffer.snapshot()[0].text == "debut sans fin de ligne"


# --------------------------------------------------------------- sélection


async def test_selection_part_de_la_derniere_ligne_et_s_etend() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes("un", "deux", "trois"))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 10)) as pilot:
        view = app.query_one(LogView)
        assert view.start_selection()
        assert view.follow is False
        assert view.selected_text() == ("trois", 1)
        view.move_cursor(-1)
        await pilot.pause()
        assert view.selected_text() == ("deux\ntrois", 2)
        view.move_cursor(-10)  # borné à la première ligne
        assert view.selection_size == 3


async def test_lignes_copiees_entieres_meme_tronquees_ou_repliees() -> None:
    longue = "x" * 100
    buffer = LogBuffer()
    buffer.feed(
        lignes("2026-08-07T10:41:52.000000000Z " + longue, "fin")
    )
    app = _Banc(buffer)
    async with app.run_test(size=(30, 10)) as pilot:
        view = app.query_one(LogView)
        for wrap in (False, True):
            view.wrap = wrap
            assert view.start_selection()
            view.select_all()
            await pilot.pause()
            assert view.selected_text() == (f"10:41:52 {longue}\nfin", 2)
            view.end_selection()


async def test_fin_de_selection_rend_le_suivi() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes("a", "b"))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 10)):
        view = app.query_one(LogView)
        assert view.follow
        view.start_selection()
        view.end_selection()
        assert view.follow and not view.selecting

        view.toggle_follow()  # suivi coupé avant : il le reste après
        view.start_selection()
        view.end_selection()
        assert not view.follow


async def test_tampon_vide_pas_de_selection() -> None:
    app = _Banc(LogBuffer())
    async with app.run_test(size=(40, 10)):
        view = app.query_one(LogView)
        assert view.start_selection() is False
        assert not view.selecting


async def test_selection_reste_sur_son_texte_quand_le_tampon_tourne() -> None:
    """Tampon plein : les indices glissent, la sélection doit suivre son texte."""
    buffer = LogBuffer(6)
    buffer.feed(lignes(*(f"l{i}" for i in range(6))))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 4)) as pilot:
        view = app.query_one(LogView)
        view.start_selection()  # curseur sur l5
        view.move_cursor(-1)
        await pilot.pause()
        assert view.selected_text() == ("l4\nl5", 2)
        top_before = view.render_line(0).text

        buffer.feed(lignes("l6", "l7"))  # évince l0 et l1
        view.on_new_lines()
        await pilot.pause()
        assert view.selected_text() == ("l4\nl5", 2)
        # La vue figée ne glisse pas non plus.
        assert view.render_line(0).text == top_before


async def test_selection_evincee_ne_copie_rien() -> None:
    buffer = LogBuffer(3)
    buffer.feed(lignes("a", "b", "c"))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 10)) as pilot:
        view = app.query_one(LogView)
        view.start_selection()
        view.cursor_to_start()
        buffer.feed(lignes("d", "e", "f", "g"))
        view.on_new_lines()
        await pilot.pause()
        assert view.selected_text() == ("", 0)


# ------------------------------------------------------------------ souris


async def test_glisser_sur_une_ligne_copie_au_caractere_pres() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes("alpha beta", "gamma delta"))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 10)) as pilot:
        await pilot.mouse_down(LogView, offset=(6, 0))
        await pilot.hover(LogView, offset=(9, 0))
        await pilot.mouse_up(LogView, offset=(9, 0))
        assert app.copies == [("beta", 1)]
        view = app.query_one(LogView)
        assert not view.selecting and view.follow  # le suivi reprend


async def test_glisser_sur_plusieurs_lignes() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes("alpha beta", "gamma delta", "epsilon"))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 10)) as pilot:
        await pilot.mouse_down(LogView, offset=(6, 0))
        await pilot.hover(LogView, offset=(4, 1))
        await pilot.mouse_up(LogView, offset=(4, 1))
        assert app.copies == [("beta\ngamma", 2)]


async def test_glisser_vers_le_haut_et_au_dela_du_texte() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes("alpha beta", "gamma"))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 10)) as pilot:
        await pilot.mouse_down(LogView, offset=(30, 1))  # après « gamma »
        await pilot.hover(LogView, offset=(6, 0))
        await pilot.mouse_up(LogView, offset=(6, 0))
        assert app.copies == [("beta\ngamma", 2)]


async def test_simple_clic_ne_copie_rien() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes("alpha"))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 10)) as pilot:
        await pilot.click(LogView, offset=(2, 0))
        view = app.query_one(LogView)
        assert app.copies == []
        assert view.follow and not view.selecting


async def test_glisser_hors_du_panneau_fait_defiler() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes(*(f"l{i:02d}" for i in range(40))))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 6)) as pilot:  # 5 lignes visibles
        view = app.query_one(LogView)
        view.goto_top()
        await pilot.mouse_down(LogView, offset=(0, 0))
        await pilot.hover(LogView, offset=(0, 5))  # sur la barre, sous le panneau
        await asyncio.sleep(0.4)
        await pilot.mouse_up(LogView, offset=(0, 5))
        (text, count), = app.copies
        assert text.startswith("l00\nl01")
        assert count > 5


async def test_molette_fait_defiler_et_coupe_le_suivi() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes(*(f"l{i:02d}" for i in range(40))))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 6)) as pilot:
        view = app.query_one(LogView)
        assert view.render_line(4).text.startswith("l39")
        app.screen._forward_event(
            events.MouseScrollUp(None, 1, 1, 0, 0, 0, False, False, False, 1, 1)
        )
        await pilot.pause()
        assert not view.follow
        assert view.render_line(4).text.startswith("l36")


# ------------------------------------------------------- rendu partiel


def _espionne(view: LogView, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Note chaque refresh() de la vue : () = tout, sinon les régions."""
    appels: list[tuple[Any, ...]] = []
    original = view.refresh

    def espion(*regions: Any, **kwargs: Any) -> Any:
        appels.append(regions)
        return original(*regions, **kwargs)

    monkeypatch.setattr(view, "refresh", espion)
    return appels


async def test_repeint_partiel_couvre_toutes_les_lignes_changees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buffer = LogBuffer(500)
    buffer.feed(lignes(*(f"ligne {i} " + "x" * (i % 50) for i in range(200))))
    app = _Banc(buffer)
    async with app.run_test(size=(60, 12)) as pilot:
        view = app.query_one(LogView)
        await pilot.pause()
        appels = _espionne(view, monkeypatch)

        def ecran() -> list[tuple[Any, ...]]:
            return [tuple(view.render_line(y)) for y in range(view.size.height)]

        etapes: list[Callable[[], object]] = [
            lambda: view.scroll_by(-1),
            lambda: view.scroll_by(-view.page),
            lambda: view.scroll_by(3),
            lambda: view.set_search("ligne 1"),
            lambda: view.next_match(1),
            lambda: view.start_selection(),
            lambda: view.move_cursor(-2),
            lambda: view.move_cursor(-view.page),
            lambda: view.end_selection(),
            lambda: view.toggle_wrap(),
            lambda: view.scroll_by(-5),
            lambda: view.set_search(""),
            lambda: view.goto_end(),
            lambda: view.goto_top(),
        ]
        for i, etape in enumerate(etapes):
            avant = ecran()
            appels.clear()
            etape()
            await pilot.pause()
            apres = ecran()
            changees = {y for y, (a, b) in enumerate(zip(avant, apres)) if a != b}
            if any(regions == () for regions in appels):
                continue  # repeint complet
            repeintes = {region.y for regions in appels for region in regions}
            assert changees <= repeintes, (i, changees, repeintes)


async def test_nouvelles_lignes_vue_remontee_ne_repeignent_rien(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buffer = LogBuffer(100)
    buffer.feed(lignes(*(f"l{i}" for i in range(100))))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 10)) as pilot:
        view = app.query_one(LogView)
        view.scroll_by(-20)  # remonte : le suivi est coupé
        await pilot.pause()
        haut = view.render_line(0).text
        appels = _espionne(view, monkeypatch)
        buffer.feed(lignes(*(f"n{i}" for i in range(30))))  # évince aussi l0…l29
        view.on_new_lines()
        await pilot.pause()
        assert appels == []
        assert view.render_line(0).text == haut


async def test_page_fait_defiler_d_un_ecran() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes(*(f"l{i}" for i in range(100))))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 11)) as pilot:  # vue de 10 lignes
        view = app.query_one(LogView)
        await pilot.pause()
        assert view.render_line(9).text.strip() == "l99"
        view.scroll_by(-view.page)
        await pilot.pause()
        assert view.render_line(9).text.strip() == "l90"  # 9 lignes plus haut
        assert view.follow is False


async def test_rafale_de_defilements_un_seul_repeint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Touche maintenue ou trackpad : l'état suit chaque événement, mais les
    lignes ne sont comparées et repeintes qu'une fois pour toute la rafale."""
    buffer = LogBuffer()
    buffer.feed(lignes(*(f"l{i}" for i in range(100))))
    app = _Banc(buffer)
    async with app.run_test(size=(40, 11)) as pilot:  # vue de 10 lignes
        view = app.query_one(LogView)
        await pilot.pause()
        appels = _espionne(view, monkeypatch)
        for _ in range(7):
            view.scroll_by(-1)
        assert not view.follow and view.render_line(9).text.strip() == "l92"
        assert appels == []  # rien de repeint pendant la rafale
        await pilot.pause()
        assert appels == [()]  # puis un seul repeint, complet


async def test_rendu_direct_identique_a_celui_de_textual() -> None:
    """render_lines saute la mise en forme de Textual : elle ne doit rien
    changer, y compris aux résultats surlignés, à la sélection et aux
    horodatages grisés."""
    from textual.geometry import Region
    from textual.widget import Widget

    buffer = LogBuffer()
    buffer.feed(
        lignes(
            *(
                f"2026-08-07T10:41:{i % 60:02d}.000000000Z GET /api {i} WARN error"
                for i in range(30)
            )
        )
    )
    app = _Banc(buffer)
    async with app.run_test(size=(50, 12)) as pilot:
        view = app.query_one(LogView)
        view.set_search("api")
        view.start_selection()
        view.move_cursor(-2)
        view.scroll_x_by(3)
        await pilot.pause()
        for crop in (Region(0, 0, 50, 11), Region(5, 2, 20, 4)):
            nous = [list(strip) for strip in view.render_lines(crop)]
            textual = [list(strip) for strip in Widget.render_lines(view, crop)]
            assert nous == textual


async def test_rendu_decale_identique_a_celui_de_textual() -> None:
    """Décalée, une ligne est découpée dans la ligne entière déjà filtrée :
    même résultat que la ligne reconstruite, y compris pour les lignes plus
    courtes que le décalage et la sélection qui déborde en fin de ligne."""
    from textual.geometry import Region
    from textual.widget import Widget

    buffer = LogBuffer()
    buffer.feed(
        lignes(
            *(
                ("court" if i % 3 == 0 else f"{i} WARN " + "api xyz " * 12)
                for i in range(30)
            )
        )
    )
    app = _Banc(buffer)
    async with app.run_test(size=(40, 12)) as pilot:
        view = app.query_one(LogView)
        view.set_search("api")
        view.start_selection()
        view.move_cursor(-4)
        for delta in (3, 9, 40):
            view.scroll_x_by(delta)
            await pilot.pause()
            assert view.column > 0
            for crop in (Region(0, 0, 40, 11), Region(5, 2, 20, 4)):
                nous = [list(strip.simplify()) for strip in view.render_lines(crop)]
                textual = [
                    list(strip.simplify()) for strip in Widget.render_lines(view, crop)
                ]
                assert nous == textual


# --------------------------------------------------------- horizontal


def _longues(n: int = 5) -> bytes:
    return lignes(*(f"{i}" + "abcdefghij" * 6 for i in range(n)))  # 61 colonnes


async def test_defilement_horizontal_borne_par_la_plus_longue_ligne() -> None:
    buffer = LogBuffer()
    buffer.feed(_longues() + lignes("court"))
    app = _Banc(buffer)
    async with app.run_test(size=(20, 10)) as pilot:
        view = app.query_one(LogView)
        assert view.column == 0
        view.scroll_x_by(8)
        await pilot.pause()
        assert view.column == 8
        assert view.render_line(0).text == "hijabcdefghijabcdefg"
        assert view.render_line(5).text.strip() == ""  # « court » est à gauche
        view.scroll_x_by(500)
        assert view.column == 61 - 20  # la fin de la plus longue, au bord droit
        assert view.render_line(0).text.endswith("hij")
        view.scroll_x_by(-500)
        assert view.column == 0


async def test_wrap_ignore_et_remet_le_decalage_horizontal() -> None:
    buffer = LogBuffer()
    buffer.feed(_longues())
    app = _Banc(buffer)
    async with app.run_test(size=(20, 10)):
        view = app.query_one(LogView)
        view.scroll_x_by(10)
        view.toggle_wrap()
        assert view.column == 0
        view.scroll_x_by(10)  # en wrap, tout tient : sans effet
        assert view.column == 0
        view.toggle_wrap()
        assert view.column == 0


async def test_fin_de_ligne_vise_la_plus_longue_a_l_ecran() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes("x" * 100, *(f"l{i}" + "y" * 40 for i in range(20))))
    app = _Banc(buffer)
    async with app.run_test(size=(20, 6)):  # la ligne de 100 est hors de l'écran
        view = app.query_one(LogView)
        view.scroll_x_end()
        assert view.column == 43 - 20
        view.scroll_x_to(0)
        assert view.column == 0


async def test_molette_horizontale_et_shift_molette() -> None:
    buffer = LogBuffer()
    buffer.feed(_longues())
    app = _Banc(buffer)
    async with app.run_test(size=(20, 10)) as pilot:
        view = app.query_one(LogView)
        app.screen._forward_event(
            events.MouseScrollRight(None, 1, 1, 0, 0, 0, False, False, False, 1, 1)
        )
        await pilot.pause()
        assert view.column == 4
        app.screen._forward_event(  # shift + molette vers le bas : à droite
            events.MouseScrollDown(None, 1, 1, 0, 0, 0, True, False, False, 1, 1)
        )
        await pilot.pause()
        assert view.column == 8 and view.follow
        app.screen._forward_event(
            events.MouseScrollLeft(None, 1, 1, 0, 0, 0, False, False, False, 1, 1)
        )
        await pilot.pause()
        assert view.column == 4


async def test_glisser_tient_compte_du_decalage_horizontal() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes("0123456789" * 5))
    app = _Banc(buffer)
    async with app.run_test(size=(20, 10)) as pilot:
        view = app.query_one(LogView)
        view.scroll_x_by(20)
        await pilot.pause()
        await pilot.mouse_down(LogView, offset=(2, 0))
        await pilot.hover(LogView, offset=(5, 0))
        await pilot.mouse_up(LogView, offset=(5, 0))
        assert app.copies == [("2345", 1)]  # colonnes 22 à 25 de la ligne


async def test_recherche_decale_vers_un_resultat_hors_ecran() -> None:
    buffer = LogBuffer()
    buffer.feed(lignes("debut " + "." * 60 + " cible", "cible tout de suite"))
    app = _Banc(buffer)
    async with app.run_test(size=(30, 10)) as pilot:
        view = app.query_one(LogView)
        view.set_search("cible")  # premier résultat : colonnes 67 à 71
        await pilot.pause()
        assert 0 < view.column <= 67 and 72 <= view.column + 30
        assert "cible" in view.render_line(0).text
        view.next_match(1)  # le second, en colonne 0 : retour à gauche
        assert view.column == 0
