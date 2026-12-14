"""Pré-visualiza o JSON NASA POWER salvo: uma linha por dia e variável, sem gravar.

Uso:
    python -m app.operations.nasa_power --file tests/fixtures/nasa_power_recife_20261101_20261107_utc.json
    python -m app.operations.nasa_power --file ARQUIVO.json --json
"""

import argparse
import json

from app.connectors.memory import MemoryExternalStore
from app.connectors.nasa_power import NasaPowerFileConnector
from app.connectors.pipeline import ExternalPipeline
from app.transformer.nasa_power import normalize_nasa_power


def preview(path):
    """Executa a pipeline em memória; devolve (linhas, rejeições, resumo)."""
    connector = NasaPowerFileConnector(path)
    store = MemoryExternalStore()
    run_id = ExternalPipeline(store).run(connector, normalize_nasa_power)
    rows = []
    for entry in store.observations.values():
        observation = entry["observation"]
        rows.append({
            "fonte": "NASA POWER",
            "source_key": entry["source_key"],
            "ponto": observation.point.cell_id,
            "data": observation.observed_start.date().isoformat(),
            "variavel": observation.variable,
            "unidade": observation.unit,
            "valor": observation.value,
        })
    rows.sort(key=lambda row: (row["data"], row["variavel"]))
    rejections = sorted(
        ({"registro": rejection["raw"].record_key, "motivo": rejection["reason_code"]}
         for rejection in store.rejections.values()),
        key=lambda row: row["registro"],
    )
    run = store.runs[run_id]
    summary = {key: run[key] for key in ("records_seen", "inserted", "rejected")}
    return rows, rejections, summary


def main():
    parser = argparse.ArgumentParser(description="Pré-visualização NASA POWER; nada é gravado.")
    parser.add_argument("--file", required=True, help="JSON salvo com time-standard=UTC")
    parser.add_argument("--json", action="store_true", help="Saída em JSON")
    args = parser.parse_args()
    rows, rejections, summary = preview(args.file)
    if args.json:
        print(json.dumps({"mode": "preview; sem gravação", "summary": summary,
                          "rows": rows, "rejections": rejections},
                         ensure_ascii=False, indent=2))
        return
    print(f"{'fonte':<11} {'ponto':<15} {'data':<10}  {'variável':<30} {'unidade':<7} {'valor':>8}")
    for row in rows:
        print(f"{row['fonte']:<11} {row['ponto']:<15} {row['data']:<10}  "
              f"{row['variavel']:<30} {row['unidade']:<7} {row['valor']:>8}")
    for rejection in rejections:
        print(f"REJEITADO {rejection['registro']}: {rejection['motivo']}")
    print(f"Registros: {summary['records_seen']} | observações: {summary['inserted']} | "
          f"rejeições: {summary['rejected']} | modo: pré-visualização, nada gravado")


if __name__ == "__main__":
    main()
