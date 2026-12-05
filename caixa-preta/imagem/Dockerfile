FROM debian:trixie-20261123-slim

# journalctl vem no pacote systemd; ip, no iproute2. Sem os "recommends"
# para a imagem nao trazer o que nao usa.
RUN apt-get update \
 && apt-get install -y --no-install-recommends systemd iproute2 \
 && rm -rf /var/lib/apt/lists/*

COPY --chmod=755 caixa-preta.sh /usr/local/bin/caixa-preta

# Usuario admin do Pi (uid 1000), dono de ./logs; o grupo do journal entra
# pelo compose (group_add)
USER 1000:1000

CMD ["caixa-preta"]
