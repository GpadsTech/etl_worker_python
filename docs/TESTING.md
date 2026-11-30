# Testes

Executar os comandos na raiz do repositório, com as dependências instaladas no
ambiente virtual. A contagem atual é informada pelo runner; não usar números de
execuções antigas como critério de aprovação.

## Testes offline

Não consultam Firebase ou PostgreSQL e são a suíte padrão para desenvolvimento/CI:

```bash
.venv/bin/python -m tests
.venv/bin/python -m tests.runner tests.unit.test_timestamp
.venv/bin/python -m tests.runner tests.unit.test_reconciliation
.venv/bin/python -m unittest discover -s tests/unit -q
```

## Integração autorizada

Requer credenciais válidas e `RUN_INTEGRATION=1`. Usa automaticamente o `.env`
da raiz (Supabase restrito). Variáveis já exportadas prevalecem sobre seu conteúdo.

```bash
# Supabase configurado no .env, com login restrito:
RUN_INTEGRATION=1 .venv/bin/python -m tests.runner integration

# Alternativa local, com acesso restrito em arquivo ignorado pelo Git:
ETL_ENV_FILE=config-private/local-etl.env RUN_INTEGRATION=1 .venv/bin/python -m tests.runner integration

# Apenas um módulo:
RUN_INTEGRATION=1 .venv/bin/python -m tests.runner tests.integration.test_timestamp_migration
```

No PowerShell, definir `$env:RUN_INTEGRATION = "1"` antes do comando e remover
essa variável ao terminar. `ETL_ENV_FILE` só é necessário para selecionar outro
destino de teste; limpar também seleções antigas de ambiente.

### Isolamento e limites

- O Firebase é consultado somente para leitura. Os testes descobrem equipamentos
  dinamicamente; não dependem de IDs fixos da origem.
- Testes comuns de escrita usam tabelas temporárias por sessão, preservadas entre
  commits e removidas ao fechar a conexão, inclusive após falhas.
- A busca de tabelas temporárias exclui schemas permanentes; perda de sessão
  provoca erro em vez de reconectar sem o isolamento.
- Migrações de estrutura/instantes são exercitadas em tabelas temporárias;
  `test_migration_sequence` cobre a fase 000–002. Permissões reais têm suíte separada.
- Testes da trava usam sessões distintas e chave isolada.
- Sem dados na origem, um teste pode ser pulado; falhas de acesso ou formato
  não devem ser interpretadas como sucesso.
- Verificar falhas, erros **e pulados** no resumo. Uma suíte inteira pulada não
  comprova integração.

Esses testes não carregam o histórico nas tabelas definitivas, nem comprovam
capacidade, desempenho de índices, backups ou implantação do worker.

O ensaio operacional de backup/restauração, delta e retorno é separado dessas
suítes: seguir o [procedimento de reconciliação](ensaio-reconciliacao.md).
Ele gera evidências privadas e usa um cluster descartável para restauração.

## Permissões: somente cluster descartável

`tests.integration.test_private_access` cria roles e tabelas permanentes e faz
operações negativas de acesso. **Nunca executar no Supabase nem no banco local
habitual.** Usar cluster dedicado vazio, com credencial administrativa.

Além de configurar `POSTGRES_*` para esse destino, autorizar explicitamente:

```bash
RUN_INTEGRATION=1 RUN_PERMISSION_INTEGRATION=1 PERMISSION_TEST_DATABASE=permissions_test \
  .venv/bin/python -m tests.runner tests.integration.test_private_access
```

`PERMISSION_TEST_DATABASE` deve corresponder ao `POSTGRES_DB` configurado.
As variáveis de autorização não selecionam o destino: conferir também host,
porta e banco antes de executar. Sem a autorização extra, essa suíte é pulada.

Detalhes de roles e migrações: [guia SQL](../app/sql/README.md).

## Paginação e correção histórica

- `tests.unit.test_pagination` exercita consultas limitadas, ordenação, fronteira
  apagada, repetição, horizonte e validação do formato de push ID.
- `tests.unit.test_paginated_worker` e `tests.integration.test_pagination`
  compartilham cenários de falha/retomada, atraso e backfill. A integração usa SQL
  real em tabelas TEMP, com Firebase simulado.
- `tests.integration.test_historical_corrections` valida prévia, hashes e
  atomicidade de UPDATE/auditoria em tabelas TEMP. Não corrige dados definitivos.
- Testes antigos de persistência usam `tests/legacy_paging.py` para isolar suas
  queries Mock/IDs curtos; não são evidência de paginação. Os novos testes usam
  push IDs válidos e o simulador limitado `SnapshotSource`.
- `test_private_access` inclui a migração 005 e prova que a auditoria é exclusiva
  da administração; exige o cluster descartável descrito acima.

Na suíte de permissões, o caso `test_abrupt_process_exit_after_commits_then_new_process_resumes`
encerra um subprocesso com `os._exit` depois dos commits e antes do checkpoint;
outro subprocesso retoma com sessões/tabelas persistentes no cluster descartável.
As demais interrupções são injetadas. Nenhum desses testes equivale a queda de
máquina, desconexão real da rede nem teste de capacidade em produção.

## Legado

`tests/legacy/test_bootstrap.py` está fora da suíte ativa. O bootstrap legado
não é necessário para a primeira carga: o worker atual lê o histórico quando
não há checkpoint.

## Desempenho de gravação (T06)

Os testes funcionais verificam contagem por `rowcount`, tamanho configurável,
falha entre grupos, replay e leitura inválida no meio de um grupo. Eles não
aprovam desempenho.

O ensaio separado `app.operations.benchmark` usa tabelas comuns com WAL e índices,
em schema próprio removido ao fim. Mede referência e proposta com dados iguais,
local e Supabase separadamente, e registra 20 consultas aquecidas por equipamento.
Exige acesso de criação de schema: usar perfil administrativo separado, sem
alterar o `.env` da coleta. Procedimento e limitações:
[comparação de desempenho](desempenho-lotes.md).
O bootstrap legado ficou fora da T06 por decisão explícita.

## Conectores externos (T07)

- `python -m app.connectors.example` usa dados fictícios em memória, sem
  credenciais, banco ou rede.
- `tests.unit.test_connectors` cobre contrato, identidade, pontos, tempo/unidade
  e regressões do adapter Firebase.
- `tests.integration.test_connectors` repete colisão entre fontes, retomada e
  rejeição em SQL TEMP. Falha entre observações e checkpoint desfaz a página.
- A suíte de permissões inclui 006 e reaplicação apenas em cluster descartável.
- Backup/restauração das tabelas externas é ensaio separado com administrador
  e destino local descartável.

Detalhes: [contrato comum](conectores.md).

## INMET histórico (T08)

- `tests.unit.test_inmet`: ZIP/CSV reduzido com válido, ausente e malformado;
  download/cache, limites, repetição, datas, codificação e atualização.
- `tests.integration.test_inmet`: SQL TEMP com replay e revisão recusada/aceita;
  falha de auditoria ou checkpoint desfaz também a alteração.
- Permissões descartáveis cobrem migração 007 e carga/replay INMET com writer
  restrito. A primeira carga não depende da auditoria 007.
- Dados oficiais não são baixados pela suíte; o ensaio real separado usa o cache
  privado, sem versionar o ZIP. Ver [manual](inmet.md).
