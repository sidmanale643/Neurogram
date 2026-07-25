"""SQLite persistence compatible with Neurogram's JavaScript database.

The adapter deliberately stores JSON as text and timestamps as ISO strings: those
are part of the existing SQLite contract, not Python implementation details.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from ..config import AtlasConfig

T = TypeVar("T")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS memories (
 id TEXT PRIMARY KEY, raw_text TEXT NOT NULL, ingestion_date TEXT NOT NULL,
 summary TEXT, type TEXT NOT NULL DEFAULT 'fact', title TEXT NOT NULL DEFAULT '',
 confidence REAL NOT NULL DEFAULT 0.6, tags TEXT NOT NULL DEFAULT '[]',
 scope TEXT NOT NULL DEFAULT 'agent', source TEXT NOT NULL DEFAULT 'ui', owner_hash TEXT,
 version INTEGER NOT NULL DEFAULT 1, strength REAL NOT NULL DEFAULT 0.75 CHECK(strength BETWEEN 0 AND 1),
 importance_bias REAL NOT NULL DEFAULT 1 CHECK(importance_bias BETWEEN 0 AND 1),
 memory_layer TEXT NOT NULL DEFAULT 'short_term' CHECK(memory_layer IN ('short_term','long_term')),
 lifecycle_status TEXT NOT NULL DEFAULT 'active' CHECK(lifecycle_status IN ('active','archived','pruned')),
 strength_updated_at TEXT NOT NULL DEFAULT (datetime('now')), access_count INTEGER NOT NULL DEFAULT 0,
 source_count INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT (datetime('now')),
 updated_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS memory_extractions (id INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT NOT NULL, extraction_json TEXT NOT NULL, model TEXT NOT NULL, schema_version INTEGER NOT NULL DEFAULT 1, authoritative INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now')), FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS entities (id INTEGER PRIMARY KEY AUTOINCREMENT, canonical_name TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('person','place','object','concept','organization')), created_at TEXT NOT NULL DEFAULT(datetime('now')), UNIQUE(canonical_name,kind));
CREATE TABLE IF NOT EXISTS entity_aliases (id INTEGER PRIMARY KEY AUTOINCREMENT, entity_id INTEGER NOT NULL, alias TEXT NOT NULL, normalized_alias TEXT NOT NULL, canonical INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT(datetime('now')), FOREIGN KEY(entity_id) REFERENCES entities(id) ON DELETE CASCADE, UNIQUE(entity_id,normalized_alias));
CREATE TABLE IF NOT EXISTS entity_resolution_suggestions (id INTEGER PRIMARY KEY AUTOINCREMENT, source_entity_id INTEGER NOT NULL,target_entity_id INTEGER NOT NULL,source_name TEXT NOT NULL,target_name TEXT NOT NULL,kind TEXT NOT NULL,observed_alias TEXT NOT NULL,normalized_alias TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','merged','rejected')),created_at TEXT NOT NULL DEFAULT(datetime('now')),resolved_at TEXT,CHECK(source_entity_id <> target_entity_id),UNIQUE(source_entity_id,target_entity_id));
CREATE TABLE IF NOT EXISTS memory_entities (id INTEGER PRIMARY KEY AUTOINCREMENT,memory_id TEXT NOT NULL,entity_id INTEGER NOT NULL,mention TEXT NOT NULL,role TEXT,confidence REAL NOT NULL DEFAULT 1.0,created_at TEXT NOT NULL DEFAULT(datetime('now')),FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE,FOREIGN KEY(entity_id) REFERENCES entities(id) ON DELETE CASCADE,UNIQUE(memory_id,entity_id,mention));
CREATE TABLE IF NOT EXISTS relationships (id INTEGER PRIMARY KEY AUTOINCREMENT,source_entity_id INTEGER NOT NULL,target_entity_id INTEGER NOT NULL,predicate TEXT NOT NULL,memory_id TEXT NOT NULL,confidence REAL NOT NULL DEFAULT 1.0,evidence TEXT,created_at TEXT NOT NULL DEFAULT(datetime('now')),FOREIGN KEY(source_entity_id) REFERENCES entities(id) ON DELETE CASCADE,FOREIGN KEY(target_entity_id) REFERENCES entities(id) ON DELETE CASCADE,FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE,UNIQUE(source_entity_id,target_entity_id,predicate,memory_id));
CREATE TABLE IF NOT EXISTS region_activations (id INTEGER PRIMARY KEY AUTOINCREMENT,memory_id TEXT NOT NULL,region TEXT NOT NULL,weight REAL NOT NULL,left_weight REAL,right_weight REAL,mapping_version INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL DEFAULT(datetime('now')),FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE,UNIQUE(memory_id,region,mapping_version));
CREATE TABLE IF NOT EXISTS memory_comparisons (left_memory_id TEXT NOT NULL,right_memory_id TEXT NOT NULL,input_hash TEXT NOT NULL,model TEXT NOT NULL,schema_version INTEGER NOT NULL,comparison_json TEXT NOT NULL,generated_at TEXT NOT NULL,PRIMARY KEY(left_memory_id,right_memory_id,input_hash,model,schema_version),FOREIGN KEY(left_memory_id) REFERENCES memories(id) ON DELETE CASCADE,FOREIGN KEY(right_memory_id) REFERENCES memories(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS memory_revisions (id INTEGER PRIMARY KEY AUTOINCREMENT,memory_id TEXT NOT NULL,revision_number INTEGER NOT NULL,snapshot_json TEXT NOT NULL,created_at TEXT NOT NULL,FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE,UNIQUE(memory_id,revision_number));
CREATE TABLE IF NOT EXISTS memory_sources (id TEXT PRIMARY KEY,text TEXT NOT NULL,source TEXT NOT NULL CHECK(source IN ('ui','cli','import')),ingestion_date TEXT NOT NULL,metadata_json TEXT NOT NULL DEFAULT '{}',extraction_status TEXT NOT NULL DEFAULT 'pending' CHECK(extraction_status IN ('pending','processing','completed','failed')),extraction_attempts INTEGER NOT NULL DEFAULT 0,extraction_error TEXT,extraction_model TEXT,extraction_schema_version INTEGER,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_revisions (id TEXT PRIMARY KEY,source_id TEXT NOT NULL,text TEXT NOT NULL,author TEXT,reason TEXT,metadata_json TEXT NOT NULL DEFAULT '{}',created_at TEXT NOT NULL,FOREIGN KEY(source_id) REFERENCES memory_sources(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS source_memory_links (id INTEGER PRIMARY KEY AUTOINCREMENT,source_id TEXT NOT NULL,source_revision_id TEXT,memory_id TEXT NOT NULL,action TEXT NOT NULL CHECK(action IN ('created','updated','unchanged')),evidence_json TEXT NOT NULL,extraction_model TEXT,extraction_schema_version INTEGER NOT NULL,decision_confidence REAL NOT NULL,decision_reason TEXT NOT NULL,created_at TEXT NOT NULL,FOREIGN KEY(source_id) REFERENCES memory_sources(id) ON DELETE CASCADE,FOREIGN KEY(source_revision_id) REFERENCES source_revisions(id) ON DELETE SET NULL,FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS cognitive_annotations (id INTEGER PRIMARY KEY AUTOINCREMENT,memory_id TEXT NOT NULL,memory_version INTEGER NOT NULL,annotation_json TEXT NOT NULL,model TEXT NOT NULL,schema_version INTEGER NOT NULL,created_at TEXT NOT NULL,FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE,UNIQUE(memory_id,memory_version,schema_version));
CREATE TABLE IF NOT EXISTS annotation_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT,memory_id TEXT NOT NULL,source_id TEXT,memory_version INTEGER NOT NULL,model TEXT NOT NULL,schema_version INTEGER NOT NULL,status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','completed','failed')),attempts INTEGER NOT NULL DEFAULT 0,max_attempts INTEGER NOT NULL DEFAULT 5,available_at TEXT NOT NULL,claimed_at TEXT,completed_at TEXT,last_error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE,FOREIGN KEY(source_id) REFERENCES memory_sources(id) ON DELETE SET NULL,UNIQUE(memory_id,memory_version,schema_version));
CREATE TABLE IF NOT EXISTS vector_index_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT,memory_id TEXT NOT NULL,source_id TEXT,memory_version INTEGER NOT NULL,status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','completed','failed')),attempts INTEGER NOT NULL DEFAULT 0,max_attempts INTEGER NOT NULL DEFAULT 8,available_at TEXT NOT NULL,claimed_at TEXT,completed_at TEXT,last_error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE,FOREIGN KEY(source_id) REFERENCES memory_sources(id) ON DELETE SET NULL,UNIQUE(memory_id,memory_version));
CREATE TABLE IF NOT EXISTS ingestion_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT,source_id TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','completed','failed')),attempts INTEGER NOT NULL DEFAULT 0,max_attempts INTEGER NOT NULL DEFAULT 5,available_at TEXT NOT NULL,claimed_at TEXT,completed_at TEXT,last_error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,FOREIGN KEY(source_id) REFERENCES memory_sources(id) ON DELETE CASCADE,UNIQUE(source_id));
CREATE TABLE IF NOT EXISTS memory_ip_quotas (ip_hash TEXT PRIMARY KEY,submission_count INTEGER NOT NULL DEFAULT 0 CHECK(submission_count >= 0),locked_at TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS memory_access_events (id INTEGER PRIMARY KEY AUTOINCREMENT,memory_id TEXT NOT NULL,accessed_at TEXT NOT NULL,FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS memory_lineage (parent_id TEXT NOT NULL,child_id TEXT NOT NULL,relationship TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(parent_id,child_id,relationship),FOREIGN KEY(parent_id) REFERENCES memories(id) ON DELETE CASCADE,FOREIGN KEY(child_id) REFERENCES memories(id) ON DELETE CASCADE);
"""

INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_extractions_memory ON memory_extractions(memory_id);
CREATE INDEX IF NOT EXISTS idx_extractions_memory_latest ON memory_extractions(memory_id,created_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS idx_entities_kind ON entities(kind); CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(canonical_name);
CREATE INDEX IF NOT EXISTS idx_entity_aliases_entity ON entity_aliases(entity_id); CREATE INDEX IF NOT EXISTS idx_entity_aliases_normalized ON entity_aliases(normalized_alias);
CREATE INDEX IF NOT EXISTS idx_entity_resolution_status ON entity_resolution_suggestions(status,created_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_entities_memory ON memory_entities(memory_id); CREATE INDEX IF NOT EXISTS idx_memory_entities_entity ON memory_entities(entity_id);
CREATE INDEX IF NOT EXISTS idx_relationships_source ON relationships(source_entity_id); CREATE INDEX IF NOT EXISTS idx_relationships_target ON relationships(target_entity_id); CREATE INDEX IF NOT EXISTS idx_relationships_memory ON relationships(memory_id);
CREATE INDEX IF NOT EXISTS idx_region_activations_memory ON region_activations(memory_id); CREATE INDEX IF NOT EXISTS idx_memory_comparisons_left ON memory_comparisons(left_memory_id); CREATE INDEX IF NOT EXISTS idx_memory_comparisons_right ON memory_comparisons(right_memory_id);
CREATE INDEX IF NOT EXISTS idx_memory_revisions_memory ON memory_revisions(memory_id,revision_number DESC); CREATE INDEX IF NOT EXISTS idx_sources_status ON memory_sources(extraction_status,updated_at); CREATE INDEX IF NOT EXISTS idx_source_revisions_source ON source_revisions(source_id,created_at DESC); CREATE INDEX IF NOT EXISTS idx_source_links_source ON source_memory_links(source_id,created_at ASC); CREATE INDEX IF NOT EXISTS idx_source_links_memory ON source_memory_links(memory_id,created_at DESC);
CREATE INDEX IF NOT EXISTS idx_annotation_jobs_claim ON annotation_jobs(status,available_at,id); CREATE INDEX IF NOT EXISTS idx_vector_jobs_claim ON vector_index_jobs(status,available_at,id); CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_claim ON ingestion_jobs(status,available_at,id); CREATE INDEX IF NOT EXISTS idx_memory_access_time ON memory_access_events(memory_id,accessed_at); CREATE INDEX IF NOT EXISTS idx_memory_lineage_child ON memory_lineage(child_id,created_at); CREATE INDEX IF NOT EXISTS idx_memories_source ON memories(source); CREATE INDEX IF NOT EXISTS idx_memories_lifecycle ON memories(lifecycle_status,memory_layer,strength);
"""

_MEMORY_ADDITIONS = {"source": "TEXT NOT NULL DEFAULT 'ui'", "type": "TEXT NOT NULL DEFAULT 'fact'", "title": "TEXT NOT NULL DEFAULT ''", "confidence": "REAL NOT NULL DEFAULT 0.6", "tags": "TEXT NOT NULL DEFAULT '[]'", "scope": "TEXT NOT NULL DEFAULT 'agent'", "version": "INTEGER NOT NULL DEFAULT 1", "owner_hash": "TEXT", "strength": "REAL NOT NULL DEFAULT 0.75", "importance_bias": "REAL NOT NULL DEFAULT 1", "memory_layer": "TEXT NOT NULL DEFAULT 'short_term'", "lifecycle_status": "TEXT NOT NULL DEFAULT 'active'", "strength_updated_at": "TEXT NOT NULL DEFAULT ''", "access_count": "INTEGER NOT NULL DEFAULT 0", "source_count": "INTEGER NOT NULL DEFAULT 1"}


def _now() -> str: return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
def _json(value: Any, default: Any) -> Any:
    try: return json.loads(value) if value is not None else default
    except (TypeError, json.JSONDecodeError): return default


class SQLiteAdapter:
    """A transaction-safe, direct ``sqlite3`` adapter for current Atlas files."""
    def __init__(self, path: str | Path | AtlasConfig, *, initialize: bool = True) -> None:
        self.path = Path(path.database_path if isinstance(path, AtlasConfig) else path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # FastAPI may execute request handling on a different thread from the
        # app factory. SQLite remains serialized by this adapter's transaction
        # boundaries, while this flag keeps the local connection usable there.
        self.connection = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self._transaction_depth = 0
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        if initialize: self.initialize()

    def close(self) -> None: self.connection.close()
    def __enter__(self) -> "SQLiteAdapter": return self
    def __exit__(self, *_: object) -> None: self.close()
    def rows(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]: return [dict(row) for row in self.connection.execute(sql, tuple(params))]
    def row(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        value = self.connection.execute(sql, tuple(params)).fetchone(); return dict(value) if value else None
    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor: return self.connection.execute(sql, tuple(params))
    @contextmanager
    def transaction(self) -> Iterator["SQLiteAdapter"]:
        # Core graph writes compose pruning and duplicate merging in one
        # all-or-nothing operation.  Savepoints keep those nested boundaries
        # atomic without SQLite's "cannot start a transaction" failure.
        depth = self._transaction_depth
        marker = f"atlas_transaction_{depth}"
        if depth == 0:
            self.connection.execute("BEGIN IMMEDIATE")
        else:
            self.connection.execute(f"SAVEPOINT {marker}")
        self._transaction_depth += 1
        try:
            yield self
        except BaseException:
            if depth == 0:
                self.connection.execute("ROLLBACK")
            else:
                self.connection.execute(f"ROLLBACK TO SAVEPOINT {marker}")
                self.connection.execute(f"RELEASE SAVEPOINT {marker}")
            raise
        else:
            if depth == 0:
                self.connection.execute("COMMIT")
            else:
                self.connection.execute(f"RELEASE SAVEPOINT {marker}")
        finally:
            self._transaction_depth -= 1
    def atomic(self, callback: Callable[[], T]) -> T:
        with self.transaction(): return callback()

    def initialize(self) -> None:
        self.connection.executescript(SCHEMA_SQL)
        self._migrate_columns("memories", _MEMORY_ADDITIONS)
        self._migrate_columns("region_activations", {"left_weight": "REAL", "right_weight": "REAL"})
        self._migrate_columns("memory_sources", {"text": "TEXT NOT NULL DEFAULT ''", "source": "TEXT NOT NULL DEFAULT 'import'", "ingestion_date": "TEXT NOT NULL DEFAULT ''", "extraction_error": "TEXT", "extraction_model": "TEXT", "extraction_schema_version": "INTEGER"})
        self._migrate_columns("source_revisions", {"text": "TEXT NOT NULL DEFAULT ''", "author": "TEXT"})
        self._migrate_columns("source_memory_links", {"extraction_model": "TEXT", "extraction_schema_version": "INTEGER NOT NULL DEFAULT 1", "decision_confidence": "REAL NOT NULL DEFAULT 0", "decision_reason": "TEXT NOT NULL DEFAULT ''"})
        self._migrate_annotation_jobs()
        self.execute("UPDATE memories SET title=substr(raw_text,1,50) WHERE title='' ")
        self.execute("UPDATE memories SET strength_updated_at=COALESCE(NULLIF(strength_updated_at,''),updated_at,created_at) WHERE strength_updated_at='' OR strength_updated_at IS NULL")
        self.connection.executescript(INDEX_SQL)
        self.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(memory_id UNINDEXED,title,summary,raw_text,tags,tokenize='porter unicode61')")
        # JavaScript performs these graph migrations at startup.  Existing
        # databases can otherwise lack normalized aliases for canonical names,
        # causing punctuation/case variants to miss exact resolution.
        from ..core.entities import EntityGraphService
        EntityGraphService(self).merge_duplicate_entities()
        for entity in self.list_entities():
            self.add_entity_alias(int(entity["id"]), entity["canonical_name"], canonical=True)
        self.sync_fts()

    def _migrate_columns(self, table: str, additions: Mapping[str, str]) -> None:
        present = {r["name"] for r in self.rows(f"PRAGMA table_info({table})")}
        for name, ddl in additions.items():
            if name not in present: self.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    def _has_column(self, table: str, column: str) -> bool:
        return column in {r["name"] for r in self.rows(f"PRAGMA table_info({table})")}

    def _migrate_annotation_jobs(self) -> None:
        """Convert the pre-source queue shape without dropping any valid job."""
        columns = {r["name"] for r in self.rows("PRAGMA table_info(annotation_jobs)")}
        if {"source_id", "memory_version", "available_at"} <= columns:
            return
        # This is the one historical migration that changes table shape.  Copy
        # first, preserve order, and only then remove the legacy table.
        self.connection.executescript("""
          DROP INDEX IF EXISTS idx_annotation_jobs_claim;
          DROP INDEX IF EXISTS idx_annotation_jobs_memory;
          ALTER TABLE annotation_jobs RENAME TO annotation_jobs_legacy;
          CREATE TABLE annotation_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT NOT NULL, source_id TEXT,
            memory_version INTEGER NOT NULL, model TEXT NOT NULL, schema_version INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','completed','failed')),
            attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5,
            available_at TEXT NOT NULL, claimed_at TEXT, completed_at TEXT, last_error TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE,
            FOREIGN KEY(source_id) REFERENCES memory_sources(id) ON DELETE SET NULL,
            UNIQUE(memory_id,memory_version,schema_version));
          INSERT OR IGNORE INTO annotation_jobs(memory_id,source_id,memory_version,model,schema_version,status,attempts,max_attempts,available_at,claimed_at,completed_at,last_error,created_at,updated_at)
          SELECT legacy.memory_id,NULL,COALESCE(memory.version,1),legacy.model,legacy.schema_version,
                 CASE legacy.status WHEN 'retry' THEN 'pending' ELSE legacy.status END,
                 legacy.attempts,legacy.max_attempts,COALESCE(legacy.retry_at,legacy.created_at),
                 legacy.claimed_at,legacy.completed_at,legacy.last_error,legacy.created_at,legacy.updated_at
          FROM annotation_jobs_legacy legacy JOIN memories memory ON memory.id=legacy.memory_id
          ORDER BY legacy.created_at,legacy.id;
          DROP TABLE annotation_jobs_legacy;
        """)

    # Memory and FTS repository
    def create_memory(self, memory_id: str, raw_text: str, ingestion_date: str, summary: str | None = None, source: str = "ui", metadata: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        metadata = metadata or {}; now = _now(); tags = metadata.get("tags", [])
        self.execute("INSERT INTO memories(id,raw_text,ingestion_date,summary,type,title,confidence,tags,scope,source,owner_hash,strength_updated_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?, 'agent',?,?,?,?,?)", (memory_id,raw_text,ingestion_date,summary,metadata.get("type","fact"),metadata.get("title",raw_text[:50]),metadata.get("confidence",.6),json.dumps(tags),source,metadata.get("ownerHash"),now,now,now))
        self.index_fts(memory_id); return self.get_memory(memory_id)

    def store_memory(self, memory_id: str, raw_text: str, ingestion_date: str, extraction: Mapping[str, Any], model: str, source: str = "ui", metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Persist an extracted memory and all of its deterministic graph data."""
        from ..core.entities import EntityGraphService
        from ..extensions.brain.region_mapper import REGION_MAPPING_VERSION, map_extraction_to_regions

        with self.transaction():
            memory = self.create_memory(memory_id, raw_text, ingestion_date, extraction.get("summary"), source, metadata)
            assert memory is not None
            self.save_extraction(memory_id, extraction, model)
            self.save_region_activations(memory_id, map_extraction_to_regions(extraction), REGION_MAPPING_VERSION)
            EntityGraphService(self).persist_memory_graph(memory_id, extraction)
            return self.get_memory(memory_id) or memory

    def update_memory_graph(self, *, memory_id: str, raw_text: str, ingestion_date: str, extraction: Mapping[str, Any], model: str, metadata: Mapping[str, Any] | None = None, schema_version: int = 1) -> dict[str, Any]:
        """Replace a memory's derived graph while retaining an exact revision snapshot."""
        from ..core.entities import EntityGraphService
        from ..extensions.brain.region_mapper import REGION_MAPPING_VERSION, map_extraction_to_regions

        metadata = metadata or {}
        with self.transaction():
            current = self.get_memory(memory_id)
            if current is None:
                raise ValueError(f"Memory not found: {memory_id}")
            self.add_revision(memory_id, self._memory_graph_snapshot(memory_id))
            tags = list(dict.fromkeys([*(current.get("tags") or []), *(metadata.get("tags") or [])]))
            now = _now()
            self.execute(
                "UPDATE memories SET raw_text=?,ingestion_date=?,summary=?,type=?,title=?,confidence=?,tags=?,version=version+1,updated_at=? WHERE id=?",
                (raw_text, ingestion_date, extraction.get("summary"), metadata.get("type", "fact"), metadata.get("title", raw_text[:50]), metadata.get("confidence", .6), json.dumps(tags), now, memory_id),
            )
            self.execute("DELETE FROM relationships WHERE memory_id=?", (memory_id,))
            self.execute("DELETE FROM memory_entities WHERE memory_id=?", (memory_id,))
            self.execute("DELETE FROM region_activations WHERE memory_id=?", (memory_id,))
            self.execute("DELETE FROM memory_comparisons WHERE left_memory_id=? OR right_memory_id=?", (memory_id, memory_id))
            self.save_extraction(memory_id, extraction, model, schema_version)
            self.save_region_activations(memory_id, map_extraction_to_regions(extraction), REGION_MAPPING_VERSION)
            EntityGraphService(self).persist_memory_graph(memory_id, extraction)
            self.index_fts(memory_id)
            memory = self.get_memory(memory_id)
            assert memory is not None
            return {"memory": memory, "revisionNumber": self.row("SELECT MAX(revision_number) AS n FROM memory_revisions WHERE memory_id=?", (memory_id,))["n"]}

    def _memory_graph_snapshot(self, memory_id: str) -> dict[str, Any]:
        return {
            "memory": self.get_memory(memory_id),
            "extractions": self.get_extractions(memory_id),
            "entities": self.rows("SELECT e.* FROM entities e WHERE e.id IN (SELECT entity_id FROM memory_entities WHERE memory_id=? UNION SELECT source_entity_id FROM relationships WHERE memory_id=? UNION SELECT target_entity_id FROM relationships WHERE memory_id=?) ORDER BY e.id", (memory_id, memory_id, memory_id)),
            "entityLinks": self.rows("SELECT * FROM memory_entities WHERE memory_id=? ORDER BY id", (memory_id,)),
            "relationships": self.rows("SELECT * FROM relationships WHERE memory_id=? ORDER BY id", (memory_id,)),
            "regionActivations": self.rows("SELECT * FROM region_activations WHERE memory_id=? ORDER BY mapping_version,id", (memory_id,)),
        }
    def get_memory(self, memory_id: str, *, owner_hash: str | None = None) -> dict[str, Any] | None:
        sql = "SELECT * FROM memories WHERE id=?" + (" AND owner_hash=?" if owner_hash else ""); row = self.row(sql, (memory_id, owner_hash) if owner_hash else (memory_id,)); return self._memory(row)
    def get_memories(self, *, limit: int = 100, offset: int = 0, source: str | None = None, owner_hash: str | None = None) -> list[dict[str, Any]]:
        sql="SELECT * FROM memories WHERE lifecycle_status='active'"; p: list[Any]=[]
        if owner_hash: sql+=" AND owner_hash=?"; p.append(owner_hash)
        if source: sql+=" AND source=?"; p.append(source)
        return [self._memory(r) for r in self.rows(sql+" ORDER BY created_at DESC LIMIT ? OFFSET ?", (*p,limit,offset))]
    def update_memory(self, memory_id: str, **values: Any) -> dict[str, Any] | None:
        allowed={"raw_text","ingestion_date","summary","type","title","confidence","tags","scope","source","owner_hash","strength","importance_bias","memory_layer","lifecycle_status","strength_updated_at","access_count","source_count"}; items={k:(json.dumps(v) if k=="tags" and not isinstance(v,str) else v) for k,v in values.items() if k in allowed}
        if not items: return self.get_memory(memory_id)
        items["updated_at"]=_now(); sql=", ".join(f"{k}=?" for k in items); self.execute(f"UPDATE memories SET {sql} WHERE id=?", (*items.values(),memory_id)); self.index_fts(memory_id); return self.get_memory(memory_id)
    def delete_memory(self, memory_id: str) -> None:
        with self.transaction():
            self.execute("DELETE FROM memories WHERE id=?", (memory_id,))
            self.remove_fts(memory_id)
            self.prune_orphan_entities()
    def _memory(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is not None: row["tags"]=_json(row.get("tags"), []); return row
        return None
    def sync_fts(self) -> None:
        self.execute("DELETE FROM memories_fts"); self.execute("INSERT INTO memories_fts(memory_id,title,summary,raw_text,tags) SELECT id,title,summary,raw_text,tags FROM memories"); self.execute("INSERT INTO memories_fts(memories_fts) VALUES('optimize')")
    def index_fts(self, memory_id: str) -> None:
        row=self.row("SELECT * FROM memories WHERE id=?",(memory_id,)); self.remove_fts(memory_id)
        if row: self.execute("INSERT INTO memories_fts(memory_id,title,summary,raw_text,tags) VALUES(?,?,?,?,?)",(memory_id,row["title"] or "",row["summary"] or "",row["raw_text"],row["tags"] or "[]"))
    def remove_fts(self, memory_id: str) -> None: self.execute("DELETE FROM memories_fts WHERE memory_id=?",(memory_id,))
    def search_fts(self, query: str, *, limit: int = 20, owner_hash: str | None = None) -> list[dict[str, Any]]:
        """Return Node-compatible FTS hits without broadening the query.

        ``src/db.js`` quotes each whitespace-delimited term and combines the
        phrases with ``OR``.  In particular it does *not* append FTS's prefix
        operator, so ``coffee`` must not silently become ``coffee*`` here.
        SQLite FTS returns negative BM25 ranks; preserving that raw score is
        necessary for exact BM25 ordering and the JavaScript threshold rules.
        """
        terms = " OR ".join(
            f'"{term.replace(chr(34), chr(34) * 2)}"'
            for term in str(query).strip().split()
            if term
        )
        if not terms:
            return []
        sql = (
            "SELECT m.*, bm25(memories_fts) AS rank "
            "FROM memories_fts JOIN memories m ON m.id=memories_fts.memory_id "
            "WHERE memories_fts MATCH ? AND m.lifecycle_status='active'"
        )
        params: list[Any] = [terms]
        if owner_hash:
            sql += " AND m.owner_hash=?"
            params.append(owner_hash)
        try:
            return [
                self._memory(row)
                for row in self.rows(sql + " ORDER BY rank LIMIT ?", (*params, limit))
            ]
        except sqlite3.Error:
            # FTS is intentionally best-effort in the Node implementation.
            return []

    # Generic repositories preserve every remaining current table without model coupling.
    def insert(self, table: str, values: Mapping[str, Any], *, ignore_conflict: bool = False) -> int:
        if not table.replace("_", "").isalnum(): raise ValueError("invalid table")
        encoded={k: json.dumps(v) if k.endswith("_json") and not isinstance(v,str) else v for k,v in values.items()}; columns=", ".join(encoded); marks=", ".join("?" for _ in encoded); verb="INSERT OR IGNORE" if ignore_conflict else "INSERT"
        return int(self.execute(f"{verb} INTO {table}({columns}) VALUES({marks})", encoded.values()).lastrowid)
    def records(self, table: str, *, where: str = "", params: Iterable[Any] = (), order_by: str = "") -> list[dict[str, Any]]:
        if not table.replace("_", "").isalnum(): raise ValueError("invalid table")
        suffix=(f" WHERE {where}" if where else "")+(f" ORDER BY {order_by}" if order_by else ""); return [self._decode(r) for r in self.rows(f"SELECT * FROM {table}{suffix}",params)]
    def _decode(self, row: dict[str, Any]) -> dict[str, Any]:
        for key,value in row.items():
            if key.endswith("_json"): row[key]=_json(value, {} if key in {"metadata_json","snapshot_json","annotation_json","comparison_json"} else [])
        return row
    # Entity graph repository.  Normalisation lives in core.entities so this
    # adapter remains a compatible, direct SQLite boundary.
    def create_entity(self, canonical_name: str, kind: str) -> int:
        return int(self.execute("INSERT INTO entities(canonical_name,kind,created_at) VALUES(?,?,?)", (canonical_name, kind, _now())).lastrowid)
    def upsert_entity(self, canonical_name: str, kind: str) -> int:
        self.execute("INSERT INTO entities(canonical_name,kind,created_at) VALUES(?,?,?) ON CONFLICT(canonical_name,kind) DO NOTHING",(canonical_name,kind,_now())); return int(self.row("SELECT id FROM entities WHERE canonical_name=? AND kind=?",(canonical_name,kind))["id"])
    def get_entity(self, entity_id: int) -> dict[str, Any] | None: return self.row("SELECT * FROM entities WHERE id=?", (entity_id,))
    def list_entities(self) -> list[dict[str, Any]]: return self.rows("SELECT id,canonical_name,kind,created_at FROM entities ORDER BY id")
    def update_entity(self, entity_id: int, canonical_name: str, kind: str) -> None: self.execute("UPDATE entities SET canonical_name=?,kind=? WHERE id=?", (canonical_name,kind,entity_id))
    def delete_entity(self, entity_id: int) -> None: self.execute("DELETE FROM entities WHERE id=?", (entity_id,))
    def find_exact_entity_matches(self, value: str, kind: str) -> list[dict[str, Any]]:
        from ..core.entities import normalize_entity_key
        key=normalize_entity_key(value)
        if not key: return []
        return self.rows("""SELECT DISTINCT e.id,e.canonical_name,e.kind FROM entities e LEFT JOIN entity_aliases ea ON ea.entity_id=e.id WHERE e.kind=? AND (ea.normalized_alias=? OR lower(trim(e.canonical_name))=?) ORDER BY e.id ASC""", (kind,key,key))
    def add_entity_alias(self, entity_id: int, alias: str, *, canonical: bool = False) -> None:
        from ..core.entities import normalize_entity_key, normalize_entity_name
        display,key=normalize_entity_name(alias),normalize_entity_key(alias)
        if key: self.execute("INSERT INTO entity_aliases(entity_id,alias,normalized_alias,canonical,created_at) VALUES(?,?,?,?,?) ON CONFLICT(entity_id,normalized_alias) DO UPDATE SET canonical=MAX(entity_aliases.canonical,excluded.canonical)", (entity_id,display,key,int(canonical),_now()))
    def get_entity_aliases(self, entity_id: int) -> list[dict[str, Any]]: return self.rows("SELECT id,entity_id,alias,normalized_alias,canonical,created_at FROM entity_aliases WHERE entity_id=? ORDER BY canonical DESC,alias COLLATE NOCASE ASC,id ASC", (entity_id,))
    def find_fuzzy_entity_candidates(self, values: Iterable[str], kind: str, excluded_entity_id: int) -> list[dict[str, Any]]:
        from ..core.entities import normalize_entity_key
        keys={normalize_entity_key(value) for value in values if normalize_entity_key(value)}
        if not keys: return []
        rows=self.rows("SELECT DISTINCT e.id,e.canonical_name,e.kind,ea.normalized_alias FROM entities e JOIN entity_aliases ea ON ea.entity_id=e.id WHERE e.kind=? AND e.id<>? ORDER BY e.id ASC", (kind,excluded_entity_id))
        found: dict[int,dict[str,Any]]={}
        for row in rows:
            right=set(row["normalized_alias"].split())
            if any((tokens:=set(key.split())) and tokens != right and (tokens <= right or right <= tokens) for key in keys): found[row["id"]]={key:row[key] for key in ("id","canonical_name","kind")}
        return list(found.values())
    def create_resolution_suggestion(self, source_entity_id: int, target_entity_id: int, source_name: str, target_name: str, kind: str, observed_alias: str, normalized_alias: str) -> None:
        self.execute("INSERT OR IGNORE INTO entity_resolution_suggestions(source_entity_id,target_entity_id,source_name,target_name,kind,observed_alias,normalized_alias) VALUES(?,?,?,?,?,?,?)", (source_entity_id,target_entity_id,source_name,target_name,kind,observed_alias,normalized_alias))
    def get_resolution_suggestion(self, suggestion_id: int) -> dict[str, Any] | None:
        return self.row("""SELECT s.*,s.observed_alias AS alias,s.kind AS source_kind,s.kind AS target_kind,COALESCE(source.canonical_name,s.source_name) AS source_name,COALESCE(target.canonical_name,s.target_name) AS target_name FROM entity_resolution_suggestions s LEFT JOIN entities source ON source.id=s.source_entity_id LEFT JOIN entities target ON target.id=s.target_entity_id WHERE s.id=?""", (suggestion_id,))
    def get_resolution_suggestions(self, *, status: str | None = None) -> list[dict[str, Any]]:
        sql="""SELECT s.*,s.observed_alias AS alias,s.kind AS source_kind,s.kind AS target_kind,COALESCE(source.canonical_name,s.source_name) AS source_name,COALESCE(target.canonical_name,s.target_name) AS target_name FROM entity_resolution_suggestions s LEFT JOIN entities source ON source.id=s.source_entity_id LEFT JOIN entities target ON target.id=s.target_entity_id"""
        return self.rows(sql + (" WHERE s.status=?" if status else "") + " ORDER BY s.created_at DESC,s.id DESC", (status,) if status else ())
    def get_resolution_suggestions_for_entity(self, entity_id: int) -> list[dict[str, Any]]:
        return self.rows("""SELECT * FROM entity_resolution_suggestions WHERE source_entity_id=? OR target_entity_id=? ORDER BY created_at DESC,id DESC""", (entity_id,entity_id))
    def set_resolution_status(self, suggestion_id: int, status: str, resolved_at: str) -> None: self.execute("UPDATE entity_resolution_suggestions SET status=?,resolved_at=? WHERE id=?", (status,resolved_at,suggestion_id))
    def reject_pending_suggestions_for_entity(self, entity_id: int, resolved_at: str, *, except_id: int | None = None) -> None:
        sql="UPDATE entity_resolution_suggestions SET status='rejected',resolved_at=? WHERE status='pending' AND (source_entity_id=? OR target_entity_id=?)"; params: tuple[Any,...]=(resolved_at,entity_id,entity_id)
        if except_id is not None: sql+=" AND id<>?"; params+= (except_id,)
        self.execute(sql,params)
    def copy_entity_graph(self, source_id: int, target_id: int) -> None:
        self.execute("INSERT OR IGNORE INTO entity_aliases(entity_id,alias,normalized_alias,canonical,created_at) SELECT ?,alias,normalized_alias,0,created_at FROM entity_aliases WHERE entity_id=?", (target_id,source_id))
        self.execute("INSERT OR IGNORE INTO memory_entities(memory_id,entity_id,mention,role,confidence,created_at) SELECT memory_id,?,mention,role,confidence,created_at FROM memory_entities WHERE entity_id=?", (target_id,source_id))
        self.execute("""INSERT OR IGNORE INTO relationships(source_entity_id,target_entity_id,predicate,memory_id,confidence,evidence,created_at) SELECT CASE WHEN source_entity_id=? THEN ? ELSE source_entity_id END,CASE WHEN target_entity_id=? THEN ? ELSE target_entity_id END,predicate,memory_id,confidence,evidence,created_at FROM relationships WHERE source_entity_id=? OR target_entity_id=?""", (source_id,target_id,source_id,target_id,source_id,source_id))
    def delete_entity_graph(self, entity_id: int) -> None:
        self.execute("DELETE FROM memory_entities WHERE entity_id=?", (entity_id,)); self.execute("DELETE FROM relationships WHERE source_entity_id=? OR target_entity_id=?", (entity_id,entity_id))
    def prune_orphan_entities(self) -> int:
        return int(self.execute("DELETE FROM entities WHERE id NOT IN (SELECT entity_id FROM memory_entities UNION SELECT source_entity_id FROM relationships UNION SELECT target_entity_id FROM relationships)").rowcount)
    def link_memory_entity(self, memory_id: str, entity_id: int, mention: str, role: str | None = None, confidence: float = 1.0) -> int: return self.insert("memory_entities",{"memory_id":memory_id,"entity_id":entity_id,"mention":mention,"role":role,"confidence":confidence,"created_at":_now()},ignore_conflict=True)
    def add_relationship(self, source_entity_id: int, target_entity_id: int, predicate: str, memory_id: str, confidence: float = 1.0, evidence: str | None = None) -> int: return self.insert("relationships",{"source_entity_id":source_entity_id,"target_entity_id":target_entity_id,"predicate":predicate,"memory_id":memory_id,"confidence":confidence,"evidence":evidence,"created_at":_now()},ignore_conflict=True)
    def get_memories_for_entity(self, entity_id: int) -> list[dict[str, Any]]:
        return [self._memory(row) for row in self.rows("SELECT m.*,me.mention,me.role,me.confidence AS entity_confidence FROM memory_entities me JOIN memories m ON m.id=me.memory_id WHERE me.entity_id=? AND m.lifecycle_status='active'", (entity_id,))]
    def get_entities_for_memory(self, memory_id: str) -> list[dict[str, Any]]:
        return self.rows("""SELECT e.id,e.canonical_name,e.kind,me.mention,me.role,me.confidence
            FROM memory_entities me JOIN entities e ON e.id=me.entity_id
            WHERE me.memory_id=? ORDER BY e.canonical_name COLLATE NOCASE,e.id""", (memory_id,))
    def get_relationships_for_entity(self, entity_id: int) -> list[dict[str, Any]]:
        return self.rows("""SELECT r.*,se.canonical_name AS source_name,se.kind AS source_kind,te.canonical_name AS target_name,te.kind AS target_kind FROM relationships r JOIN entities se ON se.id=r.source_entity_id JOIN entities te ON te.id=r.target_entity_id WHERE r.source_entity_id=? OR r.target_entity_id=? ORDER BY r.created_at DESC,r.id DESC""", (entity_id,entity_id))
    def get_relationships_for_memory(self, memory_id: str) -> list[dict[str, Any]]:
        return self.rows("""SELECT r.*,se.canonical_name AS source_name,se.kind AS source_kind,te.canonical_name AS target_name,te.kind AS target_kind FROM relationships r JOIN entities se ON se.id=r.source_entity_id JOIN entities te ON te.id=r.target_entity_id WHERE r.memory_id=?""", (memory_id,))
    def get_structural_memory_links(self, memory_id: str) -> list[dict[str, Any]]:
        """Return the graph candidates used by the related-memory service."""
        entities = self.rows("""SELECT DISTINCT candidate.memory_id,e.id,e.canonical_name,e.kind FROM memory_entities current JOIN memory_entities candidate ON candidate.entity_id=current.entity_id AND candidate.memory_id<>current.memory_id JOIN memories candidate_memory ON candidate_memory.id=candidate.memory_id AND candidate_memory.lifecycle_status='active' JOIN entities e ON e.id=current.entity_id WHERE current.memory_id=? ORDER BY candidate.memory_id,e.canonical_name,e.id""", (memory_id,))
        relationships = self.rows("""SELECT DISTINCT candidate.memory_id,current.source_entity_id,source.canonical_name AS source_name,source.kind AS source_kind,current.predicate,current.target_entity_id,target.canonical_name AS target_name,target.kind AS target_kind FROM relationships current JOIN relationships candidate ON candidate.source_entity_id=current.source_entity_id AND candidate.target_entity_id=current.target_entity_id AND candidate.predicate=current.predicate AND candidate.memory_id<>current.memory_id JOIN memories candidate_memory ON candidate_memory.id=candidate.memory_id AND candidate_memory.lifecycle_status='active' JOIN entities source ON source.id=current.source_entity_id JOIN entities target ON target.id=current.target_entity_id WHERE current.memory_id=? ORDER BY candidate.memory_id,current.predicate""", (memory_id,))
        candidates: dict[str, dict[str, Any]] = {}
        for row in entities:
            candidates.setdefault(row["memory_id"], {"memory_id": row["memory_id"], "shared_entities": [], "shared_relationships": []})["shared_entities"].append({key: value for key, value in row.items() if key != "memory_id"})
        for row in relationships:
            candidates.setdefault(row["memory_id"], {"memory_id": row["memory_id"], "shared_entities": [], "shared_relationships": []})["shared_relationships"].append({key: value for key, value in row.items() if key != "memory_id"})
        return list(candidates.values())
    def serialize_memory(self, memory: Mapping[str, Any], *, include_relationships: bool = True) -> dict[str, Any]:
        """Return the SDK/API memory shape used by the JavaScript application."""
        return {**memory, "extraction": self.get_latest_extraction(memory["id"]), "entities": self.get_entities_for_memory(memory["id"]), "relationships": self.get_relationships_for_memory(memory["id"]) if include_relationships else [], "regions": self.get_region_activations(memory["id"]), "lineage": self.get_memory_lineage(memory["id"])}
    def save_extraction(self, memory_id: str, extraction: Any, model: str, schema_version: int = 1, authoritative: bool = False) -> int: return self.insert("memory_extractions",{"memory_id":memory_id,"extraction_json":extraction,"model":model,"schema_version":schema_version,"authoritative":int(authoritative),"created_at":_now()})
    def get_extractions(self, memory_id: str) -> list[dict[str, Any]]: return self.records("memory_extractions",where="memory_id=?",params=(memory_id,),order_by="created_at ASC,id ASC")
    def save_region_activations(self, memory_id: str, activations: Iterable[Mapping[str, Any]], mapping_version: int = 3) -> None:
        with self.transaction():
            self.execute("DELETE FROM region_activations WHERE memory_id=? AND mapping_version=?",(memory_id,mapping_version))
            for item in activations:
                hemi=item.get("hemispheres") or {}; self.insert("region_activations",{"memory_id":memory_id,"region":item["region"],"weight":item["weight"],"left_weight":hemi.get("left"),"right_weight":hemi.get("right"),"mapping_version":mapping_version,"created_at":_now()})
    def get_region_activations(self, memory_id: str, *, mapping_version: int = 3) -> list[dict[str, Any]]:
        rows = self.rows("SELECT region,weight,left_weight,right_weight,mapping_version FROM region_activations WHERE memory_id=? AND mapping_version=? ORDER BY weight DESC,region ASC", (memory_id,mapping_version))
        return [{"region": row["region"], "weight": row["weight"], "mapping_version": row["mapping_version"], **({"hemispheres": {"left": row["left_weight"], "right": row["right_weight"]}} if row["left_weight"] is not None and row["right_weight"] is not None else {})} for row in rows]
    # Fade lifecycle interface. Keep transaction and timestamp behavior aligned
    # with the existing JavaScript repository.
    def get_memory_access_times(self, memory_id: str, *, since: str | None = None) -> list[str]:
        sql = "SELECT accessed_at FROM memory_access_events WHERE memory_id=?"
        params: tuple[Any, ...] = (memory_id,)
        if since is not None:
            sql += " AND accessed_at>=?"
            params = (memory_id, since)
        return [row["accessed_at"] for row in self.rows(sql + " ORDER BY accessed_at ASC", params)]
    def record_memory_access(self, memory_id: str, accessed_at: str | None = None) -> None:
        instant = accessed_at or _now()
        with self.transaction():
            self.execute("INSERT INTO memory_access_events(memory_id,accessed_at) VALUES(?,?)", (memory_id, instant))
            self.execute("UPDATE memories SET access_count=access_count+1,updated_at=? WHERE id=?", (instant, memory_id))
    def update_memory_lifecycle(self, memory_id: str, *, strength: float | None = None, importance_bias: float | None = None, memory_layer: str | None = None, status: str | None = None, source_count: int | None = None, now: str | None = None) -> dict[str, Any] | None:
        current = self.get_memory(memory_id)
        if current is None:
            raise ValueError(f"Memory not found: {memory_id}")
        instant = now or _now()
        self.execute("UPDATE memories SET strength=?,importance_bias=?,memory_layer=?,lifecycle_status=?,source_count=?,strength_updated_at=?,updated_at=? WHERE id=?", (max(0, min(1, current["strength"] if strength is None else strength)), max(0, min(1, current["importance_bias"] if importance_bias is None else importance_bias)), memory_layer or current["memory_layer"], status or current["lifecycle_status"], current["source_count"] if source_count is None else source_count, instant, instant, memory_id))
        return self.get_memory(memory_id)
    def get_memories_for_lifecycle(self) -> list[dict[str, Any]]:
        return [self._memory(row) for row in self.rows("SELECT * FROM memories WHERE lifecycle_status='active' ORDER BY created_at ASC")]
    # Compatibility aliases for the concise repository names introduced first.
    def record_access(self, memory_id: str, accessed_at: str | None = None) -> None: self.record_memory_access(memory_id, accessed_at)
    def create_source(self, source_id: str, text: str, source: str, ingestion_date: str, metadata: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        now=_now(); values={"id":source_id,"text":text,"source":source,"ingestion_date":ingestion_date,"metadata_json":metadata or {},"created_at":now,"updated_at":now}
        if self._has_column("memory_sources", "content"): values["content"]=text
        self.insert("memory_sources",values); return self.get_source(source_id)
    def get_source(self, source_id: str, *, include_revisions: bool = False) -> dict[str, Any] | None:
        result=self.row("SELECT * FROM memory_sources WHERE id=?",(source_id,))
        if result is not None:
            result=self._decode(result)
            if include_revisions: result["revisions"]=self.records("source_revisions",where="source_id=?",params=(source_id,),order_by="created_at DESC,id DESC")
        return result
    def create_source_revision(self, revision_id: str, source_id: str, text: str, *, author: str | None = None, reason: str | None = None, metadata: Mapping[str, Any] | None = None) -> int:
        values={"id":revision_id,"source_id":source_id,"text":text,"author":author,"reason":reason,"metadata_json":metadata or {},"created_at":_now()}
        if self._has_column("source_revisions", "content"):
            values["content"]=text
            values["revision_number"]=self.row("SELECT COALESCE(MAX(revision_number),0)+1 AS n FROM source_revisions WHERE source_id=?",(source_id,))["n"]
        return self.insert("source_revisions",values)
    def update_source_status(self, source_id: str, status: str, *, increment_attempts: bool = False, error: str | None = None, model: str | None = None, schema_version: int | None = None) -> dict[str, Any] | None:
        self.execute("UPDATE memory_sources SET extraction_status=?, extraction_attempts=extraction_attempts+?, extraction_error=?, extraction_model=COALESCE(?,extraction_model), extraction_schema_version=COALESCE(?,extraction_schema_version), updated_at=? WHERE id=?",(status,int(increment_attempts),error,model,schema_version,_now(),source_id)); return self.get_source(source_id)
    def link_source_memory(self, source_id: str, memory_id: str, action: str, evidence: Any, *, source_revision_id: str | None = None, model: str | None = None, schema_version: int = 1, confidence: float = 0, reason: str = "") -> int: return self.insert("source_memory_links",{"source_id":source_id,"source_revision_id":source_revision_id,"memory_id":memory_id,"action":action,"evidence_json":evidence or [],"extraction_model":model,"extraction_schema_version":schema_version,"decision_confidence":confidence,"decision_reason":reason,"created_at":_now()})
    def get_source_memory_links(self, source_id: str) -> list[dict[str, Any]]:
        return self.records("source_memory_links", where="source_id=?", params=(source_id,), order_by="created_at ASC,id ASC")
    def add_revision(self, memory_id: str, snapshot: Any) -> int:
        number=self.row("SELECT COALESCE(MAX(revision_number),0)+1 AS n FROM memory_revisions WHERE memory_id=?",(memory_id,))["n"]; return self.insert("memory_revisions",{"memory_id":memory_id,"revision_number":number,"snapshot_json":snapshot,"created_at":_now()})
    def revisions(self, memory_id: str) -> list[dict[str, Any]]: return self.records("memory_revisions",where="memory_id=?",params=(memory_id,),order_by="revision_number DESC,id DESC")
    def add_lineage(self, parent_id: str, child_id: str, relationship: str) -> int: return self.insert("memory_lineage",{"parent_id":parent_id,"child_id":child_id,"relationship":relationship,"created_at":_now()},ignore_conflict=True)
    def get_memory_lineage(self, memory_id: str) -> list[dict[str, Any]]:
        return self.rows("SELECT parent_id,child_id,relationship,created_at FROM memory_lineage WHERE parent_id=? OR child_id=? ORDER BY created_at,parent_id,child_id", (memory_id, memory_id))
    def get_comparison(self, left_memory_id: str, right_memory_id: str, input_hash: str, model: str, schema_version: int) -> dict[str, Any] | None:
        row = self.row("SELECT * FROM memory_comparisons WHERE left_memory_id=? AND right_memory_id=? AND input_hash=? AND model=? AND schema_version=?", (left_memory_id, right_memory_id, input_hash, model, schema_version))
        return self._decode(row) if row else None
    def save_comparison(self, left_memory_id: str, right_memory_id: str, input_hash: str, model: str, schema_version: int, comparison: Any, generated_at: str | None = None) -> int:
        with self.transaction():
            self.execute("DELETE FROM memory_comparisons WHERE left_memory_id=? AND right_memory_id=? AND model=? AND schema_version=?", (left_memory_id, right_memory_id, model, schema_version))
            return self.insert("memory_comparisons", {"left_memory_id":left_memory_id,"right_memory_id":right_memory_id,"input_hash":input_hash,"model":model,"schema_version":schema_version,"comparison_json":comparison,"generated_at":generated_at or _now()})
    def enqueue_job(self, table: str, values: Mapping[str, Any]) -> int:
        if table not in {"annotation_jobs","vector_index_jobs","ingestion_jobs"}: raise ValueError("unknown job table")
        now=_now(); return self.insert(table,{**values,"available_at":values.get("available_at",now),"created_at":values.get("created_at",now),"updated_at":values.get("updated_at",now)},ignore_conflict=True)
    def claim_job(self, table: str, *, now: str | None = None) -> dict[str, Any] | None:
        if table not in {"annotation_jobs","vector_index_jobs","ingestion_jobs"}: raise ValueError("unknown job table")
        now=now or _now()
        with self.transaction():
            job=self.row(f"SELECT * FROM {table} WHERE status='pending' AND available_at<=? ORDER BY available_at,id LIMIT 1",(now,))
            if job is None: return None
            self.execute(f"UPDATE {table} SET status='processing',attempts=attempts+1,claimed_at=?,updated_at=? WHERE id=? AND status='pending'",(now,now,job["id"]))
            return self.row(f"SELECT * FROM {table} WHERE id=?",(job["id"],))

    # Durable worker queues.  These deliberately expose the same small state
    # machine as the JavaScript repository: pending -> processing -> completed
    # (or pending again / failed).  Every transition is persisted so jobs can
    # safely outlive a worker process.
    def _memory_version(self, memory_id: str) -> int:
        row = self.row("SELECT version FROM memories WHERE id=?", (memory_id,))
        if row is None: raise ValueError(f"Memory not found: {memory_id}")
        return int(row["version"])
    def enqueue_annotation_job(self, memory_id: str, *, source_id: str | None = None, model: str, schema_version: int, max_attempts: int = 5, now: str | None = None) -> int:
        return self.enqueue_job("annotation_jobs", {"memory_id": memory_id, "source_id": source_id, "memory_version": self._memory_version(memory_id), "model": model, "schema_version": schema_version, "max_attempts": max_attempts, "available_at": now or _now()})
    def enqueue_vector_index_job(self, memory_id: str, *, source_id: str | None = None, max_attempts: int = 8, now: str | None = None) -> int:
        return self.enqueue_job("vector_index_jobs", {"memory_id": memory_id, "source_id": source_id, "memory_version": self._memory_version(memory_id), "max_attempts": max_attempts, "available_at": now or _now()})
    def enqueue_ingestion_job(self, source_id: str, *, max_attempts: int = 5, now: str | None = None) -> int:
        return self.enqueue_job("ingestion_jobs", {"source_id": source_id, "max_attempts": max_attempts, "available_at": now or _now()})
    def get_annotation_status(self, memory_id: str) -> str | None:
        row=self.row("SELECT status FROM annotation_jobs WHERE memory_id=? ORDER BY memory_version DESC,id DESC LIMIT 1", (memory_id,)); return row["status"] if row else None
    def get_vector_index_status(self, memory_id: str) -> str | None:
        row=self.row("SELECT status FROM vector_index_jobs WHERE memory_id=? ORDER BY memory_version DESC,id DESC LIMIT 1", (memory_id,)); return row["status"] if row else None
    def get_ingestion_status(self, source_id: str) -> str | None:
        row=self.row("SELECT status FROM ingestion_jobs WHERE source_id=? ORDER BY id DESC LIMIT 1", (source_id,)); return row["status"] if row else None
    def _recover_jobs(self, table: str, *, now: str, retry_at: str, stale_before: str) -> int:
        return int(self.execute(f"UPDATE {table} SET status='pending',available_at=?,claimed_at=NULL,updated_at=? WHERE status='processing' AND claimed_at<?", (retry_at, now, stale_before)).rowcount)
    def recover_annotation_jobs(self, *, now: str, retry_at: str | None = None, stale_before: str) -> int: return self._recover_jobs("annotation_jobs", now=now, retry_at=retry_at or now, stale_before=stale_before)
    def recover_vector_index_jobs(self, *, now: str, retry_at: str | None = None, stale_before: str) -> int: return self._recover_jobs("vector_index_jobs", now=now, retry_at=retry_at or now, stale_before=stale_before)
    def recover_ingestion_jobs(self, *, now: str, retry_at: str | None = None, stale_before: str) -> int: return self._recover_jobs("ingestion_jobs", now=now, retry_at=retry_at or now, stale_before=stale_before)
    def _retry_job(self, table: str, *, job_id: int, error: str, retry_at: str, updated_at: str, terminal: bool = False) -> None:
        self.execute(f"UPDATE {table} SET status=?,available_at=?,claimed_at=NULL,last_error=?,updated_at=? WHERE id=?", ("failed" if terminal else "pending", retry_at, error, updated_at, job_id))
    def retry_annotation_job(self, **values: Any) -> None: self._retry_job("annotation_jobs", **values)
    def retry_vector_index_job(self, **values: Any) -> None: self._retry_job("vector_index_jobs", **values)
    def retry_ingestion_job(self, **values: Any) -> None: self._retry_job("ingestion_jobs", **values)
    def _complete_job(self, table: str, *, job_id: int, completed_at: str) -> None:
        self.execute(f"UPDATE {table} SET status='completed',completed_at=?,claimed_at=NULL,last_error=NULL,updated_at=? WHERE id=?", (completed_at, completed_at, job_id))
    def complete_annotation_job(self, *, job_id: int, completed_at: str) -> None: self._complete_job("annotation_jobs", job_id=job_id, completed_at=completed_at)
    def complete_vector_index_job(self, *, job_id: int, completed_at: str) -> None: self._complete_job("vector_index_jobs", job_id=job_id, completed_at=completed_at)
    def complete_ingestion_job(self, *, job_id: int, completed_at: str) -> None: self._complete_job("ingestion_jobs", job_id=job_id, completed_at=completed_at)
    def _fail_job(self, table: str, job_id: int, *, error: str, failed_at: str, **_: Any) -> None:
        self.execute(f"UPDATE {table} SET status='failed',last_error=?,claimed_at=NULL,updated_at=? WHERE id=?", (error, failed_at, job_id))
    def fail_annotation_job(self, job_id: int, **values: Any) -> None: self._fail_job("annotation_jobs", job_id, **values)
    def fail_vector_index_job(self, job_id: int, **values: Any) -> None: self._fail_job("vector_index_jobs", job_id, **values)
    def fail_ingestion_job(self, job_id: int, **values: Any) -> None: self._fail_job("ingestion_jobs", job_id, **values)
    def claim_annotation_job(self, *, now: str | None = None) -> dict[str, Any] | None: return self.claim_job("annotation_jobs", now=now)
    def claim_vector_index_job(self, *, now: str | None = None) -> dict[str, Any] | None: return self.claim_job("vector_index_jobs", now=now)
    def claim_ingestion_job(self, *, now: str | None = None) -> dict[str, Any] | None: return self.claim_job("ingestion_jobs", now=now)
    def get_latest_extraction(self, memory_id: str) -> dict[str, Any] | None:
        row=self.row("SELECT * FROM memory_extractions WHERE memory_id=? ORDER BY created_at DESC,id DESC LIMIT 1", (memory_id,)); return self._decode(row) if row else None
    def save_cognitive_annotation(self, *, memory_id: str, annotation: Any, model: str, schema_version: int, now: str | None = None) -> None:
        self.execute("INSERT INTO cognitive_annotations(memory_id,memory_version,annotation_json,model,schema_version,created_at) VALUES(?,?,?,?,?,?) ON CONFLICT(memory_id,memory_version,schema_version) DO UPDATE SET annotation_json=excluded.annotation_json,model=excluded.model,created_at=excluded.created_at", (memory_id, self._memory_version(memory_id), json.dumps(annotation), model, schema_version, now or _now()))
    def complete_cognitive_annotation(self, *, memory_id: str, expected_version: int, annotation: Any, activations: Iterable[Mapping[str, Any]], mapping_version: int, model: str, schema_version: int, job_id: int, completed_at: str) -> bool:
        # Recheck version inside the transaction: an old worker may have spent
        # minutes in an LLM call while a newer memory revision was saved.
        with self.transaction():
            if self._memory_version(memory_id) != expected_version:
                self.complete_annotation_job(job_id=job_id, completed_at=completed_at)
                return False
            self.save_cognitive_annotation(memory_id=memory_id, annotation=annotation, model=model, schema_version=schema_version, now=completed_at)
            self.save_region_activations(memory_id, activations, mapping_version)
            self.complete_annotation_job(job_id=job_id, completed_at=completed_at)
            return True

# Clear aliases for callers that use repository wording in the migration plan.
SQLiteRepository = SQLiteAdapter
Database = SQLiteAdapter
