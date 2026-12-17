"""Local structured incident ledger synchronized with Hindsight Memory."""

import asyncio
import json
from pathlib import Path
from typing import Optional
from app.config import settings
from app.models import IncidentRecord


class IncidentStore:
    """Thread/async-safe JSON store mirroring incidents retained in Hindsight."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or settings.store_path
        self._lock = asyncio.Lock()

    def _read_sync(self) -> list[dict]:
        if not self.path.exists():
            return []
        try:
            raw = self.path.read_text(encoding="utf-8").strip()
            if not raw:
                return []
            data = json.loads(raw)
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []

    def _write_sync(self, records: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(records, indent=2), encoding="utf-8")

    async def list_all(self) -> list[IncidentRecord]:
        """Return all stored incidents ordered newest first."""
        async with self._lock:
            rows = self._read_sync()
            incidents = [IncidentRecord.model_validate(r) for r in rows]
            incidents.sort(key=lambda item: item.timestamp, reverse=True)
            return incidents

    async def get(self, incident_id: str) -> Optional[IncidentRecord]:
        """Fetch a single incident by ID."""
        async with self._lock:
            for row in self._read_sync():
                if row.get("id") == incident_id:
                    return IncidentRecord.model_validate(row)
            return None

    async def upsert(self, incident: IncidentRecord) -> None:
        """Insert or update an incident record."""
        async with self._lock:
            rows = self._read_sync()
            payload = incident.model_dump()
            replaced = False
            for idx, row in enumerate(rows):
                if row.get("id") == incident.id:
                    rows[idx] = payload
                    replaced = True
                    break
            if not replaced:
                rows.append(payload)
            self._write_sync(rows)

    async def clear(self) -> None:
        """Remove all stored incidents from the local ledger."""
        async with self._lock:
            self._write_sync([])


incident_store = IncidentStore()
