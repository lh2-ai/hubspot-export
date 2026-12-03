"""Output storage (S3 or local disk), checkpoint state, and part-file writer.

Layout under <S3_URI>/<S3_FOLDER>/<RUN_ID>/ (S3_FOLDER defaults to "hubspot"):

    _state/<step_id>.json        checkpoint for each step (source of truth for resume)
    _state/_lock.json            soft lock so two instances don't run the same RUN_ID
    _logs/<host>-<start>.log     run logs
    _manifest.json               summary written at the end of each run
    <area>/...                   exported data (.jsonl.gz parts, .json, raw blobs)

Every write is a whole-object PUT to a deterministic key, so re-running a step after a
crash overwrites the same keys instead of creating duplicates.
"""
from __future__ import annotations

import asyncio
import gzip
import io
import json
import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Config
from .http import dumps

log = logging.getLogger("storage")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Storage:
    """Async facade; blocking I/O runs in worker threads."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.root = f"{cfg.s3_prefix}/{cfg.run_id}".strip("/")

    def key(self, rel: str) -> str:
        return f"{self.root}/{rel.lstrip('/')}"

    def uri(self, rel: str) -> str:
        raise NotImplementedError

    # Implemented by subclasses (sync)
    def _put(self, key: str, data: bytes, content_type: str) -> None: ...
    def _put_file(self, key: str, path: str, content_type: str | None) -> None: ...
    def _get(self, key: str) -> bytes | None: ...
    def _size(self, key: str) -> int | None: ...
    def _list(self, prefix: str) -> list[str]: ...

    async def put_bytes(self, rel: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        await asyncio.to_thread(self._put, self.key(rel), data, content_type)

    async def put_json(self, rel: str, obj: Any) -> None:
        data = json.dumps(obj, ensure_ascii=False, indent=1, default=str).encode()
        await self.put_bytes(rel, data, "application/json")

    async def put_file(self, rel: str, path: str, content_type: str | None = None) -> None:
        await asyncio.to_thread(self._put_file, self.key(rel), path, content_type)

    async def get_bytes(self, rel: str) -> bytes | None:
        return await asyncio.to_thread(self._get, self.key(rel))

    async def get_json(self, rel: str) -> Any:
        data = await self.get_bytes(rel)
        return None if data is None else json.loads(data)

    async def size(self, rel: str) -> int | None:
        return await asyncio.to_thread(self._size, self.key(rel))

    async def list(self, rel_prefix: str) -> list[str]:
        """List keys under a prefix, returned relative to the run root, sorted."""
        keys = await asyncio.to_thread(self._list, self.key(rel_prefix))
        cut = len(self.root) + 1
        return sorted(k[cut:] for k in keys)

    async def read_jsonl_gz(self, rel: str) -> list[dict]:
        data = await self.get_bytes(rel)
        if data is None:
            return []
        text = gzip.decompress(data).decode()
        return [json.loads(line) for line in text.splitlines() if line]


class S3Storage(Storage):
    def __init__(self, cfg: Config):
        super().__init__(cfg)
        import boto3
        from boto3.s3.transfer import TransferConfig
        from botocore.config import Config as BotoConfig

        self.bucket = cfg.s3_bucket
        self.s3 = boto3.client(
            "s3",
            endpoint_url=cfg.s3_endpoint_url,
            region_name=cfg.s3_region,
            config=BotoConfig(retries={"max_attempts": 10, "mode": "adaptive"}, max_pool_connections=64,
                              s3={"use_arn_region": True}),
        )
        self.transfer = TransferConfig(multipart_threshold=64 * 1024 * 1024, multipart_chunksize=64 * 1024 * 1024, max_concurrency=4)
        self.extra: dict[str, str] = {}
        if cfg.s3_storage_class:
            self.extra["StorageClass"] = cfg.s3_storage_class
        if cfg.s3_sse:
            self.extra["ServerSideEncryption"] = cfg.s3_sse
        if cfg.s3_kms_key_id:
            self.extra["SSEKMSKeyId"] = cfg.s3_kms_key_id

    def uri(self, rel: str) -> str:
        return f"s3://{self.bucket}/{self.key(rel)}"

    def _put(self, key: str, data: bytes, content_type: str) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type, **self.extra)

    def _put_file(self, key: str, path: str, content_type: str | None) -> None:
        extra = dict(self.extra)
        if content_type:
            extra["ContentType"] = content_type
        self.s3.upload_file(path, self.bucket, key, ExtraArgs=extra or None, Config=self.transfer)

    def _get(self, key: str) -> bytes | None:
        try:
            return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except self.s3.exceptions.NoSuchKey:
            return None

    def _size(self, key: str) -> int | None:
        from botocore.exceptions import ClientError

        try:
            return int(self.s3.head_object(Bucket=self.bucket, Key=key)["ContentLength"])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def _list(self, prefix: str) -> list[str]:
        keys: list[str] = []
        paginator = self.s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            keys.extend(obj["Key"] for obj in page.get("Contents", []))
        return keys


class LocalStorage(Storage):
    """Writes to a local directory. For testing without S3."""

    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self.base = Path(cfg.local_output_dir)

    def uri(self, rel: str) -> str:
        return str(self.base / self.key(rel))

    def _path(self, key: str) -> Path:
        return self.base / key

    def _put(self, key: str, data: bytes, content_type: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)

    def _put_file(self, key: str, path: str, content_type: str | None) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, p)

    def _get(self, key: str) -> bytes | None:
        p = self._path(key)
        return p.read_bytes() if p.exists() else None

    def _size(self, key: str) -> int | None:
        p = self._path(key)
        return p.stat().st_size if p.exists() else None

    def _list(self, prefix: str) -> list[str]:
        p = self._path(prefix)
        # prefix may be a directory or a partial filename
        root = p if p.is_dir() else p.parent
        if not root.exists():
            return []
        out = []
        for f in root.rglob("*"):
            if f.is_file() and not f.name.endswith(".tmp"):
                k = str(f.relative_to(self.base))
                if k.startswith(prefix):
                    out.append(k)
        return out


def make_storage(cfg: Config) -> Storage:
    return S3Storage(cfg) if cfg.storage == "s3" else LocalStorage(cfg)


# ---------------------------------------------------------------------- state

class StateStore:
    """Per-step checkpoints stored next to the data (so any instance can resume)."""

    def __init__(self, storage: Storage):
        self.storage = storage
        self._cache: dict[str, dict] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _rel(self, step_id: str) -> str:
        return f"_state/{step_id}.json"

    async def load(self, step_id: str) -> dict:
        if step_id not in self._cache:
            self._cache[step_id] = await self.storage.get_json(self._rel(step_id)) or {"status": "pending"}
        return self._cache[step_id]

    async def save(self, step_id: str, state: dict) -> None:
        lock = self._locks.setdefault(step_id, asyncio.Lock())
        async with lock:
            state["updated_at"] = utcnow()
            self._cache[step_id] = state
            await self.storage.put_json(self._rel(step_id), state)

    async def update(self, step_id: str, **fields: Any) -> dict:
        state = dict(await self.load(step_id))
        state.update(fields)
        await self.save(step_id, state)
        return state

    async def reset(self, step_id: str) -> None:
        await self.save(step_id, {"status": "pending", "reset_at": utcnow()})

    async def all(self) -> dict[str, dict]:
        keys = await self.storage.list("_state/")
        out = {}
        for k in keys:
            name = k[len("_state/"):-len(".json")]
            if name.startswith("_"):
                continue
            out[name] = await self.storage.get_json(k) or {}
        return out


# ---------------------------------------------------------------- part writer

class PartWriter:
    """Buffers records and writes numbered gzip JSON-lines parts.

    Part numbers are persisted in the step checkpoint, so after a restart the writer
    continues at the next number and any half-written part is simply overwritten.
    """

    def __init__(self, storage: Storage, base: str, records_per_part: int, next_part: int = 0):
        self.storage = storage
        self.base = base.rstrip("/")
        self.records_per_part = records_per_part
        self.next_part = next_part
        self.buffer: list[dict] = []
        self.written = 0

    def add(self, records: list[dict]) -> None:
        self.buffer.extend(records)

    @property
    def full(self) -> bool:
        return len(self.buffer) >= self.records_per_part

    async def flush(self) -> int:
        """Write the buffer as one part. Returns the number of records written."""
        if not self.buffer:
            return 0
        bio = io.BytesIO()
        with gzip.GzipFile(fileobj=bio, mode="wb", compresslevel=6, mtime=0) as gz:
            for rec in self.buffer:
                gz.write(dumps(rec).encode())
                gz.write(b"\n")
        rel = f"{self.base}/part-{self.next_part:05d}.jsonl.gz"
        await self.storage.put_bytes(rel, bio.getvalue(), "application/gzip")
        n = len(self.buffer)
        self.written += n
        self.next_part += 1
        self.buffer = []
        return n
