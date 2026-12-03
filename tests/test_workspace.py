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

import os
from unittest.mock import patch

import pytest

from streamwright.mcp.workspace import (
    MAX_CONTENT_BYTES,
    ROOTS_ENV,
    WorkspaceError,
    allowed_roots,
    resolve_workspace_path,
)

JOB = "kind: DuckDBJob\nname: j\n"


@pytest.fixture
def outside_credentials(tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    credentials = outside / "credentials"
    credentials.write_text("aws_secret_access_key: TOPSECRETVALUE\n", encoding="utf-8")
    return credentials


def test_roots_default_to_working_directory(monkeypatch, tmp_path):
    monkeypatch.delenv(ROOTS_ENV)
    monkeypatch.chdir(tmp_path)
    assert allowed_roots() == [os.path.realpath(tmp_path)]


def test_roots_are_pathsep_separated(monkeypatch, tmp_path):
    monkeypatch.setenv(ROOTS_ENV, os.pathsep.join([str(tmp_path / "a"), str(tmp_path / "b")]))
    assert allowed_roots() == [os.path.realpath(tmp_path / "a"), os.path.realpath(tmp_path / "b")]


def test_path_outside_roots_is_rejected_without_being_read(call, job_tools, outside_credentials):
    with patch("builtins.open") as opened:
        results = [call("validate_source_config", source_dir=str(outside_credentials)),
                   call("inspect_stream_transform", source_dir=str(outside_credentials), stream_name="orders")]
        results += [call(tool, path=str(outside_credentials)) for tool in job_tools]
    for result in results:
        assert "outside the allowed workspace roots" in repr(result)
        assert "TOPSECRETVALUE" not in repr(result)
    opened.assert_not_called()


def test_overlay_outside_roots_is_rejected(call, job_tools, tmp_path, outside_credentials):
    job = tmp_path / "job.yaml"
    job.write_text(JOB, encoding="utf-8")

    for tool in job_tools:
        result = call(tool, path=str(job), overlays=[str(outside_credentials)])
        assert result["valid"] is False
        assert "'overlays' is outside the allowed workspace roots" in result["errors"][0]["message"]


def test_parent_traversal_is_rejected(tmp_path):
    with pytest.raises(WorkspaceError):
        resolve_workspace_path(str(tmp_path / ".." / "elsewhere"))


def test_symlink_escape_is_rejected(call, tmp_path, outside_credentials):
    link = tmp_path / "link"
    link.symlink_to(outside_credentials.parent)

    result = call("validate_duckdb_job", path=str(link / "credentials"))

    assert result["valid"] is False
    message = result["errors"][0]["message"]
    assert "outside the allowed workspace roots: " in message and os.path.realpath(tmp_path) in message
    assert "`content`" in message


@pytest.mark.parametrize("uri", ["s3://bucket/job.yaml", "http://example.com/job.yaml", "file:///etc/passwd"])
def test_uri_paths_are_rejected(call, job_tools, uri):
    for tool in job_tools:
        result = call(tool, path=uri)
        assert result["valid"] is False
        assert "not a URI" in result["errors"][0]["message"]
    assert "not a URI" in call("validate_source_config", source_dir=uri)["errors"][0]["message"]


def test_oversized_content_is_rejected(call, job_tools):
    for tool in job_tools:
        result = call(tool, content="x" * (MAX_CONTENT_BYTES + 1))
        assert result["valid"] is False
        assert "larger than" in result["errors"][0]["message"]


def test_yaml_error_does_not_echo_file_content(call, tmp_path):
    job = tmp_path / "job.yaml"
    job.write_text("name: j\npassword: [TOPSECRETVALUE\nother: 1\n", encoding="utf-8")

    result = call("validate_duckdb_job", path=str(job))

    assert result["valid"] is False
    assert "TOPSECRETVALUE" not in repr(result)


def test_yaml_error_in_overlay_does_not_echo_file_content(call, tmp_path):
    job = tmp_path / "job.yaml"
    job.write_text(JOB, encoding="utf-8")
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text("password: [TOPSECRETVALUE\nother: 1\n", encoding="utf-8")

    result = call("validate_duckdb_job", path=str(job), overlays=[str(overlay)])

    assert result["valid"] is False
    assert "TOPSECRETVALUE" not in repr(result)


def test_source_yaml_error_does_not_echo_file_content(call, tmp_path):
    (tmp_path / "source.yaml").write_text("name: s\npassword: [TOPSECRETVALUE\nother: 1\n", encoding="utf-8")

    assert "TOPSECRETVALUE" not in repr(call("validate_source_config", source_dir=str(tmp_path)))
    assert "TOPSECRETVALUE" not in repr(call("inspect_stream_transform", source_dir=str(tmp_path),
                                             stream_name="orders"))


def _source_folder(folder):
    (folder / "streams").mkdir(parents=True)
    (folder / "source.yaml").write_text("name: s\n", encoding="utf-8")
    return folder


def test_a_symlinked_stream_file_outside_the_roots_is_refused(call, tmp_path, outside_credentials):
    source = _source_folder(tmp_path / "src")
    (source / "streams" / "orders.yaml").symlink_to(outside_credentials)
    for result in (call("validate_source_config", source_dir=str(source)),
                   call("inspect_stream_transform", source_dir=str(source), stream_name="orders")):
        assert "orders.yaml, which resolves outside the allowed workspace roots" in repr(result)
        assert "TOPSECRETVALUE" not in repr(result) and str(outside_credentials) not in repr(result)


def test_a_streams_root_does_not_reach_its_parents_source_yaml(call, monkeypatch, tmp_path):
    source = _source_folder(tmp_path / "src")
    (source / "streams" / "orders.yaml").write_text("name: orders\n", encoding="utf-8")
    monkeypatch.setenv(ROOTS_ENV, str(source / "streams"))
    for result in (call("validate_source_config", source_dir=str(source / "streams")),
                   call("inspect_stream_transform", source_dir=str(source / "streams"), stream_name="orders")):
        assert "which resolves outside the allowed workspace roots" in repr(result)


def test_a_macro_file_outside_the_roots_is_refused(call, job_tools, tmp_path, outside_credentials):
    source = _source_folder(tmp_path / "src")
    (source / "source.yaml").write_text("name: s\nmacros: [%s]\n" % outside_credentials, encoding="utf-8")
    (source / "streams" / "orders.yaml").write_text("name: orders\n", encoding="utf-8")
    job = tmp_path / "job.yaml"
    job.write_text(JOB + "macros: [%s]\n" % os.path.relpath(outside_credentials, tmp_path), encoding="utf-8")
    results = [call("validate_source_config", source_dir=str(source)),
               call("inspect_stream_transform", source_dir=str(source), stream_name="orders"),
               call("validate_source_config", source_dir=str(job))]
    results += [call(tool, path=str(job)) for tool in job_tools]
    for result in results:
        assert "it lists the macro file" in repr(result) and "outside the allowed workspace roots" in repr(result)
        assert "TOPSECRETVALUE" not in repr(result)


@pytest.mark.parametrize(("target", "manifest"), [("jobs", "jobs/job.yaml"),          # a folder holding job.yaml
                                                  ("src/streams/orders.yaml", "src/streams/orders.yaml"),
                                                  ("src", "src/job.yaml")])           # detect_kind reads it first
def test_source_config_confines_the_macros_of_a_job_its_kind_names(call, tmp_path, outside_credentials, target,
                                                                   manifest):
    _source_folder(tmp_path / "src")
    (tmp_path / "jobs").mkdir()
    manifest = tmp_path / manifest
    manifest.write_text(JOB + "macros: [%s]\n" % os.path.relpath(outside_credentials, manifest.parent),
                        encoding="utf-8")

    result = call("validate_source_config", source_dir=str(tmp_path / target))

    assert [e["code"] for e in result["errors"]] == ["path-not-allowed"]
    assert "it lists the macro file" in result["errors"][0]["message"]
    assert "TOPSECRETVALUE" not in repr(result)


def test_a_job_folder_whose_job_yaml_leads_outside_the_roots_is_refused(call, job_tools, tmp_path,
                                                                        outside_credentials):
    outside_job = outside_credentials.parent / "job.yaml"
    outside_job.write_text(JOB + "TOPSECRETVALUE: 1\n", encoding="utf-8")
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs" / "job.yaml").symlink_to(outside_job)

    results = [call("validate_source_config", source_dir=str(tmp_path / "jobs"))]
    results += [call(tool, path=str(tmp_path / "jobs")) for tool in job_tools]
    for result in results:
        assert "job.yaml, which resolves outside the allowed workspace roots" in repr(result)
        assert "TOPSECRETVALUE" not in repr(result)


def test_a_macro_file_is_confined_where_core_opens_it(call, job_tools, tmp_path, outside_credentials):
    source = _source_folder(tmp_path / "src")
    (tmp_path / "deep" / "dir").mkdir(parents=True)
    (source / "link").symlink_to(tmp_path / "deep" / "dir")
    (source / "m.sql").symlink_to(outside_credentials)          # link/../m.sql opens src/m.sql, not deep/m.sql
    (source / "source.yaml").write_text("name: s\nmacros: [link/../m.sql]\n", encoding="utf-8")
    (source / "streams" / "orders.yaml").write_text("name: orders\n", encoding="utf-8")
    job = tmp_path / "job.yaml"
    job.write_text(JOB + "macros: [src/link/../m.sql]\n", encoding="utf-8")
    results = [call("validate_source_config", source_dir=str(source)),
               call("inspect_stream_transform", source_dir=str(source), stream_name="orders")]
    results += [call(tool, path=str(job)) for tool in job_tools]
    for result in results:
        assert "it lists the macro file %s" % (source / "m.sql") in repr(result)
        assert "TOPSECRETVALUE" not in repr(result)


def test_a_macro_path_through_a_link_leading_outside_is_not_refused(call, tmp_path, outside_credentials):
    (tmp_path / "out").symlink_to(outside_credentials.parent)
    (tmp_path / "m.sql").write_text("CREATE MACRO plus_one(x) AS x + 1;\n", encoding="utf-8")
    job = tmp_path / "job.yaml"
    job.write_text(JOB + "macros: [out/../m.sql]\n", encoding="utf-8")       # opens tmp_path/m.sql

    result = call("validate_duckdb_job", path=str(job))

    assert "path-not-allowed" not in [e["code"] for e in result["errors"]]


def test_a_source_given_as_content_reads_no_macro_file(call, outside_credentials):
    content = "kind: source\nname: s\nmacros: [%s]\nstreams: []\n" % outside_credentials
    result = call("inspect_stream_transform", content=content, stream_name="orders")
    assert result == {"found": False, "error": "A source given as 'content' has no folder to read its macro files "
                                               "from: give 'source_dir'."}
    assert "TOPSECRETVALUE" not in repr(call("validate_source_config", content=content))
