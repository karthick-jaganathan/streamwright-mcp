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

"""`inspect_stream_transform`: core's describe_stream of a source given by path (inside the roots) or as text."""

from typing import Any

from streamwright.core.config.loader import SourceFilesError, read_source, read_source_text
from streamwright.core.engine.sql.inspection import describe_stream

from streamwright.mcp.workspace import WorkspaceError, check_content_size, confine_source, resolve_workspace_path


def inspect_stream_transform(stream_name: str, source_dir: str | None = None,
                             content: str | None = None) -> dict[str, Any]:
    """The plan of one stream of the source at `source_dir` (inside the workspace roots) or in `content`."""
    if (content is None) == (source_dir is None):
        return {"found": False, "error": "Give exactly one of 'source_dir' or 'content'."}
    try:
        if content is not None:
            check_content_size(content)
            source = read_source_text(content)
            if isinstance(source, dict) and source.get("macros"):
                return {"found": False, "error": "A source given as 'content' has no folder to read its macro files "
                                                 "from: give 'source_dir'."}
        else:
            path = resolve_workspace_path(source_dir, "source_dir")
            confine_source(path)
            source = read_source(path)
    except (WorkspaceError, SourceFilesError) as exc:
        return {"found": False, "error": str(exc)}
    return describe_stream(source, stream_name)
