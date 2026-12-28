"""The API must recognize a database that this code or the query encoder cannot read."""
from types import SimpleNamespace

import pytest

from app.db.compatibility import compatibility_report, expected_columns, expected_revision


class Connection:
    def __init__(self, columns, models, revision):
        self.columns, self.models, self.revision = columns, models, revision

    def execute(self, statement, *_):
        sql = str(statement)
        if "information_schema" in sql:
            return [(table, column) for table, columns in self.columns.items() for column in columns]
        if "alembic_version" in sql:
            return SimpleNamespace(scalars=lambda: [self.revision])
        return self.models


def report(models, *, drop=(), revision=None, model="qwen3-embedding:0.6b"):
    columns = expected_columns() | {"alembic_version": {"version_num"}}
    columns["places"] = columns["places"] - set(drop)
    return compatibility_report(Connection(columns, models, revision or expected_revision()), model)


def test_current_schema_with_matching_vectors_is_compatible():
    result = report([("qwen3-embedding:0.6b", 10, 10), (None, 0, 2)])
    assert result["ok"] and result["schema"]["current"]
    assert result["embedding"]["places_without_vector"] == 2


def test_missing_catalog_columns_are_named():
    result = report([("qwen3-embedding:0.6b", 1, 1)], drop=["experience_type", "routing_label"],
                    revision="20261222_trip_pref_ledger")
    assert not result["ok"] and not result["schema"]["current"]
    assert result["schema"]["missing_columns"] == {"places": ["experience_type", "routing_label"]}


@pytest.mark.parametrize("models, ok", [
    ([("openrouter/nvidia/nemotron-3.5-embed-1b:free", 5, 5)], False),
    ([("qwen3-embedding:0.6b", 4, 4), ("openrouter/nvidia/nemotron-3.5-embed-1b:free", 1, 1)], False),
    ([(None, 0, 5)], False),
    ([("qwen3-embedding:0.6b", 5, 5)], True),
])
def test_vectors_from_another_encoder_are_rejected(models, ok):
    assert report(models)["embedding"]["ok"] is ok


def test_both_names_of_the_same_encoder_are_compatible():
    assert report([("openrouter/nvidia/nemotron-3.5-embed-1b:free", 5, 5)],
                  model="nvidia/nemotron-3.5-embed-1b:free")["embedding"]["ok"]
