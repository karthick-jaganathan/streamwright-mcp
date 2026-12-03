#!/usr/bin/env python
# /*************************************************************************
# * Copyright 2026 Karthick Jaganathan
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# * https://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# **************************************************************************/

import functools
import json
from types import MappingProxyType
from unittest.mock import patch

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from streamwright.core.runtime import components
from streamwright.core.runtime.definitions import engine_connectors
from streamwright.core.sdk.contract import ConnectorDefinition

from streamwright.mcp.connectors import (
    get_connector_contract,
    get_connector_guide,
    is_valid_connector_name,
    list_connectors,
)
from streamwright.mcp.engines import (
    EngineDescriptor,
    EngineError,
    EngineRegistry,
    discover_engines,
    source_engine,
    split_sections,
)
from streamwright.mcp.server import MAX_RESULT_CHARS

CATALOG = MappingProxyType({
    "alpha": {"title": "Alpha", "family": "demo", "summary": "an installed one",
              "install": {"pip": "streamwright-alpha"}},
    "beta": {"title": "Beta", "family": "demo", "summary": "not installed", "install": {"git": "git+https://example.invalid/beta"}},
})


def fake_engine(describe=None):
    base = source_engine()
    known = {"alpha", "gamma", "builtin"}             # an engine describes only what it has: none for other names
    return EngineDescriptor(kind="FakeJob", key="fake", title="fake", schemas={}, guide=None, validate=base.validate,
                            describe_connector=describe or (lambda name: {"name": name} if name in known else None))


@pytest.fixture
def registry():
    alpha = {"name": "alpha", "distribution": "streamwright-alpha", "version": "1.0"}
    gamma = {"name": "gamma", "distribution": "streamwright-gamma", "version": "2.0"}
    by_engine = {"source": [alpha], "fake": [alpha, gamma]}   # the engines each connector definition has adapters for
    with patch("streamwright.mcp.engines.engine_connectors", side_effect=lambda engine: by_engine.get(engine, [])):
        yield EngineRegistry([source_engine(), fake_engine()])


def test_installed_connectors_list_the_engines_their_definitions_name(registry):
    listed = {item["name"]: item for item in list_connectors(registry)}

    assert listed["alpha"]["engines"] == ["source", "FakeJob"]
    assert listed["gamma"]["engines"] == ["FakeJob"] and listed["gamma"]["distribution"] == "streamwright-gamma"


def test_engine_filter(registry):
    assert [item["name"] for item in list_connectors(registry, engine="source")] == ["alpha"]
    with pytest.raises(ToolError, match="Unknown engine"):
        list_connectors(registry, engine="nope")


def test_the_catalog_adds_install_hints_for_connectors_that_are_not_installed(registry):
    with patch("streamwright.core.catalog.connectors", return_value=CATALOG):
        listed = {item["name"]: item for item in list_connectors(registry, include_hub=True)}

    assert listed["alpha"]["installed"] is True and listed["alpha"]["title"] == "Alpha"
    assert listed["beta"]["installed"] is False
    assert listed["beta"]["install_command"] == "streamwright connectors install beta"
    assert listed["beta"]["install"] == {"git": "git+https://example.invalid/beta"}
    assert "streamwright[spark]" not in repr(listed)


def test_contract_comes_from_each_engine_that_has_the_connector(registry):
    contract = get_connector_contract(registry, "gamma")

    assert contract["name"] == "gamma" and contract["installed"] is True
    assert contract["engines"] == {"FakeJob": {}}           # one engine: everything it declares is shared


def test_contract_for_an_engine_without_an_adapter(registry):
    contract = get_connector_contract(registry, "gamma", engine="source")

    assert contract["installed"] is True and contract["engines"] == {}
    assert "supports: FakeJob" in contract["message"]


def test_a_provider_built_into_an_engine_is_described_not_installed(registry):
    with patch("streamwright.core.catalog.connectors") as fetch:
        contract = get_connector_contract(registry, "builtin")

    assert contract["built_in"] is True and contract["installed"] is True and "install_command" not in contract
    assert "built into FakeJob" in contract["message"]
    fetch.assert_not_called()                        # no hub lookup for what the engine has


def test_duckdb_jobs_describe_their_response_and_duckdb_providers():
    registry = discover_engines()
    if registry.get("DuckDBJob") is None:
        pytest.skip("the DuckDBJob engine is not installed")
    for name in ("response", "duckdb"):
        contract = get_connector_contract(registry, name, engine="DuckDBJob")
        assert contract["built_in"] is True and "install_command" not in contract


def test_contract_for_a_missing_connector_uses_the_catalog(registry):
    with patch("streamwright.core.catalog.connectors", return_value=CATALOG):
        contract = get_connector_contract(registry, "beta")

    assert contract["installed"] is False
    assert contract["install_command"] == "streamwright connectors install beta"
    assert contract["install"] == {"git": "git+https://example.invalid/beta"}


def test_contract_for_a_missing_connector_survives_an_unreachable_catalog(registry):
    with patch("streamwright.core.catalog.connectors", side_effect=RuntimeError("hub unreachable")):
        contract = get_connector_contract(registry, "beta")

    assert contract["catalog_error"] == "hub unreachable"
    assert contract["install_command"] == "streamwright connectors install beta"


@pytest.mark.parametrize("name", ["../../evil/repo/main/x", "A", "a b", "a/b", "", "1abc", "a" * 64, "a.yaml", "a?b=c"])
def test_invalid_connector_names_are_rejected_before_any_lookup(registry, name):
    assert not is_valid_connector_name(name)
    with patch("streamwright.core.catalog.connectors") as fetch, pytest.raises(ToolError):
        get_connector_contract(registry, name)
    fetch.assert_not_called()


@pytest.mark.parametrize("name", ["postgres", "google_ads", "a", "s3"])
def test_valid_connector_names_are_accepted(name):
    assert is_valid_connector_name(name)


def test_real_installed_connectors_through_the_protocol(call):
    contract = call("get_connector_contract", name="postgres")

    assert contract["installed"] is True
    assert {**contract, **contract["engines"]["DuckDBJob"]}["secret_keys"] == ["dsn", "password"]
    listed = {item["name"]: item for item in call("list_connectors")}
    assert {"source", "DuckDBJob"} <= set(listed["postgres"]["engines"])
    # contract v1.2 §6a: a job engine reaches any source connector through a call step, shown as `call` reach
    assert "DuckDBJob" in listed["mongodb"]["engines"]
    assert listed["mongodb"]["reach"]["DuckDBJob"] == "call"      # mongodb has no native duckdb adapter


def test_an_installed_connector_guide_is_paged_by_section(call):
    sections = call("get_connector_guide", name="postgres")["sections"]
    assert "Connection" in sections and "Operations" in sections
    assert call("get_connector_contract", name="postgres")["guide_sections"] == sections
    connection = call("get_connector_guide", name="postgres", section="connection")
    assert connection["section"] == "Connection" and "`host`" in connection["text"]
    assert call("get_connector_contract", name="postgres")["driver"]["modules"] == ["psycopg", "psycopg2"]


def test_a_guide_section_includes_its_subsections():
    text = "# T\n\n## Connection\n\n### Keys\n\nk\n\n### Auth\n\na\n\n## Engines\n\ne\n"
    sections = split_sections(text)
    assert list(sections) == ["Connection", "Keys", "Auth", "Engines"]
    assert sections["Connection"] == "## Connection\n\n### Keys\n\nk\n\n### Auth\n\na"
    assert sections["Keys"] == "### Keys\n\nk"


def test_a_guide_needs_an_installed_connector():
    with pytest.raises(EngineError, match=r"not an installed connector.*built in.*install"):
        get_connector_guide("no_such_connector")


def test_a_type_of_an_sdk_connector_is_described_and_a_rest_connector_points_to_its_guide(call, monkeypatch):
    sdk = ConnectorDefinition("typed_sdk", "Typed SDK", "test", connection=(), operations=(), adapters={},
                              describe_type="typed_sdk_library:describe_type")
    components.register(sdk)
    monkeypatch.setattr(components, "describe_type", lambda name, type_name: {
        "kind": "enum", "values": ["Daily", "Summary"], "connector": name, "name": type_name}
        if type_name == "ReportAggregation" else None)
    try:
        assert call("describe_connector_type", name="typed_sdk", type_name="ReportAggregation") == {
            "found": True, "kind": "enum", "values": ["Daily", "Summary"], "connector": "typed_sdk",
            "name": "ReportAggregation"}
        missing = call("describe_connector_type", name="typed_sdk", type_name="reportaggregation")
        assert missing["found"] is False and "case-sensitive" in missing["hint"]
    finally:
        components.unregister("typed_sdk")
    rest = call("describe_connector_type", name="postgres", type_name="Anything")
    assert rest["found"] is False and "get_connector_guide('postgres')" in rest["hint"]
    with pytest.raises(ToolError, match="Invalid type name"):
        call("describe_connector_type", name="postgres", type_name="../x")


INSTALLED = sorted(components.available())


@pytest.fixture(scope="module")
def real_registry():
    """The installed engines, with the connector lists read once (core reads its entry points on every call)."""
    cached = functools.lru_cache(maxsize=None)(engine_connectors)
    with patch("streamwright.mcp.engines.engine_connectors", side_effect=cached):
        yield discover_engines()


def _operations(contract):
    return [*contract.get("operations", []), *(op for entry in contract["engines"].values()
                                               for op in entry.get("operations", []))]


@pytest.mark.parametrize("name", INSTALLED)
def test_a_default_contract_is_small_and_says_each_thing_once(call, real_registry, name):
    contract = call("get_connector_contract", name=name)

    assert len(json.dumps(contract)) <= MAX_RESULT_CHARS and "truncated" not in contract
    assert "operation=" in contract["operation_hint"]
    for entry in contract["engines"].values():
        assert "operations" not in entry or "operations" not in contract
        assert not [key for key, value in entry.items() if key in contract and contract[key] == value]
    for operation in _operations(contract):
        assert {"name", "arguments", "required"} <= set(operation) and set(operation["required"]) <= set(
            operation["arguments"])


@pytest.mark.parametrize("name", INSTALLED)
def test_every_summarised_operation_is_available_in_full(real_registry, name):
    summary = get_connector_contract(real_registry, name)
    names = [operation["name"] for operation in _operations(summary)]

    for operation in _operations(summary):
        full = get_connector_contract(real_registry, name, operation=operation["name"].upper())["operation"]
        assert full["name"] == operation["name"]
        assert [argument["name"] for argument in full.get("arguments", [])] == operation["arguments"]
    with pytest.raises(EngineError, match=r"has no operation 'no\.such_operation'; operations: ") as error:
        get_connector_contract(real_registry, name, operation="no.such_operation")
    assert all(item in str(error.value) for item in names)


def test_the_engine_filter_keeps_one_engine_of_the_contract(real_registry):
    name = INSTALLED[0]
    kinds = list(get_connector_contract(real_registry, name)["engines"])

    assert list(get_connector_contract(real_registry, name, engine=kinds[-1])["engines"]) == [kinds[-1]]
