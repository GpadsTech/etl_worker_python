# Contrato comum de conectores (T07)

## Objetivo

Conector busca conteúdo bruto; transformador interpreta; store grava.
Fontes externas **não precisam de `firebase_id`**. Esta entrega contém contrato,
estrutura e exemplo fictício offline, não uma integração externa real.

O Firebase mantém modelos, tabelas, grupos, janela de atraso e checkpoints.
O avanço normal recebe páginas de `FirebaseConnector`, que usa o paginador
existente. A reconsulta continua com o intervalo nativo por chave.
Não migramos o histórico Firebase para o modelo externo.

## Contrato de aquisição

Definido em `app/connectors/contracts.py`:

```python
class Connector(Protocol):
    metadata: SourceMetadata

    def pages(self, *, cursor: dict | None, page_size: int) -> Iterator[RawPage]:
        ...
```

| Tipo | Informações |
| --- | --- |
| `SourceMetadata` | `source_key`, nome, versão do conector, `stream_key`, detalhes JSON |
| `RawRecord` | `record_key` estável, `original_id` opcional, conteúdo bruto JSON |
| `RawPage` | Tupla de registros e objeto JSON `cursor_after` |

- `source_key` identifica um conjunto de dados, não uma execução/versão do código.
  Namespace estável, minúsculo, até 128 caracteres; exemplo: `example.source-a`.
- `stream_key` distingue estação/coleção. Checkpoint é por **fonte + fluxo**.
- `record_key` identifica o mesmo registro mesmo quando a divisão das páginas muda;
  não usar índice transitório da página.
- `stream_key` e `record_key` têm até 512 bytes. Um identificador longo pode
  fundamentar uma chave estável compacta; seu conteúdo original não é truncado.
- `original_id` preserva a representação original, inclusive zeros à esquerda.
  Ausência é `None`, não um Firebase ID inventado.
- Cursor é opaco para a camada comum. Só o conector interpreta seu conteúdo.
  `cursor_after` representa o avanço após a página, inclusive a última.
  Fim sem novas leituras não produz uma página que resete o checkpoint.
- Página vazia pode avançar um cursor legítimo; cursor repetido/cíclico interrompe.
  Também são recusados `record_key` repetidos na mesma página.
- O limite solicitado é de 1 a 10.000 registros. Conteúdo bruto e metadados
  devem ser JSON válido, sem NaN, infinito, objetos Python ou chaves não textuais.
- Metadados devem estar disponíveis sem aquisição e não podem conter senhas/tokens.
  Segredos pertencem à configuração privada.

O conector não normaliza variáveis nem grava. Falha de aquisição interrompe sem
avançar a página não confirmada. Nenhum contrato cria um snapshot transacional
da origem: a estabilidade do cursor/conjunto precisa ser documentada por provedor.

## Observações, pontos e tempo

`ExternalObservation` e `ObservationPoint` ficam em `app/connectors/observations.py`.
Cada observação registra fonte, ponto, variável, unidade, intervalo observado,
tipo/instante de referência, valor finito, qualidade, ingestão, execução e versão.
Identificadores originais e conteúdo bruto também ficam preservados.

- **`station`**: estação física da fonte.
- **`grid_cell`**: exige `grid_id` e `cell_id`. Não é apresentada como estação
  física nem necessariamente como medição direta.

Nome e coordenadas são opcionais. Coordenadas precisam vir em par, ser finitas
e respeitar os limites geográficos; não são inventadas do ID.
A identidade do ponto inclui tipo, original e grade/célula quando aplicável.
Nova definição de uma grade precisa de identidade que a diferencie da antiga.

Datas exigem fuso explícito. O exemplo aceita ISO 8601 e **não herda**
`America/Sao_Paulo` do Firebase. Cada futuro conector deve documentar a interpretação
da sua origem antes de produzir instantes com fuso.

| `time_reference` | Significado |
| --- | --- |
| `instant` | Início, fim e referência são iguais |
| `interval_end` | Intervalo não vazio; referência igual ao fim |
| `issue_time` | Referência de emissão/ciclo, distinta do intervalo válido |

Intervalos são `[início, fim)`; um instante usa início igual ao fim.
Valor ausente/não finito, unidade ausente e tempo sem interpretação explícita
viram rejeições no exemplo. Não presumir Celsius ou UTC.
O recorte inicial é de observações numéricas finitas. Categorias textuais não
são convertidas em códigos inventados: ficam preservadas como rejeição até uma
extensão explícita do modelo/transformação.
Qualidade ausente vira `{"status": "unknown"}`, não “boa”.
Qualidade fornecida é preservada em objeto JSON. Não há conversão automática
de unidade: `300 K` permanece `300 K`.

## Identificação única

Chave do banco:

```text
(source_key, observation_key)
```

O exemplo forma `observation_key` com SHA-256 de JSON estável:

```text
obs-v1 + [
  record_key, identidade do ponto, variável,
  início/fim em UTC, tipo/instante de referência em UTC,
  dimensões adicionais da fonte
]
```

`obs-v1` é a versão do algoritmo de identidade, não do conector.
Os códigos originais ficam em colunas próprias; o hash não os substitui como
informação de procedência.

Valor, unidade, qualidade, ingestão, fluxo e versão do conector não entram na chave.
Alterá-los não deve fabricar outra cópia do evento.
Níveis, alturas, membros de conjuntos ou outras dimensões, quando distinguirem
observações, devem ser declarados em `dimensions`. A identidade de cada novo
conector precisa de revisão: não copiar cegamente o exemplo.
O código da variável também precisa ser estável: renomeá-lo ou mudar dimensões
é uma alteração de identidade que exige plano, não apenas um upgrade comum.

Duas fontes com ID `123` coexistem mesmo com `observation_key` igual.
Pontos/variáveis/intervalos diferentes da mesma fonte exigem chaves distintas.

**Primeira versão aceita permanece** (`DO NOTHING`). Upgrade do conector ou
troca de valor/unidade/qualidade não sobrescreve a observação.
Cadastros de fonte/ponto também não mudam automaticamente.
Correção e reprocessamento de rejeições externas são assuntos futuros, não
atualizações silenciosas desta entrega.

**Extensão T08:** o INMET tem CLI própria para pacote anual real e revisão
administrativa explícita de uma nova publicação, com auditoria 007.
Isso não muda a política genérica do T07 nem o Firebase.
Ver [manual INMET](inmet.md).

## Transformação e confirmação

O transformador recebe cópia do registro e devolve observações, sem rede/SQL.
Para dado inválido, levanta `InvalidRecord` com código sem conteúdo privado.
Pode produzir várias variáveis, preservando `original_id` em todas.
Erros de programação/contrato não são disfarçados como dados rejeitados.

Limites: até 1.000 observações por registro e 10.000 por página.
Excesso por registro é rejeitado; excesso na página interrompe sem truncar.
O `SqlExternalStore` confirma na mesma transação:

```text
pontos + observações + rejeições + contadores da execução + checkpoint
```

Erro SQL de dados desfaz o lote e isola registros com savepoints, preservando
os válidos. Falha operacional ou ao salvar rejeições/checkpoint desfaz a página.
Os grupos SQL seguem `ETL_DB_BATCH_SIZE`, mas a página é a unidade de confirmação.
Escolher página limitada ao construir uma pipeline de provedor real.
Nenhuma fonte externa real foi acrescentada ao loop de `app.main` nesta task.

O store SQL usa a trava de sessão do ETL; não reconecta se a perder.
A execução fica `succeeded` quando a classificação inteira foi salva, mesmo
com rejeições; `failed` em falhas operacionais/contratuais.
Encerramento abrupto pode deixar `running`: não interpretar como sucesso.
Uma nova execução retoma o último checkpoint confirmado.

Rejeições são histórico por `(fonte, fluxo, record_key)`, preservando o primeiro
conteúdo, não uma fila resolvida automaticamente. Contadores distinguem registros
recebidos, observações novas/existentes e registros rejeitados.

## Banco, permissões e backup

Migração `006_external_connectors.sql`:

| Tabela | Função |
| --- | --- |
| `external_sources` | Fonte e metadados |
| `external_points` | Estações/células com tipo e IDs originais |
| `external_observations` | Valores e procedência |
| `external_runs` | Execuções, versão, estado e contadores |
| `external_checkpoints` | Cursor por fonte/fluxo |
| `external_rejections` | Conteúdo inválido e motivo |

Tudo fica em `etl_private`. ETL tem SELECT/INSERT; só pode atualizar execuções
e checkpoints. Não recebe DELETE/TRUNCATE/UPDATE de observações.
AI/Data API/PUBLIC não recebem acesso novo: as observações guardam também conteúdo
bruto, e exposição exige uma decisão própria.

Aplicar como dono, após estrutura privada/roles da 003, em manutenção autorizada.
A 006 é independente da auditoria de correções da 005.
**Não foi aplicada implicitamente nas bases permanentes durante os testes.**
O Firebase não depende dela para continuar.

Backup administrativo inclui as seis tabelas quando instaladas. A conferência
Firebase continua usando suas quatro tabelas originais. Backup antigo em estrutura
nova só aceita tabelas opcionais ausentes do manifesto quando vazias.
Não omitir dados novos por falta de acesso.

## Exemplo e validação

```bash
python -m app.connectors.example
python -m unittest tests.unit.test_connectors -v
```

O exemplo não usa `.env`, banco, Firebase ou internet. São dados fictícios:
duas fontes, três pontos, quatro observações e uma rejeição.
Replay em outro fluxo/versão não duplica a observação. O comando não grava arquivos.
O store em memória é apenas demonstração/teste, sem persistência ou garantia de
concorrência de produção.

Testes SQL usam tabelas TEMP no local/Supabase. Migração, permissões e backup
completo usam cluster descartável. Resultados: relatório local `sprint02/task05.md`.
