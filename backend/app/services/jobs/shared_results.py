"""One writer per job. Readers always see the last atomic GCS snapshot."""

import json
from datetime import datetime, timezone
from uuid import UUID

from google.api_core.exceptions import NotFound, PreconditionFailed
from google.cloud.storage.retry import DEFAULT_RETRY

from app.services.jobs.result_manager import ResultManager

IO = {"timeout": 5, "retry": DEFAULT_RETRY.with_deadline(10)}
INTERRUPTED = dict(status="failed", error_code="JOB_INTERRUPTED",
                   error="Job interrupted or execution deadline exceeded.")


class SharedResults(ResultManager):
    def __init__(self, bucket, ttl_seconds=None):
        super().__init__(ttl_seconds)
        self.bucket = bucket
        self.generations = {}

    def _save(self, job_id, **changes):
        entry = dict(self._store[job_id], **changes)
        blob = self.bucket.blob(f"jobs/{job_id}.json")
        blob.cache_control = "no-store"
        blob.upload_from_string(
            json.dumps(entry, default=datetime.isoformat),
            if_generation_match=self.generations.get(job_id, 0),
            content_type="application/json", **IO,
        )
        if entry["completed_at"]:
            del self._store[job_id]
            self.generations.pop(job_id, None)
        else:
            self.generations[job_id] = blob.generation
            self._store[job_id] = entry

    def create(self, job_id, job_type, fingerprint=None):
        if job_id in self._store:
            raise PreconditionFailed("Job already registered")
        super().create(job_id, job_type)
        try:
            self._save(job_id, fingerprint=fingerprint,
                       deadline=self._store[job_id]["created_at"].timestamp() + 600)
        except Exception:
            self._store.pop(job_id, None)
            raise

    def set_processing(self, job_id):
        if self.remaining(job_id) <= 0:
            raise TimeoutError()
        self._save(job_id, status="processing")

    def remaining(self, job_id):
        return self._store[job_id]["deadline"] - datetime.now(timezone.utc).timestamp()

    def interrupt(self, job_id):
        if job_id not in self._store:
            return
        try:
            self._save(job_id, **INTERRUPTED, completed_at=datetime.now(timezone.utc))
        except PreconditionFailed:
            self._store.pop(job_id, None)
            self.generations.pop(job_id, None)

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
            blob = self.bucket.blob(f"jobs/{job_id}.json")
            raw = blob.download_as_bytes(**IO)
        except NotFound:
            return None
        entry = json.loads(raw)
        for field in ("created_at", "completed_at"):
            if entry[field]:
                entry[field] = datetime.fromisoformat(entry[field])
        if (datetime.now(timezone.utc) - entry["created_at"]).total_seconds() > self._ttl_seconds:
            return None
        # Fence an abandoned worker before allowing a retry. Legacy snapshots
        # have no deadline and remain readable until their original TTL.
        if (not entry["completed_at"] and entry.get("deadline")
                and datetime.now(timezone.utc).timestamp() >= entry["deadline"]):
            if blob.generation is None:
                raise RuntimeError("Missing snapshot generation")
            entry.update(**INTERRUPTED, completed_at=datetime.now(timezone.utc))
            target = self.bucket.blob(blob.name)
            target.cache_control = "no-store"
            try:
                target.upload_from_string(json.dumps(entry, default=datetime.isoformat),
                                          if_generation_match=blob.generation,
                                          content_type="application/json", **IO)
            except PreconditionFailed:
                return self.get(job_id)
        return entry
