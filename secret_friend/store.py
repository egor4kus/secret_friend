"""Transactional game rules; no transport-specific code or external calls."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import re
import secrets
import sqlite3
from pathlib import Path


class GameError(Exception):
    """An operation cannot be performed in the current state."""


class Forbidden(GameError):
    pass


class Stale(GameError):
    pass


EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
INVITE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")


class Store:
    def __init__(self, path: str | Path, admin_username: str, initial_invite: str):
        self.path = str(path)
        self.admin_username = admin_username.removeprefix("@").casefold()
        if not re.fullmatch(r"[a-z0-9_]{5,32}", self.admin_username):
            raise ValueError("Укажите корректный username организатора")
        if not INVITE.fullmatch(initial_invite):
            raise ValueError("Начальный секрет приглашения должен содержать 20–64 допустимых символа")
        with self.tx() as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if tables:
                if 'schema_version' not in tables:
                    raise RuntimeError('Неподдерживаемая база данных')
                rows = db.execute('SELECT version FROM schema_version').fetchall()
                if len(rows) != 1 or rows[0][0] != 3:
                    raise RuntimeError('Неподдерживаемая версия базы данных')
            for statement in SCHEMA.split(";\n"):
                if statement.strip():
                    db.execute(statement)
            if not tables:
                db.execute("INSERT INTO schema_version VALUES (3)")
            db.execute("INSERT OR IGNORE INTO settings(id, invite, generation, state) VALUES(1, ?, 1, 'open')", (initial_invite,))
            db.execute("INSERT OR IGNORE INTO waves(generation, number, state) SELECT generation, 1, 'open' FROM settings WHERE state='open'")

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA busy_timeout=30000")
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _settings(db):
        return db.execute("SELECT * FROM settings WHERE id=1").fetchone()

    @classmethod
    def _admin(cls, db, actor):
        admin_id = cls._settings(db)["admin_id"]
        if admin_id is None or not isinstance(actor, int) or isinstance(actor, bool) or admin_id != actor:
            raise Forbidden("Недостаточно прав")

    @classmethod
    def _open(cls, db):
        s = cls._settings(db)
        if s["state"] != "open":
            raise GameError("Обмен подарками уже состоялся" if s['state'] == 'finished' else 'Игра завершена')
        return s

    @staticmethod
    def _admitted(db, actor):
        if not db.execute("SELECT 1 FROM admitted WHERE telegram_id=?", (actor,)).fetchone():
            raise Forbidden("Нужна пригласительная ссылка")

    def admit(self, telegram_id: int, username: str | None, token: str | None) -> bool:
        if not isinstance(telegram_id, int) or isinstance(telegram_id, bool) or telegram_id <= 0:
            raise Forbidden("Недопустимый идентификатор")
        with self.tx() as db:
            s = self._settings(db)
            known = db.execute("SELECT 1 FROM admitted WHERE telegram_id=?", (telegram_id,)).fetchone()
            valid = isinstance(token, str) and INVITE.fullmatch(token) is not None and hmac.compare_digest(token, s["invite"])
            if not known and not valid:
                raise Forbidden("Нужна пригласительная ссылка")
            if valid:
                db.execute("INSERT OR IGNORE INTO admitted VALUES (?)", (telegram_id,))
            if s["admin_id"] is None and valid and username and username.removeprefix("@").casefold() == self.admin_username:
                db.execute("UPDATE settings SET admin_id=? WHERE id=1 AND admin_id IS NULL", (telegram_id,))
            return self._settings(db)["admin_id"] == telegram_id

    def rotate_invite(self, actor: int) -> str:
        with self.tx() as db:
            self._admin(db, actor)
            value = secrets.token_urlsafe(32)
            db.execute("UPDATE settings SET invite=? WHERE id=1", (value,))
            return value

    @staticmethod
    def _validate(name, wishes, email, manual=False):
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise GameError("Укажите имя и фамилию")
        if wishes is not None and (not isinstance(wishes, str) or len(wishes) > 3000):
            raise GameError("Пожелания слишком длинные")
        if email:
            email = email.strip()
            if len(email) > 254 or not EMAIL.fullmatch(email):
                raise GameError("Проверьте адрес электронной почты")
        elif manual:
            raise GameError("Для участника без Telegram нужна почта")
        return name.strip(), (wishes or "").strip(), email or None

    def register(self, actor: int, name: str, wishes: str = "", email: str | None = None, username: str | None = None, manual: bool = False) -> int:
        if not manual:
            email = None
        name, wishes, email = self._validate(name, wishes, email, manual)
        with self.tx() as db:
            s = self._open(db)
            self._admitted(db, actor)
            if manual:
                self._admin(db, actor)
            elif db.execute("SELECT 1 FROM participants WHERE generation=? AND telegram_id=?", (s["generation"], actor)).fetchone():
                raise GameError("Вы уже зарегистрированы")
            wave = db.execute("SELECT id FROM waves WHERE generation=? AND state='open'", (s["generation"],)).fetchone()
            cur = db.execute("INSERT INTO participants(generation,wave_id,telegram_id,username,name,wishes,email) VALUES (?,?,?,?,?,?,?)", (s["generation"], wave["id"], None if manual else actor, None if manual else username, name, wishes, email))
            return cur.lastrowid

    def list_participants(self, actor: int):
        with self.tx() as db:
            self._admin(db, actor)
            s = self._settings(db)
            return [dict(row) for row in db.execute("SELECT p.id,p.name,p.wishes,p.email,p.telegram_id,p.username,w.number wave,w.state,a.opened FROM participants p JOIN waves w ON w.id=p.wave_id LEFT JOIN assignments a ON a.giver=p.id WHERE p.generation=? ORDER BY w.number,p.id", (s["generation"],))]

    @staticmethod
    def _snapshot(db, wave_id):
        ids = [str(x[0]) for x in db.execute("SELECT id FROM participants WHERE wave_id=? ORDER BY id", (wave_id,))]
        return ids, hashlib.sha256(",".join(ids).encode()).hexdigest()

    def prepare_draw(self, actor: int):
        with self.tx() as db:
            self._admin(db, actor)
            s = self._open(db)
            wave = db.execute("SELECT * FROM waves WHERE generation=? AND state='open'", (s["generation"],)).fetchone()
            ids, digest = self._snapshot(db, wave["id"])
            names = [row[0] for row in db.execute("SELECT name FROM participants WHERE wave_id=? ORDER BY id", (wave["id"],))]
            if len(ids) < 2:
                raise GameError(f"В этой волне {len(ids)} участников. Нужно минимум 2")
            token = secrets.token_urlsafe(24)
            db.execute("INSERT INTO confirmations(token,kind,generation,wave_id,snapshot) VALUES(?,'draw',?,?,?)", (token, s["generation"], wave["id"], digest))
            return token, names

    @staticmethod
    def _enqueue(db, participant_id, kind, event_id, assignment_version=None, profile_version=None, body=None):
        p = db.execute("SELECT * FROM participants WHERE id=?", (participant_id,)).fetchone()
        if not p:
            return
        for channel, destination in (("telegram", p["telegram_id"]), ("email", p["email"])):
            if destination:
                db.execute("INSERT OR IGNORE INTO outbox(generation,participant_id,channel,kind,event_id,assignment_version,profile_version,body) VALUES(?,?,?,?,?,?,?,?)", (p["generation"], participant_id, channel, kind, event_id, assignment_version, profile_version, body))

    def confirm_draw(self, actor: int, token: str, mail_configured: bool):
        # SMTP availability does not change the draw; the outbox retries delivery.
        with self.tx() as db:
            self._admin(db, actor)
            s = self._open(db)
            c = db.execute("SELECT * FROM confirmations WHERE token=? AND kind='draw'", (token,)).fetchone()
            if not c or c["generation"] != s["generation"]:
                raise Stale("Подтверждение устарело")
            wave = db.execute("SELECT * FROM waves WHERE id=? AND state='open'", (c["wave_id"],)).fetchone()
            if not wave:
                raise Stale("Волна уже распределена")
            ids, digest = self._snapshot(db, wave["id"])
            if digest != c["snapshot"] or len(ids) < 2:
                raise Stale("Состав изменился. Подтвердите жеребьёвку заново")
            ids = [int(i) for i in ids]
            secrets.SystemRandom().shuffle(ids)
            for i, giver in enumerate(ids):
                recipient = ids[(i + 1) % len(ids)]
                db.execute("INSERT INTO assignments(giver,recipient,version) VALUES(?,?,1)", (giver, recipient))
                profile = db.execute("SELECT version FROM participants WHERE id=?", (recipient,)).fetchone()[0]
                self._enqueue(db, giver, "result", f"draw:{wave['id']}:{giver}", 1, profile)
            db.execute("UPDATE waves SET state='drawn' WHERE id=?", (wave["id"],))
            db.execute("INSERT INTO waves(generation,number,state) VALUES(?,?,'open')", (s["generation"], wave["number"] + 1))
            db.execute("DELETE FROM confirmations WHERE wave_id=?", (wave["id"],))

    def result(self, actor: int):
        with self.tx() as db:
            self._admitted(db, actor)
            s = self._settings(db)
            if s['state'] == 'deleted':
                raise GameError('Игра завершена')
            row = db.execute("SELECT r.name,r.wishes,r.username,a.revealed,a.opened,a.version FROM participants p JOIN assignments a ON a.giver=p.id JOIN participants r ON r.id=a.recipient WHERE p.generation=? AND p.telegram_id=?", (s["generation"], actor)).fetchone()
            return dict(row) if row else None

    def open_result(self, actor: int, version: int):
        with self.tx() as db:
            self._admitted(db, actor)
            s = self._settings(db)
            if s['state'] == 'deleted':
                raise Stale('Кнопка устарела')
            row = db.execute('SELECT a.giver,a.version FROM participants p JOIN assignments a ON a.giver=p.id WHERE p.generation=? AND p.telegram_id=?', (s['generation'],actor)).fetchone()
            if not row or row['version'] != version:
                raise Stale('Назначение изменилось. Откройте актуальную коробку из меню')
            db.execute('UPDATE assignments SET opened=1 WHERE giver=? AND version=?', (row['giver'],version))

    def edit(self, actor: int, participant_id: int, name: str, wishes: str, email: str | None, username: str | None = None):
        with self.tx() as db:
            s = self._settings(db)
            if s['state'] == 'deleted':
                raise GameError('Игра завершена')
            p = db.execute("SELECT * FROM participants WHERE id=? AND generation=?", (participant_id, s["generation"])).fetchone()
            if not p:
                raise GameError("Участник не найден")
            if p["telegram_id"] != actor:
                self._admin(db, actor)
                if p["telegram_id"] is not None:
                    raise Forbidden("Эту анкету меняет сам участник")
            else:
                email = p['email']
            name, wishes, email = self._validate(name, wishes, email, p["telegram_id"] is None)
            version = p["version"] + 1
            db.execute("UPDATE participants SET name=?,wishes=?,email=?,username=?,version=? WHERE id=?", (name, wishes, email, username if p["telegram_id"] else None, version, participant_id))
            a = db.execute("SELECT * FROM assignments WHERE recipient=?", (participant_id,)).fetchone()
            if a:
                self._enqueue(db, a["giver"], "profile", f"profile:{participant_id}:{version}", a["version"], version)
            if email and email != p["email"]:
                own = db.execute("SELECT a.version,r.version AS profile_version FROM assignments a JOIN participants r ON r.id=a.recipient WHERE a.giver=?", (participant_id,)).fetchone()
                if own:
                    db.execute("INSERT OR IGNORE INTO outbox(generation,participant_id,channel,kind,event_id,assignment_version,profile_version) VALUES(?,?,'email','result',?,?,?)", (s["generation"], participant_id, f"email:{participant_id}:{version}", own["version"], own["profile_version"]))

    def set_email(self, actor: int, participant_id: int, email: str | None, expected_version: int | None = None):
        with self.tx() as db:
            self._admin(db, actor)
            s = self._settings(db)
            if s['state'] == 'deleted':
                raise GameError('Игра завершена')
            p = db.execute('SELECT * FROM participants WHERE id=? AND generation=?', (participant_id,s['generation'])).fetchone()
            if not p or (expected_version is not None and p['version'] != expected_version):
                raise Stale('Анкета изменилась. Выберите участника заново')
            _, _, email = self._validate(p['name'],p['wishes'],email,p['telegram_id'] is None)
            if email == p['email']:
                return
            version = p['version'] + 1
            db.execute('UPDATE participants SET email=?,version=? WHERE id=?', (email,version,participant_id))
            a = db.execute('SELECT * FROM assignments WHERE recipient=?', (participant_id,)).fetchone()
            if a:
                self._enqueue(db,a['giver'],'profile',f'profile:{participant_id}:{version}',a['version'],version)
            if email:
                own = db.execute('SELECT a.version,r.version AS profile_version FROM assignments a JOIN participants r ON r.id=a.recipient WHERE a.giver=?', (participant_id,)).fetchone()
                if own:
                    db.execute("INSERT OR IGNORE INTO outbox(generation,participant_id,channel,kind,event_id,assignment_version,profile_version) VALUES(?,?,'email','result',?,?,?)", (s['generation'],participant_id,f'email:{participant_id}:{version}',own['version'],own['profile_version']))

    def remove(self, actor: int, participant_id: int):
        with self.tx() as db:
            s = self._settings(db)
            if s['state'] == 'deleted':
                raise GameError('Игра завершена')
            p = db.execute("SELECT p.*,w.state FROM participants p JOIN waves w ON w.id=p.wave_id WHERE p.id=? AND p.generation=?", (participant_id, s["generation"])).fetchone()
            if not p:
                raise GameError("Участник не найден")
            if p["state"] == "drawn" or p["telegram_id"] != actor:
                self._admin(db, actor)
            if p["state"] == "drawn":
                count = db.execute("SELECT count(*) FROM participants WHERE wave_id=?", (p["wave_id"],)).fetchone()[0]
                if count < 3:
                    raise GameError("В распределённой волне осталось два участника")
                before = db.execute("SELECT * FROM assignments WHERE recipient=?", (participant_id,)).fetchone()
                after = db.execute("SELECT * FROM assignments WHERE giver=?", (participant_id,)).fetchone()
                db.execute("DELETE FROM assignments WHERE giver IN (?,?)", (participant_id, before["giver"]))
                version = before["version"] + 1
                db.execute("INSERT INTO assignments(giver,recipient,version) VALUES(?,?,?)", (before["giver"], after["recipient"], version))
                profile = db.execute("SELECT version FROM participants WHERE id=?", (after["recipient"],)).fetchone()[0]
                self._enqueue(db, before["giver"], "changed", f"changed:{before['giver']}:{version}", version, profile)
            db.execute("DELETE FROM participants WHERE id=?", (participant_id,))

    def reveal(self, actor: int, participant_id: int, expected_recipient: int | None = None, expected_version: int | None = None, request_token: str | None = None):
        with self.tx() as db:
            s = self._settings(db)
            if s['state'] != 'finished':
                raise GameError('Раскрыть личность можно после обмена подарками')
            p = db.execute("SELECT * FROM participants WHERE id=? AND generation=?", (participant_id, s["generation"])).fetchone()
            if not p:
                raise GameError("Участник не найден")
            if p["telegram_id"] != actor:
                self._admin(db, actor)
                if p["telegram_id"] is not None:
                    raise Forbidden("Участник раскрывает себя самостоятельно")
            a = db.execute("SELECT * FROM assignments WHERE giver=?", (participant_id,)).fetchone()
            if not a:
                raise GameError("Жеребьёвка ещё не проведена")
            if expected_recipient is not None and (a['recipient'] != expected_recipient or a['version'] != expected_version):
                raise Stale('Назначение изменилось. Откройте меню заново')
            if request_token is not None and not db.execute("SELECT 1 FROM reveal_requests WHERE token=? AND giver=? AND recipient=? AND assignment_version=? AND status='pending'", (request_token,participant_id,a['recipient'],a['version'])).fetchone():
                raise Stale('Эта просьба уже не актуальна')
            if not a["revealed"]:
                db.execute("UPDATE assignments SET revealed=1 WHERE giver=?", (participant_id,))
                self._enqueue(db, a["recipient"], "reveal", f"reveal:{participant_id}:{a['version']}", a["version"], p["version"], str(participant_id))
            db.execute("UPDATE reveal_requests SET status='accepted' WHERE giver=? AND recipient=? AND assignment_version=? AND status='pending'", (participant_id,a['recipient'],a['version']))

    def finish(self, actor: int, generation: int):
        with self.tx() as db:
            self._admin(db, actor)
            s = self._open(db)
            if s["generation"] != generation:
                raise Stale("Подтверждение устарело")
            db.execute("UPDATE settings SET state='finished' WHERE id=1")

    def delete_game(self, actor: int, generation: int):
        with self.tx() as db:
            self._admin(db, actor)
            s = self._settings(db)
            if s['generation'] != generation or s['state'] == 'deleted':
                raise Stale('Подтверждение устарело')
            db.execute("DELETE FROM waves")
            db.execute("DELETE FROM confirmations")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                db.execute("DELETE FROM sessions")
            db.execute("UPDATE settings SET state='deleted' WHERE id=1")

    def reopen(self, actor: int, generation: int):
        with self.tx() as db:
            self._admin(db, actor)
            s = self._settings(db)
            if s["state"] != "deleted" or s["generation"] != generation:
                raise Stale("Кнопка устарела")
            db.execute("UPDATE settings SET state='open',generation=generation+1 WHERE id=1")
            db.execute("INSERT INTO waves(generation,number,state) VALUES(?,1,'open')", (generation + 1,))


SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY CHECK(id=1),invite TEXT NOT NULL,admin_id INTEGER,generation INTEGER NOT NULL,state TEXT NOT NULL CHECK(state IN ('open','finished','deleted')));
CREATE TABLE IF NOT EXISTS admitted(telegram_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS waves(id INTEGER PRIMARY KEY AUTOINCREMENT,generation INTEGER NOT NULL,number INTEGER NOT NULL,state TEXT NOT NULL CHECK(state IN ('open','drawn')),UNIQUE(generation,number));
CREATE UNIQUE INDEX IF NOT EXISTS one_open_wave ON waves(generation) WHERE state='open';
CREATE TABLE IF NOT EXISTS participants(id INTEGER PRIMARY KEY AUTOINCREMENT,generation INTEGER NOT NULL,wave_id INTEGER NOT NULL REFERENCES waves(id) ON DELETE CASCADE,telegram_id INTEGER,username TEXT,name TEXT NOT NULL,wishes TEXT NOT NULL,email TEXT,version INTEGER NOT NULL DEFAULT 1,UNIQUE(generation,telegram_id));
CREATE TABLE IF NOT EXISTS assignments(giver INTEGER PRIMARY KEY REFERENCES participants(id) ON DELETE CASCADE,recipient INTEGER NOT NULL UNIQUE REFERENCES participants(id) ON DELETE CASCADE,version INTEGER NOT NULL,revealed INTEGER NOT NULL DEFAULT 0,opened INTEGER NOT NULL DEFAULT 0 CHECK(opened IN (0,1)),CHECK(giver<>recipient));
CREATE TABLE IF NOT EXISTS confirmations(token TEXT PRIMARY KEY,kind TEXT NOT NULL,generation INTEGER NOT NULL,wave_id INTEGER NOT NULL REFERENCES waves(id) ON DELETE CASCADE,snapshot TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY AUTOINCREMENT,generation INTEGER NOT NULL,participant_id INTEGER NOT NULL REFERENCES participants(id) ON DELETE CASCADE,channel TEXT NOT NULL,kind TEXT NOT NULL,event_id TEXT NOT NULL,assignment_version INTEGER,profile_version INTEGER,body TEXT,status TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,next_attempt REAL NOT NULL DEFAULT 0,UNIQUE(event_id,channel));
CREATE TABLE IF NOT EXISTS reveal_requests(token TEXT PRIMARY KEY,giver INTEGER NOT NULL REFERENCES participants(id) ON DELETE CASCADE,recipient INTEGER NOT NULL REFERENCES participants(id) ON DELETE CASCADE,assignment_version INTEGER NOT NULL,status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','accepted','declined')),UNIQUE(giver,recipient,assignment_version));
"""
