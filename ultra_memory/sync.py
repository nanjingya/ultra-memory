"""Conflict-Free (CRDT / LWW + Tombstone) Multi-Device & Team Sync Engine.

Allows seamless, zero-cloud-lock-in synchronization across laptops or team repos
via any Git repository, iCloud Drive, Dropbox, OneDrive, or Syncthing folder
without ever corrupting SQLite binary WAL files.

Features:
  - Deterministic LWW (Last-Write-Wins) + Counter-Max merge for memories, profiles & graph edges
  - Tombstone propagation so deleted memories never resurrect across devices
  - Optional authenticated passphrase encryption (PBKDF2-HMAC-SHA256 + Encrypt-then-MAC,
    100% Python stdlib, zero external dependencies)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .consolidator import get_embedding

if TYPE_CHECKING:
    from .engine import MemoryEngine


_MAGIC_ENC = "UMEM_ENC_V1"


def _xor_keystream(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    """Counter-mode SHA-256 stream cipher (used inside Encrypt-then-HMAC)."""
    out = bytearray(len(data))
    blocks = (len(data) + 31) // 32
    for counter in range(blocks):
        block_key = hashlib.sha256(enc_key + nonce + struct.pack("<Q", counter)).digest()
        start = counter * 32
        end = min(len(data), start + 32)
        for i in range(start, end):
            out[i] = data[i] ^ block_key[i - start]
    return bytes(out)


def encrypt_bundle(plaintext_bytes: bytes, passphrase: str) -> bytes:
    """Compress and encrypt sync bundle with PBKDF2-HMAC-SHA256 + Encrypt-then-MAC."""
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    key_material = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, 100_000, dklen=64)
    enc_key, mac_key = key_material[:32], key_material[32:]

    compressed = zlib.compress(plaintext_bytes, level=6)
    ciphertext = _xor_keystream(enc_key, nonce, compressed)
    mac = hmac.new(mac_key, salt + nonce + ciphertext, hashlib.sha256).digest()

    envelope = {
        "magic": _MAGIC_ENC,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        "mac": base64.b64encode(mac).decode("ascii"),
    }
    return json.dumps(envelope, indent=2).encode("utf-8")


def decrypt_bundle(raw_bytes: bytes, passphrase: str) -> bytes:
    """Verify HMAC-SHA256 tag and decrypt an encrypted sync bundle."""
    env = json.loads(raw_bytes.decode("utf-8"))
    if env.get("magic") != _MAGIC_ENC:
        raise ValueError("Not an encrypted ultra-memory bundle")

    salt = base64.b64decode(env["salt"])
    nonce = base64.b64decode(env["nonce"])
    ciphertext = base64.b64decode(env["ciphertext"])
    expected_mac = base64.b64decode(env["mac"])

    key_material = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, 100_000, dklen=64)
    enc_key, mac_key = key_material[:32], key_material[32:]
    actual_mac = hmac.new(mac_key, salt + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(actual_mac, expected_mac):
        raise ValueError("Invalid passphrase or tampered sync bundle (HMAC mismatch)")

    compressed = _xor_keystream(enc_key, nonce, ciphertext)
    return zlib.decompress(compressed)


def build_sync_state(engine: MemoryEngine, *, scope: str | None = None) -> dict[str, Any]:
    """Export deterministic snapshot of memories, profiles, graph edges, and tombstones."""
    store = engine.store
    where_scope = "WHERE scope = ?" if scope else ""
    params = [scope] if scope else []

    with store._lock:
        mem_rows = store._conn.execute(
            f"""
            SELECT id, scope, kind, tier, title, content, tags, metadata, importance,
                   access_count, reinforced_count, superseded_by, source_agent,
                   created_at, updated_at, last_accessed_at
            FROM memories {where_scope}
            ORDER BY id ASC
            """,
            params,
        ).fetchall()
        prof_rows = store._conn.execute(
            f"SELECT scope, key, value, history, updated_at FROM profiles {where_scope} ORDER BY scope, key",
            params,
        ).fetchall()
        edge_rows = store._conn.execute(
            f"""
            SELECT id, scope, subject, predicate, object, edge_type, memory_id,
                   event_time, event_end_time, valid_from, valid_to
            FROM graph_edges {where_scope}
            ORDER BY id ASC
            """,
            params,
        ).fetchall()
        tomb_rows = store._conn.execute(
            f"SELECT id, scope, deleted_at FROM deleted_tombstones {where_scope} ORDER BY id ASC",
            params,
        ).fetchall()

    return {
        "format": "ultra-memory-sync-v1",
        "memories": [dict(r) for r in mem_rows],
        "profiles": [dict(r) for r in prof_rows],
        "graph_edges": [dict(r) for r in edge_rows],
        "tombstones": [dict(r) for r in tomb_rows],
    }


def merge_sync_state(engine: MemoryEngine, remote: dict[str, Any]) -> dict[str, int]:
    """CRDT / LWW merge of a remote sync state into the local SQLite database."""
    if remote.get("format") != "ultra-memory-sync-v1":
        raise ValueError("Unsupported sync bundle format")

    store = engine.store
    stats = {"inserted": 0, "updated": 0, "deleted": 0, "profiles_merged": 0, "edges_merged": 0}

    # 1. Apply remote tombstones first
    remote_tombs: dict[str, float] = {}
    with store._lock:
        local_tombs = {
            r["id"]: float(r["deleted_at"])
            for r in store._conn.execute("SELECT id, deleted_at FROM deleted_tombstones").fetchall()
        }

    for t in remote.get("tombstones", []):
        tid = str(t["id"])
        del_at = float(t["deleted_at"])
        remote_tombs[tid] = max(remote_tombs.get(tid, 0.0), del_at)
        if del_at > local_tombs.get(tid, 0.0):
            local_tombs[tid] = del_at
            with store._lock:
                with store._conn:
                    store._conn.execute(
                        "INSERT OR REPLACE INTO deleted_tombstones (id, scope, deleted_at) VALUES (?, ?, ?)",
                        (tid, t.get("scope", "global"), del_at),
                    )
            cur_mem = store.get(tid)
            if cur_mem and cur_mem.updated_at <= del_at:
                store.delete(tid)
                stats["deleted"] += 1

    # 2. Merge memories (LWW on updated_at + counter-max for access_count & reinforced_count)
    for m in remote.get("memories", []):
        mid = str(m["id"])
        m_updated = float(m["updated_at"])
        if mid in local_tombs and local_tombs[mid] >= m_updated:
            continue

        existing = store.get(mid)
        tags_list = json.loads(m["tags"]) if isinstance(m["tags"], str) else (m.get("tags") or [])
        meta_dict = json.loads(m["metadata"]) if isinstance(m["metadata"], str) else (m.get("metadata") or {})

        if existing is None:
            emb = get_embedding(f"{m['title']}\n{m['content']}")
            store.insert(
                record_id=mid,
                scope=str(m["scope"]),
                kind=str(m["kind"]),
                tier=str(m["tier"]),
                title=str(m["title"]),
                content=str(m["content"]),
                tags=tags_list,
                metadata=meta_dict,
                importance=float(m["importance"]),
                source_agent=str(m.get("source_agent", "sync")),
                embedding=emb,
                created_at=float(m["created_at"]),
            )
            with store._lock:
                with store._conn:
                    store._conn.execute(
                        """
                        UPDATE memories
                        SET access_count = ?, reinforced_count = ?, superseded_by = ?,
                            updated_at = ?, last_accessed_at = ?
                        WHERE id = ?
                        """,
                        (
                            int(m.get("access_count", 0)),
                            int(m.get("reinforced_count", 1)),
                            m.get("superseded_by"),
                            m_updated,
                            float(m.get("last_accessed_at", m_updated)),
                            mid,
                        ),
                    )
            stats["inserted"] += 1
        elif m_updated > existing.updated_at + 1e-6:
            emb = get_embedding(f"{m['title']}\n{m['content']}")
            store.update(
                mid,
                title=str(m["title"]),
                content=str(m["content"]),
                kind=str(m["kind"]),
                tier=str(m["tier"]),
                tags=tags_list,
                metadata=meta_dict,
                importance=float(m["importance"]),
                embedding=emb,
            )
            with store._lock:
                with store._conn:
                    store._conn.execute(
                        """
                        UPDATE memories
                        SET access_count = ?, reinforced_count = ?, superseded_by = ?,
                            updated_at = ?, last_accessed_at = ?
                        WHERE id = ?
                        """,
                        (
                            max(existing.access_count, int(m.get("access_count", 0))),
                            max(existing.reinforced_count, int(m.get("reinforced_count", 1))),
                            m.get("superseded_by") or existing.superseded_by,
                            m_updated,
                            max(existing.last_accessed_at, float(m.get("last_accessed_at", m_updated))),
                            mid,
                        ),
                    )
            stats["updated"] += 1

    # 3. Merge profiles (LWW on updated_at)
    with store._lock:
        for p in remote.get("profiles", []):
            row = store._conn.execute(
                "SELECT updated_at FROM profiles WHERE scope = ? AND key = ?",
                (p["scope"], p["key"]),
            ).fetchone()
            p_upd = float(p["updated_at"])
            if row is None or p_upd > float(row["updated_at"]) + 1e-6:
                with store._conn:
                    store._conn.execute(
                        """
                        INSERT OR REPLACE INTO profiles (scope, key, value, history, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (p["scope"], p["key"], p["value"], p.get("history", "[]"), p_upd),
                    )
                stats["profiles_merged"] += 1

    # 4. Merge bi-temporal graph edges
    with store._lock:
        for e in remote.get("graph_edges", []):
            eid = str(e["id"])
            if e.get("memory_id") and e["memory_id"] in local_tombs:
                continue
            row = store._conn.execute("SELECT valid_to FROM graph_edges WHERE id = ?", (eid,)).fetchone()
            if row is None:
                with store._conn:
                    store._conn.execute(
                        """
                        INSERT INTO graph_edges (
                            id, scope, subject, predicate, object, edge_type, memory_id,
                            event_time, event_end_time, valid_from, valid_to
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            eid,
                            e["scope"],
                            e["subject"],
                            e["predicate"],
                            e["object"],
                            e.get("edge_type", "relation"),
                            e.get("memory_id"),
                            float(e.get("event_time", e["valid_from"])),
                            e.get("event_end_time"),
                            float(e["valid_from"]),
                            e.get("valid_to"),
                        ),
                    )
                stats["edges_merged"] += 1
            elif row["valid_to"] is None and e.get("valid_to") is not None:
                with store._conn:
                    store._conn.execute(
                        "UPDATE graph_edges SET valid_to = ?, event_end_time = COALESCE(event_end_time, ?) WHERE id = ?",
                        (float(e["valid_to"]), e.get("event_end_time"), eid),
                    )
                stats["edges_merged"] += 1

    return stats


def sync_export_file(
    engine: MemoryEngine,
    bundle_path: str | Path,
    *,
    scope: str | None = None,
    passphrase: str | None = None,
) -> dict[str, Any]:
    """Export sync state to a JSON or encrypted `.enc` file."""
    state = build_sync_state(engine, scope=scope)
    raw = json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")
    out_bytes = encrypt_bundle(raw, passphrase) if passphrase else raw
    path = Path(bundle_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out_bytes)
    return {
        "bundle_path": str(path),
        "encrypted": bool(passphrase),
        "memories": len(state["memories"]),
        "graph_edges": len(state["graph_edges"]),
    }


def sync_import_file(
    engine: MemoryEngine,
    bundle_path: str | Path,
    *,
    passphrase: str | None = None,
) -> dict[str, Any]:
    """Import and CRDT-merge a JSON or encrypted `.enc` sync bundle."""
    path = Path(bundle_path)
    raw = path.read_bytes()
    if passphrase:
        raw = decrypt_bundle(raw, passphrase)
    else:
        probe = json.loads(raw.decode("utf-8"))
        if probe.get("magic") == _MAGIC_ENC:
            raise ValueError("Bundle is encrypted; provide --passphrase / ULTRA_MEMORY_SYNC_KEY")
    state = json.loads(raw.decode("utf-8"))
    return merge_sync_state(engine, state)


def sync_bidirectional_dir(
    engine: MemoryEngine,
    sync_dir: str | Path,
    *,
    scope: str | None = None,
    passphrase: str | None = None,
) -> dict[str, Any]:
    """Pull-merge-push bidirectional sync via a shared Git / Cloud-Drive folder."""
    folder = Path(sync_dir)
    folder.mkdir(parents=True, exist_ok=True)
    fname = "ultra-memory.sync.enc" if passphrase else "ultra-memory.sync.json"
    bundle = folder / fname

    merge_res = {"inserted": 0, "updated": 0, "deleted": 0, "profiles_merged": 0, "edges_merged": 0}
    if bundle.exists():
        merge_res = sync_import_file(engine, bundle, passphrase=passphrase)

    export_res = sync_export_file(engine, bundle, scope=scope, passphrase=passphrase)
    return {"sync_file": str(bundle), "merged": merge_res, "exported": export_res}
