"""One writer per job. Readers always see the last atomic GCS snapshot."""

import json
from datetime import datetime, timezone
from uuid import UUID

from google.api_core.exceptions import NotFound
from google.cloud.storage.retry import DEFAULT_RETRY

from app.services.jobs.result_manager import ResultManager

IO = {"timeout": 5, "retry": DEFAULT_RETRY.with_deadline(10)}


class SharedResults(ResultManager):
    def __init__(self, bucket, ttl_seconds=None):
        super().__init__(ttl_seconds)
        self.bucket = bucket

    def _save(self, job_id, **changes):
        entry = dict(self._store[job_id], **changes)
        blob = self.bucket.blob(f"jobs/{job_id}.json")
        blob.cache_control = "no-store"
        blob.upload_from_string(
            json.dumps(entry, default=datetime.isoformat),
            content_type="application/json", **IO,
        )
        if entry["completed_at"]:
            del self._store[job_id]
        else:
            self._store[job_id] = entry

    def create(self, job_id, job_type):
        super().create(job_id, job_type)
        try:
            self._save(job_id)
        except Exception:
            self._store.pop(job_id, None)
            raise

    def set_processing(self, job_id):
        self._save(job_id, status="processing")

    def set_completed(self, job_id, result):
        self._save(job_id, status="completed", result=result,
                   completed_at=datetime.now(timezone.utc))

    def set_failed(self, job_id, error):
        self._save(job_id, status="failed", error=error,
                   completed_at=datetime.now(timezone.utc))

    def get(self, job_id):
        try:
            if str(UUID(job_id)) != job_id:
                return None
        except ValueError:
            return None
        try:
            raw = self.bucket.blob(f"jobs/{job_id}.json").download_as_bytes(**IO)
        except NotFound:
            return None
        entry = json.loads(raw)
        for field in ("created_at", "completed_at"):
            if entry[field]:
                entry[field] = datetime.fromisoformat(entry[field])
        if (datetime.now(timezone.utc) - entry["created_at"]).total_seconds() > self._ttl_seconds:
            return None
        return entry
