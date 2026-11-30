# Gravação em grupos e comparação de desempenho (T06)

## O que mudou

A gravação em lote já existia. Agora `ETL_DB_BATCH_SIZE` define o limite dos
grupos de gravação do worker e das instruções SQL dos repositórios atuais.
Padrão **500**, permitido de **1 a 10.000**.

```dotenv
ETL_PAGE_SIZE=500
ETL_DB_BATCH_SIZE=500
```

O primeiro controla a busca no Firebase; o segundo, a gravação no banco.
Um lote de banco maior que a página não acumula dados de páginas futuras:
com os dois valores acima, os grupos têm até 500 leituras. Para experimentar
grupos de 1.000 no fluxo completo, a página também precisa comportá-los.
Não mudar padrões em produção apenas com base no ensaio isolado de gravação.

O worker salva cada grupo antes de seguir ao próximo, mas só avança o checkpoint
após concluir **todos** os grupos da página. Se um grupo posterior falhar,
os anteriores podem estar salvos; a página é relida com proteção contra duplicatas.
Leituras inválidas continuam indo para rejeições duráveis. Erro SQL de dados
desfaz a chamada e tenta as leituras individualmente, preservando as válidas.

Uma chamada direta de `insert_many` ou `save_many` continua sendo atômica:
um commit no fim ou rollback inteiro. O limite de duração por quantidade no
fluxo normal é aplicado pelo worker, sem mudar essa garantia dos repositórios.
Não é garantia de duração máxima: a rede e o servidor também influenciam.

A contagem de medições usa `cursor.rowcount`, com uma instrução por grupo,
sem devolver IDs via `RETURNING`. Continua contando somente registros novos;
conflitos permanecem `DO NOTHING`. O bootstrap legado não foi alterado, por
decisão explícita do escopo.

## Ensaio reproduzível

Ferramenta: `python -m app.operations.benchmark`.
Requer Linux (`/proc` para memória), PostgreSQL preparado e credencial com
permissão de criar/remover schema. **Não elevar o acesso do `.env` da coleta.**
Usar um perfil administrativo separado em janela acordada.

O ensaio:

1. Usa uma captura fixa do Firebase, sem consultar a origem durante as medições.
2. Normaliza uma vez; identifica explicitamente registros sintéticos adicionais.
3. Cria schema único `benchmark_t06_<uuid>` e tabelas comuns, com WAL e estrutura/
   índices copiados das medições do destino (`LIKE ... INCLUDING ALL`).
4. Nunca redireciona o repositório para as tabelas reais da aplicação; não reconecta
   se perder a sessão isolada.
5. Confere todas as colunas e quantidades inseridas, não apenas o tempo.
6. Remove somente o próprio schema ao terminar.

Criar schemas/tabelas de teste gera WAL, armazenamento temporário e carga no
servidor. Os dados de negócio não são alterados, mas o ensaio não é sem custo
nem substitui um ambiente dedicado de homologação.

### Referência

Copiar `app/repository/base.py` do commit anterior à mudança para uma pasta
privada de evidências e registrar seu SHA-256. A ferramenta carrega esse código
de referência; **usar apenas arquivo confiável do próprio Git**.
Um hash impede troca acidental do arquivo, não torna código desconhecido seguro.

Exemplo para congelar a referência, sem sobrescrever uma evidência existente:

```bash
git show 2428f9e:app/repository/base.py > /CAMINHO/PRIVADO/reference-base.py
sha256sum /CAMINHO/PRIVADO/reference-base.py
```

Esse arquivo já usa lote de 500, não uma versão artificialmente lenta de inserção
individual. Os grupos são separados por origem/equipamento, como no worker.
A comparação com `proposed-500` mantém a quantidade de chamadas/commits.
`proposed-1000` é um ensaio separado de ajuste do tamanho de grupo, não uma
promessa de ganho com `ETL_PAGE_SIZE=500`.

```bash
ETL_ENV_FILE=config-private/local-admin.env python -m app.operations.benchmark \
  --environment local \
  --snapshot /CAMINHO/PRIVADO/firebase.json \
  --reference-file /CAMINHO/PRIVADO/reference-base.py \
  --reference-sha256 SHA256_DA_REFERENCIA \
  --batch-sizes 500 1000 --write-repetitions 7 \
  --warmups 3 --query-repetitions 20 \
  --output /CAMINHO/PRIVADO/RESULTADO_NOVO
```

Repetir no Supabase com `config-private/supabase-admin.env` e
`--environment supabase`, em saída nova. Não juntar resultados de ambientes
diferentes numa única distribuição.

Sem `--records`, preservar o volume real capturado. `--records 10000` amplia
o conjunto, se necessário, copiando valores com novos identificadores:
o relatório identifica quantos registros foram gerados. Não apresentar esses
dados adicionais como leituras reais de 04/11 ou de outra data.

## O que é medido

- **Gravação:** duração das chamadas ao repositório e seus commits; registros
  realmente inseridos/s. Conexão, preparação das tabelas, limpeza, normalização
  e conferência dos valores ficam fora desse cronômetro e são explicitados.
- **Repetições:** um aquecimento por variante, seguido das repetições medidas,
  intercalando referência/propostas e alternando a ordem.
- **Memória aproximada:** memória residente do processo Python, amostrada a cada
  10 ms, incluindo os dados preparados. Não mede a RAM do PostgreSQL nem garante
  capturar picos mais curtos.
- **Consulta:** todas as colunas de um equipamento em 30 dias, com ordenação
  definida e sem `LIMIT` que esconda o volume retornado. O período termina na
  última leitura daquele equipamento, não na data atual com resultado vazio.
- **Cliente:** tempo de executar e receber todas as linhas, com três aquecimentos
  e pelo menos 20 repetições. p95 pelo método de posto mais próximo.
- **Servidor:** 20 execuções separadas de `EXPLAIN (ANALYZE, BUFFERS, SETTINGS,
  FORMAT JSON)`, com planos e tempo do servidor. Não confundir o tempo instrumentado
  com o tempo da consulta comum no cliente.
- **Comunicação:** 20 medições aquecidas de `SELECT 1` como aproximação de uma
  ida/volta. Inclui cliente, pooler e servidor: não é latência pura da rede.

O resultado registra versão Python/PostgreSQL, sistema, configurações relevantes,
índices, conjunto usado, tempos individuais, memória e remoção do schema.
Cache quente não significa disco frio; não há limpeza de cache do sistema.
Versões, hardware e rede do local e do Supabase diferem. Comparar o código dentro
de cada ambiente, e apresentar a diferença entre ambientes separadamente.

## Como julgar a meta

Usar a referência atual no **mesmo ambiente**. Não exigir que o Supabase remoto
iguale a taxa do computador local nem chamar esse contraste de regressão do código.
Também não confundir taxa de replay com taxa de inserção: cada repetição de carga
começa com as tabelas isoladas vazias.

Relatar a taxa mediana, dispersão e p95 das consultas. Com 20 repetições, o p95
é a 19ª medição ordenada: é uma estimativa desse ensaio, não uma garantia futura.
Ganho pequeno e instável não comprova produtividade mantida.

Se a taxa proposta ficar abaixo da referência ou a consulta passar de 1 segundo,
registrar o resultado, o provável gargalo e a necessidade de revisão com o mentor.
As datas de 04/11 e 16/11 são referências históricas do enunciado: não inventar
uma aprovação ou medição nessas datas.

Resultados e decisões da execução ficam no relatório local `sprint02/task04.md`.
Artefatos contêm dados/planos reais: não publicar no Git nem expor credenciais.
