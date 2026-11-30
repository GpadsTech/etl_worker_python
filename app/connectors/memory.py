"""Store de demonstração: confirmação por página, sem arquivos ou serviços."""

from contextlib import nullcontext
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
import uuid

from app.connectors.pipeline import PageCounts
from app.connectors.contracts import ContractError


class MemoryExternalStore:
    def __init__(self):
        self.sources = {}
        self.points = {}
        self.observations = {}
        self.runs = {}
        self.checkpoints = {}
        self.rejections = {}

    def exclusive(self):
        return nullcontext()

    def start(self, metadata):
        self.sources.setdefault(metadata.source_key, deepcopy(metadata))
        run_id = str(uuid.uuid4())
        self.runs[run_id] = {
            "source_key": metadata.source_key, "stream_key": metadata.stream_key,
            "connector_version": metadata.connector_version, "status": "running",
            "started_at": datetime.now(timezone.utc), "finished_at": None,
            **asdict(PageCounts()), "pages_committed": 0, "error_type": None,
        }
        return run_id

    def checkpoint(self, metadata):
        return deepcopy(self.checkpoints.get((metadata.source_key, metadata.stream_key)))

    def save_page(self, metadata, run_id, page, prepared):
        run = self.runs.get(run_id)
        if (run is None or run["source_key"] != metadata.source_key
                or run["stream_key"] != metadata.stream_key or run["status"] != "running"):
            raise ContractError("Execução externa não está ativa.")
        points, observations, rejections = deepcopy((self.points, self.observations, self.rejections))
        inserted = existing = rejected = 0
        now = datetime.now(timezone.utc)
        for record in prepared:
            if record.reason_code:
                rejections.setdefault((metadata.source_key, metadata.stream_key, record.raw.record_key), {
                    "raw": deepcopy(record.raw), "reason_code": record.reason_code,
                    "connector_version": metadata.connector_version, "run_id": run_id,
                    "rejected_at": now,
                })
                rejected += 1
                continue
            for observation in record.observations:
                points.setdefault((metadata.source_key, observation.point.point_key), observation.point)
                identity = (metadata.source_key, observation.observation_key)
                if identity in observations:
                    existing += 1
                else:
                    observations[identity] = {
                        "observation": deepcopy(observation), "record_key": record.raw.record_key,
                        "raw_payload": deepcopy(record.raw.payload),
                        "source_key": metadata.source_key, "stream_key": metadata.stream_key,
                        "connector_version": metadata.connector_version, "run_id": run_id,
                        "ingested_at": now,
                    }
                    inserted += 1
        # Só publicar o estado depois de terminar todos os registros da página.
        self.points, self.observations, self.rejections = points, observations, rejections
        self.checkpoints[(metadata.source_key, metadata.stream_key)] = deepcopy(page.cursor_after)
        counts = PageCounts(len(prepared), inserted, existing, rejected)
        run = self.runs[run_id]
        for field, value in asdict(counts).items():
            run[field] += value
        run["pages_committed"] += 1
        return counts

    def finish(self, metadata, run_id, status, error_type=None):
        run = self.runs.get(run_id)
        if (run is None or run["source_key"] != metadata.source_key
                or run["stream_key"] != metadata.stream_key or run["status"] != "running"):
            raise ContractError("Execução externa não encontrada/encerrada.")
        self.runs[run_id].update(
            status=status, finished_at=datetime.now(timezone.utc), error_type=error_type,
        )
