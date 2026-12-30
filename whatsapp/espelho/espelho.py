"""Espelho de um canal público do Telegram em grupos e canais do WhatsApp.

A cada INTERVALO segundos lê a página pública do canal (t.me/s/<canal>, sem
login), pega os posts novos e manda cada um, com a mesma foto e o mesmo
texto, aos grupos do WhatsApp pela API do gowa (go-whatsapp-web-multidevice,
no mesmo compose). Só muda o necessário para o WhatsApp:

- a marcação: <b> vira *negrito*, <s> vira ~riscado~, <i> vira _itálico_;
- a foto: muito alta ou muito larga ganha borda branca até ficar quadrada
  (no WhatsApp ela aparecia espremida no balão).

Na primeira execução só marca o último post como visto: o passado não sai.
Post mais velho que IDADE_MAX não sai (preço velho, Pi que ficou fora do ar).
No máximo MAX_POR_CICLO posts saem por ciclo, do mais antigo para o mais novo:
depois de uma queda longa os atrasados saem aos poucos, sem rajada (risco de
banimento do chip), com PAUSA_ENTRE_POSTS segundos entre um e outro. Post
pulado por idade ou por convite não conta no limite.

Variáveis (ver README): WHATSAPP_CANAL, WHATSAPP_GRUPOS (JIDs de grupo ou de
canal, separados por vírgula), WHATSAPP_AMAZON_TAG, WHATSAPP_HC_PING_URL,
GOWA_URL, GOWA_DEVICE, INTERVALO, IDADE_MAX, MAX_POR_CICLO, PAUSA_ENTRE_POSTS, PAUSA_ENTRE_GRUPOS e
ESTADO. Para pausar:
`docker stop espelho` (o gowa segue conectado).

Saúde: cada ciclo bom manda um ping ao Healthchecks.io; número deslogado do
WhatsApp manda /fail (alerta na hora); qualquer outro erro não manda nada e o
silêncio vira alerta depois da tolerância do check.
"""

from __future__ import annotations

import html
import io
import json
import logging
import os
import re
import socket
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image

log = logging.getLogger("espelho")

PAGE = "https://t.me/s/{canal}"
USER_AGENT = "Mozilla/5.0 (X11; Linux aarch64) espelho/1.0"
URL_IN_STYLE = re.compile(r"url\('([^']+)'\)")
ALLOWED = {"b", "strong", "i", "em", "u", "s", "del", "code", "pre", "a"}
# Post do canal que divulga o próprio grupo ("também estamos no WhatsApp")
# não faz sentido dentro do grupo: fica de fora.
CONVITE_WHATSAPP = "chat.whatsapp.com/"
# Oferta e cupom sempre têm link para fora do Telegram. Sem ele é recado do
# canal (mensagem fixada, aviso "pinned «...»"): em 29/12/2026 os dois saíram
# no WhatsApp.
LINK_DE_FORA = re.compile(r'href="https?://(?!(?:t|telegram)\.me[/"])')
# Fim do JID de um canal do WhatsApp (o de grupo termina em "@g.us").
CANAL_WHATSAPP = "@newsletter"
# Proporção (largura / altura) que o WhatsApp mostra sem espremer.
MIN_RATIO, MAX_RATIO = 0.8, 1.25


# --- leitura do canal (adaptado do relay.py do ofertas-telegram) -----------


@dataclass
class Post:
    id: int
    text: str = ""  # HTML do Telegram
    photo: str | None = None
    date: datetime | None = None


class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.posts: list[Post] = []
        self.cur: Post | None = None
        self.parts: list[str] = []
        self.depth = 0
        self.stack: list[str | None] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if tag == "div" and "js-widget_message" in cls and a.get("data-post"):
            self._close()
            post_id = a["data-post"].rsplit("/", 1)[-1]
            if post_id.isdigit():
                self.cur = Post(int(post_id))
            return
        if self.cur is None:
            return
        if self.depth:
            self._inside_text(tag, a, cls)
            return
        if tag == "div" and "js-message_text" in cls and not self.parts:
            self.depth = 1
        elif tag == "a" and "tgme_widget_message_photo_wrap" in cls:
            m = URL_IN_STYLE.search(a.get("style") or "")
            if m and not self.cur.photo:
                self.cur.photo = m.group(1)
        elif tag == "time" and a.get("datetime") and not self.cur.date:
            try:
                self.cur.date = datetime.fromisoformat(a["datetime"])
            except ValueError:
                pass

    def _inside_text(self, tag, a, cls):
        if tag == "div":
            self.depth += 1
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "a" and a.get("href", "").startswith("http"):
            self.parts.append(f'<a href="{html.escape(a["href"])}">')
            self.stack.append("a")
        elif tag in ALLOWED and tag != "a" and "emoji" not in cls:
            self.parts.append(f"<{tag}>")
            self.stack.append(tag)
        elif tag != "img":
            self.stack.append(None)

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if tag == "div":
            self.depth -= 1
            if self.depth == 0 and self.cur is not None:
                self.cur.text = "".join(self.parts).strip()
            return
        if tag in ("br", "img") or not self.stack:
            return
        closed = self.stack.pop()
        if closed:
            self.parts.append(f"</{closed}>")

    def handle_data(self, data):
        if self.depth:
            self.parts.append(html.escape(data, quote=False))

    def _close(self):
        if self.cur is not None:
            self.posts.append(self.cur)
        self.cur, self.parts, self.depth, self.stack = None, [], 0, []

    def close(self):
        super().close()
        self._close()


def parse_page(page: str) -> list[Post]:
    p = _PageParser()
    p.feed(page)
    p.close()
    return p.posts


# --- conversão para o WhatsApp -------------------------------------------

TAGS = [
    (r"</?(b|strong)>", "*"),
    (r"</?(i|em)>", "_"),
    (r"</?(s|del)>", "~"),
    (r"</?(code|pre)>", "```"),
]


AMAZON_TAG_PARAM = re.compile(
    r"(https?://(?:www\.)?amazon\.com\.br/[^\s\"<>]*?[?&](?:amp;)?tag=)[^&\s\"<>]+"
)
VALID_TAG = re.compile(r"^[a-z0-9][a-z0-9-]*-2[0-9]$")


def retag(text: str, tag: str | None) -> str:
    """Troca a tag de afiliado nos links da Amazon pela do WhatsApp, para medir
    as vendas separadas. Tag vazia ou fora do formato "nome-20": não mexe (o
    link sai igual ao do Telegram, nunca quebrado). Links curtos (meli.la,
    s.shopee.com.br, tidd.ly) não têm tag visível e ficam como vieram."""
    if not tag or not VALID_TAG.match(tag):
        return text
    return AMAZON_TAG_PARAM.sub(lambda m: m.group(1) + tag, text)


def to_whatsapp(text: str) -> str:
    """HTML do Telegram -> texto do WhatsApp, com a mesma redação."""

    def link(m: re.Match) -> str:
        url, label = html.unescape(m.group(1)), m.group(2)
        plain = html.unescape(re.sub(r"<[^>]+>", "", label)).strip()
        return url if plain == url else f"{label} {url}"

    text = re.sub(r'<a href="([^"]+)">(.*?)</a>', link, text, flags=re.DOTALL)
    for pat, rep in TAGS:
        text = re.sub(pat, rep, text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    # A página pública põe cada emoji num <b>: "*🔥*" vira "🔥".
    text = re.sub(r"\*([^\w\s*]+)\*", r"\1", text)
    return text.strip()


def square_photo(data: bytes) -> bytes:
    """Foto fora de MIN_RATIO..MAX_RATIO ganha borda branca até ficar
    quadrada; as outras voltam como vieram."""
    with Image.open(io.BytesIO(data)) as im:
        w, h = im.size
        if h and MIN_RATIO <= w / h <= MAX_RATIO:
            return data
        side = max(w, h)
        canvas = Image.new("RGB", (side, side), "white")
        rgb = im.convert("RGBA")
        canvas.paste(rgb, ((side - w) // 2, (side - h) // 2), rgb)
        out = io.BytesIO()
        canvas.save(out, "JPEG", quality=90)
        return out.getvalue()


# --- HTTP ------------------------------------------------------------------


def http_get(url: str, timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes]]):
    boundary = uuid.uuid4().hex
    body = io.BytesIO()
    for name, value in fields.items():
        body.write(f"--{boundary}\r\n".encode())
        body.write(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        body.write(value.encode() + b"\r\n")
    for name, (filename, data) in files.items():
        body.write(f"--{boundary}\r\n".encode())
        body.write(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            "Content-Type: image/jpeg\r\n\r\n".encode()
        )
        body.write(data + b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())
    return body.getvalue(), f"multipart/form-data; boundary={boundary}"


class Gowa:
    def __init__(self, base: str, device: str):
        self.base, self.device = base.rstrip("/"), device

    def _post(self, path: str, body: bytes, ctype: str) -> dict:
        req = urllib.request.Request(
            self.base + path,
            data=body,
            method="POST",
            headers={"Content-Type": ctype, "X-Device-Id": self.device},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            out = json.loads(resp.read() or b"{}")
        if out.get("code") != "SUCCESS":
            raise RuntimeError(f"gowa {path}: {out.get('code')} {out.get('message')}")
        return out

    @staticmethod
    def _message_id(out: dict) -> str | None:
        return (out.get("results") or {}).get("message_id")

    def _get(self, path: str) -> dict:
        req = urllib.request.Request(
            self.base + path, headers={"X-Device-Id": self.device}
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            out = json.loads(resp.read() or b"{}")
        if out.get("code") != "SUCCESS":
            raise RuntimeError(
                f"gowa {path.split('?')[0]}: {out.get('code')} {out.get('message')}"
            )
        return out.get("results") or {}

    def disappearing(self, group: str) -> int:
        """Tempo das mensagens temporárias do grupo, em segundos (0 = desligado).
        Mensagem enviada sem esse tempo num grupo temporário aparece com o aviso
        "Esta mensagem não desaparecerá"."""
        res = self._get("/group/info?group_id=" + urllib.parse.quote(group))
        return int(res.get("DisappearingTimer") or 0) if res.get("IsEphemeral") else 0

    def send_image(
        self, group: str, caption: str, image: bytes, duration: int = 0
    ) -> str | None:
        fields = {"phone": group, "caption": caption}
        if duration:
            fields["duration"] = str(duration)
        body, ctype = multipart(fields, {"image": ("foto.jpg", image)})
        return self._message_id(self._post("/send/image", body, ctype))

    def send_text(self, group: str, text: str, duration: int = 0) -> str | None:
        data: dict = {"phone": group, "message": text}
        if duration:
            data["duration"] = duration
        payload = json.dumps(data).encode()
        return self._message_id(
            self._post("/send/message", payload, "application/json")
        )

    def revoke(self, group: str, message_id: str) -> None:
        """Apaga a mensagem para todos no grupo."""
        payload = json.dumps({"phone": group}).encode()
        path = "/message/" + urllib.parse.quote(message_id, safe="") + "/revoke"
        self._post(path, payload, "application/json")

    def session(self) -> tuple[bool, bool]:
        """(conectado ao WhatsApp, número logado). Deslogado só volta com
        pareamento novo; desconectado costuma ser queda passageira."""
        res = self._get("/app/status")
        return bool(res.get("is_connected")), bool(res.get("is_logged_in"))


class Healthcheck:
    """Ping no Healthchecks.io. Sem URL não faz nada. A URL é segredo: nunca
    vai para o log, nem em mensagem de erro."""

    def __init__(self, url: str | None, opener=urllib.request.urlopen):
        self.url = (url or "").strip().rstrip("/")
        self.opener = opener

    def ping(self, fail: bool = False) -> None:
        if not self.url:
            return
        try:
            with self.opener(self.url + ("/fail" if fail else ""), timeout=10):
                pass
        except Exception as e:  # noqa: BLE001 - ping falho não derruba o ciclo
            log.warning("ping do Healthchecks falhou: %s", type(e).__name__)


# --- ciclo -----------------------------------------------------------------


# Quantos posts espelhados ficam no estado para poder apagar no WhatsApp.
# A página pública mostra uns 20; o WhatsApp só apaga para todos por ~2 dias.
MAX_ENVIADOS = 60
# Ciclos seguidos sem o post na página antes de apagar no WhatsApp: uma
# leitura ruim da página não apaga nada.
CICLOS_PARA_APAGAR = 2


class Estado:
    """Último post espelhado e, por post, as mensagens enviadas a cada grupo,
    num arquivo do volume (sobrevive a reinício)."""

    def __init__(self, path: Path):
        self.path = path

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(self.path)

    def last_id(self) -> int | None:
        try:
            return int(self._load()["last_id"])
        except (KeyError, TypeError, ValueError):
            return None

    def save(self, last_id: int) -> None:
        data = self._load()
        data["last_id"] = last_id
        self._write(data)

    def enviados(self) -> dict[int, dict[str, str]]:
        return {int(k): v for k, v in self._load().get("enviados", {}).items()}

    def sumidos(self) -> dict[int, int]:
        return {int(k): v for k, v in self._load().get("sumidos", {}).items()}

    def record(self, post_id: int, messages: dict[str, str]) -> None:
        data = self._load()
        env = data.setdefault("enviados", {})
        env[str(post_id)] = messages
        for k in sorted(env, key=int)[:-MAX_ENVIADOS]:
            del env[k]
        data["last_id"] = post_id
        self._write(data)

    def save_deletions(
        self, enviados: dict[int, dict[str, str]], sumidos: dict[int, int]
    ) -> None:
        data = self._load()
        data["enviados"] = {str(k): v for k, v in enviados.items()}
        data["sumidos"] = {str(k): v for k, v in sumidos.items()}
        self._write(data)


def sync_deletions(posts: list[Post], estado: Estado, gowa: Gowa) -> int:
    """Apaga no WhatsApp o post espelhado que sumiu da página do canal (apagado
    no Telegram). Só olha posts dentro da faixa da página (do mais antigo dela
    para cima): abaixo disso, sumir é só ter saído da página. Devolve quantos
    posts foram apagados."""
    if not posts:
        return 0
    on_page = {p.id for p in posts}
    lowest = min(on_page)
    enviados, sumidos = estado.enviados(), estado.sumidos()
    apagados = 0
    for post_id in sorted(enviados):
        if post_id < lowest or post_id in on_page:
            sumidos.pop(post_id, None)
            continue
        sumidos[post_id] = sumidos.get(post_id, 0) + 1
        if sumidos[post_id] < CICLOS_PARA_APAGAR:
            log.info("post %d sumiu da página; confere no próximo ciclo", post_id)
            continue
        for group, message_id in enviados[post_id].items():
            try:
                gowa.revoke(group, message_id)
            except Exception as e:  # noqa: BLE001 - passou a janela de apagar, segue
                log.warning(
                    "post %d não apagado no WhatsApp: %s", post_id, str(e)[:150]
                )
        del enviados[post_id]
        sumidos.pop(post_id, None)
        apagados += 1
        log.info("post %d apagado no Telegram: apagado no WhatsApp", post_id)
    estado.save_deletions(enviados, sumidos)
    return apagados


def cycle(
    posts: list[Post],
    estado: Estado,
    gowa: Gowa,
    groups: list[str],
    max_age: float,
    gap: float,
    now: datetime,
    amazon_tag: str | None = None,
    fetch=http_get,
    sleep=time.sleep,
    max_per_cycle: int = 3,
    post_gap: float = 20,
) -> int:
    """Espelha os posts novos; devolve quantos saíram. Para no primeiro erro
    de envio (o post fica para o próximo ciclo) e depois de max_per_cycle
    envios: o estado só avança até o último enviado, o resto sai no ciclo
    seguinte. Canal vai depois dos grupos e o erro dele só vira aviso: parar
    ali repetiria o post nos grupos a cada ciclo."""
    groups = sorted(groups, key=lambda g: g.endswith(CANAL_WHATSAPP))
    if not posts:
        return 0
    last = estado.last_id()
    newest = max(p.id for p in posts)
    if last is None:
        estado.save(newest)
        log.info("primeira execução: marcado o post %d, nada enviado", newest)
        return 0
    sent = 0
    timers: dict[str, int] = {}

    def timer(group: str) -> int:
        # Lido uma vez por ciclo, só quando há post a mandar: segue sozinho se
        # o tempo das mensagens temporárias do grupo mudar.
        if group.endswith(CANAL_WHATSAPP):
            return 0  # canal não tem mensagem temporária
        if group not in timers:
            try:
                timers[group] = gowa.disappearing(group)
            except Exception as e:  # noqa: BLE001 - manda sem o tempo mesmo
                log.warning("tempo do grupo não lido: %s", str(e)[:150])
                timers[group] = 0
        return timers[group]

    for post in sorted((p for p in posts if p.id > last), key=lambda p: p.id):
        if sent >= max_per_cycle:
            log.info(
                "limite de %d post(s) por ciclo; o resto fica para o próximo",
                max_per_cycle,
            )
            break
        age = (now - post.date).total_seconds() if post.date else 0
        if age > max_age:
            log.info("post %d com %d min, pulado", post.id, age // 60)
            estado.save(post.id)
            continue
        if CONVITE_WHATSAPP in post.text:
            log.info("post %d divulga o WhatsApp, pulado", post.id)
            estado.save(post.id)
            continue
        if not LINK_DE_FORA.search(post.text):
            log.info("post %d sem link de oferta, pulado", post.id)
            estado.save(post.id)
            continue
        if sent:
            sleep(post_gap)  # sem rajada dentro do ciclo
        caption = to_whatsapp(retag(post.text, amazon_tag))
        image = square_photo(fetch(post.photo)) if post.photo else None
        messages: dict[str, str] = {}
        for i, group in enumerate(groups):
            if i:
                sleep(gap)
            message_id = None
            try:
                if image is not None:
                    message_id = gowa.send_image(group, caption, image, timer(group))
                elif caption:
                    message_id = gowa.send_text(group, caption, timer(group))
            except Exception as e:
                if not group.endswith(CANAL_WHATSAPP):
                    raise
                log.warning("post %d não saiu no canal: %s", post.id, str(e)[:150])
            if message_id:
                messages[group] = message_id
        estado.record(post.id, messages)
        sent += 1
        log.info("post %d espelhado em %d destino(s)", post.id, len(messages))
    return sent


def prefer_ipv4() -> None:
    """O Pi resolve o IPv6 do Telegram mas não tem rota para ele: cada
    download esperava ~20 s pelo IPv6 antes do IPv4. IPv4 primeiro, IPv6
    continua como reserva."""
    original = socket.getaddrinfo

    def ipv4_first(*args, **kwargs):
        return sorted(original(*args, **kwargs), key=lambda r: r[0] != socket.AF_INET)

    socket.getaddrinfo = ipv4_first


class Saude:
    """Um ciclo com saúde: confere a sessão, espelha e só então pinga.

    Deslogado só vira /fail no segundo ciclo seguido: num deploy ou na subida
    do Pi o gowa leva cerca de 1 s para restaurar a sessão, e a primeira
    pergunta sai "deslogado" (alarme falso em 30/11)."""

    def __init__(self, gowa: Gowa, hc: Healthcheck):
        self.gowa, self.hc = gowa, hc
        self.deslogado = 0

    def tick(self, run_cycle) -> None:
        connected, logged_in = self.gowa.session()
        if not logged_in:
            self.deslogado += 1
            if self.deslogado < 2:
                log.info("número deslogado (gowa subindo?); confere no próximo ciclo")
                return
            log.warning("número deslogado do WhatsApp: parear de novo (README)")
            self.hc.ping(fail=True)
            return
        self.deslogado = 0
        if not connected:
            log.warning("gowa sem conexão com o WhatsApp; tenta no próximo ciclo")
            return
        run_cycle()
        self.hc.ping()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    canal = os.environ["WHATSAPP_CANAL"]
    groups = [g.strip() for g in os.environ["WHATSAPP_GRUPOS"].split(",") if g.strip()]
    gowa = Gowa(
        os.environ.get("GOWA_URL", "http://127.0.0.1:3010"),
        os.environ.get("GOWA_DEVICE", "precocaiu"),
    )
    interval = float(os.environ.get("INTERVALO", "300"))
    max_age = float(os.environ.get("IDADE_MAX", "7200"))
    gap = float(os.environ.get("PAUSA_ENTRE_GRUPOS", "20"))
    max_per_cycle = int(os.environ.get("MAX_POR_CICLO", "3"))
    post_gap = float(os.environ.get("PAUSA_ENTRE_POSTS", "20"))
    estado = Estado(Path(os.environ.get("ESTADO", "/data/estado.json")))
    amazon_tag = os.environ.get("WHATSAPP_AMAZON_TAG", "").strip() or None
    if amazon_tag and not VALID_TAG.match(amazon_tag):
        log.warning(
            "WHATSAPP_AMAZON_TAG fora do formato nome-20: links da Amazon sem troca"
        )
    hc = Healthcheck(os.environ.get("WHATSAPP_HC_PING_URL"))
    if not hc.url:
        log.warning("WHATSAPP_HC_PING_URL vazia: sem aviso de saúde")
    log.info("espelho no ar: %d destino(s), ciclo de %ds", len(groups), interval)
    prefer_ipv4()

    def run_cycle() -> None:
        page = http_get(PAGE.format(canal=canal)).decode("utf-8", "replace")
        posts = parse_page(page)
        sent = cycle(
            posts,
            estado,
            gowa,
            groups,
            max_age,
            gap,
            datetime.now(UTC),
            amazon_tag,
            max_per_cycle=max_per_cycle,
            post_gap=post_gap,
        )
        sync_deletions(posts, estado, gowa)
        # Uma linha por ciclo: sem ela, "nada novo" parecia travado
        log.info("ciclo ok: %d enviado(s), último post %s", sent, estado.last_id())

    saude = Saude(gowa, hc)
    while True:
        try:
            saude.tick(run_cycle)
        except Exception as e:  # noqa: BLE001 - um ciclo ruim não derruba o serviço
            log.warning("ciclo falhou: %s: %s", type(e).__name__, str(e)[:200])
        time.sleep(interval)


if __name__ == "__main__":
    main()
