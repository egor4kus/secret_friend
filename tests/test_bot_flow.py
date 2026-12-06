import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from secret_friend.bot import Bot
from secret_friend.delivery import deliver
from secret_friend.services import Services
from secret_friend.store import GameError, Store
from secret_friend.telegram import TelegramError


class FakeTelegram:
    def __init__(self):
        self.messages = []
        self.documents = []
        self.fail_for = set()
    def send(self, actor, text, buttons=None):
        if actor in self.fail_for:
            raise TelegramError(403)
        self.messages.append((actor, text, buttons))
    def call(self, *args, **kwargs):
        return True
    def document(self, actor, content):
        self.documents.append((actor, content))


class FlowHelpers:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name)/'db.sqlite', 'organizer', 'a'*32)
        self.service = Services(self.store)
        self.telegram = FakeTelegram()
        self.config = SimpleNamespace(welcome='Правила игры', mail_configured=False)
        self.bot = Bot(self.store, self.service, self.telegram, self.config, 'test_bot')
        self.start(1, 'organizer')

    def start(self, actor, username='user'):
        self.msg(actor, '/start ' + 'a'*32, username)

    def msg(self, actor, text, username='user'):
        self.bot.process({'message':{'chat':{'id':actor,'type':'private'},'from':{'id':actor,'username':username},'text':text}})

    def click(self, actor, action, arg=None, username='user'):
        for chat, text, rows in reversed(self.telegram.messages):
            if chat != actor or not rows: continue
            for row in rows:
                for b in row:
                    parts = b['callback_data'].split('|')
                    if parts[1] == action and (arg is None or parts[2] == arg):
                        self.bot.process({'callback_query':{'id':'callback','from':{'id':actor,'username':username},'message':{'chat':{'id':actor,'type':'private'}},'data':b['callback_data']}})
                        return b['callback_data']
        self.fail('No button ' + action)

    def register(self, actor):
        self.start(actor)
        self.click(actor, 'register')
        self.msg(actor, f'Имя {actor}')
        self.click(actor, 'skip')
        self.click(actor, 'wizard_save')


class FlowTests(FlowHelpers, unittest.TestCase):
    def test_waiting_count_tracks_other_confirmed_participants_in_same_wave(self):
        label = 'Других людей, ожидающих жеребьёвку вместе с тобой: '
        self.register(2)
        self.assertIn(label + '0', self.telegram.messages[-1][1])
        self.start(3)
        self.click(3, 'register')
        self.msg(3, 'Черновик')
        self.msg(2, '/start')
        self.assertIn(label + '0', self.telegram.messages[-1][1])
        manual = self.store.register(1, 'Без Telegram', email='friend@example.test', manual=True)
        self.msg(2, '/start')
        self.assertIn(label + '1', self.telegram.messages[-1][1])
        self.store.remove(1, manual)
        self.msg(2, '/start')
        self.assertIn(label + '0', self.telegram.messages[-1][1])
        self.click(3, 'skip')
        self.click(3, 'wizard_save')
        self.msg(2, '/start')
        self.assertIn(label + '1', self.telegram.messages[-1][1])
        self.store.confirm_draw(1, self.store.prepare_draw(1)[0], False)
        self.msg(2, '/start')
        self.assertNotIn(label, self.telegram.messages[-1][1])
        self.register(4)
        self.assertIn(label + '0', self.telegram.messages[-1][1])
        self.store.register(1, 'Новый участник', email='late@example.test', manual=True)
        self.msg(4, '/start')
        self.assertIn(label + '1', self.telegram.messages[-1][1])
        self.store.finish(1, 1)
        self.msg(4, '/start')
        self.assertNotIn(label, self.telegram.messages[-1][1])

    def test_registration_draw_delivery_reveal_and_reset(self):
        for actor in (2,3,4): self.register(actor)
        self.click(1,'admin',username='organizer')
        self.click(1,'draw',username='organizer')
        self.click(1,'yes',username='organizer')
        self.assertEqual(len(self.store.list_participants(1)),3)
        while deliver(self.service,self.telegram,self.config): pass
        for actor in (2,3,4):
            results = [(text,buttons) for chat,text,buttons in self.telegram.messages if chat==actor and 'тайный друг определён' in text]
            self.assertEqual(len(results),1)
            self.assertNotIn('Ты даришь подарок:',results[0][0])
            self.assertTrue(any(button['text']=='Узнать' for row in results[0][1] for button in row))
        self.click(1,'confirm_finish',username='organizer')
        self.click(1,'yes',username='organizer')
        self.assertEqual(self.service.state(1)[0]['state'],'finished')
        self.assertEqual(len(self.store.list_participants(1)),3)
        self.assertIsNone(self.service.next_delivery())
        self.msg(2,'/start')
        self.click(2,'reveal')
        self.click(2,'yes')
        self.assertIn((2, 'Уведомление отправлено', None), self.telegram.messages)
        while deliver(self.service,self.telegram,self.config): pass
        reveals = [(chat,text) for chat,text,_ in self.telegram.messages if 'решил раскрыть' in text]
        self.assertEqual(len(reveals),1)
        self.assertNotEqual(reveals[0][0],2)
        self.click(1,'admin',username='organizer')
        self.click(1,'confirm_delete',username='organizer')
        self.click(1,'yes',username='organizer')
        self.assertEqual(self.service.state(1)[0]['state'],'deleted')
        self.click(1,'admin',username='organizer')
        self.click(1,'confirm_open',username='organizer')
        self.click(1,'yes',username='organizer')
        self.assertEqual(self.service.state(1)[0]['generation'],2)

    def test_old_confirmation_and_admin_button_do_not_apply(self):
        self.start(2)
        self.click(2,'register')
        self.msg(2,'Первый участник')
        self.click(2,'skip')
        old = self.click(2,'wizard_save')
        self.store.remove(2, self.service.state(2)[1]['id'])
        self.click(2,'register')
        self.msg(2,'Второй участник'); self.click(2,'skip')
        self.bot.process({'callback_query':{'id':'c','from':{'id':2,'username':'user'},'message':{'chat':{'id':2,'type':'private'}},'data':old}})
        self.assertIsNone(self.service.state(2)[1])
        generation = self.service.state(2)[0]['generation']
        self.bot.process({'callback_query':{'id':'c','from':{'id':2,'username':'user'},'message':{'chat':{'id':2,'type':'private'}},'data':f'{generation}|draw|'}})
        self.assertIsNone(self.service.state(2)[1])

    def test_stale_delivery_after_recipient_update(self):
        for actor in (2,3,4): self.register(actor)
        self.click(1,'admin',username='organizer')
        self.click(1,'draw',username='organizer'); self.click(1,'yes',username='organizer')
        recipient = self.service.state(2)[1]
        self.store.edit(2,recipient['id'],'Обновлённое имя','Книга',None,'user')
        while deliver(self.service,self.telegram,self.config): pass
        texts = [text for _,text,_ in self.telegram.messages if 'тайный друг определён' in text or 'открыть актуальную коробку' in text]
        self.assertEqual(len(texts),3)
        self.assertNotIn('Обновлённое имя', '\n'.join(texts))
        self.assertNotIn('Имя 2', '\n'.join(texts))

    def test_delivery_failure_and_retry_do_not_redraw(self):
        for actor in (2,3,4): self.register(actor)
        self.click(1,'admin',username='organizer')
        self.click(1,'draw',username='organizer'); self.click(1,'yes',username='organizer')
        before = self.store.result(2)
        self.telegram.fail_for.add(2)
        while deliver(self.service,self.telegram,self.config): pass
        report = self.service.delivery_report(1)
        self.assertTrue(any(x['status']=='failed' for x in report))
        self.assertEqual(self.service.delivery_totals(1).get(('telegram','sent')), 2)
        self.assertEqual(self.service.delivery_totals(1).get(('telegram','failed')), 1)
        self.telegram.fail_for.clear()
        self.assertEqual(self.service.retry_failed(1),1)
        while deliver(self.service,self.telegram,self.config): pass
        self.assertEqual(self.store.result(2),before)
        self.assertFalse(self.service.delivery_report(1))


class MailAndQueueTests(FlowHelpers, unittest.TestCase):
    def test_mail_and_telegram_are_independent(self):
        self.config = SimpleNamespace(welcome='Правила', mail_configured=True, smtp_from='sender@example.test', smtp_host='smtp.example.test', smtp_port=587, smtp_user='test', smtp_password='test', smtp_mode='starttls')
        self.bot.config = self.config
        self.start(2)
        self.store.set_email(1,self.store.register(2,'Имя 2'),'two@example.test')
        for actor in (3,4): self.register(actor)
        self.click(1,'admin',username='organizer'); self.click(1,'draw',username='organizer'); self.click(1,'yes',username='organizer')
        sent = []
        class FakeSMTP:
            def __init__(self,*args,**kwargs): pass
            def ehlo(self): pass
            def starttls(self,context): pass
            def login(self,*args): pass
            def send_message(self,msg): sent.append(msg)
            def __enter__(self): return self
            def __exit__(self,*args): pass
        self.telegram.fail_for.add(2)
        with patch('secret_friend.delivery.smtplib.SMTP',FakeSMTP):
            while deliver(self.service,self.telegram,self.config): pass
        self.assertEqual(len(sent),1)
        self.assertEqual(sent[0]['To'],'two@example.test')
        self.assertIn('Ты даришь подарок:',sent[0].get_content())
        self.assertTrue(any(x['channel']=='telegram' and x['status']=='failed' for x in self.service.delivery_report(1)))

    def test_announcement_once_and_export_without_assignments(self):
        for actor in (2,3,4): self.register(actor)
        self.click(1,'admin',username='organizer')
        self.click(1,'announce',username='organizer')
        self.msg(1,'Встречаемся в субботу',username='organizer')
        data = self.click(1,'send_announcement',username='organizer')
        self.assertIn((1, 'Объявление отправлено участникам: 3', None), self.telegram.messages)
        self.bot.process({'callback_query':{'id':'c','from':{'id':1,'username':'organizer'},'message':{'chat':{'id':1,'type':'private'}},'data':data}})
        while deliver(self.service,self.telegram,self.config): pass
        self.assertEqual(sum('Сообщение организатора всем участникам:' in t for _,t,_ in self.telegram.messages),3)
        self.click(1,'people','0',username='organizer')
        self.click(1,'export',username='organizer')
        contents = self.telegram.documents[-1][1].decode('utf-8-sig')
        self.assertIn('Имя 2',contents)
        self.assertNotIn('получатель',contents)
        self.assertNotIn('даритель',contents)

    def test_changed_address_receives_current_result(self):
        for actor in (2,3,4): self.register(actor)
        self.click(1,'admin',username='organizer'); self.click(1,'draw',username='organizer'); self.click(1,'yes',username='organizer')
        while deliver(self.service,self.telegram,self.config): pass
        p = self.service.state(2)[1]
        self.store.set_email(1,p['id'],'new@example.test')
        job = self.service.next_delivery()
        while job and job.get('channel') != 'email':
            if not job.get('obsolete'): self.service.complete_delivery(job, True)
            job = self.service.next_delivery()
        self.assertEqual(job['channel'],'email')
        self.assertEqual(job['destination'],'new@example.test')
        self.assertIn('Ты даришь подарок:',job['text'])

class AnnouncementChannelTests(FlowHelpers, unittest.TestCase):
    def prepare_announcement(self):
        self.start(2)
        self.store.set_email(1,self.store.register(2, 'Имя 2'),'recipient@example.test')
        self.store.register(1, 'Без Telegram', email='manual@example.test', manual=True)
        self.click(1,'admin',username='organizer')
        self.click(1,'announce',username='organizer')
        self.msg(1,'Тестовое объявление',username='organizer')
        self.click(1,'send_announcement',username='organizer')

    def test_missing_smtp_does_not_block_telegram(self):
        self.prepare_announcement()
        while deliver(self.service,self.telegram,self.config): pass
        self.assertTrue(any(chat == 2 and 'Тестовое объявление' in text for chat,text,_ in self.telegram.messages))
        errors = self.service.delivery_report(1)
        self.assertEqual(sum(r['n'] for r in errors if r['channel']=='email' and r['status']=='failed'), 2)
        self.assertFalse(any(r['channel']=='telegram' for r in errors))

    def test_smtp_failure_does_not_block_telegram(self):
        self.config = SimpleNamespace(welcome='Правила', mail_configured=True, smtp_from='sender@example.test', smtp_host='smtp.example.test', smtp_port=587, smtp_user='test', smtp_password='test', smtp_mode='starttls')
        self.bot.config = self.config
        self.prepare_announcement()
        with patch('secret_friend.delivery.smtplib.SMTP', side_effect=OSError('unavailable')):
            while deliver(self.service,self.telegram,self.config): pass
        self.assertTrue(any(chat == 2 and 'Тестовое объявление' in text for chat,text,_ in self.telegram.messages))
        report = self.service.delivery_report(1)
        self.assertEqual(sum(r['n'] for r in report if r['channel']=='email' and r['status']=='pending'), 2)
        self.assertFalse(any(r['channel']=='telegram' for r in report))

    def test_export_contains_only_name_and_wave(self):
        self.start(2)
        pid=self.store.register(2, '=Формула', 'личные пожелания', username='someuser'); self.store.set_email(1,pid,'recipient@example.test')
        self.click(1,'admin',username='organizer')
        self.click(1,'people','0',username='organizer')
        self.click(1,'export',username='organizer')
        import csv, io
        data = list(csv.reader(io.StringIO(self.telegram.documents[-1][1].decode('utf-8-sig'))))
        self.assertEqual(data, [['Имя и фамилия','Волна','Почта','Нажал «Узнать»'],["'=Формула",'1','recipient@example.test','—']])

class LifecycleSafetyTests(FlowHelpers, unittest.TestCase):
    def test_finish_preserves_drawn_and_waiting_and_rejects_stale_actions(self):
        for actor in (2,3,4): self.register(actor)
        self.click(1,'admin',username='organizer')
        self.click(1,'draw',username='organizer')
        self.click(1,'yes',username='organizer')
        self.register(5)
        _, person, _ = self.service.state(2)
        generation = self.service.state(1)[0]['generation']
        result_before = self.store.result(2)
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(self.store.path)) as db:
            jobs_before = db.execute('SELECT count(*) FROM outbox').fetchone()[0]
        self.store.finish(1,generation)
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM outbox').fetchone()[0], jobs_before)
        self.assertEqual(len(self.store.list_participants(1)),4)
        self.assertEqual(self.store.result(2),result_before)
        for actor,action in ((5,'register'),(1,'draw')):
            self.bot.process({'callback_query':{'id':'c','from':{'id':actor,'username':'organizer' if actor==1 else 'user'},'message':{'chat':{'id':actor,'type':'private'}},'data':f'{generation}|{action}|'}})
        self.assertEqual(len(self.store.list_participants(1)),4)
        self.assertEqual(self.store.result(2),result_before)

    def test_stale_reveal_button_before_finish_has_no_effect(self):
        for actor in (2,3,4): self.register(actor)
        self.click(1,'admin',username='organizer'); self.click(1,'draw',username='organizer'); self.click(1,'yes',username='organizer')
        person=self.service.state(2)[1]
        generation=self.service.state(2)[0]['generation']
        self.bot.process({'callback_query':{'id':'c','from':{'id':2,'username':'user'},'message':{'chat':{'id':2,'type':'private'}},'data':f"{generation}|reveal|{person['id']}"}})
        self.assertEqual(self.store.result(2)['revealed'],0)
        self.assertIsNone(self.service.session(2))

class MailRecoveryTests(FlowHelpers, unittest.TestCase):
    def test_draw_without_smtp_recovers_mail_after_configuration(self):
        self.start(2)
        self.store.set_email(1,self.store.register(2,'Имя 2'),'recipient@example.test')
        for actor in (3,4): self.register(actor)
        self.click(1,'admin',username='organizer')
        self.click(1,'draw',username='organizer')
        self.click(1,'yes',username='organizer')
        before=self.store.result(2)
        while deliver(self.service,self.telegram,self.config): pass
        self.assertEqual(self.service.delivery_totals(1).get(('email','failed')),1)
        self.config=SimpleNamespace(welcome='Правила',mail_configured=True,smtp_from='sender@example.test',smtp_host='smtp.example.test',smtp_port=587,smtp_user='test',smtp_password='test',smtp_mode='starttls')
        sent=[]
        class FakeSMTP:
            def __init__(self,*args,**kwargs): pass
            def ehlo(self): pass
            def starttls(self,context): pass
            def login(self,*args): pass
            def send_message(self,msg): sent.append(msg)
            def __enter__(self): return self
            def __exit__(self,*args): pass
        self.service.retry_email_on_startup()
        with patch('secret_friend.delivery.smtplib.SMTP',FakeSMTP):
            while deliver(self.service,self.telegram,self.config): pass
        self.assertEqual(len(sent),1)
        self.assertEqual(sent[0]['To'],'recipient@example.test')
        self.assertEqual(self.store.result(2),before)
        self.assertFalse(self.service.delivery_report(1))

class DirectAndRevealRequestTests(FlowHelpers, unittest.TestCase):
    def test_request_goes_to_own_giver_once_without_revealing_identity(self):
        for actor in (2,3,4): self.register(actor)
        self.click(1,'admin',username='organizer'); self.click(1,'draw',username='organizer'); self.click(1,'yes',username='organizer')
        recipient=self.service.state(2)[1]
        with self.store.tx() as db:
            assignment=db.execute('SELECT * FROM assignments WHERE recipient=?',(recipient['id'],)).fetchone()
            giver=db.execute('SELECT * FROM participants WHERE id=?',(assignment['giver'],)).fetchone()
        from secret_friend.store import GameError
        with self.assertRaises(GameError): self.service.request_reveal(2)
        while deliver(self.service,self.telegram,self.config): pass
        self.store.finish(1,1)
        self.msg(2,'/start')
        self.click(2,'request_reveal')
        self.click(2,'yes')
        self.assertIn((2, 'Просьба отправлена', None), self.telegram.messages)
        self.assertFalse(self.service.request_reveal(2))
        job=self.service.next_delivery()
        self.assertEqual(job['kind'],'reveal_request')
        self.assertEqual(job['participant_id'],giver['id'])
        self.assertNotIn(giver['name'],job['text'])
        self.assertIn('Решение остаётся за тобой',job['text'])
        self.assertFalse(job['text'].endswith('.'))
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT revealed FROM assignments WHERE giver=?',(giver['id'],)).fetchone()[0],0)
        self.assertIn('|reveal_accept|',job['buttons'][0][0]['callback_data'])

    def test_request_reaches_manual_giver_via_email(self):
        manual=self.store.register(1,'Без Telegram',email='manual@example.test',manual=True)
        for actor in (2,3): self.register(actor)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        with self.store.tx() as db:
            recipient=db.execute('SELECT p.telegram_id FROM assignments a JOIN participants p ON p.id=a.recipient WHERE a.giver=?',(manual,)).fetchone()[0]
        while deliver(self.service,self.telegram,self.config): pass
        self.store.finish(1,1)
        self.assertTrue(self.service.request_reveal(recipient))
        job=self.service.next_delivery()
        self.assertEqual((job['kind'],job['channel'],job['participant_id']),('reveal_request','email',manual))
        self.assertNotIn('buttons',job)

    def test_direct_message_confirms_target_and_uses_both_channels(self):
        self.start(2)
        participant=self.store.register(2,'Имя 2','секретное пожелание')
        self.store.set_email(1,participant,'recipient@example.test')
        self.click(1,'admin',username='organizer'); self.click(1,'people','0',username='organizer')
        self.click(1,'person',str(participant),username='organizer'); self.click(1,'direct',str(participant),username='organizer')
        self.msg(1,'Текст для участника.',username='organizer')
        self.assertTrue(any(chat==1 and 'Имя 2' in text and 'Текст для участника' in text for chat,text,_ in self.telegram.messages))
        old=self.click(1,'send_direct',username='organizer')
        self.assertIn((1, 'Сообщение отправлено', None), self.telegram.messages)
        self.bot.process({'callback_query':{'id':'c','from':{'id':1,'username':'organizer'},'message':{'chat':{'id':1,'type':'private'}},'data':old}})
        while deliver(self.service,self.telegram,self.config): pass
        self.assertEqual(sum(chat==2 and text.endswith('Текст для участника.') for chat,text,_ in self.telegram.messages),1)
        report=self.service.delivery_report(1)
        self.assertEqual(sum(r['n'] for r in report if r['channel']=='email' and r['status']=='failed'),1)
        self.assertTrue(all('пожелание' not in text for chat,text,_ in self.telegram.messages if chat==1))

    def test_direct_does_not_send_if_target_changed_after_preview(self):
        self.start(2)
        pid=self.store.register(2,'Имя 2')
        p=self.service.participant(1,pid)
        self.store.edit(2,pid,'Новое имя','',None,'user')
        from secret_friend.store import GameError, Forbidden
        with self.assertRaises(GameError): self.service.direct(1,pid,p['version'],'Сообщение')
        with self.assertRaises(Forbidden): self.service.direct(2,pid,p['version'],'Сообщение')
        self.assertIsNone(self.service.next_delivery())

class FinishedReassignmentTests(FlowHelpers, unittest.TestCase):
    def test_reassignment_does_not_transfer_old_reveal_or_request(self):
        for actor in (2,3,4,5): self.register(actor)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        while deliver(self.service,self.telegram,self.config): pass
        giver=self.service.state(2)[1]
        with self.store.tx() as db:
            old_recipient=db.execute('SELECT p.* FROM assignments a JOIN participants p ON p.id=a.recipient WHERE a.giver=?',(giver['id'],)).fetchone()
        self.store.finish(1,1)
        self.store.reveal(2,giver['id'])
        self.assertTrue(self.service.request_reveal(old_recipient['telegram_id']))
        self.store.remove(1,old_recipient['id'])
        result=self.store.result(2)
        self.assertEqual(result['revealed'],0)
        with self.store.tx() as db:
            new_recipient=db.execute('SELECT p.* FROM assignments a JOIN participants p ON p.id=a.recipient WHERE a.giver=?',(giver['id'],)).fetchone()
        self.assertNotEqual(new_recipient['id'],old_recipient['id'])
        self.assertTrue(self.service.request_reveal(new_recipient['telegram_id']))
        requests=[]; reveals=[]
        while True:
            job=self.service.next_delivery()
            if not job: break
            if job.get('obsolete'): continue
            if job['kind']=='reveal_request': requests.append(job)
            if job['kind']=='reveal': reveals.append(job)
            self.service.complete_delivery(job,True)
        self.assertFalse(reveals)
        self.assertEqual(len(requests),1)
        self.assertEqual(requests[0]['participant_id'],giver['id'])

    def test_profile_editing_stops_after_finish_and_email_remains_available(self):
        self.register(2)
        manual = self.store.register(1, 'Без Telegram', email='before@example.test', manual=True)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        person=self.service.state(2)[1]
        self.bot.home(2)
        self.click(2,'edit',str(person['id']))
        self.click(2,'field','name')
        self.msg(2,'Новое имя')
        session = self.service.session(2)
        old_save = '1|wizard_save|' + session['nonce']
        self.store.finish(1,1)
        self.bot.home(2)
        buttons = [b['callback_data'].split('|')[1] for row in self.telegram.messages[-1][2] for b in row]
        self.assertNotIn('edit', buttons)
        self.assertNotIn('resume', buttons)
        self.bot.person(1,manual)
        actions = [b['callback_data'].split('|')[1] for row in self.telegram.messages[-1][2] for b in row]
        self.assertNotIn('edit', actions)
        self.assertIn('admin_email', actions)
        self.bot.process({'callback_query':{'id':'c','from':{'id':2,'username':'user'},'message':{'chat':{'id':2,'type':'private'}},'data':old_save}})
        self.assertEqual(self.service.state(2)[1]['name'], 'Имя 2')
        self.assertIsNone(self.service.session(2))
        for actor, pid, email in ((2,person['id'],None),(1,manual,'before@example.test')):
            self.bot.process({'callback_query':{'id':'c','from':{'id':actor,'username':'organizer' if actor==1 else 'user'},'message':{'chat':{'id':actor,'type':'private'}},'data':f'1|edit|{pid}'}})
            self.assertIsNone(self.service.session(actor))
            with self.assertRaises(GameError):
                self.store.edit(actor,pid,'Новое имя','Книги',email,'user')
        self.bot.person(1,manual)
        self.click(1,'admin_email',str(manual),username='organizer')
        self.msg(1,'after@example.test',username='organizer')
        self.click(1,'email_save',username='organizer')
        self.assertEqual(self.service.participant(1,manual)['email'],'after@example.test')

    def test_editing_text_started_before_finish_is_discarded(self):
        self.register(2)
        person = self.service.state(2)[1]
        self.bot.home(2)
        self.click(2,'edit',str(person['id']))
        self.click(2,'field','name')
        self.store.finish(1,1)
        self.msg(2,'Новое имя')
        self.assertEqual(self.service.state(2)[1]['name'],'Имя 2')
        self.assertIsNone(self.service.session(2))

class RequestedDeliveryTests(FlowHelpers, unittest.TestCase):
    def test_reveal_request_goes_to_both_giver_channels_once(self):
        self.start(2); self.store.register(2,'Имя 2')
        self.start(3); giver=self.store.register(3,'Имя 3'); self.store.set_email(1,giver,'giver@example.test')
        self.start(4); self.store.register(4,'Имя 4')
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        with self.store.tx() as db:
            recipient=db.execute('SELECT p.telegram_id FROM assignments a JOIN participants p ON p.id=a.recipient WHERE a.giver=?',(giver,)).fetchone()[0]
        while deliver(self.service,self.telegram,self.config): pass
        self.store.finish(1,1)
        self.assertTrue(self.service.request_reveal(recipient))
        self.assertFalse(self.service.request_reveal(recipient))
        a=self.service.next_delivery(); self.service.complete_delivery(a,True)
        b=self.service.next_delivery()
        self.assertEqual({a['channel'],b['channel']},{'telegram','email'})
        self.assertTrue(all(j['participant_id']==giver and j['kind']=='reveal_request' for j in (a,b)))
        self.assertTrue(all('Решение остаётся за тобой' in j['text'] for j in (a,b)))
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT revealed FROM assignments WHERE giver=?',(giver,)).fetchone()[0],0)

    def test_failed_email_is_retried_automatically_after_temporary_error(self):
        self.start(2); self.store.set_email(1,self.store.register(2,'Имя 2'),'recipient@example.test')
        self.service.announce(1,'Объявление')
        while deliver(self.service,self.telegram,self.config): pass
        self.assertEqual(self.service.delivery_totals(1).get(('email','failed')),1)
        with self.store.tx() as db:
            db.execute("UPDATE outbox SET next_attempt=0 WHERE channel='email'")
        self.config=SimpleNamespace(welcome='Правила',mail_configured=True,smtp_from='sender@example.test',smtp_host='smtp.example.test',smtp_port=587,smtp_user='test',smtp_password='test',smtp_mode='starttls')
        delivered=[]
        class FakeSMTP:
            def __init__(self,*args,**kwargs): pass
            def ehlo(self): pass
            def starttls(self,context): pass
            def login(self,*args): pass
            def send_message(self,msg): delivered.append(msg)
            def __enter__(self): return self
            def __exit__(self,*args): pass
        with patch('secret_friend.delivery.smtplib.SMTP',FakeSMTP):
            self.assertTrue(deliver(self.service,self.telegram,self.config))
        self.assertEqual(len(delivered),1)
        self.assertEqual(self.service.delivery_totals(1).get(('email','sent')),1)


class FinishedAnnouncementTests(FlowHelpers, unittest.TestCase):
    def test_explicit_announcement_after_finish_without_automatic_broadcast(self):
        for actor in (2,3,4): self.register(actor)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        while deliver(self.service,self.telegram,self.config): pass
        self.store.finish(1,1)
        self.assertIsNone(self.service.next_delivery())
        self.click(1,'admin',username='organizer')
        self.click(1,'announce',username='organizer')
        self.msg(1,'Спасибо участникам',username='organizer')
        self.click(1,'send_announcement',username='organizer')
        while deliver(self.service,self.telegram,self.config): pass
        self.assertEqual(sum('Сообщение организатора всем участникам:' in text and 'Спасибо участникам' in text for _,text,_ in self.telegram.messages),3)


if __name__ == '__main__': unittest.main()
