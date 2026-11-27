"""Тесты заголовка X-API-Key (верный / неверный / отсутствует)."""
import pytest

from common.settings import settings


@pytest.mark.usefixtures('apply_migrations')
def test_api_key_correct_wrong_absent(client):
    # верный ключ — доступ есть
    assert client.get('/people', headers={'X-API-Key': settings.API_KEY}).status_code == 200

    # неверный ключ — 401
    assert client.get('/people', headers={'X-API-Key': 'wrong-key'}).status_code == 401

    # ключ отсутствует — 401
    assert client.get('/people').status_code == 401
