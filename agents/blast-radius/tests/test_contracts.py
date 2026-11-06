"""Blast-radius contract parsing: OpenAPI keys and path templates in client code."""

import pytest

from bwr.testing import load_agent

contracts = __import__(type(load_agent("blast-radius")).__module__ + ".rules.contracts", fromlist=["x"])
openapi_keys, path_regex = contracts.openapi_keys, contracts.path_regex


# ---------- contracts ----------

def test_openapi_keys_resolve_refs():
    doc = {"openapi": "3.0.0", "paths": {"/v1/x": {"post": {"responses": {"200": {"content": {
        "application/json": {"schema": {"$ref": "#/components/schemas/R"}}}}}}}},
        "components": {"schemas": {"R": {"type": "object", "properties": {"a": {"type": "integer"},
                                                                           "b": {"type": "object", "properties": {"c": {}}}}}}}}
    keys = openapi_keys(doc)
    assert {"POST /v1/x", "POST /v1/x/response.a", "POST /v1/x/response.b", "POST /v1/x/response.b.c"} <= set(keys)


@pytest.mark.parametrize("line,hit", [
    ("fetch(`/v1/users/${id}`)", True), ('get("/v1/users/{id}")', True), ('"/v1/users/" + id', True),
    ('"/v1/users"', False), ('"/v1/users-old/1"', False),
])
def test_path_regex_templates(line, hit):
    assert bool(path_regex("/v1/users/{id}").search(line)) is hit
