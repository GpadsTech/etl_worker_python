"""
Base para os repositórios ativos de persistência.

Política de conflito: histórico append-only.

A chave primária é ``(equipamento, firebase_id)`` e as inserções usam
``ON CONFLICT DO NOTHING``. O banco guarda a primeira versão recebida de
cada leitura; correções feitas no Firebase não são aplicadas pela coleta.
Correção administrativa explícita: ``app.reprocess_history correct``,
com auditoria transacional e sem conceder UPDATE ao runtime.

O firebase_id não é reutilizado dentro de um equipamento. Alterações de
timestamp ou payload da mesma leitura não criam uma nova linha.

A chave primária não deve ser alterada para ``(equipamento, timestamp)``:
existem leituras reais com o mesmo ``hora`` e ``firebase_id`` diferentes
(ex.: 26 registros da BOIA001 em 2026-07-21 00:00:00), que seriam
descartadas pela política de conflito.
"""

from psycopg2.extras import execute_values

from app.database.connection import DatabaseConnection
from app.config.config import config


# Compatibilidade dos testes/consumidores antigos; o runtime lê a configuração.
BATCH_SIZE = 500


def configured_batch_size(value=None):
    size = config.ETL_DB_BATCH_SIZE if value is None else value
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= 10000:
        raise ValueError("ETL_DB_BATCH_SIZE deve estar entre 1 e 10000.")
    return size


class BaseRepository:
    """
    Insere objetos de domínio em lote, uma transação por chamada.
    """

    table_name: str = ""
    columns: tuple[str, ...] = ()
    conflict_columns: tuple[str, ...] = ()

    def __init__(self, database: DatabaseConnection, batch_size=None):
        self.database = database
        self.batch_size = configured_batch_size(batch_size)

    def _values(self, obj) -> tuple:
        return tuple(
            getattr(obj, column)
            for column in self.columns
        )

    def existing_ids(self, device_id, ids):
        """Consulta limitada às identidades da página atual."""
        if not ids:
            return set()
        with self.database.connect().cursor() as cursor:
            cursor.execute(
                f"SELECT firebase_id FROM {self.table_name} "
                f"WHERE {self.conflict_columns[0]}=%s AND firebase_id=ANY(%s)",
                (device_id, list(ids)),
            )
            return {row[0] for row in cursor.fetchall()}

    def insert(self, obj) -> bool:
        """
        Insere um único registro.

        Retorna True se a linha foi criada e False se já existia.
        """

        return self.insert_many([obj]) == 1

    def insert_many(self, objects) -> int:
        """
        Insere vários registros em lote.

        Retorna a quantidade de linhas efetivamente criadas. Registros
        já existentes são ignorados pela chave primária. Em caso de
        erro, a transação inteira é revertida e a exceção é propagada.
        """

        objects = list(objects)

        if not objects:
            return 0

        connection = self.database.connect()

        inserted = 0

        query = f"""
            INSERT INTO {self.table_name}
            ({", ".join(self.columns)})
            VALUES %s
            ON CONFLICT ({", ".join(self.conflict_columns)})
            DO NOTHING;
        """

        try:

            with connection.cursor() as cursor:

                for start in range(0, len(objects), self.batch_size):

                    chunk = objects[start:start + self.batch_size]

                    execute_values(
                        cursor,
                        query,
                        [self._values(obj) for obj in chunk],
                        page_size=len(chunk),
                    )

                    # Uma instrução por chunk: rowcount já conta apenas inserts,
                    # sem transferir todos os IDs pela rede (RETURNING).
                    inserted += cursor.rowcount

            self.database.commit()

            return inserted

        except Exception:

            self.database.rollback()

            raise
