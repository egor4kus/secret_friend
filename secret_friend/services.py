"""Application persistence and delivery preparation."""
from __future__ import annotations

import json
import time
import uuid
from .store import Forbidden, GameError, Stale


class Services:
    def __init__(self, store):
        self.store = store
        with store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS sessions(actor INTEGER PRIMARY KEY, generation INTEGER NOT NULL, data TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute("""CREATE TABLE IF NOT EXISTS dialog_tokens(
                token TEXT PRIMARY KEY, generation INTEGER NOT NULL,
                giver INTEGER NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
                recipient INTEGER NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
                assignment_version INTEGER NOT NULL, direction TEXT NOT NULL,
                UNIQUE(generation,giver,recipient,assignment_version,direction))""")

    def state(self, actor):
        with self.store.tx() as db:
            s = self.store._settings(db)
            self.store._admitted(db, actor)
            p = db.execute('SELECT p.*, w.state wave_state, w.number wave_number FROM participants p JOIN waves w ON w.id=p.wave_id WHERE p.generation=? AND p.telegram_id=?', (s['generation'], actor)).fetchone()
            wave = db.execute("SELECT number FROM waves WHERE generation=? AND state='open'", (s['generation'],)).fetchone()
            return dict(s), dict(p) if p else None, wave['number'] if wave else None

    def waiting_others(self, actor):
        with self.store.tx() as db:
            self.store._admitted(db, actor)
            return db.execute('''SELECT count(other.id) FROM participants own
                JOIN settings s ON s.generation=own.generation
                JOIN waves w ON w.id=own.wave_id
                LEFT JOIN participants other ON other.wave_id=own.wave_id AND other.id!=own.id
                WHERE own.telegram_id=? AND s.state='open' AND w.state='open' ''', (actor,)).fetchone()[0]

    def session(self, actor):
        with self.store.tx() as db:
            s = self.store._settings(db)
            row = db.execute('SELECT data FROM sessions WHERE actor=? AND generation=?', (actor, s['generation'])).fetchone()
            return json.loads(row['data']) if row else None

    def save_session(self, actor, data):
        with self.store.tx() as db:
            self.store._admitted(db, actor)
            generation = self.store._settings(db)['generation']
            if data is None:
                db.execute('DELETE FROM sessions WHERE actor=?', (actor,))
            else:
                db.execute('INSERT OR REPLACE INTO sessions(actor,generation,data) VALUES(?,?,?)', (actor, generation, json.dumps(data, ensure_ascii=False)))

    def username(self, actor, username):
        with self.store.tx() as db:
            s = self.store._settings(db)
            p = db.execute('SELECT * FROM participants WHERE telegram_id=? AND generation=?', (actor, s['generation'])).fetchone()
            if not p or p['username'] == username:
                return
            version = p['version'] + 1
            db.execute('UPDATE participants SET username=?,version=? WHERE id=?', (username, version, p['id']))
            a = db.execute('SELECT * FROM assignments WHERE recipient=?', (p['id'],)).fetchone()
            if a:
                self.store._enqueue(db, a['giver'], 'profile', f"profile:{p['id']}:{version}", a['version'], version)

    def participant(self, actor, pid):
        with self.store.tx() as db:
            self.store._admin(db, actor)
            s = self.store._settings(db)
            row = db.execute('SELECT p.*,w.state wave_state,w.number wave_number,a.version assignment_version FROM participants p JOIN waves w ON w.id=p.wave_id LEFT JOIN assignments a ON a.giver=p.id WHERE p.id=? AND p.generation=?', (pid,s['generation'])).fetchone()
            if not row:
                raise GameError('Участник не найден')
            return dict(row)

    def invite(self, actor):
        with self.store.tx() as db:
            self.store._admin(db, actor)
            return self.store._settings(db)['invite']

    def announce(self, actor, body):
        if not body or len(body) > 3000:
            raise GameError('Текст объявления должен содержать не более 3000 символов')
        with self.store.tx() as db:
            self.store._admin(db, actor)
            s = self.store._settings(db)
            if s['state'] == 'deleted':
                raise GameError('Игра завершена')
            event = 'announcement:' + uuid.uuid4().hex
            people = db.execute('SELECT id FROM participants WHERE generation=?', (s['generation'],)).fetchall()
            for person in people:
                self.store._enqueue(db, person['id'], 'announcement', event + ':' + str(person['id']), body=body)
            return len(people)

    def direct(self, actor, participant_id, expected_version, body):
        if not body or len(body) > 3000:
            raise GameError('Текст сообщения должен содержать не более 3000 символов')
        with self.store.tx() as db:
            self.store._admin(db, actor)
            s = self.store._settings(db)
            if s['state'] == 'deleted':
                raise GameError('Игра завершена')
            p = db.execute('SELECT * FROM participants WHERE id=? AND generation=?', (participant_id, s['generation'])).fetchone()
            if not p or p['version'] != expected_version:
                raise GameError('Данные получателя изменились. Выберите его и подтвердите отправку заново')
            self.store._enqueue(db, p['id'], 'direct', 'direct:' + uuid.uuid4().hex, body=body)

    def request_reveal(self, actor):
        with self.store.tx() as db:
            self.store._admitted(db, actor)
            s = self.store._settings(db)
            if s['state'] != 'finished':
                raise GameError('Попросить о раскрытии можно после обмена подарками')
            recipient = db.execute('SELECT id FROM participants WHERE generation=? AND telegram_id=?', (s['generation'],actor)).fetchone()
            if not recipient:
                raise GameError('Участник не найден')
            a = db.execute('SELECT * FROM assignments WHERE recipient=?', (recipient['id'],)).fetchone()
            if not a:
                raise GameError('Жеребьёвка вашей волны не проводилась')
            event = f"request-reveal:{a['giver']}:{a['version']}:{recipient['id']}"
            if db.execute('SELECT 1 FROM reveal_requests WHERE giver=? AND recipient=? AND assignment_version=?', (a['giver'],recipient['id'],a['version'])).fetchone():
                return False
            db.execute("INSERT INTO reveal_requests(token,giver,recipient,assignment_version) VALUES(?,?,?,?)", (uuid.uuid4().hex[:20],a['giver'],recipient['id'],a['version']))
            self.store._enqueue(db, a['giver'], 'reveal_request', event, a['version'], body=str(recipient['id']))
            return True

    def reveal_context(self, actor, participant_id, expected_version):
        with self.store.tx() as db:
            s = self.store._settings(db)
            if s['state'] != 'finished':
                raise GameError('Раскрыть личность можно после обмена подарками')
            p = db.execute('SELECT * FROM participants WHERE id=? AND generation=?', (participant_id,s['generation'])).fetchone()
            if not p:
                raise Stale('Кнопка устарела')
            if p['telegram_id'] != actor:
                self.store._admin(db,actor)
                if p['telegram_id'] is not None:
                    raise Forbidden('Участник раскрывает себя самостоятельно')
            a = db.execute('SELECT * FROM assignments WHERE giver=?', (participant_id,)).fetchone()
            if not a or a['version'] != expected_version:
                raise Stale('Назначение изменилось. Откройте меню заново')
            return {'giver':participant_id,'recipient':a['recipient'],'version':a['version']}

    def request_context(self, actor, token):
        with self.store.tx() as db:
            self.store._admitted(db,actor)
            s = self.store._settings(db)
            row = db.execute("""SELECT q.*,p.telegram_id,a.revealed FROM reveal_requests q
                JOIN participants p ON p.id=q.giver JOIN assignments a ON a.giver=q.giver
                AND a.recipient=q.recipient AND a.version=q.assignment_version
                WHERE q.token=? AND p.generation=?""", (token,s['generation'])).fetchone()
            if s['state'] != 'finished' or not row or row['telegram_id'] != actor or row['status'] != 'pending' or row['revealed']:
                raise Stale('Эта просьба уже не актуальна')
            return {'giver':row['giver'],'recipient':row['recipient'],'version':row['assignment_version'],'request_token':token}

    def pending_request(self, actor):
        with self.store.tx() as db:
            s = self.store._settings(db)
            if s['state'] != 'finished':
                return None
            row = db.execute("""SELECT q.token FROM reveal_requests q JOIN participants p ON p.id=q.giver
                JOIN assignments a ON a.giver=q.giver AND a.recipient=q.recipient AND a.version=q.assignment_version
                WHERE p.generation=? AND p.telegram_id=? AND q.status='pending' AND a.revealed=0""", (s['generation'],actor)).fetchone()
            return row['token'] if row else None

    def decline_reveal(self, actor, token):
        with self.store.tx() as db:
            self.store._admitted(db,actor)
            s = self.store._settings(db)
            row = db.execute("""SELECT q.*,p.telegram_id,a.revealed FROM reveal_requests q
                JOIN participants p ON p.id=q.giver JOIN assignments a ON a.giver=q.giver
                AND a.recipient=q.recipient AND a.version=q.assignment_version
                WHERE q.token=? AND p.generation=?""", (token,s['generation'])).fetchone()
            if s['state'] != 'finished' or not row or row['telegram_id'] != actor:
                raise Stale('Эта просьба уже не актуальна')
            if row['status'] == 'declined':
                return False
            if row['status'] != 'pending' or row['revealed']:
                raise Stale('Эта просьба уже не актуальна')
            db.execute("UPDATE reveal_requests SET status='declined' WHERE token=?", (token,))
            self.store._enqueue(db,row['recipient'],'reveal_declined',f"reveal-declined:{row['giver']}:{row['assignment_version']}:{row['recipient']}",row['assignment_version'],body=str(row['giver']))
            return True

    def _check_dialog(self, db, actor, context):
        s = self.store._settings(db)
        if s['state'] not in ('open', 'finished') or context['generation'] != s['generation']:
            raise Stale('Этот диалог больше недоступен')
        if context['direction'] not in ('to_recipient','to_giver'):
            raise Stale('Этот диалог больше недоступен')
        a = db.execute('SELECT * FROM assignments WHERE giver=? AND recipient=? AND version=?', (context['giver'],context['recipient'],context['assignment_version'])).fetchone()
        sender = context['giver'] if context['direction'] == 'to_recipient' else context['recipient']
        p = db.execute('SELECT telegram_id FROM participants WHERE id=? AND generation=?', (sender,s['generation'])).fetchone()
        if not a or not p or p['telegram_id'] != actor:
            raise Stale('Этот диалог больше недоступен')

    def dialog_context(self, actor, direction):
        if direction not in ('to_recipient','to_giver'):
            raise GameError('Выберите направление переписки')
        with self.store.tx() as db:
            self.store._admitted(db, actor)
            s = self.store._settings(db)
            p = db.execute('SELECT id FROM participants WHERE telegram_id=? AND generation=?', (actor,s['generation'])).fetchone()
            if not p:
                raise GameError('Сначала зарегистрируйтесь')
            column = 'giver' if direction == 'to_recipient' else 'recipient'
            a = db.execute(f'SELECT * FROM assignments WHERE {column}=?', (p['id'],)).fetchone()
            if not a:
                raise GameError('Жеребьёвка вашей волны не проводилась')
            context = {'generation':s['generation'],'giver':a['giver'],'recipient':a['recipient'],'assignment_version':a['version'],'direction':direction}
            self._check_dialog(db, actor, context)
            return context

    def reply_context(self, actor, token):
        with self.store.tx() as db:
            self.store._admitted(db, actor)
            row = db.execute('SELECT generation,giver,recipient,assignment_version,direction FROM dialog_tokens WHERE token=?', (token,)).fetchone()
            if not row:
                raise Stale('Этот диалог больше недоступен')
            context = dict(row)
            self._check_dialog(db, actor, context)
            return context

    def send_anonymous(self, actor, context, text):
        if not isinstance(text,str) or not text.strip() or len(text) > 3000:
            raise GameError('Сообщение должно содержать не более 3000 символов')
        with self.store.tx() as db:
            self.store._admitted(db, actor)
            self._check_dialog(db, actor, context)
            target = context['recipient'] if context['direction'] == 'to_recipient' else context['giver']
            reply_direction = 'to_giver' if context['direction'] == 'to_recipient' else 'to_recipient'
            token = uuid.uuid4().hex[:20]
            db.execute('INSERT OR IGNORE INTO dialog_tokens(token,generation,giver,recipient,assignment_version,direction) VALUES(?,?,?,?,?,?)', (token,context['generation'],context['giver'],context['recipient'],context['assignment_version'],reply_direction))
            token = db.execute('SELECT token FROM dialog_tokens WHERE generation=? AND giver=? AND recipient=? AND assignment_version=? AND direction=?', (context['generation'],context['giver'],context['recipient'],context['assignment_version'],reply_direction)).fetchone()[0]
            body = json.dumps({'giver':context['giver'],'recipient':context['recipient'],'direction':context['direction'],'text':text.strip(),'reply_token':token},ensure_ascii=False)
            self.store._enqueue(db, target, 'anonymous', 'anonymous:' + uuid.uuid4().hex, context['assignment_version'], body=body)

    def delivery_report(self, actor):
        with self.store.tx() as db:
            self.store._admin(db, actor)
            return [dict(row) for row in db.execute("SELECT p.name,o.channel,o.status,COUNT(*) n FROM outbox o JOIN participants p ON p.id=o.participant_id WHERE o.status IN ('failed','pending') AND o.kind NOT IN ('anonymous','reveal_request','reveal_declined') GROUP BY p.id,o.channel,o.status ORDER BY o.status,p.name")]

    def delivery_totals(self, actor):
        with self.store.tx() as db:
            self.store._admin(db, actor)
            rows = db.execute("SELECT channel,status,COUNT(*) n FROM outbox WHERE status IN ('pending','sent','failed') AND kind NOT IN ('anonymous','reveal_request','reveal_declined') GROUP BY channel,status").fetchall()
            return {(r['channel'],r['status']): r['n'] for r in rows}

    def retry_failed(self, actor):
        with self.store.tx() as db:
            self.store._admin(db, actor)
            cur = db.execute("UPDATE outbox SET status='pending',attempts=0,next_attempt=0 WHERE status='failed'")
            return cur.rowcount

    def retry_email_on_startup(self):
        with self.store.tx() as db:
            db.execute("UPDATE outbox SET next_attempt=0 WHERE channel='email' AND status='failed'")

    def next_delivery(self):
        """Prepare current message just before delivery; caller serializes all mutations."""
        with self.store.tx() as db:
            s = self.store._settings(db)
            row = db.execute("SELECT o.*,p.name,p.telegram_id,p.email FROM outbox o JOIN participants p ON p.id=o.participant_id WHERE (o.status='pending' OR (o.status='failed' AND o.channel='email')) AND o.next_attempt<=? AND (?<>'open' OR o.kind<>'reveal') ORDER BY o.id LIMIT 1", (time.time(), s['state'])).fetchone()
            if not row:
                return None
            job = dict(row)
            recipient = row['telegram_id'] if row['channel'] == 'telegram' else row['email']
            text = None
            if s['state'] in ('open', 'finished') and s['generation'] == row['generation'] and recipient:
                if row['kind'] in ('result', 'profile', 'changed'):
                    a = db.execute('SELECT a.version,a.opened,r.name,r.wishes,r.username,r.version profile_version FROM assignments a JOIN participants r ON r.id=a.recipient WHERE a.giver=?', (row['participant_id'],)).fetchone()
                    if a and a['version'] == row['assignment_version'] and a['profile_version'] == row['profile_version']:
                        if row['channel'] == 'telegram' and (not a['opened'] or row['kind'] == 'result'):
                            text = '🎁 Твой тайный друг определён! Нажми «Узнать», чтобы открыть коробку.' if row['kind'] == 'result' else '🎁 Данные или назначение изменились. Нажми «Узнать», чтобы открыть актуальную коробку.'
                            job['buttons'] = [[{'text':'Узнать','callback_data':f"{s['generation']}|learn|{a['version']}"}]]
                        else:
                            lead = {'result': 'Жеребьёвка проведена!', 'profile': 'Данные или назначение твоего тайного друга изменились. Актуальная карточка:', 'changed': 'Назначение изменилось. Актуальная карточка:'}[row['kind']]
                            text = lead + '\n\n' + result_card(a, finished=s['state']=='finished')
                elif row['kind'] == 'reveal':
                    giver = db.execute('SELECT p.name,a.version,a.revealed FROM participants p JOIN assignments a ON a.giver=p.id WHERE p.id=? AND a.recipient=?', (row['body'], row['participant_id'])).fetchone()
                    if giver and giver['version'] == row['assignment_version'] and giver['revealed']:
                        text = 'Твой даритель решил раскрыть свою личность: ' + giver['name']
                elif row['kind'] == 'reveal_request' and s['state'] == 'finished':
                    a = db.execute("SELECT a.version,q.token,q.status FROM assignments a JOIN reveal_requests q ON q.giver=a.giver AND q.recipient=a.recipient AND q.assignment_version=a.version WHERE a.giver=? AND a.recipient=?", (row['participant_id'], row['body'])).fetchone()
                    if a and a['version'] == row['assignment_version'] and a['status'] == 'pending':
                        text = 'Твой получатель просит тебя раскрыть свою личность. Решение остаётся за тобой.'
                        if row['channel'] == 'telegram':
                            job['buttons'] = [[{'text': 'Раскрыть', 'callback_data': f"{s['generation']}|reveal_accept|{a['token']}"}, {'text':'Не раскрывать','callback_data':f"{s['generation']}|reveal_decline|{a['token']}"}]]
                        elif not row['telegram_id']:
                            text += '\n\nРаскрыть личность через ответ на это письмо нельзя.'
                elif row['kind'] == 'reveal_declined' and s['state'] == 'finished':
                    a = db.execute("SELECT a.version,a.revealed FROM assignments a JOIN reveal_requests q ON q.giver=a.giver AND q.recipient=a.recipient AND q.assignment_version=a.version WHERE a.giver=? AND a.recipient=? AND q.status='declined'", (row['body'],row['participant_id'])).fetchone()
                    if a and a['version'] == row['assignment_version'] and not a['revealed']:
                        text = 'Твой даритель решил не раскрывать свою личность.'
                elif row['kind'] == 'announcement':
                    text = 'Сообщение организатора всем участникам:\n\n' + row['body']
                elif row['kind'] == 'direct':
                    text = 'Личное сообщение от организатора:\n\n' + row['body']
                elif row['kind'] == 'anonymous':
                    try:
                        payload = json.loads(row['body'])
                        a = db.execute('SELECT version FROM assignments WHERE giver=? AND recipient=?', (payload['giver'],payload['recipient'])).fetchone()
                        target = payload['recipient'] if payload['direction'] == 'to_recipient' else payload['giver'] if payload['direction'] == 'to_giver' else None
                        if a and a['version'] == row['assignment_version'] and target == row['participant_id']:
                            lead = 'Сообщение от твоего тайного дарителя:' if payload['direction'] == 'to_recipient' else 'Сообщение от того, кому ты даришь подарок:'
                            text = lead + '\n\n' + payload['text']
                            if row['channel'] == 'telegram':
                                job['buttons'] = [[{'text':'Ответить','callback_data':f"{s['generation']}|chat_reply|{payload['reply_token']}"}]]
                            else:
                                text += '\n\nОтвет на это письмо не будет доставлен собеседнику.'
                                if row['telegram_id']:
                                    text += ' Для ответа открой бота в Telegram.'
                    except (ValueError,TypeError,KeyError):
                        pass
            if not text:
                db.execute("UPDATE outbox SET status='obsolete' WHERE id=?", (row['id'],))
                return {'obsolete': True}
            job.update(destination=recipient, text=text)
            return job

    def complete_delivery(self, job, success, permanent=False):
        with self.store.tx() as db:
            if success:
                db.execute("UPDATE outbox SET status='sent' WHERE id=? AND status IN ('pending','failed')", (job['id'],))
            else:
                attempts = job['attempts'] + 1
                status = 'failed' if permanent or attempts >= 5 or job['status'] == 'failed' else 'pending'
                delay = min(60 * 2**min(attempts-1, 6), 3600)
                db.execute("UPDATE outbox SET status=?, attempts=?, next_attempt=? WHERE id=? AND status IN ('pending','failed')", (status, attempts, time.time() + delay, job['id']))

    def recovery_state(self):
        with self.store.tx() as db:
            rows = db.execute("SELECT key,value FROM meta WHERE key IN ('recovery_required','skip_pending_updates')").fetchall()
            return {row['key']: row['value'] for row in rows}

    def skip_updates_complete(self, offset):
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('offset',?)", (str(offset),))
            db.execute("DELETE FROM meta WHERE key='skip_pending_updates'")

    def offset(self):
        with self.store.tx() as db:
            row = db.execute("SELECT value FROM meta WHERE key='offset'").fetchone()
            return int(row['value']) if row else 0

    def save_offset(self, value):
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('offset',?)", (str(value),))


def result_card(p, finished=False):
    text = ('Ты дарил подарок: ' if finished else 'Ты даришь подарок: ') + p['name']
    if not finished:
        text += '\nПожелания: ' + (p['wishes'] or 'не указаны')
    if p['username']:
        text += '\nTelegram: @' + p['username'].lstrip('@')
    return text
