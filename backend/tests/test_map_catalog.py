"""Map catalog reads the selected backend session and exposes public projections."""
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from app.api.catalog import router
from app.db.session import get_session


@pytest.fixture
def catalog():
    session = Mock()
    session.execute.return_value.mappings.return_value = []
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as client:
        yield client, session
    session.commit.assert_not_called()


@pytest.mark.parametrize(('projection', 'expected', 'absent'), [
    ('areas', {'place_id', 'area_id'}, {'name', 'photos', 'price'}),
    ('index', {'place_id', 'area_id', 'name', 'address', 'latitude', 'longitude'}, {'photos', 'price'}),
    ('map', {'place_id', 'area_id', 'photos', 'price', 'routing_latitude', 'routing_longitude'}, set()),
])
def test_catalog_selects_public_columns_and_preserves_filter_paging(catalog, projection, expected, absent):
    client, session = catalog
    rows = [{'place_id': 'selected-db-place', 'area_id': 'da_lat'}]
    session.execute.return_value.mappings.return_value = rows
    response = client.get('/api/v1/place-catalog', params=[
        ('projection', projection), ('area_id', 'da_lat'), ('area_id', 'nha_trang'),
        ('limit', 25), ('offset', 50),
    ])
    assert response.status_code == 200, response.text
    assert response.json() == rows
    statement = session.execute.call_args.args[0]
    columns = set(statement.selected_columns.keys())
    assert expected <= columns
    assert not (absent | {'embedding', 'embedding_model', 'description'}) & columns
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True})
    sql = str(compiled)
    assert "source IS DISTINCT FROM 'mock'" in sql
    assert "business_status IS DISTINCT FROM 'CLOSED_PERMANENTLY'" in sql
    assert "area_id IN ('da_lat', 'nha_trang')" in sql
    assert 'ORDER BY places.place_id' in sql
    assert 'LIMIT 25 OFFSET 50' in sql
    session.execute.assert_called_once()


def test_catalog_all_areas_can_be_read_without_a_filter(catalog):
    client, session = catalog
    response = client.get('/api/v1/place-catalog?projection=areas')
    assert response.status_code == 200 and response.json() == []
    statement = session.execute.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}))
    assert 'area_id IN' not in sql
    assert 'LIMIT 250 OFFSET 0' in sql


@pytest.mark.parametrize('query', [
    'projection=embedding', 'limit=251', 'limit=0', 'offset=-1', 'area_id=',
])
def test_invalid_catalog_query_does_not_execute(catalog, query):
    client, session = catalog
    assert client.get(f'/api/v1/place-catalog?{query}').status_code == 422
    session.execute.assert_not_called()
