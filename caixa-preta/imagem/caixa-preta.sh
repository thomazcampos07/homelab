#!/usr/bin/env bash
# Caixa-preta do Pi: grava no cartao SD, fora do log2ram, o que ajuda a
# explicar uma queda. Dois lacos em paralelo:
#
#   eventos.log  linhas do journal do host que importam numa queda: avisos e
#                erros de tudo, o kernel inteiro, NetworkManager e
#                wpa_supplicant. Cada lote vai para o disco com fsync.
#   rede.log     uma linha por minuto com o estado da rede. Prova que o Pi
#                estava ligado e mostra quando a rede caiu e voltou.
#
# O log2ram so copia o journal para o SD uma vez por dia; num desligamento
# brusco, o que aconteceu desde as 23:55 se perde. Aqui fica salvo.
set -euo pipefail

DIR=${DIR:-/logs}
IFACES=${IFACES:-wlan0 eth0}
ROTEADOR=${ROTEADOR:-192.168.15.1}
INTERNET=${INTERNET:-1.1.1.1}
INTERVALO=${INTERVALO:-60}
# Cada arquivo gira ao passar disso; fica uma copia (.1)
MAX_BYTES=${MAX_BYTES:-5000000}
# Em teste aponta para um diretorio de journal de exemplo
JOURNAL_DIR=${JOURNAL_DIR:-}

EVENTOS=$DIR/eventos.log
REDE=$DIR/rede.log
CURSOR=$DIR/.cursor

# Mesmo formato do journalctl -o short-iso
agora() { date --iso-8601=seconds; }

gira() {
  if [[ -f "$1" ]] && (($(stat -c %s "$1") > MAX_BYTES)); then
    mv -f "$1" "$1.1"
  fi
}

# Conexao TCP em vez de ping: nao precisa de capability nenhuma
tcp() {
  if timeout 3 bash -c 'exec 3<>"/dev/tcp/$1/$2"' _ "$1" "$2" 2>/dev/null; then
    echo ok
  else
    echo falha
  fi
}

journal() {
  local args=(-q --no-pager)
  [[ -n "$JOURNAL_DIR" ]] && args+=(--directory="$JOURNAL_DIR")
  journalctl "${args[@]}" "$@"
}

linha_rede() {
  local l i ip sinal rota
  l=$(agora)
  for i in $IFACES; do
    [[ -e /sys/class/net/$i ]] || continue
    ip=$(ip -4 -o addr show dev "$i" 2>/dev/null | awk '{ print $4; exit }')
    l+=" $i=$(cat "/sys/class/net/$i/operstate") ip=${ip:--}"
    sinal=$(awk -v i="$i:" '$1 == i { sub(/\.$/, "", $4); print $4 }' /proc/net/wireless 2>/dev/null || true)
    [[ -n "$sinal" ]] && l+=" sinal=${sinal}dBm"
  done
  rota=$(ip route show default 2>/dev/null | awk '{ for (n = 1; n < NF; n++) if ($n == "dev") { print $(n + 1); exit } }')
  l+=" rota=${rota:-nenhuma} roteador=$(tcp "$ROTEADOR" 80) internet=$(tcp "$INTERNET" 443)"
  echo "$l"
}

laco_rede() {
  while true; do
    gira "$REDE"
    linha_rede >>"$REDE"
    sleep "$INTERVALO"
  done
}

laco_eventos() {
  local args=(-f -o short-iso --cursor-file="$CURSOR") linha
  # Primeira vez (sem cursor): so daqui para frente. Depois, continua de onde
  # parou, inclusive atravessando um reinicio.
  [[ -s "$CURSOR" ]] || args+=(-n 0)
  # Campos iguais se somam com OU; "+" separa as alternativas
  journal "${args[@]}" \
    PRIORITY=0 PRIORITY=1 PRIORITY=2 PRIORITY=3 PRIORITY=4 \
    + _TRANSPORT=kernel \
    + SYSLOG_IDENTIFIER=NetworkManager \
    + SYSLOG_IDENTIFIER=wpa_supplicant |
    while IFS= read -r linha; do
      gira "$EVENTOS"
      # Junta o que chegar em rajada (ex.: o kernel no boot) num fsync so
      {
        printf '%s\n' "$linha"
        while IFS= read -r -t 1 linha; do printf '%s\n' "$linha"; done
      } >>"$EVENTOS"
      sync -d "$EVENTOS"
    done
}

# Sem acesso ao journal, sair com erro: o deploy ve o container reiniciando
# e volta a versao anterior
if ! journal -n 1 >/dev/null; then
  echo "sem acesso ao journal (montagem ou grupo systemd-journal?)" >&2
  exit 1
fi

mkdir -p "$DIR"
echo "$(agora) caixa-preta iniciada" >>"$EVENTOS"

laco_rede &
laco_eventos &
# Se um dos lacos morrer, sai e o Docker reinicia o container inteiro
wait -n
echo "um dos lacos parou; saindo para o Docker reiniciar" >&2
exit 1
