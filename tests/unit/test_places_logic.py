"""Юнит-тесты логики мест: выбор города, имена GeoNames."""

import pytest

from repositories.places import CITY_SIZE_MAX_KM, city_extent_km, pick_city
from services.places_import import _country_code, collect_alt_names


def test_city_extent_km():
    cases = [(None, 0.0), (0, 0.0), (1_000_000, 4.0), (10**10, CITY_SIZE_MAX_KM)]
    for population, expected in cases:
        assert city_extent_km(population) == pytest.approx(expected)


def test_pick_city_prefers_biggest_containing():
    # Район большого города ближе, но точка внутри «круга» большого города.
    candidates = [(1, 1.0, 150_000), (2, 4.0, 2_000_000), (3, 0.3, 500)]
    assert pick_city(candidates, radius_km=10) == 2


def test_pick_city_nearest_when_not_contained():
    candidates = [(1, 6.0, 10_000), (2, 2.0, 1_200)]
    assert pick_city(candidates, radius_km=10) == 2


def test_pick_city_none_outside_radius():
    assert pick_city([(1, 12.0, 1_000)], radius_km=10) is None
    assert pick_city([], radius_km=10) is None


def _alt(alt_id, gid, lang, name, preferred='', short='', colloquial='', historic=''):
    return (
        '\t'.join(
            [str(alt_id), str(gid), lang, name, preferred, short, colloquial, historic, '', '']
        )
        + '\n'
    )


def test_collect_alt_names_priority_and_filters():
    lines = [
        _alt(1, 10, 'ru', 'Первое'),
        _alt(2, 10, 'ru', 'Предпочтительное', preferred='1'),
        _alt(3, 10, 'ru', 'Короткое', short='1'),
        _alt(4, 20, 'ru', 'Историческое', historic='1'),
        _alt(5, 20, 'ru', 'Разговорное', colloquial='1'),
        _alt(6, 20, 'de', 'Deutsch'),
        _alt(7, 30, 'ru', 'Не нужен'),
        'broken line\n',
    ]
    names = collect_alt_names(iter(lines), wanted={10, 20})
    assert names == {(10, 'ru'): 'Предпочтительное'}


def test_country_code():
    cases = [
        ({'ISO_A2_EH': 'TR', 'ISO_A2': 'TR', 'ADM0_A3': 'TUR'}, 'TR'),
        ({'ISO_A2_EH': 'FR', 'ISO_A2': '-99', 'ADM0_A3': 'FRA'}, 'FR'),
        ({'ISO_A2_EH': '-99', 'ISO_A2': '-99', 'ADM0_A3': 'SOL'}, 'SOL'),
    ]
    for props, expected in cases:
        assert _country_code(props) == expected
