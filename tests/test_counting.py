import tempfile
import unittest
from pathlib import Path

from counting_bot.engine import Contagem, ler_numero, ler_meta
from counting_bot.storage import Store
from counting_bot.health import healthy, write_health


class CountingTests(unittest.TestCase):
    def test_strict_no_skip_or_recovery(self):
        c = Contagem(10)
        self.assertEqual(c.adicionar(1, 1), ("certo", 1))
        for n, user in [(3, 2), (4, 3), (5, 2), (6, 3)]:
            self.assertEqual(c.adicionar(n, user), ("errado", 2))
        self.assertEqual(c.atual, 1)
        self.assertEqual(c.adicionar(2, 1), ("seguida", 2))
        self.assertEqual(c.adicionar(2, 2), ("certo", 2))
        self.assertEqual(c.adicionar(3, 1), ("certo", 3))
        self.assertEqual(c.adicionar(2, 2), ("errado", 4))
        self.assertEqual(c.em_falta(), [])

    def test_completion_and_target_change(self):
        c = Contagem(2)
        c.adicionar(1, 1)
        c.adicionar(2, 2)
        self.assertEqual(c.adicionar(3, 1), ("terminado", 3))
        c.meta = 3
        self.assertEqual(c.adicionar(3, 1), ("certo", 3))

    def test_parser(self):
        self.assertEqual(ler_numero("n era 12?"), (12, None))
        self.assertEqual(ler_numero("2 7 0"), (270, None))
        self.assertEqual(ler_numero("<@123> 2️⃣"), (2, None))
        for value in ["-3", "2.5", "2 e 3", "texto"]:
            self.assertIsNone(ler_numero(value)[0])
        self.assertEqual(ler_meta("count-to-2100"), 2100)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "db.sqlite"
        self.store = Store(self.path)
        self.scope = (100, 200)

    def tearDown(self):
        self.store.close()
        self.folder.cleanup()

    def attempt(self, id, n, author):
        return self.store.record(self.scope, id, author, n, None, 100)

    def test_restart_and_moderation_invariants(self):
        self.assertEqual(self.attempt(1, 1, 10).result, "certo")
        self.assertEqual(self.attempt(2, 3, 20).result, "errado")
        self.assertEqual(self.attempt(3, 2, 20).result, "certo")
        self.store.flag(self.scope, 2, "dismissed")
        self.store.flag(self.scope, 2, "edited")
        self.store.flag(self.scope, 2, "deleted")
        self.store.flag(self.scope, 3, "deleted")
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.count(self.scope, 100).esperado, 3)
        self.assertEqual(self.store.get(self.scope, 2).result, "errado")
        self.assertTrue(self.store.get(self.scope, 2).dismissed)
        self.assertIsNone(self.attempt(2, 3, 10))
        self.assertEqual(self.attempt(4, 3, 10).result, "certo")
        self.assertEqual(len(self.store.attempts(self.scope)), 4)

    def test_channel_isolation_and_pending(self):
        self.attempt(1, 2, 10)
        self.assertEqual(len(self.store.pending(self.scope)), 1)
        self.assertEqual(self.store.count((100, 201), 100).esperado, 1)
        self.store.flag(self.scope, 1, "notified")
        self.assertEqual(self.store.pending(self.scope), [])
        self.attempt(2, 9, 20)
        self.store.flag(self.scope, 2, "dismissed")
        self.assertEqual(self.store.pending(self.scope), [])
        self.store.record((100, 201), 1, 10, 1, None, 100)
        self.assertEqual(self.store.count((100, 201), 100).atual, 1)

    def test_import_legacy_deleted_errors(self):
        self.store.db.executescript("CREATE TABLE erros_apagados(id INTEGER, autor INTEGER); INSERT INTO erros_apagados VALUES(2,20);")
        self.attempt(1, 1, 10)
        self.attempt(3, 2, 20)
        self.store.import_legacy(self.scope)
        self.store.import_legacy(self.scope)
        self.assertEqual(len(self.store.attempts(self.scope)), 3)
        self.assertTrue(self.store.get(self.scope, 2).deleted)
        self.assertEqual(self.store.count(self.scope, 100).atual, 2)


class HealthTests(unittest.TestCase):
    def test_health(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "health.json"
            self.assertFalse(healthy(path))
            write_health(path, ready=True)
            self.assertTrue(healthy(path))
            self.assertFalse(healthy(path, max_age=0))
            write_health(path, ready=False)
            self.assertFalse(healthy(path))
