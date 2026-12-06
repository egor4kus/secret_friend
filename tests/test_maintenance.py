import os
import fcntl
from contextlib import closing
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from secret_friend.store import Forbidden, Store


class MaintenanceTests(unittest.TestCase):
    def test_set_invite_preserves_data_and_works_while_bot_is_running(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'db.sqlite'
            old, new = 'a' * 32, 'b' * 17
            store = Store(path, 'organizer', old)
            store.admit(1, 'organizer', old)
            store.register(1, 'Участник')
            env = dict(os.environ, DB_PATH=str(path), INITIAL_INVITE=new)
            with open(str(path) + '.lock', 'a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = subprocess.run([sys.executable, '-m', 'secret_friend.maintenance', 'set-invite', '--confirm'], env=env, capture_output=True, check=True)
            self.assertNotIn(new.encode(), result.stdout + result.stderr)
            self.assertTrue(store.admit(1, None, None))
            self.assertEqual(len(store.list_participants(1)), 1)
            with self.assertRaises(Forbidden):
                store.admit(2, 'user', old)
            self.assertFalse(store.admit(2, 'user', new))
            invalid = dict(env, INITIAL_INVITE='x' * 15)
            result = subprocess.run([sys.executable, '-m', 'secret_friend.maintenance', 'set-invite', '--confirm'], env=invalid, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            result = subprocess.run([sys.executable, '-m', 'secret_friend.maintenance', 'set-invite'], env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(store.admit(3, 'user', new))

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
