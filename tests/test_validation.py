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

import asyncio
import shutil

import pytest
from conftest import SAMPLE_SOURCE, needs_console
from mcp.server.mcpserver.exceptions import ToolError
from streamwright.core.validation import Issue

from streamwright.mcp.engines import SOURCE_KIND, EngineRegistry, source_engine
from streamwright.mcp.server import server
from streamwright.mcp.validation import validate_source_config
from streamwright.mcp.workspace import ROOTS_ENV

DUCKDB_JOB = """
kind: DuckDBJob
name: mcp_test_pipeline
connections:
  target_dw:
    provider: duckdb
    path: ":memory:"
steps:
  - name: base_step
    sql: SELECT 1 AS id, 'test' AS name
    materialize: table
outputs:
  - name: out_table
    connection: target_dw
    step: base_step
    table: my_target
    mode: overwrite
"""

SECRET_JOB = """
kind: DuckDBJob
name: secret_pipeline
spec:
  secrets:
    {declared}
connections:
  warehouse:
    provider: postgres
    host: db.example.com
    database: app
    user: reader
    password: "{{{{ secrets.api_token }}}}"
steps:
  - name: base_step
    connection: warehouse
    read: table
    table: public.orders
outputs:
  - name: out_table
    connection: warehouse
    step: base_step
    table: my_target
    mode: overwrite
"""


def test_valid_source_through_the_protocol(call):
    result = call("validate_source_config", source_dir=SAMPLE_SOURCE)

    assert result["valid"] is True
    assert result["kind"] == SOURCE_KIND
    assert result["error_count"] == 0 and result["errors"] == []


def test_missing_source_is_an_issue(call, tmp_path):
    result = call("validate_source_config", source_dir=str(tmp_path / "nope"))

    assert result["valid"] is False
    assert result["errors"][0]["code"] == "unreadable-file"


def test_source_sql_errors_are_reported_with_the_engine_code(call, tmp_path):
    pipeline = tmp_path / "pipeline"
    shutil.copytree(SAMPLE_SOURCE, pipeline)
    stream = pipeline / "streams" / "orders.yaml"
    stream.write_text(stream.read_text(encoding="utf-8").replace("AS status,",
                                                                 "AS status, no_such_fn(record) AS broken,"),
                      encoding="utf-8")

    result = call("validate_source_config", source_dir=str(pipeline))

    assert result["valid"] is False
    assert any(e["code"] == "sql-check" and "no_such_fn" in e["message"] for e in result["errors"])


def test_strict_ignores_only_connector_not_installed(monkeypatch):
    not_installed = Issue("warning", "connector-not-installed", "connector 'x' is not installed", SAMPLE_SOURCE)
    other_warning = Issue("warning", "yaml-boolean", "'yes' is read as a boolean", SAMPLE_SOURCE)
    issues = []
    monkeypatch.setattr("streamwright.mcp.engines.validate_source", lambda *args, **kwargs: list(issues))
    registry = EngineRegistry([source_engine()])

    issues[:] = [not_installed]
    assert validate_source_config(registry, SAMPLE_SOURCE, strict=True)["valid"] is True
    issues[:] = [not_installed, other_warning]
    assert validate_source_config(registry, SAMPLE_SOURCE)["valid"] is True
    assert validate_source_config(registry, SAMPLE_SOURCE, strict=True)["valid"] is False


def test_source_validation_routes_a_job_manifest_to_its_engine(call, tmp_path):
    job = tmp_path / "job.yaml"
    job.write_text(DUCKDB_JOB, encoding="utf-8")

    result = call("validate_source_config", source_dir=str(job))

    assert result["kind"] == "DuckDBJob"
    assert result["valid"] is True


def test_a_manifest_kind_without_an_engine_is_reported(call, tmp_path):
    job = tmp_path / "job.yaml"
    job.write_text("kind: NoSuchJob\nname: j\n", encoding="utf-8")

    result = call("validate_source_config", source_dir=str(job))

    assert result["valid"] is False
    assert result["errors"][0]["code"] == "unknown-kind"


def test_duckdb_job_content_with_plan(call):
    result = call("validate_duckdb_job", content=DUCKDB_JOB, analyze=True)

    assert result["valid"] is True and result["errors"] == []
    assert result["subject"]["name"] == "mcp_test_pipeline" and result["subject"]["step_count"] == 1
    assert "base_step" in result["plan"] and "out_table" in result["plan"]


def test_the_plan_is_left_out_unless_requested(call):
    assert call("validate_duckdb_job", content=DUCKDB_JOB)["plan"] is None


def test_duckdb_job_problems_are_issues(call):
    result = call("validate_duckdb_job", content="kind: DuckDBJob\nname: missing_fields_pipeline\n")

    assert result["valid"] is False
    assert {"severity", "code", "message", "file", "path", "line", "column"} <= set(result["errors"][0])


@pytest.mark.parametrize("arguments", [{}, {"content": DUCKDB_JOB, "path": "x"}])
def test_exactly_one_of_content_and_path(call, arguments):
    result = call("validate_duckdb_job", **arguments)

    assert result["valid"] is False
    assert result["errors"][0]["code"] == "bad-arguments"


def test_missing_job_path_is_reported(call, tmp_path):
    result = call("validate_duckdb_job", path=str(tmp_path / "missing.yaml"))

    assert result["valid"] is False
    assert result["errors"][0]["code"] == "unreadable"


@pytest.mark.parametrize(("text", "found"), [
    ("kind: serve\nbind: 127.0.0.1:8080\njobs:\n  a: {manifest: a.yaml}\n", "serve.yaml"),
    pytest.param("kind: console\nclients:\n  acme: {stores: {main: {state: {url: 'sqlite:///s.db'}}}}\n",
                 "console.yaml", marks=needs_console),
])
def test_a_serve_or_console_yaml_is_named_not_reported_as_a_broken_job(call, tmp_path, text, found):
    inline = call("validate_duckdb_job", content=text)
    assert [e["code"] for e in inline["errors"]] == ["not-a-job"] and found in inline["errors"][0]["message"]
    config = tmp_path / found
    config.write_text(text, encoding="utf-8")
    on_disk = call("validate_duckdb_job", path=str(config))
    assert [e["code"] for e in on_disk["errors"]] == ["not-a-job"]
    assert "streamwright validate %s" % config in on_disk["errors"][0]["message"]
    assert "validate_%s_config(path=" % found.split(".")[0] in on_disk["errors"][0]["message"]
    assert call("validate_duckdb_job", content=DUCKDB_JOB)["valid"] is True      # a job still validates


CONSOLE_YAML = "kind: console\nclients:\n  acme: {stores: {main: {state: {url: 'sqlite:///s.db'}}}}\n"


@needs_console
def test_source_config_checks_a_serve_or_console_yaml_as_validate_does(call, tmp_path):
    (tmp_path / "job.yaml").write_text(DUCKDB_JOB, encoding="utf-8")
    serve = tmp_path / "serve.yaml"
    serve.write_text("kind: serve\nbind: 127.0.0.1:8080\njobs:\n  a: {manifest: job.yaml}\n", encoding="utf-8")
    console = tmp_path / "console.yaml"
    console.write_text(CONSOLE_YAML + "cors: {allow_origins: ['*']}\n", encoding="utf-8")

    served = call("validate_source_config", source_dir=str(serve))
    assert (served["kind"], served["valid"]) == ("serve.yaml", True), served["errors"]
    checked = call("validate_source_config", source_dir=str(console))
    assert checked["kind"] == "console.yaml" and [e["code"] for e in checked["errors"]] == ["console-config"]
    assert "takes no CORS settings" in checked["errors"][0]["message"]      # not "missing `kind: source`"


@needs_console
def test_source_config_takes_content(call):
    assert call("validate_source_config", content=DUCKDB_JOB)["kind"] == "DuckDBJob"
    console = call("validate_source_config", content=CONSOLE_YAML)
    assert (console["kind"], console["valid"]) == ("console.yaml", True), console["errors"]
    both = call("validate_source_config", source_dir=SAMPLE_SOURCE, content=DUCKDB_JOB)
    assert [e["code"] for e in both["errors"]] == ["bad-arguments"]


@needs_console
def test_the_serve_and_console_tools_check_a_file_or_its_text(call, tmp_path):
    (tmp_path / "job.yaml").write_text(DUCKDB_JOB, encoding="utf-8")
    serve = tmp_path / "serve.yaml"
    serve.write_text("kind: serve\njobs:\n  a: {manifest: job.yaml}\n", encoding="utf-8")
    assert call("validate_serve_config", path=str(serve), strict=True)["valid"] is True

    text = call("validate_serve_config", content=serve.read_text(encoding="utf-8"), strict=True)
    assert text["valid"] is True and [w["code"] for w in text["warnings"]] == ["files-not-read"]   # no folder
    shorthand = call("validate_console_config", content=CONSOLE_YAML.replace("url: 'sqlite:///s.db'", "sqlite: s.db"))
    assert [e["code"] for e in shorthand["errors"]] == ["console-config"]
    assert "url: sqlite:///PATH" in shorthand["errors"][0]["message"]


@needs_console
def test_a_folder_path_is_the_file_in_it(call, tmp_path, monkeypatch):
    (tmp_path / "console").mkdir()
    (tmp_path / "console" / "console.yaml").write_text(CONSOLE_YAML, encoding="utf-8")
    checked = call("validate_console_config", path=str(tmp_path / "console"))
    assert checked["valid"] is True and checked["subject"]["name"] == "console.yaml"
    missing = call("validate_serve_config", path=str(tmp_path / "console"))
    assert [e["code"] for e in missing["errors"]] == ["unreadable-file"]
    assert "has no serve.yaml or serve.yml" in missing["errors"][0]["message"]

    (tmp_path / "root" / "linked").mkdir(parents=True)
    (tmp_path / "root" / "linked" / "console.yaml").symlink_to(tmp_path / "console" / "console.yaml")
    monkeypatch.setenv(ROOTS_ENV, str(tmp_path / "root"))
    refused = call("validate_console_config", path=str(tmp_path / "root" / "linked"))
    assert [e["code"] for e in refused["errors"]] == ["path-not-allowed"]


def test_its_kind_says_what_a_file_is(call):
    result = call("validate_source_config", content="kind: serve\ncors: {origins: ['https://a.example.com']}"
                                                    "\njobs: {}\n")
    assert result["kind"] == "serve.yaml" and [e["code"] for e in result["errors"]] == ["serve-config"]
    kindless = call("validate_serve_config", content="jobs:\n  a: {manifest: job.yaml}\n")
    assert [e["message"] for e in kindless["errors"]] == ["kind: `kind` is required (`kind: serve`)"]


@needs_console
@pytest.mark.parametrize(("tool", "text", "told"), [
    ("validate_console_config", DUCKDB_JOB, "validate_source_config"),
    ("validate_console_config", "kind: serve\njobs:\n  a: {manifest: job.yaml}\n", "validate_serve_config"),
    ("validate_serve_config", CONSOLE_YAML, "validate_console_config"),
    ("validate_console_config", "kind: console\ninclude: [clients/*.yaml]\n", None),
])
def test_a_file_for_another_tool_is_named(call, tool, text, told):
    result = call(tool, content=text)
    codes = [e["code"] for e in result["errors"]]
    assert (codes == ["wrong-tool"] and told in result["errors"][0]["message"]) if told else not codes


@pytest.mark.parametrize("case", [
    pytest.param(("console.yaml", "kind: console\ninclude: [../outside/clients.yaml]\n", "it includes"),
                 marks=needs_console),
    ("serve.yaml", "kind: serve\njobs:\n  a: {manifest: ../outside/job.yaml}\n", "it serves the manifest"),
    ("serve.yaml", "kind: serve\njobs:\n  a: {manifest: job.yaml}\n", "it serves lists the macro file"),
])
@pytest.mark.parametrize("tool", ["validate_source_config", "validate_{}_config"])
def test_a_serve_or_console_yaml_reading_outside_the_roots_is_refused(call, tmp_path, monkeypatch, case, tool):
    name, text, reads = case
    (tmp_path / "root").mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "clients.yaml").write_text(CONSOLE_YAML, encoding="utf-8")
    (tmp_path / "outside" / "job.yaml").write_text(DUCKDB_JOB, encoding="utf-8")
    (tmp_path / "outside" / "macros.sql").write_text("SELECT 'TOPSECRETVALUE';\n", encoding="utf-8")
    (tmp_path / "root" / "job.yaml").write_text(DUCKDB_JOB + "macros: [../outside/macros.sql]\n", encoding="utf-8")
    config = tmp_path / "root" / name
    config.write_text(text, encoding="utf-8")
    monkeypatch.setenv(ROOTS_ENV, str(tmp_path / "root"))

    tool = tool.format(name.split(".")[0])
    result = call(tool, **{"source_dir" if tool == "validate_source_config" else "path": str(config)})

    assert [e["code"] for e in result["errors"]] == ["path-not-allowed"]
    assert reads in result["errors"][0]["message"] and "outside" in result["errors"][0]["message"]
    assert "TOPSECRETVALUE" not in repr(result)


def test_overlays_are_merged(call, tmp_path):
    job = tmp_path / "job.yaml"
    job.write_text(DUCKDB_JOB.replace("name: mcp_test_pipeline", "name: base"), encoding="utf-8")
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text("name: overlaid\n", encoding="utf-8")

    result = call("validate_duckdb_job", path=str(job), overlays=[str(overlay)])

    assert result["subject"]["name"] == "overlaid"


def test_declared_secret_needs_no_value(call):
    result = call("validate_duckdb_job", content=SECRET_JOB.format(declared="api_token: {type: string}"))

    assert result["valid"] is True, result["errors"]


def test_undeclared_secret_is_reported(call):
    result = call("validate_duckdb_job", content=SECRET_JOB.format(declared="other_token: {type: string}"))

    assert result["valid"] is False
    assert any("api_token" in e["message"] and "not declared" in e["message"] for e in result["errors"])


@pytest.mark.parametrize("tool", ["validate_duckdb_job", "validate_source_config"])
def test_no_validate_tool_takes_secret_values(tool):
    tools = {t.name: t for t in asyncio.run(server.list_tools())}

    assert "secrets" not in tools[tool].input_schema["properties"]


def test_invalid_tool_arguments_are_rejected_by_the_protocol():
    with pytest.raises(ToolError):
        asyncio.run(server.call_tool("validate_source_config", {"source_dir": ["not", "a", "path"]}))
