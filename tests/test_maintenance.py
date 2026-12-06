import os
from contextlib import closing
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from secret_friend.store import Store


class MaintenanceTests(unittest.TestCase):
    def test_backup_restore_and_rebind(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'db.sqlite'
            store = Store(path,'organizer','a'*32)
            store.admit(1,'organizer','a'*32)
            store.register(1,'Тестовый участник')
            env = dict(os.environ, DB_PATH=str(path))
            backup = subprocess.run([sys.executable,'-m','secret_friend.maintenance','backup'],env=env,capture_output=True,check=True).stdout
            store.remove(1,1)
            self.assertEqual(len(store.list_participants(1)),0)
            subprocess.run([sys.executable,'-m','secret_friend.maintenance','restore','--confirm'],env=env,input=backup,capture_output=True,check=True)
            self.assertEqual(len(store.list_participants(1)),1)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT value FROM meta WHERE key='recovery_required'").fetchone()[0], '1')
            subprocess.run([sys.executable,'-m','secret_friend.maintenance','resume','--confirm'],env=env,capture_output=True,check=True)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT value FROM meta WHERE key='skip_pending_updates'").fetchone()[0], '1')
            result = subprocess.run([sys.executable,'-m','secret_friend.maintenance','restore','--confirm'],env=env,input=b'invalid',capture_output=True)
            self.assertNotEqual(result.returncode,0)
            self.assertEqual(len(store.list_participants(1)),1)
            subprocess.run([sys.executable,'-m','secret_friend.maintenance','rebind-admin','--confirm'],env=env,capture_output=True,check=True)
            with closing(sqlite3.connect(path)) as db:
                admin, invite = db.execute('SELECT admin_id,invite FROM settings').fetchone()
            self.assertIsNone(admin)
            self.assertNotEqual(invite,'a'*32)
