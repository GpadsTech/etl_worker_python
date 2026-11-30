"""Demonstração T07: python -m app.connectors.example (sem .env/rede/banco)."""

from copy import deepcopy
from dataclasses import replace
import json

from app.connectors.contracts import RawRecord, SourceMetadata
from app.connectors.memory import MemoryExternalStore
from app.connectors.offline import OfflineConnector
from app.connectors.pipeline import ExternalPipeline
from app.transformer.external import normalize_external


def fixtures():
    station = {
        "point": {"kind": "station", "original_id": "001", "name": "Estação fictícia"},
        "variable": "temperatura", "unit": "degC", "value": 23.5,
        "observed_start": "2026-01-01T00:00:00+00:00",
        "observed_end": "2026-01-01T00:00:00+00:00",
        "time_reference": "instant", "reference_time": "2026-01-01T00:00:00+00:00",
    }
    invalid = deepcopy(station)
    invalid["value"] = "valor inválido"
    interval = deepcopy(station)
    interval.update(variable="precipitacao", unit="mm", value=2,
                    observed_end="2026-01-01T01:00:00+00:00", time_reference="interval_end",
                    reference_time="2026-01-01T01:00:00+00:00")
    other = deepcopy(station)
    other["value"] = 24.5
    grid = deepcopy(station)
    grid.update(point={"kind": "grid_cell", "original_id": "001",
                       "grid_id": "grade-ficticia", "cell_id": "0001"},
                value=300, unit="K", quality={"source_code": "demo"})
    return (
        OfflineConnector(SourceMetadata("example.source-a", "Fonte fictícia A", "offline-v1"), [
            RawRecord("123", "123", station), RawRecord("bad", "bad", invalid),
            RawRecord("124", "124", interval),
        ]),
        OfflineConnector(SourceMetadata("example.source-b", "Fonte fictícia B", "offline-v1"), [
            RawRecord("123", "123", other), RawRecord("grid-123", "123", grid),
        ]),
    )


def demonstrate():
    store = MemoryExternalStore()
    pipeline = ExternalPipeline(store, page_size=2)
    first, second = fixtures()
    pipeline.run(first, normalize_external)
    pipeline.run(second, normalize_external)
    # Repetição por outro fluxo da mesma fonte não cria identidade nova.
    replay = OfflineConnector(
        replace(first.metadata, stream_key="replay", connector_version="offline-v2"),
        first.records[:1],
    )
    replay_id = pipeline.run(replay, normalize_external)
    summary = {
        "mode": "offline; dados fictícios; nenhum serviço externo",
        "sources": len(store.sources), "points": len(store.points),
        "observations": len(store.observations), "rejections": len(store.rejections),
        "same_original_id_across_sources": sum(
            row["observation"].original_id == "123" and row["observation"].point.kind == "station"
            for row in store.observations.values()
        ),
        "replay_inserted": store.runs[replay_id]["inserted"],
        "replay_existing": store.runs[replay_id]["existing"],
        "kinds": sorted({point.kind for point in store.points.values()}),
        "firebase_id_required": False,
    }
    return summary, store


def main():
    summary, _ = demonstrate()
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
