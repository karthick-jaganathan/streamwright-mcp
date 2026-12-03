<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://docs.streamwright.net/img/readme/logo-dark-mode.svg">
    <source media="(prefers-color-scheme: light)" srcset="https://docs.streamwright.net/img/readme/logo.svg">
    <img alt="StreamWright" src="https://docs.streamwright.net/img/readme/logo-tile.svg" height="92">
  </picture>
</div>
<p align="center">
  <a href="https://pypi.org/project/streamwright-mcp/"><img src="https://img.shields.io/pypi/v/streamwright-mcp.svg" alt="PyPI"></a>
  <a href="https://pypi.org/project/streamwright-mcp/"><img src="https://img.shields.io/pypi/pyversions/streamwright-mcp.svg" alt="Python"></a>
  <a href="https://github.com/karthick-jaganathan/streamwright-mcp/blob/main/LICENSE"><img src="https://img.shields.io/pypi/l/streamwright-mcp.svg" alt="License"></a>
  <a href="https://docs.streamwright.net/ai/mcp/"><img src="https://img.shields.io/badge/docs-streamwright.net-brightgreen.svg" alt="Docs"></a>
</p>
<p align="center">
  <a href="https://streamwright.net">streamwright.net</a>
  ·
  <a href="https://docs.streamwright.net/ai/mcp/">MCP documentation</a>
  ·
  <a href="https://github.com/karthick-jaganathan/streamwright-mcp/blob/main/docs/mcp.md">Tool reference</a>
  ·
  <a href="https://github.com/karthick-jaganathan/streamwright-mcp">GitHub</a>
</p>

# StreamWright MCP

A [Model Context Protocol](https://modelcontextprotocol.io) server for [StreamWright](https://pypi.org/project/streamwright/).
AI assistants use it to discover connectors, read their contracts and the engine guides, and validate sources and
jobs. It never runs a pipeline and never reads secret values.

## Install

```bash
pip install streamwright-mcp
```

```json
{
  "mcpServers": {
    "streamwright": {"command": "streamwright-mcp"}
  }
}
```

stdio by default; `--transport sse | streamable-http` needs `--allow-http` and a token in `STREAMWRIGHT_MCP_TOKEN`
(`--host`/`--port` only apply to them). `--root DIR` (repeatable) sets the folders the tools may read manifests from
(default `STREAMWRIGHT_MCP_ROOTS`, else the working directory).

## Tools

`list_connectors` · `get_connector_contract` · `get_connector_guide` · `describe_connector_type` · `get_core_schema` ·
`get_engine_guide` · `get_cli_reference` · `search_docs` · `validate_source_config` · `inspect_stream_transform` ·
`validate_duckdb_job` · `validate_spark_job` · `validate_serve_config` · `validate_console_config`

## Links

[Documentation](https://docs.streamwright.net/ai/mcp/) ·
[Tool reference](https://github.com/karthick-jaganathan/streamwright-mcp/blob/main/docs/mcp.md) ·
[Source code](https://github.com/karthick-jaganathan/streamwright-mcp)
