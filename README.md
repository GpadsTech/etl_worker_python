<div align="center">

# 🌱 MoRHInGA | ETL Worker Python

**Pipeline de ingestão e persistência de dados ambientais de sensores e boias IoT**

![Python](https://img.shields.io/badge/Python-3.14.4%20validado-3776AB?logo=python&logoColor=white)
![Firebase](https://img.shields.io/badge/Firebase-Realtime%20Database-FFCA28?logo=firebase&logoColor=black)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)

Projeto integrante do ecossistema de monitoramento ambiental **MoRHInGA**, desenvolvido no contexto do **GPADS**.

</div>

---

## 📌 Visão geral

O **MoRHInGA ETL Worker** é um serviço em Python responsável por transferir e estruturar medições ambientais armazenadas no **Firebase Realtime Database** para um banco **PostgreSQL**.

Dispositivos de campo, como estações de sensores e boias, produzem leituras com nomes de campos e formatos de data próprios. O worker consulta essas leituras, normaliza seus campos, converte datas e valores quando necessário e persiste os registros em tabelas preparadas para consultas históricas.

**ETL** significa **Extract, Transform, Load** (*Extrair, Transformar e Carregar*):

1. **Extract:** consulta os nós `sensores` e `boias` no Firebase Realtime Database.
2. **Transform:** converte os registros em objetos de domínio `Sensor` e `Buoy`, padronizando campos e timestamps.
3. **Load:** insere os dados em `sensor_data` e `buoy_data`, evitando duplicações por chave primária.

O projeto atua como uma **camada de ingestão de dados**. Ele não é, por si só, uma interface web ou uma API HTTP.

Para configurar o ambiente, use o exemplo de variáveis neste README, sem valores
reais. O [guia SQL](app/sql/README.md) documenta as migrações e permissões;
o [guia de testes](docs/TESTING.md) explica como validar o fluxo.

A [ADR de hospedagem](docs/adr-hospedagem.md) registra a decisão pelo Render Cron
e o Supabase já configurado. O worker ainda não foi implantado no Render.

Para comparar os dados e ensaiar backup, retomada e retorno sem sobrescrever o
destino, consultar o [procedimento de reconciliação](docs/ensaio-reconciliacao.md).

## 🏗️ Arquitetura e fluxo

```mermaid
flowchart TD
    A[Estações e boias IoT] --> B[Firebase Realtime Database]
    B --> C[FirebaseClient]
    C --> D[ETLWorker]
    D --> E[Normalização dos sensores]
    D --> F[Normalização das boias]
    E --> G[SensorRepository]
    F --> H[BuoyRepository]
    G --> I[(PostgreSQL / Supabase)]
    H --> I
    D --> J[Logs e contadores por ciclo]
    D --> K[Trava de sessão PostgreSQL]
    K --> I
    D --> L[CheckpointRepository]
    L --> I
    D --> M[RejectionRepository]
    M --> I
```

### Funcionamento de um ciclo

Ao executar `python -m app.main`, com o `.env` restrito configurado, o serviço:

1. Carrega as variáveis do processo e o `.env` da raiz do projeto, e inicializa
   o logger. Arquivos externos são uma opção explícita de manutenção/testes.
2. Cria um `ETLWorker` com clientes e repositórios de persistência. Antes de cada ciclo, tenta adquirir a trava PostgreSQL; se estiver ocupada, pula o ciclo sem consultar o Firebase.
3. Lista os equipamentos de `/sensores` com uma consulta rasa.
4. Para cada equipamento, lê `etl_checkpoint`, fixa a maior chave do ciclo e reconsulta uma janela de chaves anteriores, classificando apenas IDs desconhecidos.
5. Percorre as chaves posteriores em páginas Firebase (`ETL_PAGE_SIZE=500`). Normaliza cada página, grava válidos e rejeições e só então confirma seu checkpoint. Falha de persistência/checkpoint impede a próxima página do equipamento.
6. Repete o processamento para `/boias`.
7. Registra as estatísticas do ciclo no terminal.
8. Aguarda o intervalo configurado e inicia uma nova consulta.

**Importante:** a implementação principal utiliza *polling* (consultas periódicas), com espera padrão de **60 segundos após o término de cada ciclo**; não é uma agenda fixa a cada minuto. Sem checkpoint, o histórico é percorrido por páginas. `ETL_LOOKBACK_RECORDS=1000` reconsulta as últimas mil chaves até o cursor, não mil horas nem todos os atrasos possíveis. Contrato e comandos de recuperação/correção: [Firebase incremental](docs/firebase-incremental.md). O listener em tempo real **ainda não está implementado**.

**Rejeição é um resultado da classificação, não um bloqueio do ETL.** Erros de normalização, incluindo leituras que não sejam objetos JSON, são preservados com payload e motivo. Se um erro de dados/integridade no PostgreSQL derrubar um lote, ele é revertido e os registros são tentados individualmente: os válidos são inseridos e os inválidos vão para `etl_rejections`. O processamento normal não depende de correção manual na origem nem de resolução das rejeições.

**Falha de infraestrutura é diferente de rejeição.** Se o banco estiver indisponível ou não conseguir salvar um dos resultados, o checkpoint permanece na última página confirmada para não perder leituras sem destino durável. Os commits são separados: parte dos dados pode já estar salva e será relida com segurança quanto a duplicatas no ciclo seguinte. Exceções mais amplas durante um ciclo são registradas em `main.py`, que tenta executar o ciclo seguinte após o intervalo.

### Exclusividade entre processos

Uma trava de sessão PostgreSQL (`pg_try_advisory_lock`) protege o ciclo inteiro, incluindo sensores e boias, e também o comando de reprocessamento. As chamadas diretas a `process_sensors()` e `process_buoys()` são protegidas. Todos usam uma chave fixa compartilhada no banco; chamadas aninhadas não adquirem a mesma trava repetidamente.

- Se outro processo estiver trabalhando, o loop pula o ciclo e aguarda o intervalo; o comando de reprocessamento retorna código `1`.
- A trava permanece durante os commits dos repositórios e é liberada ao sair da operação, inclusive em exceções.
- Se a sessão protegida for perdida, não há reconexão dentro daquela operação. Uma nova operação precisa adquirir a trava novamente antes de ler o Firebase ou persistir resultados.
- Se não for possível liberar a trava por SQL, a sessão original é fechada. O PostgreSQL libera a trava quando essa sessão termina.
- É necessária conexão direta ou **pooler em modo session**. Pooler em modo transaction não é compatível com esta trava de sessão.

Não é necessária migração SQL para a trava. A proteção exige que todos os processos envolvidos executem esta versão e usem o mesmo banco; pare versões antigas sem trava antes da primeira implantação. Continue configurando uma instância: exclusão mútua não é distribuição de trabalho.

## 🧰 Tecnologias

| Tecnologia | Utilização |
| --- | --- |
| Python | Implementação do worker e regras de transformação |
| Firebase Admin SDK | Autenticação e leitura do Firebase Realtime Database |
| PostgreSQL | Persistência relacional das medições |
| psycopg2 | Conexão e transações SQL |
| python-dotenv | Carregamento das variáveis de ambiente |
| colorlog | Logs coloridos no terminal |
| unittest | Testes automatizados e de integração |

As versões exatas das dependências estão fixadas em [`requirements.txt`](requirements.txt).

## 📁 Estrutura do projeto

```text
etl_worker_python/
├── app/
│   ├── config/
│   │   └── config.py                  # Variáveis de ambiente
│   ├── connectors/                    # Contrato comum, adapter Firebase e exemplo offline
│   ├── database/
│   │   ├── connection.py              # Conexão e transações PostgreSQL
│   │   ├── sensor_repository.py       # Implementação alternativa/legada
│   │   └── buoy_repository.py         # Implementação alternativa/legada
│   ├── firebase/
│   │   ├── client.py                  # Firebase Admin e referências RTDB
│   │   ├── pagination.py              # Busca limitada e janela de atraso
│   │   ├── paths.py                   # Caminhos dos nós no Firebase
│   │   └── readers/
│   │       └── listener.py            # Listener ainda não implementado
│   ├── models/
│   │   ├── sensor.py                  # Modelo Sensor
│   │   ├── buoy.py                    # Modelo Buoy
│   │   └── rejection.py               # Leitura rejeitada e motivo
│   ├── operations/
│   │   ├── reconcile.py               # Conferência Firebase × PostgreSQL
│   │   ├── backup.py                  # Backup de dados e restauração local protegida
│   │   └── rehearse.py                # Ensaio isolado de delta, retomada e retorno
│   ├── repository/
│   │   ├── base.py                    # Inserção em lote e transações
│   │   ├── checkpoint_repository.py   # Progresso por origem e equipamento
│   │   ├── rejection_repository.py    # Rejeições e tentativas de recuperação
│   │   ├── external_repository.py     # Carga externa atômica por página
│   │   ├── sensor_repository.py       # INSERT de sensores (fluxo principal)
│   │   └── buoy_repository.py         # INSERT de boias (fluxo principal)
│   ├── sql/
│   │   ├── migrations/                # Migrações versionadas 000–007
│   │   ├── README.md                  # Aplicação das migrações e permissões
│   │   └── schema.sql                 # Entrada psql que inclui as migrações
│   ├── transformer/
│   │   ├── mapper.py                  # Mapeamento de nomes dos campos
│   │   ├── normalize.py               # Normalização das leituras
│   │   └── timestamp.py               # Conversão de data e hora
│   ├── utils/
│   │   └── logger.py                  # Configuração de logs
│   ├── worker/
│   │   └── etl_worker.py              # Orquestração da ingestão
│   ├── reprocess_rejections.py        # Comando manual de recuperação
│   ├── reprocess_history.py           # Recuperação e correção histórica explícitas
│   └── main.py                        # Entrada e loop contínuo
├── docs/                               # Testes, hospedagem e procedimentos operacionais
├── legacy/                             # Bootstrap antigo, fora do fluxo principal
├── tests/                              # Testes unitários, integração e legado
├── .gitignore
├── .env.example                        # Modelo único da aplicação (Supabase restrito)
├── config-private/                     # Perfis opcionais; só os .example entram no Git
├── docker-compose.yml                  # PostgreSQL local; não hospeda o worker
├── README.md
└── requirements.txt
```

> Os repositórios em `app/repository/` são os utilizados em `ETLWorker`. Há também classes em `app/database/`; não presuma que essas implementações sejam intercambiáveis sem revisão.

## 🗃️ Estrutura dos dados no Firebase

O worker espera registros agrupados por equipamento, no formato geral:

```text
sensores/
  EST001/
    dados/
      <firebase_id>/
        hora: "2026-11-03 14:25:00"
        temperatura: 28.5
        umidade: 71
        ...

boias/
  BOIA001/
    dados/
      <firebase_id>/
        hora: "2026-11-03 14:25:00"
        ph: "7.2"
        ...
```

Esses valores são **exemplos ilustrativos**, não dados reais do sistema. Os nomes `EST001` e `BOIA001` representam os identificadores dos equipamentos; `<firebase_id>` representa a chave individual de uma leitura.

### Mapeamento de campos

| Origem: sensores | Destino |
| --- | --- |
| `ar`, `chuva`, `gas` | `ar`, `chuva`, `gas` |
| `luz`, `pressao`, `rpm` | `luz`, `pressao`, `rpm` |
| `temperatura`, `umidade`, `vento`, `volt` | `temperatura`, `umidade`, `vento`, `volt` |
| `hora` | `timestamp` |

| Origem: boias | Destino |
| --- | --- |
| `adc` | `adc` |
| `ph` | `ph` |
| `sensor_uv_v` | `sensor_uv_v` |
| `tensao_v` | `tensao_v` |
| `turbidez_v` | `turbidez_v` |
| `hora` | `timestamp` |

Os mapeamentos são definidos em `app/transformer/mapper.py`. Sensores e boias usam `hora` no formato `AAAA-MM-DD HH:MM:SS`. O formato antigo com campos em maiúsculas e `Data` separada não é aceito pelo mapper atual. Metadados como `endereco_ip` e `identificador` não são persistidos.

Em sensores e boias, valores numéricos ausentes ou vazios são convertidos para `None`; números e textos numéricos são convertidos para `float`. Booleanos, NaN, infinito e tipos inválidos são rejeitados. Sensores também possuem checagens de sanidade para alguns campos. O campo `hora` é interpretado em **`America/Sao_Paulo`**, inclusive no histórico, conforme confirmação do responsável. O parser produz datas com fuso e as medições usam `TIMESTAMPTZ`. Horários ambíguos ou inexistentes nas transições históricas de horário de verão são rejeitados para revisão, sem escolher um instante automaticamente.

## 🐘 Persistência e prevenção de duplicatas

O SQL em `app/sql/schema.sql` cria:

- **`sensor_data`**: medições de estações/sensores, incluindo temperatura, umidade, chuva, vento e outras grandezas.
- **`buoy_data`**: medições de boias, incluindo pH, turbidez, tensão e outras grandezas.
- **`etl_checkpoint`**: última chave processada por `(source, device_id)`, com data de atualização.
- **`etl_rejections`**: payload JSON, motivo, tentativas e datas de criação, última tentativa e resolução por `(source, device_id, firebase_id)`.
- **`etl_corrections`**: histórico administrativo de correções aceitas, com antes/depois e motivo; criado pela migração 005.
- **`external_*`**: fontes, estações/pontos, observações, execuções, checkpoints e rejeições externos; criados pela 006, sem substituir o histórico Firebase.

As duas tabelas de medições são tabelas PostgreSQL comuns e possuem índices
para consultas por tempo e equipamento.

As chaves são `(sensor_id, firebase_id)` e `(buoy_id, firebase_id)`, com `ON CONFLICT DO NOTHING`. O reprocessamento não duplica a leitura, mesmo se o horário mudar. IDs distintos no mesmo horário e IDs iguais em equipamentos diferentes são preservados. **Atenção:** a coleta mantém a primeira versão recebida; alterações no Firebase só substituem uma medição aceita pelo comando administrativo explícito de correção.

Se os dados forem commitados, mas a gravação do checkpoint falhar, o próximo ciclo poderá relê-los com segurança quanto a duplicatas. Leituras novas com chave anterior ao checkpoint são procuradas dentro da janela configurada; fora dela exigem recuperação explícita. Checkpoints não substituem backup nem conferência periódica.

O código que gera as chaves nos dispositivos não está neste repositório. É necessário confirmar com a equipe de firmware a ordenação, o comportamento offline e a possibilidade de inserções atrasadas antes de aprovar essa garantia em produção.

### Conectores e observações externas

O contrato comum entrega páginas de conteúdo bruto e metadados da fonte,
sem exigir `firebase_id` de outras origens. Estações e células de grade são
diferenciadas; unidade, período, referência temporal e IDs originais são preservados.
Não há provedor externo real adicionado ao loop. Exemplo fictício sem banco,
credenciais ou internet:

```bash
python -m app.connectors.example
```

Contrato, chave única e regras de carga: [guia de conectores](docs/conectores.md).

O **conector histórico INMET (T08)** já pode ler o pacote anual oficial,
com cache, procedência e recorte de 30–90 dias. Demonstração real: temperatura
da A001/Brasília em 1–30/01/2025, seleção geográfica **provisória**.
Não entra automaticamente no loop Firebase. Prévia sem gravação:

```bash
python -m app.operations.inmet --year 2025 --stations A001 \
  --start 2025-01-01 --end 2025-01-31
```

Unidades, UTC, defasagem, download e atualização: [manual INMET](docs/inmet.md).
`--load` grava explicitamente; alterações históricas exigem aprovação e auditoria 007.

**T09 — APAC:** a investigação confirmou acesso e paginação, mas não aprovou
a integração neste ciclo por pendências de horário, identidade e reutilização.
NASA POWER foi selecionada para a T10.
Ver [decisão e evidências](docs/apac-decisao.md).

O **leitor NASA POWER (ETL-M2)** lê uma resposta diária por ponto já salva
(`T2M` e `PRECTOTCORR`, em UTC) e gera uma observação por dia e variável.
O código de ausência (`-999`) vira a rejeição `missing_nasa_power_value`, e
chuva zero continua zero. Sem opções, é só uma prévia em memória:

```bash
python -m app.operations.nasa_power \
  --file tests/fixtures/nasa_power_recife_20261101_20261107_utc.json
```

`--load` grava o mesmo arquivo nas tabelas `external_*` (migração 006) do banco
do perfil ativo, usando o `SqlExternalStore` comum, e mostra quantas linhas
entraram e o total da fonte no banco. `--read` lista o que foi gravado em ordem
de data (`--point -8.059,-34.951` filtra um ponto):

```bash
python -m app.operations.nasa_power \
  --file tests/fixtures/nasa_power_recife_20261101_20261107_utc.json --load
python -m app.operations.nasa_power --read --point -8.059,-34.951
```

Repetir a carga com o mesmo ponto e as mesmas datas não duplica linhas: o mesmo
arquivo já concluído não é relido (checkpoint), e uma nova captura é relida, mas
a chave única `(source_key, observation_key)` impede novas cópias. Dias com
`-999` vão para `external_rejections`, também sem repetir.

`--fetch` faz uma consulta pequena direto na API (até 31 dias, sempre UTC e só
`T2M`/`PRECTOTCORR`), salva a resposta em `data-private/nasa_power/` (fora do
Git) e em seguida mostra a prévia ou, com `--load`, grava no banco:

```bash
python -m app.operations.nasa_power --fetch --latitude -8.059 --longitude -34.951 \
  --start 20261201 --end 20261203 --load
```

Falhas terminam com uma mensagem curta (`ERRO: ...`) e código de saída 2, sem
alterar o que já foi salvo:

| Falha | Comportamento |
|---|---|
| NASA fora do ar (HTTP 429/5xx, tempo esgotado, sem conexão) | Até 3 tentativas; depois "NASA POWER indisponível agora". O banco nem é aberto |
| Resposta sem os dados esperados (página HTML, outro período) | Não repete nem salva o arquivo |
| Consulta recusada (ex.: HTTP 422) | Mostra a mensagem da própria NASA, sem repetir |
| Banco indisponível (Supabase pausado, rede, senha) | "Banco de dados indisponível"; as linhas já gravadas não mudam e o arquivo baixado continua salvo, com o comando para repetir a carga |

Cada arquivo baixado é validado num temporário antes de ganhar nome definitivo;
uma falha nunca deixa arquivo pela metade.

### Tarefas avulsas (`app/operations/`)

Comandos executados à mão, fora do ciclo do worker. Use `--help` em cada um
para ver todas as opções.

| Comando | O que faz | Grava algo? | Detalhes |
|---|---|---|---|
| `python -m app.operations.inmet` | Prévia ou carga de um recorte do histórico INMET | Só com `--load` | [manual INMET](docs/inmet.md) |
| `python -m app.operations.nasa_power --file ARQUIVO` | Prévia de uma resposta NASA POWER salva; `--fetch` consulta a API, `--load` grava, `--read` lê em ordem de data (`--json` para saída em JSON) | Só com `--load` (`--fetch` salva o arquivo em `data-private/`) | Seção acima |
| `python -m app.operations.reconcile --output PASTA` | Compara Firebase e PostgreSQL, sem alterar nenhum dos dois | Só os relatórios na pasta | [reconciliação](docs/ensaio-reconciliacao.md) |
| `python -m app.operations.backup {backup,restore} --directory PASTA` | Backup só de dados (`pg_dump`) com manifesto e SHA-256; restauração apenas em banco local vazio | Sim (`restore` exige `--confirm-empty-local`) | [reconciliação](docs/ensaio-reconciliacao.md) |
| `python -m app.operations.rehearse {run,actor}` | Ensaio em cluster descartável: restaura o backup e testa carga, delta, replay e retorno | Só no cluster descartável | [reconciliação](docs/ensaio-reconciliacao.md) |
| `python -m app.operations.benchmark` | Mede o desempenho da gravação em grupos (requer Linux e credencial administrativa separada) | Em schema temporário, removido ao fim | [desempenho](docs/desempenho-lotes.md) |

As tarefas que usam credencial administrativa recebem um arquivo próprio por
`ETL_ENV_FILE` (por exemplo `config-private/supabase-admin.env`). Nunca eleve
as permissões do `.env` da coleta.

## 🚀 Instalação e execução local

### 1. Pré-requisitos

- **Python 3.12 a 3.14** (versão de referência em `.python-version`). A execução
  e os testes foram validados com **Python 3.14.4**. O código exige 3.12 ou
  superior; as dependências fixadas ainda não têm pacotes para o 3.15.
- Git.
- Banco PostgreSQL, local ou no Supabase, sem extensões adicionais.
- Projeto Firebase Realtime Database acessível.
- Uma **chave de conta de serviço** com as permissões adequadas, fornecida de forma segura pela equipe responsável.
- Base de fusos IANA para `America/Sao_Paulo`: o pacote `tzdata` já está em
  `requirements.txt`, pois o Windows não fornece essa base ao `zoneinfo`.
- Docker com Compose para o banco local, se escolhido. As ferramentas de backup
  e ensaio operacional requerem **Linux com Docker**, incluindo rede host e
  permissão para usar o daemon. Não pressupor suporte nativo delas no Windows/macOS.

> Não inclua o JSON de credenciais em commits, mensagens, prints ou arquivos públicos.

### 2. Clone o repositório

```bash
git clone https://github.com/GpadsTech/etl_worker_python.git
cd etl_worker_python
```

Se estiver validando uma branch ainda não integrada à principal, selecione-a antes
dos próximos passos.

### 3. Crie e ative um ambiente virtual

**Windows — Git Bash:**

```bash
py -m venv .venv
source .venv/Scripts/activate
```

**Windows — PowerShell:**

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**Linux/macOS:**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 4. Instale as dependências

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Confira a versão com `python --version` (3.12 a 3.14). No Windows com mais de
uma versão instalada, crie o ambiente com `py -3.14 -m venv .venv`.

### 5. Configure as variáveis de ambiente

Use [`.env.example`](.env.example) como modelo para **um único `.env` na raiz**.
O destino atual é o Supabase, com usuário restrito. Não sobrescreva um `.env`
preenchido nem coloque credenciais administrativas nele. Proteger com permissão
`0600` em Linux/macOS.

O programa usa esse arquivo automaticamente. Os antigos `.env.etl`,
`.env.supabase` e `.env.supabase.etl` não são necessários no projeto.
Administração e testes podem selecionar um arquivo de `config-private/`, sem misturá-lo ao
arquivo da coleta. Detalhes e recuperação dos perfis antigos:
[configuração única](docs/configuracao.md).

```dotenv
# Configuração da aplicação; não usar usuário administrativo.
FIREBASE_DATABASE_URL=https://SEU-PROJETO-default-rtdb.firebaseio.com
FIREBASE_CREDENTIALS=/caminho/absoluto/para/firebase-credentials.json

POSTGRES_HOST=aws-0-SUA-REGIAO.pooler.supabase.com
POSTGRES_PORT=5432
POSTGRES_DB=postgres
POSTGRES_USER=etl_runtime.SEU_PROJECT_REF
POSTGRES_PASSWORD=PREENCHA_A_SENHA_DO_ETL_SUPABASE
POSTGRES_SCHEMA=etl_private
POSTGRES_SSLMODE=verify-full
POSTGRES_SSLROOTCERT=/caminho/absoluto/para/ca-supabase.crt
POSTGRES_CONNECT_TIMEOUT=10
POSTGRES_STATEMENT_TIMEOUT_MS=60000
POSTGRES_LOCK_TIMEOUT_MS=5000

ETL_INTERVAL_SECONDS=60
ETL_PAGE_SIZE=500
ETL_DB_BATCH_SIZE=500
ETL_LOOKBACK_RECORDS=1000
```

| Variável | Descrição |
| --- | --- |
| `FIREBASE_DATABASE_URL` | URL do Realtime Database do projeto Firebase |
| `FIREBASE_CREDENTIALS` | Caminho do JSON da conta de serviço, absoluto ou relativo à raiz do projeto |
| `POSTGRES_HOST` | Host do servidor PostgreSQL |
| `POSTGRES_PORT` | Porta do PostgreSQL; padrão `5432` |
| `POSTGRES_DB` | Nome do banco de dados |
| `POSTGRES_USER` | Usuário de conexão |
| `POSTGRES_PASSWORD` | Senha de conexão |
| `POSTGRES_SCHEMA` | Schema de acesso; padrão `etl_private`; identificador simples em minúsculas |
| `POSTGRES_SSLMODE` | `disable`, `allow`, `prefer`, `require`, `verify-ca` ou `verify-full`; omitido: `disable` em loopback e `verify-full` nos demais hosts |
| `POSTGRES_SSLROOTCERT` | Caminho de arquivo CA legível; omitido usa a configuração de confiança padrão do libpq |
| `POSTGRES_CONNECT_TIMEOUT` | Timeout de conexão em segundos; padrão `10`, mínimo `1` (libpq usa no mínimo 2 segundos) |
| `POSTGRES_STATEMENT_TIMEOUT_MS` | Duração máxima por comando SQL; padrão `60000` ms; `0` desativa |
| `POSTGRES_LOCK_TIMEOUT_MS` | Espera máxima por lock SQL; padrão `5000` ms; `0` desativa |
| `ETL_INTERVAL_SECONDS` | Intervalo entre ciclos; padrão `60` segundos |
| `ETL_PAGE_SIZE` | Leituras por grupo; padrão `500`, entre 1 e 10.000 |
| `ETL_DB_BATCH_SIZE` | Leituras por grupo de gravação do worker; padrão `500`, entre 1 e 10.000; independente da página Firebase |
| `ETL_LOOKBACK_RECORDS` | Últimas N chaves até o checkpoint; padrão `1000`, entre 0 e 10.000; 0 desativa |
| `ETL_ENV_FILE` | Opcional para manutenção/testes; exemplo: `config-private/supabase-admin.env`; omitido usa apenas o `.env` da raiz |

**Supabase:** use os valores de host, porta, banco e usuário fornecidos pelo painel.
Escolha conexão direta ou pooler **session**, nunca transaction por causa da trava
de sessão. Configure `POSTGRES_SSLMODE=verify-full` e a CA confiável apropriada
em `POSTGRES_SSLROOTCERT` (ou no local padrão do libpq). `require` exige criptografia,
mas não garante a verificação do hostname. Limites e schema são aplicados
explicitamente na sessão após conectar, pois o pooler pode sobrescrever opções
de startup; reconexões reaplicam a configuração e não ocorrem durante uma trava
perdida. Valores inválidos são recusados sem imprimir credenciais.

`FIREBASE_CREDENTIALS` aceita caminho absoluto ou relativo à **raiz do repositório**.
O caminho acima é ilustrativo: use a localização real do JSON e mantenha-o fora
do versionamento. O `.gitignore` protege arquivos privados, incluindo:

```gitignore
.env
.env.*
!.env.example
/config-private/*
!/config-private/supabase-admin.env.example
!/config-private/local-admin.env.example
!/config-private/local-etl.env.example
.venv/
__pycache__/
*.pyc
**/credentials/
```

> O `.gitignore` não remove arquivos já rastreados nem saneia o histórico. Confirme a procedência das credenciais e revogue/substitua qualquer chave que tenha sido exposta. Em produção, use um secret file externo à imagem e ao Git.

### 6. Inicialize o PostgreSQL

#### Banco local com Docker Compose

**O Supabase é o destino padrão e não precisa do Compose.** O `docker-compose.yml`
é uma alternativa local com PostgreSQL **18.7**, separada da configuração da
aplicação. Usa `LOCAL_POSTGRES_DB` (padrão `moringa`), `LOCAL_POSTGRES_USER`
(`etl_local`), `LOCAL_POSTGRES_PORT` (`5433`) e exige `LOCAL_POSTGRES_PASSWORD`.
Assim, não reutiliza a senha do Supabase presente no `.env`. A porta interna é
`5432`; o Compose não executa o worker.

Forneça `LOCAL_POSTGRES_PASSWORD` no processo por meio seguro, pare o banco
anterior se ele ocupar a mesma porta e execute:

```bash
docker compose up -d --wait postgres
docker compose ps
```

O serviço fica acessível apenas na máquina local. Os dados ficam no volume
`postgres18_data`, separado do banco antigo. O schema é criado automaticamente
**somente na primeira inicialização com volume vazio**: `schema.sql` executa as
migrações 000/001/002/003/004/005/006/007 automaticamente. Dados do banco anterior não são importados.
Não reutilize o volume antigo nem execute `docker compose down -v` se quiser
preservar os dados.

Para parar sem apagar o volume:

```bash
docker compose down
```

#### Banco sem Docker ou já existente

Execute a entrada `psql`: em banco novo, aplica 000 → 001 → 002 → 003 → 004 → 005 → 006 → 007;
quando as tabelas já estão em `etl_private`, executa somente 003/004/005/006/007.
Interrompe em caso de erro. O exemplo abaixo é **somente para a alternativa local**,
com credencial administrativa separada. Para o Supabase já preparado, aplicar
apenas migrações pendentes usando o administrador, não o usuário do `.env`:

```bash
psql -h localhost -p 5433 -U etl_local -d moringa -v ON_ERROR_STOP=1 -f app/sql/schema.sql
```

Adapte host, porta, usuário e banco conforme o destino. **O `psql` não lê `.env`
nem `ETL_ENV_FILE` automaticamente**: informe seus parâmetros de conexão e senha
de forma segura. O usuário de migração deve ser dono das tabelas e poder criar
schema/roles (`CREATEROLE`). Não use essa credencial administrativa no worker.
PostgreSQL puro é o único destino suportado.

**Banco já existente:** com o ETL parado, valide e aplique as migrações em ordem no ambiente de teste. A 002 exige tabelas comuns, sem particionamento/herança, e aborta diante de duplicidades por equipamento/ID, sem apagar dados. Estruturas antigas gerenciadas por extensão precisam ser transferidas para tabelas comuns; não há conversão automática nem exclusão de dados. Não inicie o worker atualizado antes de atualizar as chaves. Em produção, faça backup e valide em homologação.

Como alternativa, aplicar arquivos individualmente, **somente os pendentes**.
A sequência completa abaixo serve para uma base que ainda não recebeu 003;
não executá-la integralmente depois da transferência para o schema privado:

```bash
psql -h localhost -p 5433 -U etl_local -d moringa -v ON_ERROR_STOP=1 -f app/sql/migrations/000_initial_schema.sql
psql -h localhost -p 5433 -U etl_local -d moringa -v ON_ERROR_STOP=1 -f app/sql/migrations/001_etl_rejections.sql
psql -h localhost -p 5433 -U etl_local -d moringa -v ON_ERROR_STOP=1 -f app/sql/migrations/002_device_reading_identity.sql
psql -h localhost -p 5433 -U etl_local -d moringa -v ON_ERROR_STOP=1 -f app/sql/migrations/003_private_access.sql
psql -h localhost -p 5433 -U etl_local -d moringa -v ON_ERROR_STOP=1 -f app/sql/migrations/004_measurement_timestamptz.sql
psql -h localhost -p 5433 -U etl_local -d moringa -v ON_ERROR_STOP=1 -f app/sql/migrations/005_historical_corrections.sql
psql -h localhost -p 5433 -U etl_local -d moringa -v ON_ERROR_STOP=1 -f app/sql/migrations/006_external_connectors.sql
psql -h localhost -p 5433 -U etl_local -d moringa -v ON_ERROR_STOP=1 -f app/sql/migrations/007_inmet_revisions.sql
```

Os comandos individuais acima são alternativa ao `schema.sql`, não uma etapa
adicional. Toda a definição está nas migrações; `schema.sql` apenas as inclui com
`\ir`, portanto requer **psql**, não execução direta por psycopg2 ou pelo SQL Editor.
No SQL Editor do Supabase, executar o conteúdo das migrações individualmente em ordem.
Não há executor com histórico automático: registrar externamente as versões
aplicadas. Depois da 003, `schema.sql` detecta a transferência e executa apenas 003/004/005/006/007,
sem recriar as tabelas em `public`. Não reaplicar manualmente 000/001/002 após essa
etapa. Executar com o ETL parado, não a cada inicialização.

A migração não é executada automaticamente pelo worker e não recupera leituras rejeitadas por versões anteriores, que tenham ficado apenas nos logs.

#### Permissões e Data API

A 003 move sensores, boias, checkpoints e rejeições para `etl_private`.
As roles `etl_writer` e `ai_reader` são grupos sem login nem senha:
ETL insere/consulta medições e atualiza seu estado; IA só consulta medições.
Nenhum usuário é associado automaticamente. Provisionar a credencial restrita
do worker separadamente, conforme o [guia SQL](app/sql/README.md); manter a IA
sem login até existir um consumidor. Criar `.env` com base no modelo não
cria o login `etl_runtime`: provisioná-lo antes de executar o worker. O usuário
inicializado pelo Compose é administrativo, mesmo que seu nome seja `etl_local`.

**Não expor `etl_private` pela Data API.** A migração revoga acesso de `PUBLIC`
e das roles de API existentes (`anon`, `authenticated`, `service_role`).
Não há políticas RLS porque a opção adotada é acesso PostgreSQL privado.
Veja [migrações e provisionamento](app/sql/README.md).
Aplicar a 003 antes de usar o novo padrão `POSTGRES_SCHEMA=etl_private`.
Aplicar a 004 antes de executar o parser com fuso. Ela converte o histórico com
`timestamp AT TIME ZONE 'America/Sao_Paulo'`, sem depender do fuso da sessão.
`TIMESTAMPTZ` representa o instante; a exibição depende do fuso do cliente.
Para visualizar no horário de origem: `timestamp AT TIME ZONE 'America/Sao_Paulo'`.
Não usar UTC−03:00 fixo para todo o histórico, pois houve horário de verão.

O `.env` pertence à coleta com acesso restrito ao Supabase. As credenciais
administrativas ficam em `config-private/`, com arquivos reais ignorados pelo Git;
nunca trocar o usuário do `.env` pelo dono do banco para fazer manutenção. Ferramentas
administrativas podem selecionar `ETL_ENV_FILE=config-private/supabase-admin.env`.
Variáveis já exportadas no processo têm precedência sobre qualquer arquivo.

### 7. Execute o ETL

Na raiz do projeto, com o ambiente virtual ativo e o `.env` preenchido:

```bash
python -m app.main
```

O comando é o mesmo no PowerShell. Se uma sessão antiga ainda tiver `ETL_ENV_FILE`
definido, removê-lo antes (`unset ETL_ENV_FILE` no shell; no PowerShell,
`Remove-Item Env:ETL_ENV_FILE -ErrorAction SilentlyContinue`).
Isso inicia a ingestão permanente no Supabase, não um teste. Não executar dois
destinos simultaneamente para o mesmo fluxo.

O worker executa ciclos continuamente até ser interrompido. Para encerrar com segurança, pressione **Ctrl+C**. O fluxo principal fecha a conexão com o banco ao finalizar.

### 8. Verifique a ingestão

Os logs mostram, separadamente para sensores e boias:

- **Recebidos:** leituras encaminhadas à classificação, incluindo IDs desconhecidos encontrados na janela; IDs conhecidos pulados na janela não são contados.
- **Inseridos:** novas linhas persistidas no banco.
- **Já existentes:** leituras ignoradas por conflito na chave primária.
- **Erros:** leituras com falha na normalização ou persistência.

Esses contadores não substituem o diagnóstico operacional: falhas ao salvar rejeições ou checkpoints também são registradas nos logs e podem deixar o progresso na posição anterior. Uma mensagem de ciclo concluído, isoladamente, não comprova que todos os checkpoints avançaram.

Para conferir no PostgreSQL:

```sql
SELECT COUNT(*) FROM etl_private.sensor_data;
SELECT COUNT(*) FROM etl_private.buoy_data;

SELECT sensor_id, timestamp,
       timestamp AT TIME ZONE 'America/Sao_Paulo' AS hora_brasilia,
       temperatura, umidade
FROM etl_private.sensor_data
ORDER BY timestamp DESC
LIMIT 10;

SELECT buoy_id, timestamp,
       timestamp AT TIME ZONE 'America/Sao_Paulo' AS hora_brasilia,
       ph, turbidez_v
FROM etl_private.buoy_data
ORDER BY timestamp DESC
LIMIT 10;
```

Os nomes estão qualificados com `etl_private` para funcionar em clientes como
DBeaver/psql sem depender do schema padrão configurado pelo worker.

### 9. Reprocessamento opcional de rejeições

O fluxo esperado é somente extração e classificação, sem alterações manuais no Firebase. Rejeições ficam registradas para auditoria e **não precisam ser resolvidas para o ETL continuar**. O comando abaixo é uma ferramenta excepcional de manutenção, não uma etapa obrigatória da ingestão.

Se precisar utilizá-lo, use um ambiente configurado para o banco correto. O comando disputa a mesma trava da ingestão; se ela estiver ocupada, não inicia. Para uma janela de manutenção previsível, pare o worker antes de executar a recuperação.

```bash
# Usam automaticamente o mesmo .env restrito da coleta.
# Após corrigir o normalizador: usa o payload salvo, sem consultar Firebase.
python -m app.reprocess_rejections --limit 100

# Após corrigir a leitura no Firebase: relê o registro pela chave exata.
python -m app.reprocess_rejections --source sensores --device-id EST001 --limit 50 --refresh-from-firebase
```

No PowerShell, usar os mesmos comandos. Correção de medição já aceita exige
acesso administrativo separado: ver [procedimento](docs/firebase-incremental.md).

Cada comando processa **um lote** de rejeições pendentes, priorizando as tentativas mais antigas. Não existe reprocessamento automático das rejeições no loop principal nem edição automática de payloads. Falhas operacionais da ingestão podem causar releitura no ciclo seguinte, pois impedem o avanço do checkpoint. `--source` e `--device-id` são filtros opcionais.

- O registro só é marcado como resolvido após o commit da medição. Uma medição já existente também permite resolver a rejeição, sem atualizar seus valores.
- Falhas de normalização, leitura ou insert mantêm a rejeição pendente e atualizam motivo/tentativas.
- O reprocessamento preserva o payload salvo, mesmo ao reler o Firebase, e não move checkpoints.
- Ausência da leitura no Firebase não apaga a rejeição.
- Falha ao registrar a tentativa ou resolução interrompe o comando; se a medição já foi commitada, repetir é seguro quanto a duplicatas.
- O código de saída é `0` quando não há erros no lote (inclusive lote vazio), `1` em falhas e `2` para argumentos inválidos.

As rejeições contêm dados brutos e mensagens de erro: restrinja acesso à tabela e aos backups, não exponha payloads em logs e defina retenção antes da produção. A janela normal pula IDs já conhecidos; replay de página sem checkpoint pode atualizar a rejeição existente. O payload é preservado durante o reprocessamento, não um histórico imutável de todas as versões.

## 🧪 Testes

O repositório separa testes unitários offline de testes de integração. O teste de bootstrap legado está fora da suíte ativa.

Para executar somente os testes offline:

```bash
python -m tests
# Alternativa com unittest:
python -m unittest discover -s tests/unit -t . -q
```

Para um teste específico:

```bash
python -m unittest tests.unit.test_etl_worker
```

As integrações são puladas por padrão e exigem autorização explícita:

```bash
# Usa o Supabase configurado no .env:
RUN_INTEGRATION=1 python -m tests.runner integration
```

No PowerShell, defina `$env:RUN_INTEGRATION = "1"` antes do comando e remova a
variável ao terminar. Para outro destino de teste, usar variáveis do processo
ou arquivo privado conforme o [guia de configuração](docs/configuracao.md).
Use somente credenciais e banco de teste. Os testes comuns de escrita SQL usam
tabelas temporárias por sessão; isso não valida desempenho dos índices.
A suíte de permissões exige autorização extra e cluster descartável, pois cria
roles e objetos permanentes. Consulte [TESTING.md](docs/TESTING.md) para detalhes.

## 🔧 Diagnóstico de problemas

| Sintoma | Possível causa e verificação |
| --- | --- |
| `FileNotFoundError` para credenciais | Revise `FIREBASE_CREDENTIALS` e a existência do JSON local |
| Erro de autenticação Firebase | Verifique a validade da conta de serviço e suas permissões |
| Erro de conexão com PostgreSQL | Confirme host, porta, banco, usuário, senha e servidor ativo |
| Migração 002 recusa tabelas com particionamento/herança | Transfira os dados para tabelas PostgreSQL comuns antes de aplicar a migração |
| Erro ao converter timestamps | Compare os formatos das datas do Firebase com `timestamp.py` |
| Erro de conversão numérica | Verifique strings e valores dos campos de boias/sensores |
| Zero registros recebidos | Pode não haver chaves posteriores ao checkpoint; confira também os nós `sensores/{id}/dados` e `boias/{id}/dados` |
| Zero registros novos, mas registros existentes | O mecanismo de idempotência pode estar ignorando leituras já salvas |
| Push bloqueado pelo GitHub | Remova segredos dos commits e revise o `.gitignore`; não contorne a proteção |

## ⚠️ Escopo atual e melhorias futuras

### Já implementado no fluxo principal

- Consultas periódicas incrementais ao Firebase Realtime Database.
- Primeira carga e avanço por páginas, com tamanho e janela de atraso configuráveis.
- Processamento separado de sensores e boias.
- Normalização de campos e timestamps.
- Persistência em lote no PostgreSQL.
- Checkpoint no banco por origem e equipamento.
- Persistência durável de rejeições, sem bloquear o avanço por dados inválidos.
- Isolamento de erros SQL de dados/integridade para não descartar os válidos do lote.
- Comando opcional de reprocessamento, fora do fluxo normal.
- Recuperação de histórico por intervalo e correção administrativa explícita com auditoria.
- Trava PostgreSQL compartilhada entre ingestão e reprocessamento, sem reconexão durante a operação protegida.
- Proteção contra duplicatas via `ON CONFLICT DO NOTHING`.
- Logs e contadores por ciclo.
- Tratamento de falhas por registro.
- PostgreSQL puro, migrações versionadas 000–007 e tabelas privadas em `etl_private`.
- Login restrito do ETL e role de leitura de medições para uma futura aplicação de IA.
- TLS com validação de certificado/hostname, timeouts e schema configurados na sessão.
- Datas com fuso de origem `America/Sao_Paulo` e medições em `TIMESTAMPTZ`.

### Ferramentas operacionais e validações concluídas

- Carga permanente de 9.293 medições no Supabase e avanço dos três checkpoints.
- Integração com Firebase e PostgreSQL local/Supabase, usando credencial restrita.
- Comparação por chave e por todos os valores persistidos, incluindo contagens
  por equipamento/dia, extremos de horário, nulos e amostras.
- Backup somente de dados e restauração com conferência das tabelas do manifesto
  (quatro originais; auditoria 005, seis tabelas externas 006 e revisões 007, quando instaladas).
- Ensaio em banco descartável de delta controlado, retomada, releitura sem
  duplicação, bloqueio de outro processo e retorno a partir do backup.

Essas ferramentas são executadas explicitamente e não fazem parte do loop normal.
As validações se referem ao recorte registrado na execução, não a uma garantia
de capacidade ou recuperação de produção. Procedimento e limites no
[guia de reconciliação](docs/ensaio-reconciliacao.md).

O ensaio de gravação/consultas usa tabelas comuns isoladas, compara a referência
com o código proposto e mede local e Supabase separadamente. Não confundir
integração funcional com comprovação de desempenho. Procedimento e critérios:
[gravação em grupos e desempenho](docs/desempenho-lotes.md).

### Pontos que ainda exigem atenção

- **Listener em tempo real:** `listener.py` ainda não implementa a escuta efetiva.
- **Carga inicial e backlog:** a leitura já é paginada; medir CPU, duração e memória no ambiente definitivo conforme o volume crescer.
- **Integridade:** a origem real e suas consultas foram verificadas; ainda é necessário confirmar o comportamento offline do firmware e executar conferências periódicas para atrasos fora da janela. Rejeições antigas que só ficaram nos logs não são recuperadas automaticamente.
- **Concorrência:** sessões no Supabase e disputa entre processos no ensaio
  descartável já foram validadas. Ensaiar também encerramento abrupto e retomada
  no ambiente definitivo; a trava não coordena bancos diferentes.
- **Atualização de leituras:** a coleta não substitui valores existentes. O comando de correção está implementado e testado; requer a migração 005 e acesso administrativo separado.
- **Operação:** faltam tratamento explícito de SIGTERM, limites de espera nas
  chamadas Firebase, tentativas limitadas com espera progressiva e alertas de
  ausência de sucesso. Os timeouts PostgreSQL já estão implementados e validados.
- **Deploy:** faltam Dockerfile do worker, CI/CD e provisão do job no Render.
  O Compose existente atende ao banco local; não é a implantação do worker.
- **Segurança e recuperação contínua:** transportar os segredos e a CA com
  segurança para o ambiente definitivo, definir backups duráveis/retenção e
  ensaiar restauração e operação nesse ambiente. TLS e restauração lógica já
  foram validados, mas não substituem esse preparo operacional.

A [ADR de hospedagem](docs/adr-hospedagem.md) registra o **Render Cron diário**
e o PostgreSQL do Supabase aprovado e configurado. A implantação do worker no
Render e o dimensionamento operacional continuam pendentes.

**A execução agendada ainda não está implementada:** o método `ETLWorker.run_once()` existe, mas o módulo previsto `app.run_once` ainda não foi criado. Ele precisará fechar conexões e retornar um código de saída que distinga falhas operacionais de rejeições persistidas. **Não agende `python -m app.main` como cron**, pois esse comando executa um loop contínuo. A automação de migrações no deploy também permanece pendente.

Listener em tempo real é uma evolução opcional, não um requisito para hospedar a ingestão atual.

## 🤝 Contribuição

Para contribuir, crie uma branch com uma alteração focada, execute os testes pertinentes e abra um Pull Request descrevendo o objetivo, o impacto e os procedimentos de validação. Nunca inclua credenciais, senhas, dumps privados ou dados sensíveis nos commits.

## 🔗 Repositório e contexto

- **Código-fonte:** [GpadsTech/etl_worker_python](https://github.com/GpadsTech/etl_worker_python)
- **Contexto:** pipeline de dados ambientais do projeto **MoRHInGA / GPADS**.

---

<div align="center">

**MoRHInGA • Ingestão de dados ambientais para análise histórica**

</div>
