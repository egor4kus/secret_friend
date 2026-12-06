import os
import io
from contextlib import redirect_stdout
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from secret_friend import __main__ as app
from secret_friend.config import load_config
from secret_friend.store import Store


class StartupTests(unittest.TestCase):
    def test_invite_length_validation(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            (path / 'config.toml').write_text('admin_username = "organizer"\nwelcome = "Правила игры"\n')
            env = {'CONFIG_PATH': str(path / 'config.toml'), 'DB_PATH': str(path / 'db.sqlite'), 'BOT_TOKEN': '12345:' + 'a' * 32}
            for value in ('a' * 16, 'b' * 17, 'c' * 64):
                with self.subTest(value=value), patch.dict(os.environ, dict(env, INITIAL_INVITE=value), clear=True):
                    load_config()
            for value in ('a' * 15, 'b' * 65, 'bad token' * 2):
                with self.subTest(value=value), patch.dict(os.environ, dict(env, INITIAL_INVITE=value), clear=True):
                    with self.assertRaises(ValueError):
                        load_config()

    def test_application_starts_polls_and_persists_update(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            (path/'config.toml').write_text('admin_username = "organizer"\nwelcome = "Правила игры"\n')
            env = {'CONFIG_PATH':str(path/'config.toml'), 'DB_PATH':str(path/'db.sqlite'), 'BOT_TOKEN':'12345:'+'a'*32, 'INITIAL_INVITE':'z'*32}
            sent = []
            class FakeClient:
                def __init__(self, token): self.calls = 0
                def send(self, actor, text, buttons=None): sent.append((actor,text))
                def call(self, method, data=None, timeout=30):
                    if method == 'getMe': return {'username':'test_bot'}
                    if method == 'deleteWebhook': return True
                    if method == 'getUpdates':
                        self.calls += 1
                        if self.calls > 1: raise KeyboardInterrupt
                        return [{'update_id':5,'message':{'chat':{'id':1,'type':'private'},'from':{'id':1,'username':'organizer'},'text':'/start '+'z'*32}}]
                    return True
            with patch.dict(os.environ,env,clear=True), patch.object(app,'Telegram',FakeClient), redirect_stdout(io.StringIO()):
                with self.assertRaises(KeyboardInterrupt): app.main()
            self.assertTrue(any(actor==1 and 'Правила' in text for actor,text in sent))
            store = Store(path/'db.sqlite','organizer','z'*32)
            self.assertTrue(store.admit(1,None,None))
            with store.tx() as db:
                self.assertEqual(db.execute("SELECT value FROM meta WHERE key='offset'").fetchone()[0],'6')
