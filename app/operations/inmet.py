"""CLI explícita; preview em memória é o padrão, SQL exige --load."""

import argparse
import json

from app.connectors.inmet import InmetConnector, read_station
from app.connectors.inmet_download import InmetDownloadCache
from app.connectors.memory import MemoryExternalStore
from app.connectors.pipeline import ExternalPipeline
from app.transformer.inmet import normalize_inmet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--stations", nargs="+", default=["A001"])
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True, help="Fim exclusivo")
    parser.add_argument("--cache", default="data-private/inmet")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument("--load", action="store_true")
    parser.add_argument("--allow-revision", action="store_true")
    args = parser.parse_args()
    if args.allow_revision and not args.load:
        parser.error("--allow-revision exige --load e autorização administrativa.")
    artifact = InmetDownloadCache(args.cache).obtain(args.year, refresh=args.refresh)
    connector = InmetConnector(artifact, args.stations, args.start, args.end)
    if args.inspect:
        print(json.dumps([read_station(artifact.path, s)[0] for s in args.stations],
                         ensure_ascii=False, indent=2))
        return
    database = None
    if args.load:
        from app.database.connection import DatabaseConnection
        from app.repository.inmet_repository import InmetSqlStore
        database = DatabaseConnection()
        store = InmetSqlStore(database, allow_revision=args.allow_revision)
    else:
        store = MemoryExternalStore()
    try:
        run_id = ExternalPipeline(store).run(connector, normalize_inmet)
        if database:
            with database.connect().cursor() as cursor:
                cursor.execute("SELECT to_jsonb(r) FROM external_runs r WHERE run_id=%s", (run_id,))
                run = cursor.fetchone()[0]
            database.rollback()
        else:
            run = store.runs[run_id]
        print(json.dumps({"mode": "SQL" if args.load else "preview; sem gravação",
                          "cache_status": artifact.cache_status,
                          "provenance": artifact.provenance(), "run": run},
                         ensure_ascii=False, indent=2, default=str))
    finally:
        if database:
            database.close()


if __name__ == "__main__":
    main()
