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

"""
The engines the MCP server can describe and validate, discovered from installed plug-ins.

An engine is `source` (core's own) or a job kind registered in the `streamwright.job_kinds` entry-point group, whose
entry point is a `streamwright.core.jobs.engine.JobEngine` object: the server uses only that protocol.
"""

import inspect
import os
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from mcp.server.mcpserver.exceptions import ResourceError, ToolError
from streamwright.core.jobs.engine import JobEngine, engine_name, load_job_engine
from streamwright.core.runtime import components, plugins
from streamwright.core.runtime.definitions import engine_connectors
from streamwright.core.service_configs import service_config_of, service_configs
from streamwright.core.validation import Issue
from streamwright.core.validation import schema as source_schema
from streamwright.core.validation.engine import check_components, is_valid, validate_source, validate_text

from streamwright.mcp.report import Report

SOURCE_KIND = "source"
_HEADING = re.compile(r"^(#{2,3}) +(.+?) *$", re.MULTILINE)


class EngineError(ToolError, ResourceError):
    """A request names an engine, schema or guide section that is not available (the message reaches the client)."""


@dataclass(frozen=True)
class EngineDescriptor:
    """What every tool and resource needs from one engine; the only per-engine code path of the server."""

    kind: str
    key: str
    title: str
    schemas: Mapping[str, Callable[[], dict[str, Any]]]
    guide: Callable[[str | None], dict[str, Any]]
    validate: Callable[..., Report]
    describe_connector: Callable[[str], dict[str, Any] | None]

    def connectors(self) -> list[dict[str, Any]]:
        """Name, distribution and version of the installed connectors with an adapter for this engine (their
        definitions say so; only the connectors' specs are imported)."""
        return engine_connectors(self.key)


@dataclass(frozen=True)
class ServiceDescriptor:
    """The file of a long-running command (serve.yaml, console.yaml) as tools need it: schema, guide and checks."""

    kind: str                                             # the command: serve, console
    file: str                                             # serve.yaml
    title: str
    schemas: Mapping[str, Callable[[], dict[str, Any]]]
    guide: Callable[[str | None], dict[str, Any]]
    validate: Callable[..., list[Issue]]                  # (path=None, *, text=None)
    file_in: Callable[[str], str | None]                  # a path -> the file it names (a folder: its serve.yaml)


class EngineRegistry:
    """The descriptors of the installed engines, by kind, the engines that could not be loaded, and the service
    configs."""

    def __init__(self, engines: list[EngineDescriptor], problems: dict[str, str] | None = None,
                 services: list[ServiceDescriptor] | None = None):
        self._engines = {engine.kind: engine for engine in engines}
        self.problems = dict(problems or {})
        self.services = list(services or [])

    def __iter__(self) -> Iterator[EngineDescriptor]:
        return iter(self._engines.values())

    def kinds(self) -> list[str]:
        return list(self._engines)

    def job_engines(self) -> list[EngineDescriptor]:
        return [engine for engine in self if engine.kind != SOURCE_KIND]

    def get(self, kind: str) -> EngineDescriptor | None:
        return self._engines.get(kind)

    def find(self, name: str) -> EngineDescriptor | None:
        """The engine named by its kind (`DuckDBJob`) or key (`duckdb`), ignoring case."""
        wanted = (name or "").strip().lower()
        for engine in self:
            if wanted in (engine.kind.lower(), engine.key):
                return engine
        return None

    def find_schema(self, name: str) -> tuple[EngineDescriptor | ServiceDescriptor, str] | None:
        """The engine (or service config) and schema name for `name`: an engine, a schema such as `stream`, or a
        service config such as `console`."""
        wanted = (name or "").strip().lower()
        for engine in self:
            if wanted in (engine.kind.lower(), engine.key):
                return engine, next(iter(engine.schemas))
            if wanted in engine.schemas:
                return engine, wanted
        service = self.find_service(name)
        return (service, service.kind) if service else None

    def find_service(self, name: str) -> ServiceDescriptor | None:
        """The service config named by its command (`console`) or file (`console.yaml`), ignoring case."""
        wanted = (name or "").strip().lower()
        return next((service for service in self.services if wanted in (service.kind, service.file)), None)

    def service_of(self, data: Any) -> ServiceDescriptor | None:
        """The service config a YAML document declares with its `kind:` (serve, console), or None."""
        found = service_config_of(data) if self.services else None
        return self.find_service(found.name) if found else None


def split_sections(text: str) -> dict[str, str]:
    """A markdown document by heading: {heading: text of the section}; a `##` section includes its `###` ones."""
    matches = list(_HEADING.finditer(text))
    sections = {}
    for position, match in enumerate(matches):
        level = len(match.group(1))
        end = next((later.start() for later in matches[position + 1:] if len(later.group(1)) <= level), len(text))
        sections[match.group(2)] = text[match.start():end].strip()
    return sections


def paged_guide(text: str) -> Callable[[str | None], dict[str, Any]]:
    """A guide(section) over a markdown document: the section titles, or one section found by title."""
    sections = split_sections(text)

    def guide(section: str | None = None) -> dict[str, Any]:
        if not section:
            return {"sections": list(sections)}
        wanted = section.strip().lower()
        titles = [title for title in sections if title.lower() == wanted] or [
            title for title in sections if wanted in title.lower()]
        if titles:
            return {"section": titles[0], "text": sections[titles[0]]}
        raise EngineError(f"unknown guide section '{section}'; sections: {', '.join(sections)}")

    return guide


def _source_report(issues: list[Issue], strict: bool, path: str | None) -> Report:
    subject = {"name": os.path.basename(path.rstrip(os.sep)), "path": path} if path else None
    return Report(SOURCE_KIND, is_valid(issues, strict=strict), issues, subject)


def _validate_source(path=None, content=None, overlays=(), config=None, strict=False) -> Report:
    if overlays or config:
        raise ValueError("a source takes neither overlays nor config values")
    if content is not None:
        return _source_report(validate_text(content, source_check=check_components), strict, None)
    return _source_report(validate_source(path, source_check=check_components), strict, path)


def source_engine() -> EngineDescriptor:
    return EngineDescriptor(
        kind=SOURCE_KIND,
        key=SOURCE_KIND,
        title="Source (kind: source): source.yaml and streams/*.yaml, run by the source engine",
        schemas={"source": source_schema.json_schema, "stream": source_schema.stream_json_schema},
        guide=paged_guide(inspect.getdoc(source_schema) or ""),
        validate=_validate_source,
        describe_connector=components.describe,
    )


def _job_subject(job: Mapping[str, Any] | None, path: str | None) -> dict[str, Any] | None:
    if job is None:
        return {"path": path} if path else None
    steps, outputs, connections = job.get("steps"), job.get("outputs"), job.get("connections")
    subject = {
        "name": job.get("name"),
        "kind": job.get("kind"),
        "step_count": len(steps) if isinstance(steps, list) else 0,
        "output_count": len(outputs) if isinstance(outputs, list) else 0,
        "connection_count": len(connections) if isinstance(connections, dict) else 0,
    }
    if path:
        subject["path"] = path
    return subject


def _job_report(kind: str, result: Any, path: str | None) -> Report:
    return Report(kind, result.valid, list(result.issues), _job_subject(result.job, path), result.plan)


def job_engine(engine: JobEngine) -> EngineDescriptor:
    kind = engine.kind
    key = engine_name(kind)

    def validate(path=None, content=None, overlays=(), config=None, strict=False) -> Report:
        if content is not None:
            result = engine.validate_job_text(content, overlays=overlays, config=config, strict=strict)
        else:
            result = engine.validate_job(path, overlays=overlays, config=config, strict=strict)
        return _job_report(kind, result, path)

    def describe_connector(name: str) -> dict[str, Any] | None:
        description = engine.describe_connector(name)
        return None if description is None else {"name": name, "kind": "connector", "engine": kind, **description}

    return EngineDescriptor(
        kind=kind,
        key=key,
        title=f"{kind}: a job manifest run by the {key} engine",
        schemas={key: engine.json_schema},
        guide=paged_guide(engine.guide()),
        validate=validate,
        describe_connector=describe_connector,
    )


def discover_services(configs=None) -> list[ServiceDescriptor]:
    """serve.yaml, and the files of installed plug-ins (streamwright-console's console.yaml), as core describes and
    checks them (`configs`: core's ServiceConfigs to describe, default all)."""
    return [ServiceDescriptor(kind=config.name, file=config.file, title=config.title,
                              schemas={config.name: config.json_schema}, guide=paged_guide(config.guide()),
                              validate=config.validate, file_in=config.file_in)
            for config in (service_configs() if configs is None else configs)]


def discover_engines(entry_points=None) -> EngineRegistry:
    """The `source` engine and one engine per installed job kind (a kind that cannot be loaded is a problem), and
    the service configs."""
    engines, problems = [source_engine()], {}
    for entry in plugins.discover(plugins.JOB_KINDS, entry_points=entry_points):
        kind = entry["name"]
        try:
            engines.append(job_engine(load_job_engine(kind, entry_points=entry_points)))
        except plugins.PluginError as exc:
            problems[kind] = str(exc)
    return EngineRegistry(engines, problems, discover_services())
