# whatsapp

Espelha um canal público do Telegram em grupos e canais do WhatsApp: cada
post novo sai neles com a mesma foto e o mesmo texto.

| Container | O que faz | Memória |
|---|---|---|
| `gowa` | Cliente do WhatsApp ([go-whatsapp-web-multidevice](https://github.com/aldinokemal/go-whatsapp-web-multidevice), sobre o whatsmeow) com API HTTP em `127.0.0.1:3010`. O número fica conectado como "aparelho conectado" | ~20–35 MB (limite 150 MB) |
| `espelho` | A cada 5 min lê `t.me/s/<canal>` e manda os posts novos aos grupos pela API do `gowa` (`espelho/espelho.py`) | limite 120 MB |

**Biblioteca não oficial.** Os termos do WhatsApp proíbem clientes
automatizados: o número pode ser banido. Por isso o número é um chip só para
isso, nunca um número pessoal, e o serviço só posta em grupos e canais (nunca manda
mensagem para pessoas).

## O que o espelho muda no post

- Marcação: `<b>` vira `*negrito*`, `<s>` vira `~riscado~`, `<i>` vira
  `_itálico_`. O texto é o mesmo.
- Foto muito alta ou muito larga (fora de 4:5 a 5:4) ganha borda branca até
  ficar quadrada; no WhatsApp ela aparecia espremida.
- A foto é enviada como arquivo, nunca por URL: o `gowa` v9.11.0 falha com
  "file name too long" nas URLs do CDN do Telegram.
- Grupo com mensagens temporárias: o post sai com o mesmo tempo do grupo,
  lido do `gowa` (`/group/info`) a cada ciclo com post novo. Sem isso, o
  WhatsApp mostra "Esta mensagem não desaparecerá" em cada post.

## Regras

- Primeira execução: só marca o último post como visto (`data/estado.json`);
  o passado não sai.
- Post com mais de 2 h (`IDADE_MAX`) não sai: preço velho.
- No máximo 3 posts por ciclo (`MAX_POR_CICLO`), do mais antigo para o mais
  novo, com 20 s entre um e outro (`PAUSA_ENTRE_POSTS`): depois de uma queda
  do Pi os atrasados saem 3 a cada ciclo, sem rajada (risco de banimento do
  chip). Post pulado (velho ou convite) não
  conta no limite.
- Post sem link para fora do Telegram não sai: é recado do canal (mensagem
  fixada, aviso de fixação), não oferta nem cupom.
- Post com link de convite do WhatsApp (`chat.whatsapp.com/`) não sai: é o
  canal divulgando o grupo, e não faz sentido dentro dele.
- Erro de envio: o post fica para o próximo ciclo (o estado não avança).
- Canal do WhatsApp: recebe depois dos grupos, e um erro nele só vira aviso no
  log (`não saiu no canal`). O post se perde no canal, mas não se repete nos
  grupos, e o Healthchecks não alerta.
- Com mais de um grupo, 20 s entre um grupo e outro (`PAUSA_ENTRE_GRUPOS`).

## Saúde (Healthchecks.io)

Antes de cada ciclo o espelho pergunta ao `gowa` (`/app/status`) se o número
segue conectado.

- Ciclo bom (página lida, envios ok, número conectado): ping de sucesso.
- Número deslogado em dois ciclos seguidos: `/fail`, alerta na hora. Um
  ciclo só é o `gowa` restaurando a sessão num deploy ou reinício. Conectar
  de novo pelo roteiro de Operação abaixo.
- Qualquer outro erro (Telegram fora, envio falhando, container parado):
  nada é enviado e o silêncio vira alerta depois de 15 min de tolerância.

## Variáveis (`.env`, montado pelo deploy)

| Chave | Secret no GitHub | O que é |
|---|---|---|
| `WHATSAPP_CANAL` | `WHATSAPP_CANAL` | Nome do canal do Telegram (o que vem depois de `t.me/`) |
| `WHATSAPP_GRUPOS` | `WHATSAPP_GRUPOS` | IDs dos grupos (`<número>@g.us`) e canais (`<número>@newsletter`), separados por vírgula, sem espaço |
| `WHATSAPP_AMAZON_TAG` | `WHATSAPP_AMAZON_TAG` | Tag de afiliado da Amazon só do WhatsApp (`nome-20`), trocada no `tag=` dos links da Amazon para medir as vendas separadas. Fora do formato, o link sai igual ao do canal |
| `WHATSAPP_HC_PING_URL` | `WHATSAPP_HC_PING_URL` | URL de ping do check `raspberry-pi-whatsapp` no Healthchecks.io (período 5 min, tolerância 15 min). Vazia, o espelho roda sem aviso de saúde |

O ID do grupo sai da API do `gowa`, no Pi:
`curl -s -H "X-Device-Id: precocaiu" http://127.0.0.1:3010/user/my/groups`.
O do canal, trocando o fim por `/user/my/newsletters`; o número precisa ser
dono ou admin do canal.

## Operação

- **Pausar:** `docker stop espelho` (o número segue conectado). Voltar:
  `docker start espelho`.
- **Logs:** `docker logs --tail 50 espelho` e `docker logs --tail 50 gowa`.
- **Conectar o número de novo** (sessão perdida ou nova instalação), no Pi:

  ```bash
  curl -s -X POST -H 'Content-Type: application/json' -d '{"device_id":"precocaiu"}' http://127.0.0.1:3010/devices
  curl -s -X POST "http://127.0.0.1:3010/devices/precocaiu/login/code?phone=<DDI+DDD+número, só dígitos>"
  ```

  O código de 8 caracteres vai no celular do chip: WhatsApp → Configurações
  (Settings) → Aparelhos conectados (Linked devices) → Conectar um aparelho
  (Link a device) → "Conectar com número de telefone" (Link with phone number
  instead). Vence em poucos minutos.
- **O celular do chip precisa abrir o WhatsApp pelo menos a cada 14 dias**,
  senão o WhatsApp desconecta os aparelhos vinculados.
- A sessão (`storages/`) e o estado (`data/`) ficam só no Pi, fora do Git, e
  entram no backup semanal.
