import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from secret_friend.store import Store


class SchemaTests(unittest.TestCase):
    def test_existing_database_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'game.sqlite'
            store=Store(path,'organizer','a'*32)
            store.admit(1,'organizer','a'*32)
            store.register(1,'Первый участник')
            restarted=Store(path,'organizer','b'*32)
            self.assertTrue(restarted.admit(1,None,None))
            self.assertEqual(len(restarted.list_participants(1)),1)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT version FROM schema_version').fetchone()[0],3)
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_unsupported_schema_is_rejected_without_changes(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'game.sqlite'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE schema_version(version INTEGER NOT NULL)')
                db.execute('CREATE TABLE sentinel(value TEXT NOT NULL)')
                db.execute('INSERT INTO schema_version VALUES(2)')
                db.execute("INSERT INTO sentinel VALUES('untouched')")
                db.commit()
            with self.assertRaises(RuntimeError):
                Store(path,'organizer','a'*32)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT version FROM schema_version').fetchone()[0],2)
                self.assertEqual(db.execute('SELECT value FROM sentinel').fetchone()[0],'untouched')
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='assignments'").fetchone())
            self.assertEqual(list(Path(d).glob('*.bak')),[])
