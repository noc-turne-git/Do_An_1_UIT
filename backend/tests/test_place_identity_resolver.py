import asyncio

import pytest
from sqlalchemy import event, text

from ai.schemas.place_contracts import PlaceDetailsArgs, PlaceDetailField, PlaceReference
from app.db.models import PlaceRecord
from app.repositories.place_catalog import get_public_place
from app.services.catalog_place_reader import CatalogPlaceReader, project_details
from app.services.place_identity_resolver import PlaceIdentityResolver


def record(**data):
    return PlaceRecord(place_id="fixture", name="Fixture", **data)


def test_project_catalog_data_keeps_verification_and_sparse_fields():
    hours = {"timezone": "Asia/Ho_Chi_Minh",
             "weekly_schedule": [{"weekday": 1, "open": "08:00", "close": "17:00", "is_closed": False}],
             "special_hours": [{"date": "2027-01-01", "open": None, "close": None, "is_closed": True}]}
    place = record(opening_hours=hours, opening_hours_verified=False, latitude=11.9,
                   photos=[{"photo_reference": "fixture-reference"}, {"url": "javascript:invalid"}],
                   visit_duration={"min_minutes": 60, "typical_minutes": 60, "max_minutes": 60,
                                   "source": "estimated", "confidence": 0.0},
                   price={"agent_c_budget": {"invalid": True}, "min": 20, "max": 50, "currency": "VND"})
    result = project_details(place, list(PlaceDetailField))
    assert result.place.opening_hours_verified is False
    assert result.place.opening_hours.special_hours[0].is_closed
    assert result.place.latitude == 11.9 and result.place.longitude is None
    assert result.place.photos[0].photo_reference == "fixture-reference"
    assert result.place.visit_duration is None and result.place.price is None
    assert set(result.missing_fields) >= {"visit_duration", "price", "coordinates"}
    assert {warning.code for warning in result.warnings} >= {"INVALID_STORED_PRICE", "PLANNING_DEFAULT"}


def test_valid_hours_survive_missing_timezone_and_malformed_exception():
    row = record(opening_hours_verified=True, opening_hours={
        "weekly_schedule": [{"weekday": 1, "open": "08:00", "close": "17:00", "is_closed": False}],
        "special_hours": [{"date": "bad"}],
    })
    result = project_details(row, ["opening_hours"])
    assert result.place.opening_hours.timezone is None
    assert result.place.opening_hours.weekly_schedule[0].open == "08:00"
    assert result.place.opening_hours_verified is True
    assert result.warnings[0].code == "INVALID_STORED_FIELD"


def test_hotel_source_price_and_breakfast_leave_planning_defaults_out():
    raw = {"min": 200_000, "max": 300_000, "currency": "VND", "price_status": "ESTIMATED",
           "hotel_budget": {"unit": "VND_PER_ROOM_NIGHT", "reference_occupancy": 2,
                            "reference_room_type": "Double", "nightly_cost_vnd": 250_000,
                            "confidence": "LOW", "source_urls": ["https://example.test/rates"],
                            "method": "test fixture", "note": "Stored reference room",
                            "raw_currency": "USD", "raw_price_min": 8, "raw_price_max": 12,
                            "planning_defaults": {"breakfast_included": True}}}
    place = record(category="hotel", price=raw)
    fields = ["price", "amenities_activities"]
    result = project_details(place, fields)
    assert result.place.price.unit == "VND_PER_ROOM_NIGHT"
    assert result.place.price.original_amount.currency == "USD"
    assert result.place.price.source_urls == ["https://example.test/rates"]
    assert result.place.breakfast is None
    raw["hotel_budget"]["breakfast_service"] = {"policy": "available", "source_url": "https://example.test/menu"}
    assert project_details(place, fields).place.breakfast == "available"


class IdentityCatalog:
    def __init__(self, rows=(), partial=False):
        self.rows = list(rows)
        self.partial = partial
        self.calls = []

    async def find_identities(self, name, *, area_id, limit):
        self.calls.append((name, area_id, limit))
        return self.rows[:limit]

    async def has_partial_name(self, name, *, area_id):
        self.calls.append(("partial", name, area_id))
        return self.partial

    async def has_area(self, area_id):
        self.calls.append(("area", area_id))
        return False


def test_resolver_bounds_choices_and_requires_current_reference():
    catalog = IdentityCatalog([dict(name="Fixture", place_id=f"fixture:{i}") for i in range(6)])
    resolver = PlaceIdentityResolver(catalog)
    fields = ["address"]
    result = asyncio.run(resolver.resolve(PlaceDetailsArgs(place_name="Fixture"), (), fields)).result
    assert result.status == "NEEDS_CHOICE" and result.has_more
    assert len(result.choices) == 5
    assert catalog.calls == [("Fixture", None, 6)]
    args = PlaceDetailsArgs(reference_id=result.choices[1].reference_id)
    assert asyncio.run(resolver.resolve(args, result.choices, fields)).place_id == "fixture:1"
    assert asyncio.run(resolver.resolve(args, (), fields)).result.validation_error.field == "reference_id"
    assert len(catalog.calls) == 1


def test_resolver_uses_only_verified_aliases_and_clarifies_partial_name():
    catalog = IdentityCatalog(partial=True)
    resolver = PlaceIdentityResolver(catalog)
    ref = PlaceReference(place_id="fixture", name="Fixture", area_id="da_lat", external_id="external:1",
                         source="catalog", reference_id="catalog:fixture")
    fields = ["address"]
    assert asyncio.run(resolver.resolve(PlaceDetailsArgs(place_name="external:1"), [ref], fields)).place_id == "fixture"
    assert not catalog.calls
    partial = asyncio.run(resolver.resolve(PlaceDetailsArgs(place_name="Fix", area="Đà Lạt"), (), fields)).result
    assert partial.reason == "PLACE_NAME_REQUIRED"
    assert catalog.calls[0] == ("Fix", "da_lat", 6)
    assert asyncio.run(resolver.resolve(
        PlaceDetailsArgs(place_name="Fix", area="Lâm Đồng"), (), fields)).result.reason == "AREA_REQUIRED"


@pytest.fixture
def catalog_transaction(database):
    with database.engine.connect() as connection, connection.begin() as transaction:
        yield connection
        transaction.rollback()


@pytest.mark.postgres
def test_verified_alias_respects_area_and_ambiguity(catalog_transaction):
    catalog_transaction.execute(text("""
        INSERT INTO public.places (place_id, name, area_id, source)
        VALUES ('curated-da_lat-d614121bfbb6', 'Biệt thự Hằng Nga', 'da_lat', 'csv'),
               ('second-house', 'Crazy House', 'hue', 'csv')
    """))
    resolver = PlaceIdentityResolver(CatalogPlaceReader(catalog_transaction))
    selectors = [PlaceDetailsArgs(place_name='Crazy House', area=area)
                 for area in ('Đà Lạt', 'Huế', None)]
    single = asyncio.run(resolver.resolve(selectors[0], (), ['address']))
    local, other, both = asyncio.run(resolver.resolve_batch(selectors, (), ['address']))
    assert local.place_id == single.place_id == 'curated-da_lat-d614121bfbb6'
    assert other.place_id == 'second-house'
    assert both.result.status == 'NEEDS_CHOICE'


@pytest.mark.postgres
def test_postgres_identity_projection_and_counts(catalog_transaction):
    from sqlalchemy.orm import Session

    connection = catalog_transaction
    connection.execute(text("""
        INSERT INTO public.places (place_id, name, area_id, source, business_status)
        VALUES ('A:001', 'Đồi Thông', 'da_lat', NULL, 'CLOSED_PERMANENTLY'),
               ('B:001', 'Đồi Thông', 'da_nang', 'csv', NULL),
               ('C:001', 'Đồi Thông', 'da_lat', 'mock', NULL),
               ('__VIRTUAL_START__', 'Đồi Thông', 'da_lat', NULL, NULL),
               ('D:001', 'Đồi 100%_x', 'da_lat', 'csv', NULL)
    """))
    queries = []

    def count(*args):
        queries.append(args[2].lstrip().split()[0])

    event.listen(connection, "before_cursor_execute", count)
    try:
        reader = CatalogPlaceReader(connection)
        resolver = PlaceIdentityResolver(reader)
        fields = ["address", "opening_hours"]
        args = PlaceDetailsArgs(place_name="DOI THONG", area="Đà Lạt")
        found = asyncio.run(resolver.resolve(args, (), fields))
        assert found.place_id == "A:001"
        details = asyncio.run(reader.read_details(found.place_id, fields))
        assert details.place.business_status == "CLOSED_PERMANENTLY"
        assert details.missing_fields == fields
        assert queries == ["SELECT"] * 4  # two set_config controls, two catalog reads
        duplicate = asyncio.run(resolver.resolve(PlaceDetailsArgs(place_name="Đồi Thông"), (), fields)).result
        assert [row.place_id for row in duplicate.choices] == ["A:001", "B:001"]
        assert asyncio.run(resolver.resolve(
            PlaceDetailsArgs(place_name="doi 100%_x"), (), fields)).place_id == "D:001"
        assert asyncio.run(resolver.resolve(
            PlaceDetailsArgs(place_name="doi 100%_"), (), fields)).result.reason == "PLACE_NAME_REQUIRED"
        queries.clear()
        selectors = [PlaceDetailsArgs(place_name=name, area=area) for name, area in [
            ('Đồi Thông', 'Đà Lạt'), ('Đồi Thông', None), ('doi 100%_', None),
            ('Không tồn tại', None), ('Đồi Thông', 'Khu vực không tồn tại'),
        ]]
        batch = asyncio.run(resolver.resolve_batch(selectors, (), fields))
        assert batch[0].place_id == 'A:001'
        assert [ref.place_id for ref in batch[1].result.choices] == ['A:001', 'B:001']
        assert batch[2].result.reason == 'PLACE_NAME_REQUIRED'
        assert batch[3].result.status == 'NOT_FOUND'
        assert batch[4].result.reason == 'AREA_REQUIRED'
        # One statement for all name/area pairs and one for all resolved IDs.
        batch_details = asyncio.run(reader.read_details_batch(['B:001', 'A:001', 'C:001', 'missing'], fields))
        assert set(batch_details) == {'A:001', 'B:001'}
        assert batch_details['A:001'] == details
        assert queries == ['SELECT', 'WITH', 'SELECT', 'SELECT']
        assert asyncio.run(reader.read_details("C:001", fields)) is None
        with Session(connection) as session:
            assert get_public_place(session, "C:001") is None
            assert get_public_place(session, "A:001") is not None
    finally:
        event.remove(connection, "before_cursor_execute", count)


@pytest.mark.postgres
def test_reader_timeout_and_sql_error_release_checked_out_connections(database):
    reader = CatalogPlaceReader(database.engine, statement_timeout_ms=20)
    with pytest.raises(TimeoutError):
        asyncio.run(reader._read(lambda session: session.execute(text("SELECT pg_sleep(0.3)")).scalar()))
    assert database.engine.pool.checkedout() == 0
    from shared.errors import ApplicationError

    with pytest.raises(ApplicationError, match="Could not read"):
        asyncio.run(reader._read(lambda session: session.execute(text("SELECT 1 / 0")).scalar()))
    assert database.engine.pool.checkedout() == 0
