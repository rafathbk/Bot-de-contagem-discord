import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from counting_bot.storage import Store
from migrate_legacy import migrate


class LegacyMigrationTests(unittest.TestCase):
    scope = (10, 20)

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "contagem.db"
        store = Store(self.path)
        # Old engine continued from a consecutive-author error; strict replay
        # incorrectly gets stuck at 1 on this already-established history.
        for mid, author, number in [(1, 100, 1), (2, 100, 2), (3, 200, 3), (4, 100, 4)]:
            store.record(self.scope, mid, author, number, None, 20, historical=True)
        store.set_state(self.scope, "bootstrap_cutoff", 4)
        store.set_state(self.scope, "initialized", 1)
        store.record(self.scope, 5, 200, 999, None, 20)
        store.flag(self.scope, 5, "dismissed")
        store.flag(self.scope, 5, "notified")
        store.close()

    def tearDown(self):
        self.folder.cleanup()

    def test_preview_and_offline_migration(self):
        result = migrate(self.path, 20, 4)
        self.assertEqual(result["next"], 5)
        store = Store(self.path)
        self.assertEqual(store.count(self.scope, 20).atual, 1)
        store.close()
        result = migrate(self.path, 20, 4, apply=True)
        self.assertTrue(Path(result["backup"]).is_file())
        backup = Store(result["backup"])
        self.assertEqual(backup.count(self.scope, 20).atual, 1)
        backup.close()
        store = Store(self.path)
        self.assertEqual(store.count(self.scope, 20).atual, 4)
        self.assertEqual(store.get(self.scope, 2).result, "seguida")
        bad = store.get(self.scope, 5)
        self.assertEqual((bad.result, bad.expected, bad.dismissed, bad.notified), ("errado", 5, 1, 1))
        self.assertEqual(store.record(self.scope, 6, 100, 5, None, 20).result, "seguida")
        self.assertEqual(store.record(self.scope, 7, 200, 6, None, 20).result, "errado")
        self.assertEqual(store.record(self.scope, 8, 200, 5, None, 20).result, "certo")
        self.assertEqual(store.count(self.scope, 20).atual, 5)
        store.close()
        with self.assertRaisesRegex(ValueError, "already been migrated"):
            migrate(self.path, 20, 4)

    def test_wrong_checkpoint_refuses_repair(self):
        with self.assertRaisesRegex(ValueError, "not the confirmed"):
            migrate(self.path, 20, 7, apply=True)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT MAX(number) FROM counting_attempts WHERE result='certo'").fetchone()[0], 1)

    def test_never_reaccept_previously_rejected_live_message(self):
        store = Store(self.path)
        self.assertEqual(store.record(self.scope, 6, 200, 5, None, 20).result, "errado")
        store.close()
        with self.assertRaisesRegex(ValueError, "would change verdict"):
            migrate(self.path, 20, 4, apply=True)

