import concurrent.futures
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from secret_friend.store import Forbidden, GameError, Stale, Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'game.sqlite'
        self.invite = 'A' * 32
        self.store = Store(self.path, 'organizer', self.invite)
        self.store.admit(1, 'organizer', self.invite)

    def add(self, actor, email=None):
        self.store.admit(actor, 'user', self.invite)
        pid = self.store.register(actor, f'Участник {actor}')
        if email: self.store.set_email(1,pid,email)
        return pid

    def assignments(self):
        with closing(sqlite3.connect(self.path)) as db:
            return dict(db.execute('SELECT giver, recipient FROM assignments'))

    def draw(self):
        token, names = self.store.prepare_draw(1)
        self.store.confirm_draw(1, token, True)
        return token

    def test_invite_binding_rotation_and_restart(self):
        with self.assertRaises(Forbidden):
            self.store.admit(7, 'organizer', None)
        self.store.admit(2, 'user', self.invite)
        new = self.store.rotate_invite(1)
        with self.assertRaises(Forbidden):
            self.store.admit(3, 'organizer', self.invite)
        self.assertFalse(self.store.admit(2, 'organizer', None))
        self.assertFalse(self.store.admit(3, 'organizer', new))
        reopened = Store(self.path, 'someone_else', 'B' * 32)
        self.assertTrue(reopened.admit(1, None, None))
        with self.assertRaises(Forbidden):
            reopened.rotate_invite(3)

    def test_unbound_admin_and_invalid_invite_are_rejected(self):
        other = Store(Path(self.tmp.name) / 'new.sqlite', 'organizer', self.invite)
        with self.assertRaises(Forbidden):
            other.rotate_invite(None)
        with self.assertRaises(Forbidden):
            other.admit(8, 'user', 'недопустимый-секрет')
        with self.assertRaises(Forbidden):
            other.admit(None, 'organizer', self.invite)

    def test_minimum_and_stale_confirmation(self):
        with self.assertRaises(GameError):
            self.store.prepare_draw(1)
        self.add(2)
        with self.assertRaises(GameError):
            self.store.prepare_draw(1)
        self.add(3)
        token, _ = self.store.prepare_draw(1)
        self.add(4)
        with self.assertRaises(Stale):
            self.store.confirm_draw(1, token, True)
        self.assertEqual(self.assignments(), {})

    def test_circle_later_waves_and_repeat(self):
        ids = [self.add(i) for i in range(2, 9)]
        token = self.draw()
        assignments = self.assignments()
        self.assertEqual(set(assignments), set(ids))
        self.assertEqual(set(assignments.values()), set(ids))
        for giver, recipient in assignments.items():
            self.assertNotEqual(giver, recipient)
            self.assertNotEqual(assignments[recipient], giver)
        seen, current = set(), ids[0]
        while current not in seen:
            seen.add(current)
            current = assignments[current]
        self.assertEqual(seen, set(ids))
        with self.assertRaises(Stale):
            self.store.confirm_draw(1, token, True)
        for i in range(9, 12):
            self.add(i)
        self.draw()
        self.assertTrue(assignments.items() <= self.assignments().items())

    def test_removal_and_two_person_rule(self):
        ids = [self.add(i) for i in range(2, 5)]
        self.draw()
        old = self.assignments()
        removed = ids[0]
        predecessor = next(k for k, v in old.items() if v == removed)
        successor = old[removed]
        with self.assertRaises(Forbidden):
            self.store.remove(2, removed)
        self.store.remove(1, removed)
        new = self.assignments()
        self.assertEqual(new, {predecessor: successor, successor: predecessor})
        with self.assertRaises(GameError):
            self.store.remove(1, predecessor)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE kind='changed' AND participant_id=?", (predecessor,)).fetchone()[0], 1)

    def test_cancel_before_draw_at_any_size(self):
        p = self.add(2)
        self.store.remove(2, p)
        self.assertEqual(self.store.list_participants(1), [])
        p = self.add(3)
        self.store.remove(1, p)
        self.assertEqual(self.store.list_participants(1), [])

    def test_result_privacy_and_reveal_pair_not_transferred(self):
        ids = [self.add(i) for i in range(2, 6)]
        self.draw()
        assignments = self.assignments()
        giver = ids[0]
        actor = 2
        recipient = assignments[giver]
        with self.assertRaises(GameError):
            self.store.reveal(actor, giver)
        # Old versions allowed revealing before finish; rewiring still clears that legacy flag.
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('UPDATE assignments SET revealed=1 WHERE giver=?', (giver,))
            db.commit()
        self.store.remove(1, recipient)
        self.assertEqual(self.store.result(actor)['revealed'], 0)
        self.assertNotIn('email', self.store.result(actor))
        self.store.finish(1, 1)
        self.store.reveal(actor, giver)
        self.store.reveal(actor, giver)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE kind='reveal'").fetchone()[0], 1)
        with self.assertRaises(Forbidden):
            self.store.list_participants(2)

    def test_draw_does_not_require_smtp_configuration(self):
        self.add(2, 'person@example.test')
        self.add(3)
        self.add(4)
        token, _ = self.store.prepare_draw(1)
        self.store.confirm_draw(1, token, False)
        self.assertEqual(len(self.assignments()), 3)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM outbox').fetchone()[0], 4)

    def test_concurrent_confirmation_only_one_draw(self):
        for i in range(2, 12):
            self.add(i)
        token, _ = self.store.prepare_draw(1)
        def attempt(_):
            try:
                self.store.confirm_draw(1, token, True)
                return 'ok'
            except Stale:
                return 'stale'
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(attempt, range(8)))
        self.assertEqual(results.count('ok'), 1)
        self.assertEqual(len(self.assignments()), 10)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM outbox').fetchone()[0], 10)

    def test_concurrent_registration_and_draw_are_serialized(self):
        for i in range(2, 5):
            self.add(i)
        self.store.admit(5, 'user', self.invite)
        token, _ = self.store.prepare_draw(1)

        def draw():
            try:
                self.store.confirm_draw(1, token, True)
                return True
            except Stale:
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            drawing = pool.submit(draw)
            registering = pool.submit(self.store.register, 5, 'Новый участник')
            was_drawn = drawing.result()
            new_id = registering.result()
        with closing(sqlite3.connect(self.path)) as db:
            wave_state = db.execute('SELECT w.state FROM participants p JOIN waves w ON w.id=p.wave_id WHERE p.id=?', (new_id,)).fetchone()[0]
        if was_drawn:
            self.assertEqual(wave_state, 'open')
            self.assertNotIn(new_id, self.assignments())
        else:
            self.assertEqual(wave_state, 'open')
            self.assertEqual(self.assignments(), {})
            self.draw()
            self.assertIn(new_id, self.assignments())

    def test_failed_draw_rolls_back_assignments_and_jobs(self):
        for i in range(2, 6):
            self.add(i)
        token, _ = self.store.prepare_draw(1)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TRIGGER fail_outbox BEFORE INSERT ON outbox BEGIN SELECT RAISE(ABORT, 'test failure'); END")
            db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.confirm_draw(1, token, True)
        self.assertEqual(self.assignments(), {})
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM outbox').fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM waves WHERE state='open'").fetchone()[0], 1)
            db.execute('DROP TRIGGER fail_outbox')
            db.commit()
        self.store.confirm_draw(1, token, True)
        self.assertEqual(len(self.assignments()), 4)

    def test_manual_participants_and_profile_notifications(self):
        with self.assertRaises(GameError):
            self.store.register(1, 'Без почты', manual=True)
        manual = self.store.register(1, 'Без телеграма', email='manual@example.test', manual=True)
        a = self.add(2, 'two@example.test')
        self.add(3)
        self.draw()
        assignment = self.assignments()
        recipient = assignment[a]
        with closing(sqlite3.connect(self.path)) as db:
            target = db.execute('SELECT telegram_id FROM participants WHERE id=?', (recipient,)).fetchone()
        editor = 1 if recipient == manual else target[0]
        self.store.edit(editor, recipient, 'Новое имя', 'Книги', 'updated@example.test')
        with closing(sqlite3.connect(self.path)) as db:
            channels = {row[0] for row in db.execute("SELECT channel FROM outbox WHERE kind='profile' AND participant_id=?", (a,))}
        self.assertEqual(channels, {'telegram', 'email'})
        self.assertNotIn('email', self.store.result(2))
        with self.assertRaises(Forbidden):
            self.store.edit(2, manual, 'Чужое имя', '', 'x@example.test')

    def test_manual_reveal_requires_finished_game_and_admin(self):
        manual = self.store.register(1, 'Участник без Telegram', email='manual@example.test', manual=True)
        self.add(2)
        self.add(3)
        self.draw()
        with self.assertRaises(GameError):
            self.store.reveal(1, manual)
        self.store.finish(1, 1)
        with self.assertRaises(Forbidden):
            self.store.reveal(2, manual)
        self.store.reveal(1, manual)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT revealed FROM assignments WHERE giver=?',(manual,)).fetchone()[0],1)
            self.assertGreater(db.execute("SELECT count(*) FROM outbox WHERE kind='reveal'").fetchone()[0],0)

    def test_reset_cascades_and_stale_generation(self):
        for i in range(2, 5):
            self.add(i)
        self.draw()
        result = self.store.result(2)
        before = self.assignments()
        self.store.finish(1, 1)
        self.assertEqual(self.assignments(), before)
        self.assertEqual(self.store.result(2), result)
        with self.assertRaises(GameError):
            self.store.prepare_draw(1)
        with self.assertRaises(GameError):
            self.store.register(2, 'Повтор')
        self.store.delete_game(1, 1)
        with closing(sqlite3.connect(self.path)) as db:
            for table in ('waves', 'participants', 'assignments', 'outbox'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)
        self.store.reopen(1, 1)
        with self.assertRaises(Stale):
            self.store.finish(1, 1)
        self.assertEqual(self.store.list_participants(1), [])
        self.assertFalse(self.store.admit(2, None, None))


if __name__ == '__main__':
    unittest.main()
