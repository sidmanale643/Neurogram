# Atlas Memory

`atlas-memory` is the Python SDK for Neurogram. It uses SQLite as the source
of truth. LanceDB and local embeddings are optional.

The Python package is the supported and authoritative memory implementation.
It runs without Node, an HTTP server, a frontend, or a worker process for
normal local SQLite use. Atlas is a Python-only, clean-start system.

## Install

Run these commands from this directory:

```bash
uv sync
uv run python -c "from atlas_memory import Atlas; print('atlas-memory ready')"
```

For a pip-compatible installation managed by UV:

```bash
uv pip install .
```

Install optional adapters only when they are needed:

```bash
uv sync --extra server             # FastAPI and Uvicorn
uv sync --extra cli                # Typer CLI
uv sync --extra lancedb            # LanceDB and PyArrow
uv sync --extra local-embeddings   # PyTorch and Transformers
uv sync --extra mcp                # MCP server
uv sync --extra all                # all supported optional adapters
```

The core package does not download models or open a vector store at import
time. If an optional adapter is used without its extra, Atlas reports the
required install command.

## SDK use

The synchronous client is useful in scripts and notebooks outside an active
event loop:

```python
from atlas_memory import Atlas, AtlasConfig

config = AtlasConfig(database_path="./engram.db")
with Atlas(config) as atlas:
    memory = atlas.add("The project review is on Friday.", source="cli")
    print(memory["id"])
    print(atlas.search("project review", strategy="bm25"))
```

Use `AsyncAtlas` inside an async application:

```python
import asyncio
from atlas_memory import AsyncAtlas

async def main():
    async with AsyncAtlas() as atlas:
        await atlas.add("Use a copied database for migration checks.")
        memories = await atlas.list(limit=10)
        print(memories)

asyncio.run(main())
```

The clients support add, get, list, search, update, delete, related memories,
entity lookup, comparison, and lifecycle maintenance. `hybrid` search falls
back to SQLite FTS when no vector store is configured. Vector search requires
an injected vector adapter or the LanceDB and local-embeddings extras.

## Configuration

`AtlasConfig` can be passed explicitly or loaded from the existing Neurogram
environment names:

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENGRAM_DB_PATH` | `./engram.db` | SQLite database |
| `LANCEDB_PATH` | `./lancedb` | LanceDB directory |
| `LANCEDB_TABLE` | `atlas_memories` | LanceDB table |
| `EMBEDDING_MODEL` | `Xenova/all-MiniLM-L6-v2` | Embedding model metadata |
| `EMBEDDING_DIMENSIONS` | `384` | Vector dimensions |
| `EMBEDDING_DTYPE` | `q8` | Embedding runtime setting |
| `LLM_PROVIDER` | `tokenrouter` | `tokenrouter` or `openrouter` |
| `LLM_MODEL` | provider default | Provider model override |
| `TOKENROUTER_API_KEY` | unset | TokenRouter key |
| `OPENROUTER_API_KEY` | unset | OpenRouter key |

Read-only SQLite and FTS operations do not need an LLM key. Add and update
operations need a configured provider unless an injected LLM adapter is used.

## Providers and storage

TokenRouter is the default provider and uses the `MiniMax-M3` compatibility
model. OpenRouter is also supported through `LLM_PROVIDER=openrouter` and its
API key. Provider calls use the OpenAI-compatible chat-completions shape.

SQLite is always the durable source of truth. The default local client uses
SQLite FTS. LanceDB is an optional vector adapter:

```python
from atlas_memory import AsyncAtlas, AtlasConfig
from atlas_memory.adapters.vectors.lancedb import LanceDBMemoryVectorStore

config = AtlasConfig.from_env()
vectors = LanceDBMemoryVectorStore(config)
atlas = AsyncAtlas(config, vector_store=vectors)
```

Local embeddings use the Python Transformers checkpoint corresponding to the
configured `Xenova/all-MiniLM-L6-v2` model. The first vector operation may
download that model. Use `atlas-memory[lancedb,local-embeddings]` when both
LanceDB and local embeddings are required.

## Optional application entrypoints

The installed commands are:

```text
atlas        Typer CLI
atlas-server FastAPI service
atlas-worker ingestion, cognitive, or vector worker
atlas-mcp    MCP server over stdio
```

### FastAPI

Install the server extra and start the FastAPI service:

```bash
uv sync --extra server
atlas-server
```

The default bind address is `127.0.0.1:3001`. Set `PORT`, `CORS_ORIGINS`, and
the storage/provider variables before deployment. The service is an adapter
over `AsyncAtlas`; it is not required by the SDK.

### Workers

Workers are optional because normal local SDK use runs synchronously:

```bash
uv sync --extra lancedb --extra local-embeddings
atlas-worker ingestion
atlas-worker vector --once
```

Use `--once` for a bounded run. The ingestion worker processes durable
ingestion jobs. The vector worker requires LanceDB and local embeddings and
indexes durable vector jobs. The cognitive worker stores annotations and
optional brain-region activations:

```bash
atlas-worker cognitive --once
```

### CLI

```bash
uv sync --extra cli
atlas add "A short durable memory" --json
atlas search "durable memory" --strategy bm25
atlas list --limit 20
```

Use `atlas --help` for the complete command list. Commands use the same
environment configuration as the SDK.

### MCP

Install the MCP extra and run the stdio server from the MCP client:

```bash
uv sync --extra mcp
atlas-mcp
```

Protocol messages stay on stdout. Diagnostic logs go to stderr. Read-only MCP
tools work without an LLM key; write tools follow the SDK provider requirements.

## Brain extension

Brain-region mapping and placement helpers are optional framework extensions.
The core SDK remains usable without them. Install the package with the `brain`
extra when the extension is needed by an application:

```bash
uv sync --extra brain
```

The optional prebuilt React app is served by FastAPI from `public/app` when it
is available. The service and API do not need a Node process at runtime.

## Fresh storage

This release does not support importing or reading databases created by the
retired Node implementation. Start with a new `ENGRAM_DB_PATH` and, if vector
search is enabled, a new `LANCEDB_PATH`.

## Backup and vector rebuild

Back up SQLite before every migration or maintenance run. A simple local
backup can use SQLite's online backup command:

```bash
sqlite3 engram.db ".backup 'backups/engram-$(date +%Y%m%d-%H%M%S).db'"
```

The vector index is derived data. If it is missing or incompatible, keep the
SQLite copy, remove or rename only the derived LanceDB directory, configure the
same embedding model and dimensions, and re-index each active memory through
`LanceDBMemoryVectorStore.index_memory`. Verify memory counts and sample search
results before switching an application to the rebuilt index. Do not delete the
canonical SQLite database as part of a vector rebuild.

## Versions and current limits

Semantic extraction schema and cognitive annotation schema versions are stored
with their records. Keep the database and vector configuration compatible.

The package and wheel build are validated with UV. Deterministic behavior
provider request construction is checked with injected transports, and a live
TokenRouter check is not required.
