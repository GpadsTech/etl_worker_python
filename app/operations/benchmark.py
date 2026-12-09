"""T06: comparação de gravação em schema isolado e consultas aquecidas.

Usa tabelas comuns (com WAL), copiando estrutura/índices do destino sem copiar
dados. Nunca aponta os repositórios para as tabelas permanentes da aplicação.
O arquivo de referência é código Python: aceitar somente cópia confiável do Git.
"""

import argparse
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import platform
import statistics
import threading
import time
import uuid

from psycopg2 import sql

from app.config.config import config
from app.database.connection import DatabaseConnection
from app.operations.reconcile import SOURCES, canonical, digest, write_private


def summary(samples):
    values = sorted(samples)
    if not values:
        raise ValueError("Nenhuma amostra.")
    return {
        "samples": len(values), "min": values[0], "median": statistics.median(values),
        "p95": values[math.ceil(.95 * len(values)) - 1], "max": values[-1],
    }


def dataset(snapshot, target=0):
    """0 preserva o volume real; expansão é identificada, nunca dado real."""
    objects = {}
    for source, (repository, normalize, field) in SOURCES.items():
        objects[source] = [
            normalize(firebase_id=key, **{field: device}, data=payload)
            for device, records in sorted(snapshot[source].items())
            for key, payload in sorted(records.items())
        ]
    real = sum(map(len, objects.values()))
    if not real or (target and target < real):
        raise ValueError("Usar volume real ou expansão, sem truncar silenciosamente.")
    added = max(0, target - real)
    largest = max(objects, key=lambda source: len(objects[source]))
    originals = list(objects[largest])
    identities = {obj.firebase_id for obj in originals}
    for index in range(added):
        key = "-T06" + f"{index:016d}"
        if key in identities:
            raise ValueError("Identidade sintética já existe na origem.")
        objects[largest].append(replace(originals[index % len(originals)], firebase_id=key))
    return objects, {"real_records": real, "synthetic_records": added,
                     "total_records": real + added, "source_sha256": digest(snapshot)}


def reference_types(path, expected_hash):
    path = Path(path).resolve()
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
        raise ValueError("Código de referência difere do hash autorizado.")
    spec = importlib.util.spec_from_file_location("t06_trusted_reference", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {
        source: type("Reference" + repository.__name__, (module.BaseRepository,), {
            "table_name": repository.table_name, "columns": repository.columns,
            "conflict_columns": repository.conflict_columns,
        }) for source, (repository, _, _) in SOURCES.items()
    }


class IsolatedDatabase(DatabaseConnection):
    """Não reconecta: perder o search_path isolado não pode atingir dados reais."""

    def __init__(self):
        super().__init__()
        self.prepared = False

    def connect(self):
        if self.prepared:
            if self.connection is None or self.connection.closed:
                raise ConnectionError("Sessão de benchmark perdida; não reconectar.")
            return self.connection
        return super().connect()


def rss_mib():
    # Memória residente do processo Python, não do servidor PostgreSQL.
    for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    raise RuntimeError("VmRSS indisponível.")


class MemorySample:
    def __enter__(self):
        self.before = self.peak = rss_mib()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.sample, daemon=True)
        self.thread.start()
        return self

    def sample(self):
        while not self.stop.wait(.01):
            self.peak = max(self.peak, rss_mib())

    def __exit__(self, *args):
        self.peak = max(self.peak, rss_mib())
        self.stop.set()
        self.thread.join()


def prepare(database):
    """Cria somente schema próprio; tabelas iguais às do destino atual."""
    schema = "benchmark_t06_" + uuid.uuid4().hex
    connection = database.connect()
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        for repository, _, _ in SOURCES.values():
            cursor.execute(sql.SQL("CREATE TABLE {}.{} (LIKE {}.{} INCLUDING ALL)").format(
                sql.Identifier(schema), sql.Identifier(repository.table_name),
                sql.Identifier(config.POSTGRES_SCHEMA), sql.Identifier(repository.table_name),
            ))
        cursor.execute(sql.SQL("SET search_path TO {}, pg_catalog").format(sql.Identifier(schema)))
        cursor.execute("SET TIME ZONE 'UTC'")
    database.commit()
    database.prepared = True
    return schema


def guard(database, schema):
    with database.connect().cursor() as cursor:
        cursor.execute("SELECT current_schema()")
        if cursor.fetchone()[0] != schema or not schema.startswith("benchmark_t06_"):
            raise RuntimeError("Isolamento do benchmark inválido.")


def clear(database, schema):
    guard(database, schema)
    with database.connect().cursor() as cursor:
        cursor.execute(sql.SQL("TRUNCATE {}.sensor_data, {}.buoy_data").format(
            sql.Identifier(schema), sql.Identifier(schema),
        ))
    database.commit()


def write_trial(database, schema, types, objects, size):
    clear(database, schema)
    repositories = {source: cls(database) for source, cls in types.items()}
    # Compatível com a referência anterior, que não tinha esse atributo.
    for repository in repositories.values():
        repository.batch_size = size
    groups = []
    for source, rows in objects.items():
        field = SOURCES[source][2]
        for device in sorted({getattr(obj, field) for obj in rows}):
            groups.append((source, [obj for obj in rows if getattr(obj, field) == device]))
    with MemorySample() as memory:
        start = time.perf_counter()
        inserted = 0
        for source, rows in groups:
            for offset in range(0, len(rows), size):
                inserted += repositories[source].insert_many(rows[offset:offset + size])
        elapsed = time.perf_counter() - start
    expected = sum(map(len, objects.values()))
    if inserted != expected:
        raise ValueError("Contagem inserida diverge do conjunto; não medir replay como carga.")
    with database.connect().cursor() as cursor:
        for source, (repository, _, _) in SOURCES.items():
            cursor.execute(sql.SQL("SELECT {} FROM {} ORDER BY {}, firebase_id").format(
                sql.SQL(",").join(map(sql.Identifier, repository.columns)),
                sql.Identifier(repository.table_name),
                sql.Identifier(repository.conflict_columns[0]),
            ))
            # A collation do servidor pode ordenar push IDs diferente do Python.
            actual = sorted(cursor.fetchall(), key=lambda row: (row[1], row[0]))
            wanted = sorted(
                [tuple(getattr(obj, column) for column in repository.columns)
                 for obj in objects[source]], key=lambda row: (row[1], row[0]),
            )
            if digest(actual) != digest(wanted):
                raise ValueError("Valores gravados divergentes.")
    database.rollback()
    return {
        "seconds": elapsed, "records_per_second": inserted / elapsed,
        "inserted": inserted, "rss_before_mib": memory.before,
        "rss_peak_mib": memory.peak, "rss_delta_mib": memory.peak - memory.before,
        "commit_calls": sum(math.ceil(len(rows) / size) for _, rows in groups),
        "values_verified": True,
    }


def query_trials(database, objects, warmups, repetitions):
    reports = []
    connection = database.connect()
    with connection.cursor() as cursor:
        for source, (repository, _, field) in SOURCES.items():
            cursor.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(repository.table_name)))
        database.commit()
        for source, (repository, _, field) in SOURCES.items():
            devices = sorted({getattr(obj, field) for obj in objects[source]})
            for device in devices:
                end = max(obj.timestamp for obj in objects[source]
                          if getattr(obj, field) == device) + timedelta(microseconds=1)
                start = end - timedelta(days=30)
                query = sql.SQL(
                    "SELECT * FROM {} WHERE {}=%s AND timestamp >= %s "
                    "AND timestamp < %s ORDER BY timestamp DESC, firebase_id"
                ).format(sql.Identifier(repository.table_name), sql.Identifier(field))
                parameters = (device, start, end)
                for _ in range(warmups):
                    cursor.execute(query, parameters)
                    cursor.fetchall()
                samples, plans = [], []
                result_hash = None
                count = 0
                for _ in range(repetitions):
                    before = time.perf_counter()
                    cursor.execute(query, parameters)
                    rows = cursor.fetchall()
                    samples.append(time.perf_counter() - before)
                    current_hash = digest(rows)
                    if result_hash is not None and current_hash != result_hash:
                        raise ValueError("Consulta não reproduz os mesmos valores.")
                    result_hash, count = current_hash, len(rows)
                # Instrumentação separada: não chamar EXPLAIN de latência cliente.
                for _ in range(repetitions):
                    cursor.execute(sql.SQL("EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON) ") + query,
                                   parameters)
                    plans.append(cursor.fetchone()[0][0])
                reports.append({
                    "source": source, "device_id": device, "start": start, "end": end,
                    "period_days": 30, "returned_rows": count, "result_sha256": result_hash,
                    "warmups": warmups, "client_seconds": samples,
                    "client_summary_seconds": summary(samples),
                    "server_summary_ms": summary([plan["Execution Time"] for plan in plans]),
                    "plans": plans,
                })
        connection.rollback()
    return reports


def metadata(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT version()")
        version = cursor.fetchone()[0]
        settings = {}
        for name in ("shared_buffers", "work_mem", "synchronous_commit", "jit",
                     "max_connections", "statement_timeout"):
            cursor.execute("SELECT current_setting(%s)", (name,))
            settings[name] = cursor.fetchone()[0]
        cursor.execute("SELECT datcollate, datctype FROM pg_database WHERE datname=current_database()")
        settings["database_collation"], settings["database_ctype"] = cursor.fetchone()
        cursor.execute(
            "SELECT c.relname, c.relpersistence, pg_get_indexdef(i.indexrelid) "
            "FROM pg_class c JOIN pg_index i ON i.indrelid=c.oid "
            "WHERE c.relnamespace=current_schema()::regnamespace"
        )
        indexes = cursor.fetchall()
    connection.rollback()
    return {
        "captured_at": datetime.now(timezone.utc), "python": platform.python_version(),
        "platform": platform.platform(), "processor": platform.processor(),
        "postgres": version, "settings": settings, "indexes": indexes,
        "sslmode": config.POSTGRES_SSLMODE, "memory_sampling_ms": 10,
        "memory_scope": "Python process including prepared input; not PostgreSQL memory",
        "timing_scope": "insert_many calls including commits; excludes normalization, connection, DDL, TRUNCATE and verification",
        "tables": "ordinary logged isolated tables with destination structure/indexes; not TEMP",
    }


def run(args):
    output = Path(args.output)
    if output.exists():
        raise ValueError("Escolha saída nova; preservar medições anteriores.")
    output.mkdir(parents=True, mode=0o700)
    before = time.perf_counter()
    objects, description = dataset(json.loads(Path(args.snapshot).read_text(encoding="utf-8")), args.records)
    description["normalization_seconds"] = time.perf_counter() - before
    description["normalized_sha256"] = digest({
        source: [canonical(asdict(obj)) for obj in rows] for source, rows in objects.items()
    })
    references = reference_types(args.reference_file, args.reference_sha256)
    active = {source: repository for source, (repository, _, _) in SOURCES.items()}
    variants = {"reference-500": (references, 500)}
    if not args.reference_only:
        variants.update({f"proposed-{size}": (active, size) for size in args.batch_sizes})
    database = IsolatedDatabase()
    schema = None
    report = {}
    try:
        schema = prepare(database)
        report = {"environment": args.environment, "dataset": description,
                  "conditions": metadata(database.connect()),
                  "reference_sha256": args.reference_sha256,
                  "write_repetitions": args.write_repetitions,
                  "write_warmups_per_variant": 1, "variants": {}}
        measurements = {name: [] for name in variants}
        for types, size in variants.values():
            write_trial(database, schema, types, objects, size)
        # Intercalar/alternar ordem reduz o viés de medir toda a referência primeiro.
        for repetition in range(args.write_repetitions):
            order = list(variants)
            if repetition % 2:
                order.reverse()
            for name in order:
                types, size = variants[name]
                measurements[name].append(write_trial(database, schema, types, objects, size))
        for name, (types, size) in variants.items():
            # Consultas usam o mesmo conjunto completo para cada variante.
            write_trial(database, schema, types, objects, size)
            trials = measurements[name]
            report["variants"][name] = {
                "batch_size": size, "writes": trials,
                "write_seconds": summary([trial["seconds"] for trial in trials]),
                "records_per_second": summary([trial["records_per_second"] for trial in trials]),
                "queries": query_trials(database, objects, args.warmups, args.query_repetitions),
            }
        with database.connect().cursor() as cursor:
            roundtrips = []
            for _ in range(args.warmups):
                cursor.execute("SELECT 1")
                cursor.fetchone()
            for _ in range(args.query_repetitions):
                start = time.perf_counter()
                cursor.execute("SELECT 1")
                cursor.fetchone()
                roundtrips.append(time.perf_counter() - start)
        report["select_1_roundtrip_seconds"] = summary(roundtrips)
        report["roundtrip_note"] = "proxy includes server/pooler/client; not pure network latency"
    finally:
        try:
            if schema is not None:
                database.rollback()
                guard(database, schema)
                with database.connect().cursor() as cursor:
                    cursor.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
                database.commit()
                if report:
                    report["isolated_schema_removed"] = True
        finally:
            database.close()
    write_private(output / "results.json", report)
    print(args.environment, description["total_records"], {
        name: round(result["records_per_second"]["median"], 2)
        for name, result in report["variants"].items()
    })
    return report


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("Use inteiro positivo.")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--reference-file", required=True)
    parser.add_argument("--reference-sha256", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--environment", choices=("local", "supabase"), required=True)
    parser.add_argument("--records", type=int, default=0)
    parser.add_argument("--batch-sizes", type=positive, nargs="+", default=[500, 1000])
    parser.add_argument("--write-repetitions", type=positive, default=5)
    parser.add_argument("--warmups", type=positive, default=3)
    parser.add_argument("--query-repetitions", type=positive, default=20)
    parser.add_argument("--reference-only", action="store_true")
    args = parser.parse_args()
    if any(size > 10000 for size in args.batch_sizes):
        parser.error("Lotes limitados a 10000.")
    if args.records < 0 or args.query_repetitions < 20:
        parser.error("Volume não negativo; pelo menos 20 consultas medidas.")
    run(args)


if __name__ == "__main__":
    main()
