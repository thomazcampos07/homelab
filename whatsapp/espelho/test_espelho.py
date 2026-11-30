"""Testes do espelho, sem rede: página fictícia e gowa falso.

python -m unittest discover -s whatsapp/espelho
"""

import io
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

import espelho
from PIL import Image

HERE = Path(__file__).parent
NOW = datetime(2026, 11, 30, 15, 30, tzinfo=UTC)


def jpeg(w: int, h: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), "red").save(out, "JPEG")
    return out.getvalue()


class FakeGowa:
    def __init__(self, fail=False):
        self.sent: list[tuple] = []
        self.fail = fail

    def send_image(self, group, caption, image):
        if self.fail:
            raise RuntimeError("gowa fora")
        self.sent.append(("image", group, caption, image))

    def send_text(self, group, text):
        self.sent.append(("text", group, text))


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

    def test_erro_no_envio_nao_avanca(self):
        self.estado.save(99)
        with self.assertRaises(RuntimeError):
            self.run_cycle(FakeGowa(fail=True))
        self.assertEqual(self.estado.last_id(), 99)


if __name__ == "__main__":
    unittest.main()
