"""Lazy console entrypoint for the optional Typer CLI adapter."""

from __future__ import annotations


def main() -> None:
    try:
        from .main import main as run
    except ModuleNotFoundError as error:
        if error.name == "typer":
            raise SystemExit(
                "The CLI adapter is optional. Install it with "
                "`uv sync --extra cli`."
            ) from error
        raise
    run()
