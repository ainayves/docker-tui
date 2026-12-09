"""Fiche de l'écran détail : champs connus seulement, rangés sans être coupés."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import make_container
from rich.cells import cell_len

from dsup.docker import ContainerState
from dsup.stats import ContainerStats
from dsup.widgets import Piece
from dsup.widgets.detail_card import card_fields, wrap_fields


def _text(pieces: list[Piece]) -> str:
    return "".join(text for text, _ in pieces)


def test_champs_inconnus_absents() -> None:
    info = make_container(ports=())
    labels = [_text(field).split()[0] for field in card_fields(info, None)]
    assert labels == ["id", "ports"]
    assert _text(card_fields(info, None)[1]) == "ports —"


def test_champs_complets() -> None:
    created = datetime.now(timezone.utc) - timedelta(days=3)
    info = make_container(
        created_at=created,
        restart_policy="unless-stopped",
        health="healthy",
    )
    stats = ContainerStats(
        container_id=info.id,
        cpu_percent=11.4,
        mem_used_bytes=312 * 2**20,
        mem_limit_bytes=2 * 2**30,
    )
    texts = [_text(field) for field in card_fields(info, stats)]
    assert texts[0] == "id 3f9c21ab04e7"
    assert texts[1].startswith("créé ") and texts[1].endswith("(il y a 3 j)")
    assert texts[2] == "restart unless-stopped"
    assert texts[3].startswith("santé ")
    assert texts[4:] == ["ports 8080", "cpu 11.4%", "ram 312M / 2.0G"]


def test_stats_ignorees_pour_un_conteneur_arrete() -> None:
    info = make_container(state=ContainerState.EXITED, exit_code=0)
    stats = ContainerStats(info.id, 0.0, 1024, 2048)
    labels = [_text(field).split()[0] for field in card_fields(info, stats)]
    assert "cpu" not in labels and "ram" not in labels


def test_une_seule_ligne_quand_tout_tient() -> None:
    fields = card_fields(make_container(), None)
    lines = wrap_fields(fields, 80)
    assert len(lines) == 1
    assert _text(lines[0]) == " id 3f9c21ab04e7   ports 8080"


def test_retour_a_la_ligne_entre_les_champs() -> None:
    info = make_container(
        created_at=datetime.now(timezone.utc) - timedelta(hours=5),
        restart_policy="unless-stopped",
        ports=("80", "443", "8080"),
    )
    stats = ContainerStats(info.id, 3.0, 50 * 2**20, 2**30)
    fields = card_fields(info, stats)
    lines = wrap_fields(fields, 40)
    assert len(lines) > 1
    for line in lines:
        assert cell_len(_text(line)) <= 40
    # Aucun champ coupé : on retrouve chacun entier sur une ligne.
    joined = [_text(line) for line in lines]
    for field in fields:
        assert any(_text(field) in line for line in joined)
