"""Process launcher for the worker modes supported by the Python package."""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

from ..adapters.embeddings.local_transformer import _require_transformers
from ..adapters.vectors.lancedb import LanceDBMemoryVectorStore, _require_lancedb
from ..async_client import AsyncAtlas
from ..config import AtlasConfig
from ..extensions.brain import BrainExtension
from ..exceptions import FeatureUnavailableError
from .jobs import CognitiveWorker, IngestionWorker, VectorWorker


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas-worker",
        description="Run Atlas durable ingestion, cognitive, or vector-index workers.",
    )
    parser.add_argument(
        "worker",
        choices=("ingestion", "cognitive", "vector"),
        help="worker queue to process",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="process one available job and exit instead of polling",
    )
    return parser


async def _run(worker_name: str, once: bool) -> dict[str, Any] | None:
    config = AtlasConfig.from_env()
    if worker_name == "ingestion":
        atlas = AsyncAtlas(config)
        worker = IngestionWorker(atlas.repository, atlas.ingestion)
        try:
            return await worker.run_once() if once else await worker.run()
        finally:
            await worker.stop()
            await atlas.close()

    if worker_name == "cognitive":
        atlas = AsyncAtlas(config)
        worker = BrainExtension().configure_cognitive_worker(CognitiveWorker, atlas.repository, atlas.annotate)
        try:
            return await worker.run_once() if once else await worker.run()
        finally:
            await worker.stop()
            await atlas.close()

    try:
        _require_lancedb()
        _require_transformers()
    except FeatureUnavailableError:
        raise
    vector_store = LanceDBMemoryVectorStore(config)
    atlas = AsyncAtlas(config, vector_store=vector_store)
    worker = VectorWorker(atlas.repository, vector_store.index_memory)
    try:
        return await worker.run_once() if once else await worker.run()
    finally:
        await worker.stop()
        await atlas.close()


def main() -> None:
    args = _parser().parse_args()
    try:
        result = asyncio.run(_run(args.worker, args.once))
    except FeatureUnavailableError as error:
        raise SystemExit(str(error)) from error
    except KeyboardInterrupt:
        return
    if args.once and result is not None:
        print(json.dumps(result, default=str))


if __name__ == "__main__":
    main()
