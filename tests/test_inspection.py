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

import shutil

import pytest
import yaml
from conftest import SAMPLE_SOURCE
from streamwright.core.config.loader import read_source


def test_stream_plan(call):
    result = call("inspect_stream_transform", source_dir=SAMPLE_SOURCE, stream_name="orders")

    assert result["found"] is True
    assert (result["stream_name"], result["source_name"]) == ("orders", "sample_orders")
    assert result["requests"] == [{"name": "raw_orders", "kind": "http", "spec": {"operation": {"path": "/v1/orders",
                                                                                                "method": "GET"}}}]
    step = result["transform"]["steps"][0]
    assert step["name"] == "clean_orders" and "SELECT record->>'id'" in step["select_sql"]
    assert step["reads"] == [{"name": "raw_orders", "type": "request"}]
    assert [column["name"] for column in step["columns"]] == ["order_id", "status", "total"]
    export = result["exports"][0]
    assert (export["name"], export["step"], export["primary_key"]) == ("orders", "clean_orders", ["order_id"])
    assert export["primary_key_valid"] is True
    assert result["problems"] == []


def test_stream_names_ignore_case(call):
    assert call("inspect_stream_transform", source_dir=SAMPLE_SOURCE, stream_name="ORDERS")["stream_name"] == "orders"


def test_unknown_stream_lists_the_streams(call):
    result = call("inspect_stream_transform", source_dir=SAMPLE_SOURCE, stream_name="unknown_stream_xyz")

    assert result["found"] is False and result["available_streams"] == ["orders"]


def _stream_file(tmp_path, edit):
    pipeline = tmp_path / "pipeline"
    shutil.copytree(SAMPLE_SOURCE, pipeline)
    stream = pipeline / "streams" / "orders.yaml"
    stream.write_text(edit(stream.read_text(encoding="utf-8")), encoding="utf-8")
    return str(pipeline)


def test_ctes_are_not_reported_as_reads(call, tmp_path):
    pipeline = _stream_file(tmp_path, lambda text: text.replace(
        "FROM raw_orders", "FROM (WITH recent AS (SELECT * FROM raw_orders) SELECT * FROM recent) AS r").replace(
        "record->>'id'", "r.record->>'id'").replace("record->>'status'", "r.record->>'status'").replace(
        "record->>'total'", "r.record->>'total'"))

    step = call("inspect_stream_transform", source_dir=pipeline, stream_name="orders")["transform"]["steps"][0]

    assert step["reads"] == [{"name": "raw_orders", "type": "request"}]


def test_a_missing_primary_key_column_is_reported(call, tmp_path):
    pipeline = _stream_file(tmp_path, lambda text: text.replace("primary_key: [order_id]",
                                                                "primary_key: [order_id, nope]"))

    result = call("inspect_stream_transform", source_dir=pipeline, stream_name="orders")

    assert result["exports"][0]["primary_key_missing"] == ["nope"]
    assert any("primary_key 'nope' is not a column" in problem for problem in result["problems"])


def test_sdk_requests_are_not_http(call, tmp_path):
    pipeline = _stream_file(tmp_path, lambda text: text.replace(
        "    operation:\n      path: /v1/orders\n      method: GET",
        "    operation:\n      service: orders\n      method: list"))

    request = call("inspect_stream_transform", source_dir=pipeline, stream_name="orders")["requests"][0]

    assert request["kind"] == "call" and request["spec"] == {"operation": {"service": "orders", "method": "list"}}


def test_a_non_mapping_source_does_not_crash(call, tmp_path):
    (tmp_path / "source.yaml").write_text("- just\n- a list\n", encoding="utf-8")

    assert call("inspect_stream_transform", source_dir=str(tmp_path / "source.yaml"), stream_name="x")["found"] is False


def test_a_source_given_as_text_is_planned_as_its_folder(call):
    text = yaml.safe_dump(read_source(SAMPLE_SOURCE))           # the folder, as one file with its streams inline
    by_text = call("inspect_stream_transform", content=text, stream_name="orders")
    assert by_text == call("inspect_stream_transform", source_dir=SAMPLE_SOURCE, stream_name="orders")


@pytest.mark.parametrize(("arguments", "error"), [
    ({}, "exactly one of 'source_dir' or 'content'"),
    ({"source_dir": SAMPLE_SOURCE, "content": "kind: source\n"}, "exactly one of 'source_dir' or 'content'"),
    ({"content": "kind: stream\nrequests: []\n"}, "a stream is read with its source"),
    ({"content": "streams: [\n"}, "the source text is not valid YAML at line 2"),
])
def test_content_or_source_dir_is_required_and_read_as_a_source(call, arguments, error):
    result = call("inspect_stream_transform", stream_name="orders", **arguments)
    assert result["found"] is False and error in result["error"]

