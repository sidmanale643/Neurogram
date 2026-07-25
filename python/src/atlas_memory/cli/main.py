"""Typer CLI that delegates all memory operations to :class:`atlas_memory.Atlas`."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

import typer

from .. import Atlas

app = typer.Typer(help="Store, recall, and inspect Atlas memories.", no_args_is_help=True)


def _json(value: Any) -> None:
    typer.echo(json.dumps(value, indent=2, default=str))


def _memory_line(memory: dict[str, Any]) -> str:
    return f"{memory.get('id', '-')}: {memory.get('title') or memory.get('summary') or memory.get('raw_text', '')}"


@app.command()
def add(text: str, type: Optional[str] = None, title: Optional[str] = None, confidence: Optional[float] = None, tags: Optional[str] = None, json_output: bool = typer.Option(False, "--json")) -> None:
    """Save a new memory through the SDK."""
    metadata = {key: value for key, value in {"type": type, "title": title, "confidence": confidence}.items() if value is not None}
    if tags is not None:
        metadata["tags"] = [tag.strip() for tag in tags.split(",") if tag.strip()]
    with Atlas() as atlas:
        memory = atlas.add(text, source="cli", metadata=metadata)
    _json(memory) if json_output else typer.echo(f"Created {memory['id']}: {_memory_line(memory)}")


@app.command(name="list")
def list_memories(limit: int = typer.Option(20, min=1, max=100), offset: int = typer.Option(0, min=0), source: Optional[str] = None, json_output: bool = typer.Option(False, "--json")) -> None:
    """List recent memories."""
    with Atlas() as atlas:
        memories = atlas.list(limit=limit, offset=offset, source=source)
    _json(memories) if json_output else typer.echo("\n".join(map(_memory_line, memories)) or "(no memories)")


@app.command()
def search(query: str, limit: int = typer.Option(20, min=1, max=100), threshold: Optional[float] = None, strategy: str = typer.Option("hybrid"), json_output: bool = typer.Option(False, "--json")) -> None:
    """Search memories through the SDK."""
    if strategy not in {"hybrid", "vector", "bm25"}:
        raise typer.BadParameter("must be hybrid, vector, or bm25", param_hint="--strategy")
    with Atlas() as atlas:
        memories = atlas.search(query, limit=limit, strategy=strategy, score_threshold=threshold)
    payload = {"query": query, "strategy": strategy, "memories": memories}
    _json(payload) if json_output else typer.echo("\n".join(map(_memory_line, memories)) or "(no memories)")


@app.command()
def get(memory_id: str, json_output: bool = typer.Option(False, "--json")) -> None:
    """Fetch a memory by ID."""
    with Atlas() as atlas:
        memory = atlas.get(memory_id)
    if memory is None:
        raise typer.Exit("Memory not found")
    _json(memory) if json_output else typer.echo(_memory_line(memory))


@app.command()
def related(memory_id: str, limit: int = typer.Option(5, min=1, max=20), threshold: float = 0.65, json_output: bool = typer.Option(False, "--json")) -> None:
    """Find memories related to an existing one."""
    with Atlas() as atlas:
        result = atlas.related(memory_id, limit=limit, score_threshold=threshold)
    if result is None:
        raise typer.Exit("Memory not found")
    _json(result) if json_output else typer.echo("\n".join(str(link) for link in result.get("links", [])) or "(no related memories)")


@app.command()
def update(memory_id: str, summary: str = typer.Option(..., "--summary"), json_output: bool = typer.Option(False, "--json")) -> None:
    """Replace a memory summary."""
    with Atlas() as atlas:
        memory = atlas.update(memory_id, summary=summary)
    if memory is None:
        raise typer.Exit("Memory not found")
    _json(memory) if json_output else typer.echo(f"Updated {_memory_line(memory)}")


@app.command()
def delete(memory_id: str, yes: bool = typer.Option(False, "--yes"), json_output: bool = typer.Option(False, "--json")) -> None:
    """Delete a memory after confirmation."""
    if not yes and not typer.confirm(f"Delete memory {memory_id}?"):
        raise typer.Abort()
    with Atlas() as atlas:
        deleted = atlas.delete(memory_id)
    if not deleted:
        raise typer.Exit("Memory not found")
    payload = {"ok": True, "deletedMemoryId": memory_id}
    _json(payload) if json_output else typer.echo(f"Deleted {memory_id}.")


@app.command()
def entities(query: str, json_output: bool = typer.Option(False, "--json")) -> None:
    """Find canonical entities by name or alias."""
    with Atlas() as atlas:
        results = atlas.entities(query)
    _json({"entities": results}) if json_output else typer.echo("\n".join(f"{item['id']}: {item['canonical_name']} ({item['kind']})" for item in results) or "(no matching entities)")


@app.command()
def entity(entity_id: int, json_output: bool = typer.Option(False, "--json")) -> None:
    """List memories linked to an entity ID."""
    with Atlas() as atlas:
        memories = atlas.entity_memories(entity_id)
    payload = {"entityId": entity_id, "memories": memories}
    _json(payload) if json_output else typer.echo("\n".join(map(_memory_line, memories)) or "(no memories)")


@app.command()
def config(action: Optional[str] = None, key: Optional[str] = None, value: Optional[str] = None, json_output: bool = typer.Option(False, "--json")) -> None:
    """Show, get, or set environment configuration in .env."""
    env_path = Path.cwd() / ".env"
    values = dict(line.split("=", 1) for line in env_path.read_text().splitlines() if "=" in line and not line.lstrip().startswith("#")) if env_path.exists() else {}
    if action in (None, "show"):
        payload = {**values, **{name: os.environ[name] for name in values if name in os.environ}}
        _json(payload) if json_output else typer.echo("\n".join(f"{name}={val}" for name, val in sorted(payload.items())))
        return
    if action == "get" and key:
        result = {"key": key, "value": os.environ.get(key, values.get(key, ""))}
        _json(result) if json_output else typer.echo(f"{key}={result['value']}")
        return
    if action == "set" and key and value is not None:
        values[key] = value
        env_path.write_text("".join(f"{name}={val}\n" for name, val in values.items()))
        typer.echo(f"Set {key} in .env")
        return
    raise typer.BadParameter("use config [show], config get KEY, or config set KEY VALUE")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
