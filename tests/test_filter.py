"""Tests du filtre incrémental et du tri de la maquette."""

from __future__ import annotations

from conftest import make_container

from dsup.docker import (
    ContainerInfo,
    ContainerState,
    filter_containers,
    name_matches,
    sort_containers,
)


def fleet() -> list[ContainerInfo]:
    return [
        make_container(id="1" * 64, name="api", image="ghcr.io/acme/api:1.4"),
        make_container(id="2" * 64, name="worker", image="ghcr.io/acme/worker:1.4"),
        make_container(id="3" * 64, name="postgres", image="postgres:16.3"),
        make_container(
            id="4" * 64,
            name="cron",
            image="acme/cron:1.2",
            state=ContainerState.EXITED,
            exit_code=0,
        ),
        make_container(
            id="5" * 64,
            name="batch",
            image="acme/batch:0.9",
            state=ContainerState.ERROR,
            exit_code=137,
        ),
        make_container(
            id="6" * 64,
            name="agent",
            image="acme/agent:2.0",
            state=ContainerState.RESTARTING,
        ),
    ]


def test_filtre_vide_ou_blanc_rend_tout() -> None:
    containers = fleet()
    assert filter_containers(containers, "") == containers
    assert filter_containers(containers, "   ") == containers


def test_filtre_par_nom_insensible_a_la_casse() -> None:
    assert [c.name for c in filter_containers(fleet(), "WORK")] == ["worker"]


def test_filtre_ignore_l_image() -> None:
    # "acme" n'est dans aucun nom : l'image ne compte pas.
    assert filter_containers(fleet(), "acme") == []


def test_filtre_debut_du_nom_seulement_pas_le_milieu() -> None:
    # "or" est dans worker, mais au milieu d'un mot.
    assert filter_containers(fleet(), "or") == []


def test_name_matches_debut_d_un_mot() -> None:
    assert name_matches("mariadb-recette", "re")
    assert name_matches("recette-api", "re")
    assert name_matches("projet_web.1", "web")
    assert name_matches("projet_web.1", "1")
    assert not name_matches("preprod-crm", "re")  # « p-re-prod » : milieu de mot


def test_name_matches_deborde_sur_les_mots_suivants() -> None:
    assert name_matches("rousseau-preprod-mailpit", "preprod-mail")
    assert name_matches("rousseau-preprod-mailpit", "-mail")
    assert not name_matches("rousseau-preprod-mailpit", "preprod-web")


def test_filtre_sans_correspondance() -> None:
    assert filter_containers(fleet(), "zzz") == []


def test_tri_up_puis_arretes_puis_erreurs_puis_alpha() -> None:
    names = [c.name for c in sort_containers(fleet())]
    assert names == ["agent", "api", "postgres", "worker", "cron", "batch"]
