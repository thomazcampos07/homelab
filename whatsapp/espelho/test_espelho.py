"""Testes do espelho, sem rede: página fictícia e gowa falso.

python -m unittest discover -s whatsapp/espelho
"""

import contextlib
import io
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import espelho
from PIL import Image

HERE = Path(__file__).parent
NOW = datetime(2026, 11, 30, 15, 30, tzinfo=UTC)
# Todo post de verdade leva a uma loja; sem link, o espelho pula.
LOJA = '<a href="https://loja.example/p">https://loja.example/p</a>'


def jpeg(w: int, h: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), "red").save(out, "JPEG")
    return out.getvalue()


class FakeGowa:
    def __init__(self, fail=False, timers=None, timer_fail=False):
        self.sent: list[tuple] = []
        self.durations: list[tuple] = []
        self.fail = fail
        self.timers = timers or {}
        self.timer_fail = timer_fail
        self.timer_calls = 0

    def disappearing(self, group):
        self.timer_calls += 1
        if self.timer_fail:
            raise RuntimeError("group/info fora")
        return self.timers.get(group, 0)

    def send_image(self, group, caption, image, duration=0):
        if self.fail:
            raise RuntimeError("gowa fora")
        self.sent.append(("image", group, caption, image))
        self.durations.append((group, duration))

    def send_text(self, group, text, duration=0):
        self.sent.append(("text", group, text))
        self.durations.append((group, duration))


class ParseTest(unittest.TestCase):
    def setUp(self):
        page = (HERE / "fixtures" / "canal.html").read_text(encoding="utf-8")
        self.posts = espelho.parse_page(page)

    def test_posts(self):
        self.assertEqual([p.id for p in self.posts], [100, 101])
        self.assertEqual(self.posts[0].photo, "https://cdn.example/foto100.jpg")
        self.assertIsNone(self.posts[1].photo)
        self.assertEqual(self.posts[0].date.hour, 15)

    def test_mesmo_texto_com_marcacao_do_whatsapp(self):
        self.assertEqual(
            espelho.to_whatsapp(self.posts[0].text),
            "GANCHO DO POST\n\n🔥 *Produto Exemplo & Cia - 75ml*\n\n"
            "❌ De ~R$ 100,00~\n✅ Por *R$ 83,00* (-17%)\n\n"
            "🛒 Loja\n👉 https://loja.example/p/1?x=1&y=2",
        )

    def test_link_com_texto_diferente_mostra_o_endereco(self):
        self.assertEqual(
            espelho.to_whatsapp(self.posts[1].text),
            "🎟️ Cupom *ABC10* em site https://loja.example/cupom",
        )


class PhotoTest(unittest.TestCase):
    def size(self, data):
        with Image.open(io.BytesIO(data)) as im:
            return im.size

    def test_foto_alta_vira_quadrada(self):
        self.assertEqual(self.size(espelho.square_photo(jpeg(240, 800))), (800, 800))

    def test_foto_larga_vira_quadrada(self):
        self.assertEqual(self.size(espelho.square_photo(jpeg(900, 300))), (900, 900))

    def test_foto_quase_quadrada_fica_como_veio(self):
        data = jpeg(800, 751)
        self.assertIs(espelho.square_photo(data), data)


class CycleTest(unittest.TestCase):
    def setUp(self):
        page = (HERE / "fixtures" / "canal.html").read_text(encoding="utf-8")
        self.posts = espelho.parse_page(page)
        self.tmp = tempfile.TemporaryDirectory()
        self.estado = espelho.Estado(Path(self.tmp.name) / "estado.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cycle(self, gowa, groups=("g1@g.us",), now=NOW):
        return espelho.cycle(
            self.posts,
            self.estado,
            gowa,
            list(groups),
            max_age=7200,
            gap=0,
            now=now,
            fetch=lambda url: jpeg(240, 800),
            sleep=lambda s: None,
        )

    def test_primeira_execucao_so_marca(self):
        gowa = FakeGowa()
        self.assertEqual(self.run_cycle(gowa), 0)
        self.assertEqual(gowa.sent, [])
        self.assertEqual(self.estado.last_id(), 101)

    def test_manda_so_os_novos_em_ordem_e_em_cada_grupo(self):
        self.estado.save(99)
        gowa = FakeGowa()
        self.assertEqual(self.run_cycle(gowa, groups=("g1@g.us", "g2@g.us")), 2)
        kinds = [(s[0], s[1]) for s in gowa.sent]
        self.assertEqual(
            kinds,
            [
                ("image", "g1@g.us"),
                ("image", "g2@g.us"),
                ("text", "g1@g.us"),
                ("text", "g2@g.us"),
            ],
        )
        self.assertEqual(self.estado.last_id(), 101)
        # Segunda volta: nada novo
        self.assertEqual(self.run_cycle(FakeGowa()), 0)

    def test_post_velho_pula_sem_mandar(self):
        self.estado.save(99)
        gowa = FakeGowa()
        later = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
        self.assertEqual(self.run_cycle(gowa, now=later), 0)
        self.assertEqual(gowa.sent, [])
        self.assertEqual(self.estado.last_id(), 101)

    def test_limite_por_ciclo_manda_os_mais_antigos_e_o_resto_no_proximo(self):
        self.posts = [
            espelho.Post(i, f"post {i} {LOJA}", None, NOW) for i in range(1, 6)
        ]
        self.estado.save(0)
        gowa = FakeGowa()
        self.assertEqual(self.run_cycle(gowa), 3)
        self.assertEqual([s[2][:6] for s in gowa.sent], ["post 1", "post 2", "post 3"])
        self.assertEqual(self.estado.last_id(), 3)
        gowa = FakeGowa()
        self.assertEqual(self.run_cycle(gowa), 2)
        self.assertEqual([s[2][:6] for s in gowa.sent], ["post 4", "post 5"])
        self.assertEqual(self.estado.last_id(), 5)

    def test_pausa_entre_posts_do_mesmo_ciclo(self):
        self.posts = [
            espelho.Post(i, f"post {i} {LOJA}", None, NOW) for i in range(1, 6)
        ]
        self.estado.save(0)
        sleeps = []
        sent = espelho.cycle(
            self.posts,
            self.estado,
            FakeGowa(),
            ["g1@g.us"],
            max_age=7200,
            gap=0,
            now=NOW,
            sleep=sleeps.append,
            post_gap=20,
        )
        self.assertEqual(sent, 3)
        self.assertEqual(sleeps, [20, 20])

    def test_post_pulado_nao_conta_no_limite(self):
        old = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
        self.posts = [
            espelho.Post(i, f"post {i} {LOJA}", None, old) for i in (1, 2)
        ] + [espelho.Post(i, f"post {i} {LOJA}", None, NOW) for i in range(3, 7)]
        self.estado.save(0)
        gowa = FakeGowa()
        self.assertEqual(self.run_cycle(gowa), 3)
        self.assertEqual([s[2][:6] for s in gowa.sent], ["post 3", "post 4", "post 5"])
        self.assertEqual(self.estado.last_id(), 5)

    def test_post_que_divulga_o_whatsapp_nao_sai_no_grupo(self):
        post = espelho.Post(
            id=102,
            text='📲 Também no WhatsApp: <a href="https://chat.whatsapp.com/AbC">'
            "https://chat.whatsapp.com/AbC</a>",
            date=NOW,
        )
        self.posts.append(post)
        self.estado.save(101)
        gowa = FakeGowa()
        self.assertEqual(self.run_cycle(gowa), 0)
        self.assertEqual(gowa.sent, [])
        self.assertEqual(self.estado.last_id(), 102)

    def test_fixada_e_aviso_de_fixacao_nao_saem(self):
        canal = '<a href="https://t.me/exemplo">t.me/exemplo</a>'
        self.posts += [
            espelho.Post(id=102, text=f"Bem-vindo! Manda o link: {canal}", date=NOW),
            espelho.Post(id=103, text=f"{canal} pinned «Bem-vindo!»", date=NOW),
        ]
        self.estado.save(101)
        gowa = FakeGowa()
        self.assertEqual(self.run_cycle(gowa, ("g1@g.us", "c1@newsletter")), 0)
        self.assertEqual(gowa.sent, [])
        self.assertEqual(self.estado.last_id(), 103)

    def test_erro_no_envio_nao_avanca(self):
        self.estado.save(99)
        with self.assertRaises(RuntimeError):
            self.run_cycle(FakeGowa(fail=True))
        self.assertEqual(self.estado.last_id(), 99)

    def test_segue_as_mensagens_temporarias_de_cada_grupo(self):
        # Sem o tempo do grupo, o WhatsApp avisa "Esta mensagem não
        # desaparecerá" em cada post (30/11).
        self.estado.save(99)
        gowa = FakeGowa(timers={"g1@g.us": 604800})
        self.run_cycle(gowa, groups=("g1@g.us", "g2@g.us"))
        self.assertEqual(
            gowa.durations,
            [("g1@g.us", 604800), ("g2@g.us", 0)] * 2,
        )
        # Um group/info por grupo no ciclo, não um por post
        self.assertEqual(gowa.timer_calls, 2)

    def test_sem_ler_o_tempo_do_grupo_manda_mesmo_assim(self):
        self.estado.save(99)
        gowa = FakeGowa(timer_fail=True)
        with self.assertLogs(espelho.log, "WARNING"):
            self.assertEqual(self.run_cycle(gowa), 2)
        self.assertEqual(gowa.durations, [("g1@g.us", 0)] * 2)

    def test_canal_sai_depois_dos_grupos_e_sem_ler_o_tempo(self):
        self.estado.save(100)
        gowa = FakeGowa()
        self.run_cycle(gowa, groups=("c@newsletter", "g1@g.us", "g2@g.us"))
        self.assertEqual(
            [s[1] for s in gowa.sent], ["g1@g.us", "g2@g.us", "c@newsletter"]
        )
        self.assertEqual(gowa.timer_calls, 2)

    def test_erro_no_canal_nao_repete_o_post_nos_grupos(self):
        self.estado.save(100)

        class CanalFora(FakeGowa):
            def send_text(self, group, text, duration=0):
                if group.endswith("@newsletter"):
                    raise RuntimeError("canal fora")
                super().send_text(group, text, duration)

        gowa = CanalFora()
        destinos = ("g1@g.us", "c@newsletter")
        self.assertEqual(self.run_cycle(gowa, groups=destinos), 1)
        self.assertEqual(self.estado.last_id(), 101)
        self.run_cycle(gowa, groups=destinos)
        self.assertEqual([s[1] for s in gowa.sent], ["g1@g.us"])

    def test_sem_post_novo_nao_consulta_o_grupo(self):
        self.estado.save(101)
        gowa = FakeGowa(timers={"g1@g.us": 604800})
        self.run_cycle(gowa)
        self.assertEqual(gowa.timer_calls, 0)


if __name__ == "__main__":
    unittest.main()


class RetagTest(unittest.TestCase):
    HTML = (
        '👉 <a href="https://www.amazon.com.br/dp/B0TESTE123?th=1&amp;tag=velha-20&amp;psc=1">'
        "https://www.amazon.com.br/dp/B0TESTE123?th=1&amp;tag=velha-20&amp;psc=1</a>"
    )

    def test_troca_no_link_e_no_texto(self):
        out = espelho.to_whatsapp(espelho.retag(self.HTML, "nova-20"))
        self.assertEqual(
            out, "👉 https://www.amazon.com.br/dp/B0TESTE123?th=1&tag=nova-20&psc=1"
        )

    def test_tag_como_primeiro_parametro(self):
        url = "https://www.amazon.com.br/dp/B0TESTE123?tag=velha-20"
        self.assertEqual(
            espelho.retag(url, "nova-20"),
            "https://www.amazon.com.br/dp/B0TESTE123?tag=nova-20",
        )

    def test_tag_invalida_ou_vazia_nao_mexe(self):
        for tag in (None, "", "nova", "Nova-20", "nova 20"):
            self.assertEqual(espelho.retag(self.HTML, tag), self.HTML)

    def test_outras_lojas_ficam_iguais(self):
        text = '<a href="https://meli.la/abc?tag=x-20">https://meli.la/abc?tag=x-20</a>'
        self.assertEqual(espelho.retag(text, "nova-20"), text)

    def test_ciclo_usa_a_tag(self):
        post = espelho.Post(id=200, text=self.HTML, photo=None, date=NOW)
        with tempfile.TemporaryDirectory() as tmp:
            estado = espelho.Estado(Path(tmp) / "estado.json")
            estado.save(199)
            gowa = FakeGowa()
            espelho.cycle(
                [post], estado, gowa, ["g@g.us"], 7200, 0, NOW, amazon_tag="nova-20"
            )
        self.assertIn("tag=nova-20", gowa.sent[0][2])
        self.assertNotIn("velha", gowa.sent[0][2])


class SessionGowa:
    def __init__(self, connected=True, logged_in=True):
        self.state = (connected, logged_in)

    def session(self):
        return self.state


class FakeHc:
    def __init__(self):
        self.pings: list[bool] = []

    def ping(self, fail=False):
        self.pings.append(fail)


class TickTest(unittest.TestCase):
    def setUp(self):
        self.hc = FakeHc()
        self.cycles = 0

    def run_cycle(self):
        self.cycles += 1

    def tick(self, gowa, run_cycle=None):
        espelho.Saude(gowa, self.hc).tick(run_cycle or self.run_cycle)

    def test_ciclo_bom_pinga(self):
        self.tick(SessionGowa())
        self.assertEqual((self.cycles, self.hc.pings), (1, [False]))

    def test_deslogado_na_subida_nao_alarma(self):
        saude = espelho.Saude(SessionGowa(connected=False, logged_in=False), self.hc)
        saude.tick(self.run_cycle)
        self.assertEqual((self.cycles, self.hc.pings), (0, []))
        saude.gowa = SessionGowa()
        saude.tick(self.run_cycle)
        self.assertEqual((self.cycles, self.hc.pings), (1, [False]))

    def test_deslogado_dois_ciclos_seguidos_manda_fail(self):
        saude = espelho.Saude(SessionGowa(connected=False, logged_in=False), self.hc)
        saude.tick(self.run_cycle)
        saude.tick(self.run_cycle)
        self.assertEqual((self.cycles, self.hc.pings), (0, [True]))

    def test_volta_a_logar_zera_a_contagem(self):
        saude = espelho.Saude(SessionGowa(logged_in=False), self.hc)
        saude.tick(self.run_cycle)
        saude.gowa = SessionGowa()
        saude.tick(self.run_cycle)
        saude.gowa = SessionGowa(logged_in=False)
        saude.tick(self.run_cycle)
        self.assertEqual(self.hc.pings, [False])

    def test_sem_conexao_fica_em_silencio(self):
        self.tick(SessionGowa(connected=False))
        self.assertEqual((self.cycles, self.hc.pings), (0, []))

    def test_ciclo_com_erro_nao_pinga(self):
        def boom():
            raise RuntimeError("telegram fora")

        with self.assertRaises(RuntimeError):
            self.tick(SessionGowa(), boom)
        self.assertEqual(self.hc.pings, [])


class HealthcheckTest(unittest.TestCase):
    URL = "https://hc.example/abc"

    def test_sem_url_nao_faz_nada(self):
        def opener(*a, **k):
            raise AssertionError("não devia chamar")

        espelho.Healthcheck("", opener=opener).ping()
        espelho.Healthcheck(None, opener=opener).ping(fail=True)

    def test_sucesso_e_fail(self):
        urls = []

        def opener(url, timeout):
            urls.append(url)
            return io.BytesIO(b"OK")

        hc = espelho.Healthcheck(self.URL + "/\n", opener=opener)
        hc.ping()
        hc.ping(fail=True)
        self.assertEqual(urls, [self.URL, self.URL + "/fail"])

    def test_erro_no_ping_nao_derruba_e_nao_loga_a_url(self):
        def opener(url, timeout):
            raise OSError(f"falhou {url}")

        with self.assertLogs("espelho", "WARNING") as logs:
            espelho.Healthcheck(self.URL, opener=opener).ping()
        self.assertNotIn("hc.example", "".join(logs.output))


class FakeGowaIds(FakeGowa):
    """Devolve um id por mensagem e registra o que foi apagado."""

    def __init__(self, revoke_fail=False):
        super().__init__()
        self.revoked: list[tuple] = []
        self.revoke_fail = revoke_fail

    def send_image(self, group, caption, image, duration=0):
        super().send_image(group, caption, image, duration)
        return f"msg-{len(self.sent)}"

    def send_text(self, group, text, duration=0):
        super().send_text(group, text, duration)
        return f"msg-{len(self.sent)}"

    def revoke(self, group, message_id):
        if self.revoke_fail:
            raise RuntimeError("janela de apagar passou")
        self.revoked.append((group, message_id))


def post(pid):
    return espelho.Post(id=pid, text=f"<b>post {pid}</b> {LOJA}", photo=None, date=NOW)


class ApagaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.estado = espelho.Estado(Path(self.tmp.name) / "estado.json")
        self.estado.save(99)
        self.gowa = FakeGowaIds()
        page = [post(100), post(101), post(102)]
        espelho.cycle(
            page,
            self.estado,
            self.gowa,
            ["g1@g.us", "g2@g.us"],
            7200,
            0,
            NOW,
            post_gap=0,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self, ids):
        return espelho.sync_deletions([post(i) for i in ids], self.estado, self.gowa)

    def test_guarda_os_ids_enviados_por_grupo(self):
        self.assertEqual(
            self.estado.enviados()[101], {"g1@g.us": "msg-3", "g2@g.us": "msg-4"}
        )
        self.assertEqual(self.estado.last_id(), 102)

    def test_apaga_so_no_segundo_ciclo_sem_o_post(self):
        self.assertEqual(self.sync([100, 102, 103]), 0)  # 101 sumiu: espera
        self.assertEqual(self.gowa.revoked, [])
        self.assertEqual(self.sync([100, 102, 103]), 1)
        self.assertEqual(
            self.gowa.revoked, [("g1@g.us", "msg-3"), ("g2@g.us", "msg-4")]
        )
        self.assertNotIn(101, self.estado.enviados())

    def test_leitura_ruim_de_um_ciclo_nao_apaga(self):
        self.sync([100, 102])
        self.sync([100, 101, 102])  # voltou: zera a conta
        self.sync([100, 102])
        self.assertEqual(self.gowa.revoked, [])

    def test_post_que_saiu_da_pagina_por_baixo_nao_apaga(self):
        for _ in range(3):
            self.sync([102, 103, 104])  # 100 e 101 ficaram abaixo da página
        self.assertEqual(self.gowa.revoked, [])
        self.assertIn(100, self.estado.enviados())

    def test_pagina_vazia_nao_mexe(self):
        for _ in range(3):
            self.assertEqual(self.sync([]), 0)
        self.assertEqual(self.gowa.revoked, [])

    def test_erro_ao_apagar_nao_trava(self):
        self.gowa.revoke_fail = True
        self.sync([100, 102])
        self.assertEqual(self.sync([100, 102]), 1)
        self.assertNotIn(101, self.estado.enviados())

    def test_estado_antigo_so_com_last_id(self):
        path = Path(self.tmp.name) / "antigo.json"
        path.write_text('{"last_id": 1836}')
        antigo = espelho.Estado(path)
        self.assertEqual(antigo.last_id(), 1836)
        self.assertEqual(antigo.enviados(), {})
        antigo.record(1837, {"g@g.us": "x"})
        self.assertEqual(antigo.last_id(), 1837)

    def test_guarda_no_maximo_os_ultimos(self):
        for pid in range(200, 200 + espelho.MAX_ENVIADOS + 5):
            self.estado.record(pid, {"g@g.us": str(pid)})
        ids = sorted(self.estado.enviados())
        self.assertEqual(len(ids), espelho.MAX_ENVIADOS)
        self.assertEqual(ids[-1], 200 + espelho.MAX_ENVIADOS + 4)


class GowaApiTest(unittest.TestCase):
    """O que vai para a API do gowa, com o urlopen falso."""

    def setUp(self):
        self.requests: list = []
        self.reply: dict = {"code": "SUCCESS", "results": {"message_id": "m1"}}
        patcher = mock.patch.object(espelho.urllib.request, "urlopen", self.urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gowa = espelho.Gowa("http://gowa", "dev")

    def urlopen(self, req, timeout):
        self.requests.append(req)
        return contextlib.nullcontext(io.BytesIO(json.dumps(self.reply).encode()))

    def test_le_o_tempo_do_grupo_temporario(self):
        self.reply = {
            "code": "SUCCESS",
            "results": {"IsEphemeral": True, "DisappearingTimer": 604800},
        }
        self.assertEqual(self.gowa.disappearing("1@g.us"), 604800)
        self.assertIn("/group/info?group_id=1%40g.us", self.requests[0].full_url)

    def test_grupo_sem_mensagem_temporaria(self):
        self.reply = {"code": "SUCCESS", "results": {"IsEphemeral": False}}
        self.assertEqual(self.gowa.disappearing("1@g.us"), 0)

    def test_texto_leva_o_tempo(self):
        self.assertEqual(self.gowa.send_text("1@g.us", "oi", 604800), "m1")
        body = json.loads(self.requests[0].data)
        self.assertEqual(body["duration"], 604800)

    def test_foto_leva_o_tempo(self):
        self.gowa.send_image("1@g.us", "oi", b"jpg", 604800)
        body = self.requests[0].data
        self.assertIn(b'name="duration"\r\n\r\n604800\r\n', body)

    def test_sem_tempo_nao_manda_o_campo(self):
        self.gowa.send_text("1@g.us", "oi")
        self.gowa.send_image("1@g.us", "oi", b"jpg")
        self.assertNotIn("duration", json.loads(self.requests[0].data))
        self.assertNotIn(b"duration", self.requests[1].data)
