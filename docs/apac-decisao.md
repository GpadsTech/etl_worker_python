# APAC: investigação limitada e decisão de alternativa (T09)

## Decisão

**APAC não aprovada para a integração deste ciclo. NASA POWER selecionada como
substituta para a T10, preservando as 5 horas previstas.**

Não houve bloqueio de acesso à APAC. As consultas públicas funcionaram.
O impedimento é de interpretação e contrato: não confirmamos fuso e término
das janelas, estabilidade dos códigos entre publicações nem condições
específicas de reutilização. Os dados também misturam leituras recentes,
antigas e inválidas.

A investigação foi encerrada após identificar essas pendências, sem insistir
até consumir as duas horas. Não implementamos um conector APAC nem NASA nesta
tarefa. A escolha da alternativa é técnica, não uma afirmação de equivalência
entre chuva de estação e chuva de grade.

## Consulta efetiva da APAC

Fontes oficiais consultadas em **30/11/2026**:

- [Monitoramento APAC](https://www.apac.pe.gov.br/monitoramento).
- [Serviço de chuvas](https://geoportal.apac.pe.gov.br/server/rest/services/met_monitoramento_chuvas_pe/MapServer).
- [Camada 4: chuva acumulada em 24h](https://geoportal.apac.pe.gov.br/server/rest/services/met_monitoramento_chuvas_pe/MapServer/4).
- [Item do catálogo](https://geoportal.apac.pe.gov.br/portal/sharing/rest/content/items/d0fb306fb5e64b7c9cfae9710076b994?f=pjson).

A operação `query` retornou registros de fato, sem login/token. Não usamos
apenas a existência do campo `horas_24` no catálogo como evidência.

Exemplo reproduzível:

```text
https://geoportal.apac.pe.gov.br/server/rest/services/met_monitoramento_chuvas_pe/MapServer/4/query?where=1%3D1&outFields=objectid,codigo_gmmc,municipio,ultima_leitura,ultima_leitura_hora,horas_24&orderByFields=objectid&resultOffset=0&resultRecordCount=100&returnGeometry=false&f=pjson
```

O serviço anuncia limite de 1.000 registros e suporte a paginação. Testamos
páginas de 100, ordenadas por `objectid`:

| Deslocamento | Registros | Indicador de continuação |
| --- | ---: | --- |
| 0 | 100 | Sim |
| 100 | 100 | Sim |
| 200 | 100 | Sim |
| 300 | 90 | Não |

O total coincide com os **390** informados por `returnCountOnly=true`.
Não houve OIDs nem códigos de estação duplicados nessa captura.
Isso comprova a recuperação completa do conjunto anunciado naquele momento,
**não** a completude da rede de estações nem de cada acumulado.
Não há garantia de fotografia transacional entre páginas de um serviço vivo.

## Identidade e cobertura

`codigo_gmmc` é candidato a identificação da estação: havia 390 códigos
distintos e nenhum ausente. Os primeiros 100 pares código/OID permaneceram
iguais em uma repetição imediata. Isso **não prova** estabilidade entre
atualizações, manutenção ou republicação.

Não usar `objectid` como identidade histórica garantida nem `cod_municipio`
como chave da estação: um município pode conter vários pontos.

Encontramos **170 códigos municipais distintos**, todos com prefixo IBGE `26`,
correspondente a Pernambuco. Não afirmamos que isso cobre todo o estado,
todos os municípios/distritos, toda estação necessária ou a região da T01.
O ponto de teste da alternativa no Recife também é provisório.

## Horários, ausências e atualização

Captura principal: **30/11/2026 às 16:13:52 UTC**.
Esse é o horário da consulta, não o das observações.

| Achado | Quantidade |
| --- | ---: |
| Data da última leitura em 30/11/2026 | 351 |
| Outra data informada | 36 |
| Data ausente | 3 |
| Valores negativos em `horas_24` | 36 |

Há datas de 2025 e de meses anteriores de 2026 no mesmo conjunto.
“Data de hoje” também não significa atualização suficiente para qualquer uso:
é necessário avaliar a hora, o fuso e o atraso admissível.

Problemas concretos:

- `ultima_leitura` e `ultima_leitura_hora` são texto, sem fuso declarado.
- Exemplo de `ultima_leitura_data_hora`: `2026-11-30 12:30:00 12:30:00`,
  com hora duplicada.
- Um registro sem data válida apresenta `1900-01-01 13:12:03` e acumulados `-1`.
- `-1` não é chuva negativa válida; seu significado específico de erro/ausência
  não foi confirmado. Não converter para zero nem presumir que toda leitura
  da estação esteja disponível.

## Janelas acumuladas e unidades

A descrição oficial anuncia 1, 3, 6, 12, 24, 48 e 72 horas:

| Campo | Janela anunciada | Negativos na captura |
| --- | ---: | ---: |
| `hora_1` | 1h | 108 |
| `horas_3` | 3h | 49 |
| `horas_6` | 6h | 44 |
| `horas_12` | 12h | 40 |
| `horas_24` | 24h | 36 |
| `horas_48` | 48h | 34 |
| `horas_72` | 72h | 31 |

O [painel oficial de chuvas em tempo real](https://geoportal.apac.pe.gov.br/portal/apps/opsdashboard/index.html#/7eb84bdfd8f242fc875f1c34e4632bf7)
apresenta explicitamente cada campo em **mm**, inclusive os sete períodos.
Sua configuração pública contém, por exemplo, `{horas_24} mm`.
Os aliases da camada, sozinhos, não informam essa unidade.
Não usamos `units: esriDecimalDegrees` como unidade de chuva: isso é a unidade
espacial do mapa.

Embora a unidade exibida esteja comprovada, falta confirmar se todas as janelas terminam na última leitura de cada estação
ou em outro horário de referência, além do fuso e da tolerância a lacunas.

**Regras obrigatórias para qualquer implementação futura:**

1. Não somar 1h + 3h + 6h, nem 24h + 48h + 72h: as janelas podem se sobrepor.
2. Não somar capturas consecutivas de uma janela móvel para obter chuva total.
3. Não inferir incrementos por subtração sem regra oficial e controle de lacunas.
4. Não criar observação nova só porque o sistema consultou novamente.
5. Se a fonte for aprovada no futuro, a identidade deve distinguir fonte,
   estação, variável e intervalo/referência confirmados; o horário da captura
   fica apenas como procedência.
6. Mesmo intervalo com valor corrigido é revisão explícita, não outra chuva.

## Amostra sanitizada

Trecho real, preservando apenas campos públicos necessários:

```json
{
  "codigo_gmmc": "261160614A",
  "municipio": "Recife",
  "ultima_leitura": "30/11/2026",
  "ultima_leitura_hora": "12:30:00",
  "horas_24": 0.4,
  "horas_48": 1.0,
  "horas_72": 1.6
}
```

Não interpretar os três valores como chuvas independentes. Não atribuímos UTC
ao horário da estação. Nomes de proprietário/operador, contatos, fabricantes,
cookies e credenciais não foram incluídos nos anexos.

## Condições de uso

O item do catálogo estava público, mas `licenseInfo` era nulo, `copyrightText`
vazio e a restrição de uso dos metadados XML estava vazia.
**Acesso público não equivale a licença explícita de reutilização.**
Não encontramos, nas fontes consultadas, esclarecimento suficiente para aprovar
o uso pretendido. Isso não afirma que a reutilização seja proibida.

Uma investigação futura precisaria confirmar com a APAC as regras de atribuição,
republicação, limites de acesso, fuso, sentinelas e identidade dos pontos.
Essa confirmação não será perseguida dentro das 5 horas da T10.

## Alternativa: NASA POWER

Foi testada a [API diária](https://power.larc.nasa.gov/docs/services/api/temporal/daily/)
para um ponto provisório no Recife (`-8.05`, `-34.88`), de 01 a 03/01/2025:

```text
https://power.larc.nasa.gov/api/temporal/daily/point?parameters=PRECTOTCORR&community=AG&longitude=-34.88&latitude=-8.05&start=20250101&end=20250103&format=JSON&time-standard=UTC
```

A resposta declarou:

- Parâmetro: `PRECTOTCORR`, precipitação corrigida.
- Unidade: **`mm/day`**, preservada sem renomear silenciosamente para `mm`.
- Referência: **UTC**, solicitada explicitamente. O padrão da API diária é LST,
  tempo solar local, que não deve ser confundido com horário civil de Recife.
- Fonte: **MERRA2**, dado de grade/reanálise, não estação física APAC.
- Ausência: `fill_value: -999.0`.
- Serviço: POWER Daily API, versão `v2.10.5`.
- Valores UTC: 01/01 `0.12`, 02/01 `0.20`, 03/01 `0.29`.

Esse ensaio prova acesso, parâmetro, unidade e referência temporal para três dias
históricos. Não prova precisão local, atualização de hoje ou equivalência com
acumulados móveis da APAC.

O [guia oficial de referência](https://power.larc.nasa.gov/docs/referencing/)
explica a atribuição ao projeto NASA POWER e pede nome do serviço, versão e
data de acesso em produtos/publicações. Registrar também origem MERRA2.
O guia pede notificação de publicações/redistribuição; não enviamos comunicação
externa nesta tarefa. Não apresentamos o guia como uma licença jurídica universal.

### Passagem para a T10

As **5 horas permanecem destinadas à alternativa**, sem implementação nesta T09:

- Fixar um recorte aprovado ou marcar o ponto de teste como provisório.
- Confirmar período diário, unidade, defasagem e versão do produto.
- Representar o ponto como célula de grade, preservando procedência.
- Usar cache e identidade estável, sem confundir nova captura com nova observação.
- Testar ausências, formato inválido, repetição e revisão.
- Documentar limites, atribuição e distinção entre reanálise e estação.

## Evidências e limites desta entrega

Relatório local: `sprint02/task07.md`.
Anexos: `sprint02/task07-artifacts/`, fora dos commits.
O script `investigate.py` reproduz uma captura limitada: oito minutos de teto,
20 segundos por requisição, dez páginas no máximo, dois MB por resposta e sem
retries automáticos. A execução registrada durou cerca de seis segundos.
Esse tempo é **só da captura**, não inclui a pesquisa anterior na conversa.

Foram salvos resumos, amostras sanitizadas, URLs, horários e hashes das respostas.
Corpos brutos completos e cabeçalhos não foram persistidos.
As consultas complementares ao painel e ao XML constam de
`supplemental-requests.json`; a conferência dos anexos passou em `validation.json`.
Nenhum banco, Firebase ou conector existente foi alterado.
