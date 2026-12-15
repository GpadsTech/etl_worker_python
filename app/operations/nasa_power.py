"""NASA POWER: prévia do JSON salvo (padrão), consulta direta com --fetch,
carga SQL com --load e leitura com --read.

Uso:
    python -m app.operations.nasa_power --file tests/fixtures/nasa_power_recife_20261101_20261107_utc.json
    python -m app.operations.nasa_power --file ARQUIVO.json --json
    python -m app.operations.nasa_power --file ARQUIVO.json --load
    python -m app.operations.nasa_power --fetch --latitude -8.059 --longitude -34.951 \
        --start 20261201 --end 20261203 [--load]
    python -m app.operations.nasa_power --read [--point -8.059,-34.951]

--load grava nas tabelas external_* (migração 006) do banco do perfil ativo
(.env ou ETL_ENV_FILE). Repetir com o mesmo ponto e datas não duplica linhas.
Falhas da NASA ou do banco terminam com uma mensagem curta e código 2; nada
já salvo (arquivos ou linhas no banco) é alterado.
"""

import argparse
import json
import sys

from app.connectors.contracts import ContractError
from app.connectors.memory import MemoryExternalStore
from app.connectors.nasa_power import SOURCE_KEY, NasaPowerFileConnector
from app.connectors.nasa_power_download import (
    NasaPowerDownloader, NasaPowerRequestRefused, NasaPowerUnavailable,
)
from app.connectors.pipeline import ExternalPipeline
from app.transformer.nasa_power import normalize_nasa_power

COLUMNS = ("fonte", "ponto", "data", "variavel", "unidade", "valor")
EXIT_FAILURE = 2

# Leitura em ordem de data; o ponto é identificado pela célula (lat,lon com 3 casas).
READ_QUERY = """
    SELECT p.cell_id, o.observed_start, o.variable, o.unit, o.value
    FROM external_observations o
    JOIN external_points p ON p.source_key = o.source_key AND p.point_key = o.point_key
    WHERE o.source_key = %(source)s AND (%(point)s::text IS NULL OR p.cell_id = %(point)s)
    ORDER BY o.observed_start, o.variable, p.cell_id
"""


def _row(point, start, variable, unit, value):
    return {
        "fonte": "NASA POWER", "source_key": SOURCE_KEY, "ponto": point,
        "data": start.date().isoformat(), "variavel": variable, "unidade": unit, "valor": value,
    }


def preview(path):
    """Executa a pipeline em memória; devolve (linhas, rejeições, resumo)."""
    connector = NasaPowerFileConnector(path)
    store = MemoryExternalStore()
    run_id = ExternalPipeline(store).run(connector, normalize_nasa_power)
    rows = []
    for entry in store.observations.values():
        observation = entry["observation"]
        rows.append(_row(observation.point.cell_id, observation.observed_start,
                         observation.variable, observation.unit, observation.value))
    rows.sort(key=lambda row: (row["data"], row["variavel"]))
    rejections = sorted(
        ({"registro": rejection["raw"].record_key, "motivo": rejection["reason_code"]}
         for rejection in store.rejections.values()),
        key=lambda row: row["registro"],
    )
    run = store.runs[run_id]
    summary = {key: run[key] for key in ("records_seen", "inserted", "rejected")}
    return rows, rejections, summary


def stored_counts(database):
    """Totais da fonte NASA POWER no banco (observações e rejeições)."""
    with database.connect().cursor() as cursor:
        cursor.execute("SELECT count(*) FROM external_observations WHERE source_key=%s",
                       (SOURCE_KEY,))
        observations = cursor.fetchone()[0]
        cursor.execute("SELECT count(*) FROM external_rejections WHERE source_key=%s",
                       (SOURCE_KEY,))
        rejections = cursor.fetchone()[0]
    database.rollback()
    return {"observations": observations, "rejections": rejections}


def load(path, database, store=None):
    """Grava o arquivo nas tabelas external_*; devolve a execução e os totais da fonte."""
    if store is None:
        from app.repository.external_repository import SqlExternalStore
        store = SqlExternalStore(database)
    connector = NasaPowerFileConnector(path)
    run_id = ExternalPipeline(store).run(connector, normalize_nasa_power)
    with database.connect().cursor() as cursor:
        cursor.execute(
            "SELECT status, records_seen, inserted, existing, rejected "
            "FROM external_runs WHERE run_id=%s", (run_id,))
        status, seen, inserted, existing, rejected = cursor.fetchone()
    database.rollback()
    return {
        "run_id": run_id, "status": status, "file_sha256": connector.sha256,
        "records_seen": seen, "inserted": inserted, "existing": existing, "rejected": rejected,
        "totals": stored_counts(database),
    }


def read_stored(database, point=None):
    """Observações NASA POWER gravadas, em ordem de data e variável."""
    with database.connect().cursor() as cursor:
        cursor.execute(READ_QUERY, {"source": SOURCE_KEY, "point": point})
        rows = [_row(*record) for record in cursor.fetchall()]
    database.rollback()
    return rows


def print_rows(rows):
    print(f"{'fonte':<11} {'ponto':<15} {'data':<10}  {'variável':<30} {'unidade':<7} {'valor':>8}")
    for row in rows:
        print(f"{row['fonte']:<11} {row['ponto']:<15} {row['data']:<10}  "
              f"{row['variavel']:<30} {row['unidade']:<7} {row['valor']:>8}")


class CommandFailed(Exception):
    """Falha esperada (NASA, banco ou arquivo): vira mensagem curta, sem traceback."""


def _database_errors():
    import psycopg2
    from app.database.connection import WorkerLockLostError
    return (psycopg2.OperationalError, psycopg2.InterfaceError, WorkerLockLostError)


def _short(error):
    lines = [line.strip() for line in str(error).strip().splitlines() if line.strip()]
    return lines[-1][:200] if lines else type(error).__name__


def build_parser():
    parser = argparse.ArgumentParser(
        description="NASA POWER: prévia (padrão), --fetch consulta a API, --load grava no banco, "
                    "--read lê o que foi gravado.")
    parser.add_argument("--file", help="JSON salvo com time-standard=UTC")
    parser.add_argument("--fetch", action="store_true",
                        help="Consulta a API agora e salva a resposta em --directory")
    parser.add_argument("--latitude", type=float, help="Latitude do ponto (com --fetch)")
    parser.add_argument("--longitude", type=float, help="Longitude do ponto (com --fetch)")
    parser.add_argument("--start", help="Primeiro dia AAAAMMDD (com --fetch)")
    parser.add_argument("--end", help="Último dia AAAAMMDD, inclusivo (com --fetch)")
    parser.add_argument("--directory", default="data-private/nasa_power",
                        help="Pasta das respostas baixadas (fora do Git)")
    parser.add_argument("--json", action="store_true", help="Saída em JSON")
    parser.add_argument("--load", action="store_true",
                        help="Grava nas tabelas external_* do banco do perfil ativo")
    parser.add_argument("--read", action="store_true",
                        help="Lista as observações gravadas, em ordem de data")
    parser.add_argument("--point", help="Filtra --read por ponto, ex.: -8.059,-34.951")
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    fetch_options = (args.latitude, args.longitude, args.start, args.end)
    if args.read and (args.file or args.load or args.fetch):
        parser.error("--read não usa --file, --fetch nem --load.")
    if args.fetch and args.file:
        parser.error("Use --fetch ou --file, não os dois.")
    if args.fetch and any(value is None for value in fetch_options):
        parser.error("--fetch exige --latitude, --longitude, --start e --end.")
    if not args.fetch and any(value is not None for value in fetch_options):
        parser.error("--latitude, --longitude, --start e --end só valem com --fetch.")
    if not (args.read or args.file or args.fetch):
        parser.error("Informe --file, --fetch ou --read.")
    if args.point and not args.read:
        parser.error("--point só vale com --read.")
    try:
        run(args)
    except CommandFailed as error:
        print(f"ERRO: {error}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def run(args):
    """Executa o modo pedido; falhas esperadas viram CommandFailed com orientação."""
    if args.fetch:
        try:
            downloader = NasaPowerDownloader(args.directory)
            args.file = str(downloader.fetch(args.latitude, args.longitude, args.start, args.end))
        except (NasaPowerUnavailable, NasaPowerRequestRefused) as error:
            raise CommandFailed(
                f"{error}\nNada foi gravado no banco; os arquivos e os dados já salvos "
                "continuam disponíveis. Tente novamente mais tarde.") from None
        except ValueError as error:
            raise CommandFailed(f"Consulta inválida: {error}") from None
        print(f"Resposta da NASA salva em: {args.file}")

    if args.file and not args.load:
        try:
            show_preview(args)
        except FileNotFoundError:
            raise CommandFailed(f"Arquivo não encontrado: {args.file}") from None
        except ContractError as error:
            raise CommandFailed(f"Arquivo fora do formato NASA POWER esperado: {error}") from None
        return

    from app.database.connection import DatabaseConnection, WorkerAlreadyRunningError
    database = DatabaseConnection()
    try:
        if args.read:
            show_read(args, database)
        else:
            show_load(args, database)
    except FileNotFoundError:
        raise CommandFailed(f"Arquivo não encontrado: {args.file}") from None
    except ContractError as error:
        raise CommandFailed(f"Arquivo fora do formato NASA POWER esperado: {error}") from None
    except WorkerAlreadyRunningError:
        raise CommandFailed("Outro processo do ETL está usando o banco agora; "
                            "tente novamente quando ele terminar.") from None
    except _database_errors() as error:
        message = (f"Banco de dados indisponível (não foi possível conectar ou a conexão caiu: "
                   f"{_short(error)}).")
        if args.read:
            message += "\nNada foi lido. Confira se o projeto do Supabase está ativo."
        else:
            message += ("\nNenhuma página nova foi confirmada; as linhas já gravadas não foram "
                        f"alteradas e o arquivo continua salvo em: {args.file}\n"
                        "Quando o banco voltar, repita: python -m app.operations.nasa_power "
                        f"--file \"{args.file}\" --load")
        raise CommandFailed(message) from None
    finally:
        try:
            database.close()
        except Exception:
            pass


def show_preview(args):
    rows, rejections, summary = preview(args.file)
    if args.json:
        print(json.dumps({"mode": "preview; sem gravação", "summary": summary,
                          "rows": rows, "rejections": rejections},
                         ensure_ascii=False, indent=2))
        return
    print_rows(rows)
    for rejection in rejections:
        print(f"REJEITADO {rejection['registro']}: {rejection['motivo']}")
    print(f"Registros: {summary['records_seen']} | observações: {summary['inserted']} | "
          f"rejeições: {summary['rejected']} | modo: pré-visualização, nada gravado")


def show_read(args, database):
    rows = read_stored(database, args.point)
    if args.json:
        print(json.dumps({"mode": "leitura SQL", "rows": rows}, ensure_ascii=False, indent=2))
        return
    print_rows(rows)
    print(f"Linhas lidas: {len(rows)} | modo: leitura SQL, em ordem de data")


def show_load(args, database):
    result = load(args.file, database)
    if args.json:
        print(json.dumps({"mode": "SQL", **result}, ensure_ascii=False, indent=2))
        return
    print(f"Execução {result['run_id']} ({result['status']})")
    print(f"Registros vistos: {result['records_seen']} | inseridos: {result['inserted']} | "
          f"já existentes: {result['existing']} | rejeitados: {result['rejected']}")
    totals = result["totals"]
    print(f"Total NASA POWER no banco: {totals['observations']} observações | "
          f"{totals['rejections']} rejeições")


if __name__ == "__main__":
    main()
