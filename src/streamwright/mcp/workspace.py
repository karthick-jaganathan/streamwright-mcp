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
Workspace confinement for tools that read files named by an MCP client.

A client controls every path and content argument, so paths must stay inside the allowed
workspace roots.
"""

import os
import re

import yaml
from streamwright.core.config.loader import SourceFilesError, find_source
from streamwright.core.config.reader import load_yaml
from streamwright.core.http_service.config_files import included_files
from streamwright.core.jobs.fields import check_field
from streamwright.core.jobs.manifest import MANIFEST_FILE_NAMES, JobError, load_job, manifest_directory
from streamwright.core.serve.config import SERVE_FIELD
from streamwright.core.serve.entries import job_entries

ROOTS_ENV = "STREAMWRIGHT_MCP_ROOTS"
MAX_CONTENT_BYTES = 5 * 1024 * 1024  # the core job loader's limit

_URI_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:/")


class WorkspaceError(ValueError):
    """A path or content argument is outside what the server may read."""


def allowed_roots() -> list[str]:
    """Real paths of the allowed roots: STREAMWRIGHT_MCP_ROOTS (os.pathsep-separated), else the working directory."""
    configured = [entry for entry in os.environ.get(ROOTS_ENV, "").split(os.pathsep) if entry]
    return [os.path.realpath(entry) for entry in configured or [os.getcwd()]]


def resolve_workspace_path(path: str, parameter: str = "path") -> str:
    """
    Returns the real path of `path`, which must be inside an allowed root.

    Raises:
        WorkspaceError: for URIs (s3://, file://, http://, ...), NUL bytes, and paths that
            leave the roots (through `..` or a symlink). The path is not opened.
    """
    if not isinstance(path, str) or not path.strip():
        raise WorkspaceError(f"'{parameter}' must be a non-empty filesystem path.")
    if "\0" in path:
        raise WorkspaceError(f"'{parameter}' is not a valid filesystem path.")
    if _URI_SCHEME.match(path):
        raise WorkspaceError(f"'{parameter}' must be a local filesystem path, not a URI.")
    resolved = os.path.realpath(os.path.expanduser(path))
    if _inside_roots(resolved):
        return resolved
    raise WorkspaceError(f"'{parameter}' is outside the allowed workspace roots: {', '.join(allowed_roots())}. To "
                         f"allow its folder, start the server with --root DIR per folder or {ROOTS_ENV} "
                         f"({os.pathsep}-separated), listing these roots too: either replaces the default (the "
                         "working directory). Tools that take `content` check a file's text instead of a path.")


def _inside_roots(resolved: str) -> bool:
    return any(resolved == root or resolved.startswith(root + os.sep) for root in allowed_roots())


def confine_source(path: str, parameter: str = "source_dir") -> None:
    """
    Checks every file the source at `path` (a confined real path) is read from: its source folder (which the loader
    finds by climbing from a `streams/` folder or stream file), its source.yaml, each stream file and each `macros:`
    file must resolve inside the allowed roots too, so a symlinked stream file cannot read a file outside them.

    Raises:
        WorkspaceError: naming the first file that resolves outside the roots (not where it leads).
    """
    try:
        layout = find_source(path)
    except SourceFilesError:
        return                              # nothing to read: the engine's validation says why
    for file in (layout.folder, *layout.files):
        if file is not None and not _inside_roots(os.path.realpath(file)):
            raise WorkspaceError(f"'{parameter}': the source reads {file}, which resolves outside the allowed "
                                 f"workspace roots: {', '.join(allowed_roots())}.")
    try:
        data = load_yaml(layout.source_file)
    except (OSError, yaml.YAMLError):
        return                              # the engine's validation says why
    _confine_macros(data, os.path.dirname(os.path.abspath(layout.source_file)), parameter)


def confine_job(path: str, overlays: list[str], parameter: str = "path", lister: str = "it") -> None:
    """
    Checks what validating the job manifest at `path` (inside the roots, with its confined overlays) reads: the
    job.yaml of each folder among them and each `macros:` file the manifest lists must resolve inside the allowed
    roots; `lister` names the manifest in messages.

    Raises:
        WorkspaceError: naming the first file that resolves outside the roots.
    """
    _confine_files([_manifest_file(location) for location in (path, *overlays)], "the job reads", parameter)
    try:
        data = load_job(path, overlays=overlays, written=True)
    except JobError:
        return                              # nothing more is read: the engine's validation says why
    _confine_macros(data, manifest_directory(path), parameter, lister)


def _manifest_file(location: str) -> str:
    """The file core's loader reads for `location`: a folder's job.yaml (or job.yml), else `location` itself."""
    if os.path.isdir(location):
        return next((os.path.join(location, name) for name in MANIFEST_FILE_NAMES
                     if os.path.isfile(os.path.join(location, name))), location)
    return location


def _confine_macros(data: object, folder: str | None, parameter: str, lister: str = "it") -> None:
    """
    The `macros:` files of a source or job read from `folder` must stay inside, each as core opens it: relative to
    `folder` and normalized (`link/../m.sql` is `folder/m.sql`, wherever `link` leads), then resolved.
    """
    macros = data.get("macros") if isinstance(data, dict) else None
    if isinstance(macros, list) and folder is not None:
        _confine_files([os.path.normpath(os.path.join(folder, item)) for item in macros
                        if isinstance(item, str) and item.strip()], f"{lister} lists the macro file", parameter)


def _confine_files(files: list[str], what: str, parameter: str) -> None:
    for file in files:
        if not _inside_roots(os.path.realpath(file)):
            raise WorkspaceError(f"'{parameter}': {what} {file}, which resolves outside the allowed workspace "
                                 f"roots: {', '.join(allowed_roots())}.")


def confine_includes(path: str, data: dict, parameter: str = "source_dir") -> None:
    """
    Checks that every file a serve.yaml or console.yaml (`data`, at the confined real path `path`) includes resolves
    inside the allowed roots. The files are matched, not read: run this before anything reads them.

    Raises:
        WorkspaceError: naming the first included file that resolves outside the roots.
    """
    _confine_files([file for file, _ in included_files(data.get("include"), path, [])], "it includes", parameter)


def confine_manifests(path: str, data: dict, parameter: str = "source_dir") -> None:
    """
    Checks that each job manifest a serve.yaml (`data`, at `path`, its included files confined) names, and what
    validating it reads (confine_job: its macro files), resolve inside the allowed roots. Listed only when the
    serve.yaml passes its schema: the check reads manifests only then.

    Raises:
        WorkspaceError: naming the first file that resolves outside the roots.
    """
    if check_field(data, SERVE_FIELD):
        return
    manifests = [entry.manifest for entry in job_entries(data, path, []).values()]
    _confine_files(manifests, "it serves the manifest", parameter)        # each before any is read
    for manifest in manifests:
        confine_job(manifest, [], parameter, f"the manifest {manifest} it serves")


def check_content_size(content: str, parameter: str = "content") -> None:
    """Raises WorkspaceError when inline `content` is larger than MAX_CONTENT_BYTES."""
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise WorkspaceError(f"'{parameter}' is larger than {MAX_CONTENT_BYTES} bytes.")

