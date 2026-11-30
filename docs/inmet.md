# INMET: recorte histórico (T08)

## O que foi conectado

Pacote anual **oficial de 2025**, publicado em
[Dados históricos anuais](https://portal.inmet.gov.br/dadoshistoricos):
<https://portal.inmet.gov.br/uploads/dadoshistoricos/2025.zip>.

Recorte demonstrado: **Brasília/DF, A001, 1–30 de janeiro de 2025**, temperatura
do ar. A estação é **provisória para validação técnica**: não foi possível
confirmar a região exigida na T01. Não representa aprovação geográfica do projeto.

O conector usa o contrato T07, sem alterar o fluxo Firebase. A carga SQL exige
a migração 006, aplicada pelo administrador. Nenhuma migração foi instalada
nas bases permanentes durante esta entrega.

## Formato comprovado no CSV real

Membro: `2025/INMET_CO_DF_A001_BRASILIA_01-01-2025_A_31-12-2025.CSV`.

| Informação | Evidência |
| --- | --- |
| Metadados | Oito linhas: região, UF, estação, código, latitude, longitude, altitude e fundação |
| Estação | `CODIGO (WMO):;A001`, `ESTACAO:;BRASILIA`, `UF:;DF` |
| Coordenadas | `-15,78944444`, `-47,92583332` |
| Codificação | Não é UTF-8; bytes dos acentos compatíveis com Latin-1 |
| Separador | `;`, inclusive campo vazio final |
| Decimal | Vírgula, inclusive valores como `,3` em outras colunas |
| Data/hora | `Data;Hora UTC`, exemplo `2025/01/01;0000 UTC` |
| Temperatura | `TEMPERATURA DO AR - BULBO SECO, HORARIA (°C)` |
| Ausência no recorte | Dois campos de temperatura vazios |
| Exemplo real | `2025/01/01;0000 UTC`: **20,8 °C** |

Os bytes presentes não permitem distinguir Latin-1 de Windows-1252, pois não há
bytes na faixa em que diferem. A leitura usa Latin-1 e recusa esses bytes ambíguos
caso apareçam em outra publicação. Não afirmamos que o arquivo declara a codificação.

Mapeamento inicial: `air_temperature`, unidade `degC` (mesma unidade °C, sem
conversão), instante indicado na coluna UTC. Início/fim/referência são iguais,
sem usar o fuso do Firebase e sem inventar um intervalo para a temperatura horária.
Não calculamos média horária. Qualidade fica desconhecida: o CSV não fornece
um indicador específico de qualidade para essa leitura.

Outras colunas são preservadas na linha bruta, mas **não são carregadas como
observações**. Chuva, radiação e extremos anteriores exigem interpretação própria
de seus períodos antes de serem acrescentados.

Campo vazio vira rejeição `missing_inmet_reading`; texto inválido, linha incompleta
ou hora inválida também são rejeitados com motivo próprio. A ausência não vira zero.
`-9999` não foi encontrado na temperatura anual A001 analisada; não é inferido como
ausência deste layout. Valores abaixo do zero absoluto são recusados, não carregados.
Data ilegível interrompe a aquisição: não é seguro adivinhar se pertence ao recorte.
Layout, unidade ou estação desconhecidos também interrompem.

## Executar sem gravar

Da raiz do projeto, usando o ambiente Python instalado:

```bash
python -m app.operations.inmet \
  --year 2025 --stations A001 \
  --start 2025-01-01 --end 2025-01-31
```

O fim é **exclusivo**. São 30 dias, 720 registros: 718 temperaturas válidas e
duas rejeições por ausência. Por padrão é apenas uma prévia em memória, sem banco.
Para examinar metadados/cabeçalho, acrescente `--inspect`.

Aceita 1–3 estações distintas e 30–90 dias dentro do ano do pacote.
Não cruza anos. A interface exige datas explícitas, sem escolher automaticamente
“últimos 30 dias” de um arquivo possivelmente antigo.

## Carga SQL autorizada

Depois de o administrador aplicar a 006 no destino autorizado:

```bash
ETL_ENV_FILE=config-private/local-etl.env python -m app.operations.inmet \
  --year 2025 --stations A001 \
  --start 2025-01-01 --end 2025-01-31 --load
```

Esse comando **grava no banco escolhido pelo perfil**. Não o execute contra a
base permanente sem autorização. A primeira carga usa o usuário restrito; não
precisa da 007 nem de UPDATE de observações.

Fonte: `br.inmet.automatic.hourly`. A identidade usa estação, data/hora UTC e
variável, independentemente do hash do arquivo. O fluxo distingue estações,
período e variável. O checkpoint guarda hash, versão, posição e conclusão.

- Repetição concluída do mesmo arquivo/recorte: não lê novamente o CSV.
- Retomada interrompida: confirma páginas já gravadas e continua da posição.
- Replay completo: a chave única impede novas cópias.
- Prévia em memória: começa vazia a cada comando; não simula persistência entre processos.

## Download, procedência e limites

Cache padrão: `data-private/inmet/<ano>/`, ignorado pelo Git. Pode mudar com
`--cache`. Cada ZIP é identificado pelo SHA-256. O manifesto guarda URL oficial,
data do download, tamanho, hash, ETag e Last-Modified quando fornecidos.
Cada observação guarda também membro do ZIP, hash do CSV e a linha original.
Os metadados da fonte não substituem essa procedência por observação.

Sem `--refresh`, verifica o hash local e **não consulta a rede**. Isso não afirma
que o servidor permaneceu igual: o estado é `cache_hit_unchecked`.
Cache corrompido interrompe, sem apagar a evidência ou baixar silenciosamente
por cima. Preserve-o para inspeção e use outro diretório para uma recuperação.

O download usa HTTPS oficial, restringe redirecionamentos, limita a 256 MiB,
três tentativas, timeout de rede de 30 segundos e prazo controlado de 300 segundos.
O prazo é verificado entre blocos; uma leitura em andamento pode usar o timeout
restante da operação de rede. Arquivos temporários não viram cache válido.
Uma trava recusa outro processo tentando usar o mesmo ano simultaneamente.
O pacote anterior é preservado quando uma atualização falha.

O ZIP não é extraído no disco. Só são lidos os membros das estações escolhidas,
com limite de 8 MiB por CSV, limite de expansão e conferência CRC ao ler até o fim.
O leitor também limita as linhas ao tamanho esperado de um ano horário.

## Defasagem e atualização histórica

**Não é coleta em tempo real.** O recorte é de janeiro de 2025 e o download foi
feito em 30/11/2026. O servidor informou Last-Modified de 20/03/2026.
Essa data é do pacote, não da medição nem uma promessa de publicação periódica.
Outros anos/estações podem ter lacunas e revisões.

Para consultar uma nova publicação do mesmo ano:

```bash
python -m app.operations.inmet \
  --year 2025 --stations A001 \
  --start 2025-01-01 --end 2025-01-31 --refresh
```

Usa ETag/Last-Modified para consulta condicional. HTTP 304 mantém o ZIP.
Se o servidor retornar 200 com o mesmo hash, mantém o conteúdo e a data inicial.
Hash diferente preserva o ZIP antigo e publica outro objeto no cache.
Depois, execute a carga no destino autorizado com o mesmo recorte.

Novo hash faz o conector reler o recorte; observações iguais continuam sem cópias.
Alterações de valores são **recusadas por padrão**. Para aceitar uma revisão:

1. Conferir origem, hashes e alteração esperada.
2. O administrador aplica a migração 007 e prepara backup.
3. Usar perfil administrativo autorizado, mantendo o mesmo recorte e acrescentando
   `--load --allow-revision`.

A revisão altera a observação e guarda antes/depois, hashes, execução, ator e data
na mesma transação. Não concedemos UPDATE ou acesso à auditoria ao `etl_writer`.
O mesmo hash produzindo valores diferentes é erro de transformação: nem a
autorização de revisão o aceita. Mudança de versão do transformador também exige
revisão explícita do checkpoint, não um reset automático.

Limitações: linhas que desaparecem ou passam a ausentes não apagam valores já
aceitos. Ficam preservados os valores anteriores; ausências novas são rejeições.
Cadastros de ponto não são corrigidos automaticamente. Alterações de horário,
estação ou identidade exigem análise própria. Contadores `existing` incluem
observações revisadas; o número de alterações é consultado na auditoria.
Nenhuma revisão real foi inventada: os testes de republicação usam arquivos simulados.

O backup administrativo inclui a auditoria 007 quando presente. Uma restauração
antiga só aceita tabelas opcionais não listadas no manifesto se estiverem vazias.

## Testes e fixture

```bash
python -m unittest tests.unit.test_inmet -v
ETL_ENV_FILE=config-private/local-etl.env RUN_INTEGRATION=1 \
  python -m unittest tests.integration.test_inmet -v
```

A fixture `tests/fixtures/inmet_a001_reduced.csv` é UTF-8 no repositório e os testes
a codificam em Latin-1 dentro de um ZIP. Preserva metadados e uma temperatura real
de 20,8 °C; reduz as colunas ao necessário e inclui uma ausência e texto malformado
**simulados**. Não é o arquivo oficial integral.

Os testes SQL comuns usam tabelas temporárias. Permissões, migrações e demonstração
com 718 leituras reais foram executadas em clusters descartáveis.
Relatório e evidências locais: `sprint02/task06.md` e `sprint02/task06-artifacts/`.
