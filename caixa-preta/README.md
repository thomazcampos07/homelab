# caixa-preta

Grava no cartão SD, fora do log2ram, o que ajuda a explicar uma queda do Pi.

## Por que existe

O log2ram mantém o journal em RAM e só o copia para o SD uma vez por dia
(23:55) ou num desligamento limpo. Se o Pi for tirado da tomada, perde-se
tudo desde a última cópia: até 24 horas de log.

Foi o que aconteceu em 05/12/2026. O Pi perdeu o Wi-Fi às 10:29, não
reconectou e foi reiniciado na tomada às 11:54. O journal dessas horas
sumiu, e o Beszel parou de gravar junto com a rede (o hub chama o agente em
`192.168.15.5:45876`), o que fazia parecer que o Pi tinha morrido. Só os logs
dos containers, que ficam no SD, mostraram que ele seguia ligado.

## O que grava

Em `~/docker/caixa-preta/logs/`:

| Arquivo | Conteúdo | Volume |
|---|---|---|
| `eventos.log` | Do journal do host: avisos e erros de tudo (prioridade 0–4), o kernel inteiro, NetworkManager e wpa_supplicant. Cada lote vai para o disco com `fsync`. | Centenas de linhas por dia |
| `rede.log` | Uma linha por minuto: estado e IP do `wlan0` e do `eth0`, sinal do Wi-Fi, interface da rota padrão e se o roteador (TCP 80) e a internet (TCP 443 em 1.1.1.1) respondem. | ~130 KB por dia |

Cada arquivo gira ao passar de 5 MB e mantém uma cópia (`.1`). Exemplo de
`rede.log`:

```text
2026-12-05T12:24:04-03:00 wlan0=up ip=192.168.15.5/24 sinal=-33dBm eth0=down ip=- rota=wlan0 roteador=ok internet=ok
```

O que se perde num desligamento brusco: só as linhas de rede do último
minuto e o instante exato de um travamento do kernel (que nenhum log em
arquivo pega).

## Lendo depois de uma queda

```bash
# Quando a rede caiu e voltou
ssh admin@192.168.15.5 'grep -v "roteador=ok internet=ok" ~/docker/caixa-preta/logs/rede.log | tail -20'

# O que o kernel e o Wi-Fi disseram num intervalo
ssh admin@192.168.15.5 'grep "^2026-12-05T10:2" ~/docker/caixa-preta/logs/eventos.log'
```

Um buraco nas linhas de `rede.log` significa que o Pi estava desligado ou
travado; linhas com `roteador=falha` significam que estava ligado e sem rede.

## Como funciona

- Imagem Debian slim com `journalctl` e `ip`, construída no próprio Pi
  (`pull_policy: build`). O script é [`imagem/caixa-preta.sh`](imagem/caixa-preta.sh).
- Lê o journal do host montado só leitura (`/var/log/journal`). O acesso vem
  do grupo `systemd-journal`, gid `999` no Pi (`group_add`). Se o gid mudar
  numa reinstalação, o container não sobe e o deploy volta a versão anterior.
- Guarda um cursor (`logs/.cursor`): ao reiniciar, continua de onde parou, e
  o que entrou no journal com o container parado não se perde.
- Rede do host para enxergar as interfaces reais. Sem capability nenhuma
  (testes por TCP, não ping), sistema de arquivos só leitura, uid 1000.
- Consumo medido no Pi: ~5 MB de RAM (limite de 48 MB) e CPU perto de 0%.
  A imagem ocupa ~180 MB no SD, quase tudo do pacote `systemd`.

O deploy considera o serviço saudável quando `rede.log` foi escrito nos
últimos 2 minutos. Os logs ficam de fora do backup.

## Variáveis

Sem secrets e sem `.env`. Opções no `environment` do compose:

| Variável | Padrão | Para quê |
|---|---|---|
| `ROTEADOR` | `192.168.15.1` | IP testado na porta 80 |
| `IFACES` | `wlan0 eth0` | Interfaces registradas em `rede.log` |
| `INTERVALO` | `60` | Segundos entre linhas de rede |
| `MAX_BYTES` | `5000000` | Tamanho em que cada arquivo gira |
