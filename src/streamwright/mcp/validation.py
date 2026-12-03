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
The validate tools: thin wrappers that confine client-supplied paths to the workspace and call the engine's own
validation, so the verdict is the one `streamwright validate` gives.
"""

import os
from typing import Any

import yaml
from streamwright.core.cli import detect_kind
from streamwright.core.validation.engine import is_valid

from streamwright.mcp.engines import SOURCE_KIND, EngineDescriptor, EngineRegistry, ServiceDescriptor
from streamwright.mcp.report import Report, failure
from streamwright.mcp.workspace import (
    MAX_CONTENT_BYTES,
    WorkspaceError,
    check_content_size,
    confine_includes,
    confine_job,
    confine_manifests,
    confine_source,
    resolve_workspace_path,
)


def validate_source_config(registry: EngineRegistry, source_dir: str | None = None, strict: bool = False,
                           content: str | None = None) -> dict[str, Any]:
    """
    Validates what `streamwright validate` takes: a source folder or file (`source_dir`) or its text (`content`); a
    job manifest is validated by its engine, a serve.yaml or console.yaml by its own checks.
    """
    if (content is None) == (source_dir is None):
        return failure(SOURCE_KIND, "bad-arguments", "Give exactly one of 'source_dir' or 'content'.").to_dict()
    if content is not None:
        return _validate_text(registry, content, strict)
    try:
        path = resolve_workspace_path(source_dir, "source_dir")
        data = _read_mapping(path) if registry.services else None
        service = registry.service_of(data) if data is not None else None
        if service is None:
            confine_source(path)             # before anything is read: what the source's files resolve to
            kind = detect_kind(path) or SOURCE_KIND
            if kind != SOURCE_KIND:          # a job manifest (a file, a folder's job.yaml) its engine reads
                confine_job(path, [], "source_dir")
        else:
            _confine_service(service, path, data, "source_dir")
    except WorkspaceError as exc:
        return failure(SOURCE_KIND, "path-not-allowed", str(exc), source_dir).to_dict()
    if service is not None:
        return _service_report(service, strict, path=path)
    return _engine_validate(registry, kind, path=path, strict=strict)


def validate_service_config(registry: EngineRegistry, service: ServiceDescriptor, content: str | None = None,
                            path: str | None = None, strict: bool = False) -> dict[str, Any]:
    """Validates a serve.yaml or console.yaml (`service`) given as `content` or `path`, as `streamwright validate`."""
    if (content is None) == (path is None):
        return failure(service.file, "bad-arguments", "Give exactly one of 'content' or 'path'.").to_dict()
    try:
        if content is not None:
            check_content_size(content)
            return _wrong_tool(registry, service, _mapping(content), None) or _service_report(
                service, strict, text=content)
        resolved = resolve_workspace_path(path, "path")
        file = service.file_in(resolved)         # a folder: its serve.yaml (core's rule); none: core says so
        if file is None:
            return _service_report(service, strict, path=resolved)
        resolved = resolve_workspace_path(file, "path")         # through a link, it must stay inside the roots
        if os.path.isfile(resolved) and os.path.getsize(resolved) > MAX_CONTENT_BYTES:
            raise WorkspaceError(f"'path': {resolved} is larger than {MAX_CONTENT_BYTES} bytes.")
        data = _read_mapping(resolved)
        wrong = _wrong_tool(registry, service, data, resolved)
        if wrong is not None:
            return wrong
        if data is not None and registry.service_of(data) is service:     # without its kind, nothing more is read
            _confine_service(service, resolved, data, "path")
    except WorkspaceError as exc:
        return failure(service.file, "path-not-allowed", str(exc), path).to_dict()
    return _service_report(service, strict, path=resolved)


def _service_report(service: ServiceDescriptor, strict: bool, *, path: str | None = None,
                    text: str | None = None) -> dict[str, Any]:
    issues = service.validate(path, text=text)
    subject = {"name": os.path.basename(path), "path": path} if path else None
    return Report(service.file, is_valid(issues, strict=strict), issues, subject).to_dict()


def _engine_validate(registry: EngineRegistry, kind: str, **arguments: Any) -> dict[str, Any]:
    engine = registry.get(kind)
    if engine is None:
        installed = ", ".join(registry.kinds())
        message = f"No installed engine runs `kind: {kind}` (installed: {installed})."
        return failure(kind, "unknown-kind", message, arguments.get("path")).to_dict()
    return engine.validate(**arguments).to_dict()


def _validate_text(registry: EngineRegistry, content: str, strict: bool) -> dict[str, Any]:
    """A source's text by the source engine, a job manifest's by its engine, a serve.yaml's or console.yaml's by its
    own checks."""
    try:
        check_content_size(content)
    except WorkspaceError as exc:
        return failure(SOURCE_KIND, "path-not-allowed", str(exc)).to_dict()
    data = _mapping(content)
    service = registry.service_of(data) if data is not None else None
    if service is not None:
        return _service_report(service, strict, text=content)
    kind = data.get("kind") if data is not None and isinstance(data.get("kind"), str) else None
    return _engine_validate(registry, kind or SOURCE_KIND, content=content, strict=strict)   # as detect_kind


def _mapping(text: str) -> dict | None:
    """The YAML text's mapping, or None (not YAML, or not a mapping: the checks report it)."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    return data if isinstance(data, dict) else None


def _read_mapping(path: str) -> dict | None:
    """The mapping of the YAML file at `path`, or None (no such file, too large to read here, not a mapping)."""
    if not os.path.isfile(path) or os.path.getsize(path) > MAX_CONTENT_BYTES:
        return None
    with open(path, encoding="utf-8", errors="replace") as stream:
        return _mapping(stream.read())


def _confine_service(service: ServiceDescriptor, path: str, data: dict, parameter: str) -> None:
    """
    Checks that what the check of a serve.yaml or console.yaml at `path` reads resolves inside the roots: the files
    it includes and, for a serve.yaml, the manifests of its jobs (listed only once the files are confined).

    Raises:
        WorkspaceError: naming the first file that resolves outside the roots.
    """
    confine_includes(path, data, parameter)
    if service.kind == "serve":
        confine_manifests(path, data, parameter)


def _wrong_tool(registry: EngineRegistry, service: ServiceDescriptor, data: dict | None,
                file: str | None) -> dict[str, Any] | None:
    """A report that says the YAML's `kind` is another file's and which tool checks it, or None (without a kind,
    the service's own check says it is required)."""
    kind = data.get("kind") if data is not None else None
    if not isinstance(kind, str) or kind == service.kind:
        return None
    found = registry.find_service(kind)
    what, tool = (found.file, f"validate_{found.kind}_config") if found else (
        f"`kind: {kind}` file", "validate_source_config, which validates every kind")
    return failure(service.file, "wrong-tool", f"This is a {what}, not a {service.file}: check it with {tool}.",
                   file).to_dict()


def _not_a_job(registry: EngineRegistry, kind: str, text: str, file: str | None) -> dict[str, Any] | None:
    """A report that says the YAML is a serve.yaml or console.yaml and how to check it, instead of job errors."""
    data = _mapping(text)
    found = registry.service_of(data) if data is not None else None
    if found is None:
        return None
    argument = f"path='{file}'" if file else "content=..."
    return failure(kind, "not-a-job", f"This is a {found.file}, not a {kind} manifest: check it with "
                   f"validate_{found.kind}_config({argument}) or `streamwright validate {file or found.file}` (both "
                   "also check the files it names).", file).to_dict()


def validate_job(
    registry: EngineRegistry,
    engine: EngineDescriptor,
    content: str | None = None,
    path: str | None = None,
    *,
    config: dict[str, Any] | None = None,
    overlays: list[str] | None = None,
    strict: bool = False,
    analyze: bool = False,
) -> dict[str, Any]:
    """Validates a job manifest given as `content` or `path`; the plan is reported only when `analyze`."""
    if (content is None) == (path is None):
        return failure(engine.kind, "bad-arguments", "Give exactly one of 'content' or 'path'.").to_dict()
    try:
        resolved = resolve_workspace_path(path, "path") if path is not None else None
        resolved_overlays = [resolve_workspace_path(overlay, "overlays") for overlay in overlays or []]
        if content is not None:
            check_content_size(content)
        else:
            confine_job(resolved, resolved_overlays)     # before validation reads its macro files
    except WorkspaceError as exc:
        return failure(engine.kind, "path-not-allowed", str(exc)).to_dict()
    if content is not None:
        service = _not_a_job(registry, engine.kind, content, None)
    elif os.path.isfile(resolved) and os.path.getsize(resolved) <= MAX_CONTENT_BYTES:
        with open(resolved, encoding="utf-8", errors="replace") as stream:
            service = _not_a_job(registry, engine.kind, stream.read(), resolved)
    else:
        service = None
    if service is not None:
        return service
    report: Report = engine.validate(path=resolved, content=content, overlays=resolved_overlays, config=config,
                                     strict=strict)
    if not analyze:
        report.plan = None
    return report.to_dict()
