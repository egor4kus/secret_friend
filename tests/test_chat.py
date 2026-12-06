import unittest
from test_bot_flow import FlowHelpers
from secret_friend.delivery import deliver
from secret_friend.store import Stale


class ChatTests(FlowHelpers, unittest.TestCase):
    def prepare(self):
        for actor in (2,3,4,5): self.register(actor)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        while deliver(self.service,self.telegram,self.config): pass
        self.msg(2,'/start')
        with self.store.tx() as db:
            me=db.execute('SELECT id FROM participants WHERE telegram_id=2').fetchone()[0]
            recipient=db.execute('SELECT p.telegram_id FROM assignments a JOIN participants p ON p.id=a.recipient WHERE a.giver=?',(me,)).fetchone()[0]
            giver=db.execute('SELECT p.telegram_id FROM assignments a JOIN participants p ON p.id=a.giver WHERE a.recipient=?',(me,)).fetchone()[0]
        return recipient,giver

    def test_both_directions_reply_and_forwarded_metadata_are_private(self):
        recipient,giver=self.prepare()
        self.assertNotEqual(recipient,giver)
        self.click(2,'chat','to_recipient')
        self.bot.process({'message':{'chat':{'id':2,'type':'private'},'from':{'id':2,'username':'sender_name'},'forward_origin':{'sender_user':{'id':2,'username':'private_metadata'}},'text':'Какие книги нравятся?'}})
        self.click(2,'send_chat')
        self.assertIn((2, 'Сообщение отправлено', None), self.telegram.messages)
        job=self.service.next_delivery()
        while job and (job.get('obsolete') or job.get('kind') != 'anonymous'):
            if not job.get('obsolete'): self.service.complete_delivery(job,True)
            job=self.service.next_delivery()
        self.assertEqual(job['kind'],'anonymous')
        self.assertEqual(job['destination'],recipient)
        self.assertEqual(job['text'],'Сообщение от твоего тайного дарителя:\n\nКакие книги нравятся?')
        self.assertNotIn('private_metadata',str(job['text']))
        reply=job['buttons'][0][0]['callback_data']
        with self.assertRaises(Stale): self.service.reply_context(1,reply.split('|')[2])
        with self.assertRaises(Stale): self.service.reply_context(giver,reply.split('|')[2])
        self.service.complete_delivery(job,True)
        self.bot.process({'callback_query':{'id':'callback','from':{'id':recipient,'username':'user'},'message':{'chat':{'id':recipient,'type':'private'}},'data':reply}})
        self.msg(recipient,'Люблю фантастику')
        self.click(recipient,'send_chat')
        reverse=self.service.next_delivery()
        self.assertEqual(reverse['destination'],2)
        self.assertIn('от того, кому ты даришь',reverse['text'])
        self.assertIn('Люблю фантастику',reverse['text'])
        self.assertNotIn('sender_name',reverse['text'])

    def test_stale_pair_never_redirects_draft_or_queued_message(self):
        self.prepare()
        context=self.service.dialog_context(2,'to_giver')
        self.service.send_anonymous(2,context,'Старое сообщение')
        self.store.remove(1,context['recipient'])
        with self.assertRaises(Stale): self.service.send_anonymous(2,context,'Другой текст')
        jobs=[]
        while True:
            job=self.service.next_delivery()
            if not job: break
            if not job.get('obsolete'):
                jobs.append(job)
                self.service.complete_delivery(job,True)
        self.assertFalse(any('Старое сообщение' in j['text'] for j in jobs))

    def test_reply_context_is_invalid_after_reassignment(self):
        self.prepare()
        context=self.service.dialog_context(2,'to_recipient')
        self.service.send_anonymous(2,context,'Привет')
        job=self.service.next_delivery()
        token=job['buttons'][0][0]['callback_data'].split('|')[2]
        recipient=job['destination']
        self.service.complete_delivery(job,True)
        self.store.remove(1,context['recipient'])
        with self.assertRaises(Stale): self.service.reply_context(recipient,token)

    def test_manual_email_and_both_channels_without_disclosing_sender(self):
        manual=self.store.register(1,'Без Telegram',email='manual@example.test',manual=True)
        for actor in (2,3,4): self.register(actor)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        with self.store.tx() as db:
            giver=db.execute('SELECT p.telegram_id FROM assignments a JOIN participants p ON p.id=a.giver WHERE a.recipient=?',(manual,)).fetchone()[0]
        while deliver(self.service,self.telegram,self.config): pass
        context=self.service.dialog_context(giver,'to_recipient')
        self.service.send_anonymous(giver,context,'Сообщение')
        job=self.service.next_delivery()
        self.assertEqual((job['channel'],job['destination']),('email','manual@example.test'))
        self.assertNotIn('buttons',job)
        self.assertIn('Ответ на это письмо не будет доставлен',job['text'])
        self.assertNotIn('Имя '+str(giver),job['text'])

    def test_messages_work_after_finish_and_deleted_with_game(self):
        self.prepare()
        self.store.finish(1,1)
        context=self.service.dialog_context(2,'to_recipient')
        self.service.send_anonymous(2,context,'После праздника')
        job=self.service.next_delivery()
        self.assertEqual(job['kind'],'anonymous')
        token=job['buttons'][0][0]['callback_data'].split('|')[2]
        self.store.delete_game(1,1)
        with self.assertRaises(Stale): self.service.reply_context(2,token)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM dialog_tokens').fetchone()[0],0)

    def test_telegram_and_email_both_get_the_anonymous_message(self):
        self.start(2); self.store.register(2,'Имя 2')
        self.start(3); self.store.set_email(1,self.store.register(3,'Имя 3'),'recipient@example.test')
        self.start(4); self.store.register(4,'Имя 4')
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        with self.store.tx() as db:
            giver=db.execute('SELECT p.telegram_id FROM assignments a JOIN participants p ON p.id=a.giver JOIN participants r ON r.id=a.recipient WHERE r.telegram_id=3').fetchone()[0]
        while deliver(self.service,self.telegram,self.config): pass
        self.service.send_anonymous(giver,self.service.dialog_context(giver,'to_recipient'),'Анонимный текст')
        first=self.service.next_delivery(); self.service.complete_delivery(first,True)
        second=self.service.next_delivery()
        self.assertEqual({first['channel'],second['channel']},{'telegram','email'})
        self.assertTrue(all('Анонимный текст' in job['text'] for job in (first,second)))
        email = next(job for job in (first,second) if job['channel']=='email')
        self.assertIn('собеседнику. Для ответа', email['text'])
        self.assertFalse(email['text'].endswith('.'))
        self.assertNotIn('Имя '+str(giver),first['text'])
        self.assertNotIn('Имя '+str(giver),second['text'])

    def test_concurrent_removal_and_send_cannot_retarget_message(self):
        import concurrent.futures
        self.prepare()
        context=self.service.dialog_context(2,'to_giver')
        def send():
            try:
                self.service.send_anonymous(2,context,'Проверка гонки')
            except Stale:
                return False
            return True
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            sending=pool.submit(send)
            removal=pool.submit(self.store.remove,1,context['recipient'])
            sending.result(); removal.result()
        while True:
            job=self.service.next_delivery()
            if not job: break
            if not job.get('obsolete'):
                self.assertNotIn('Проверка гонки',job['text'])
                self.service.complete_delivery(job,True)

    def test_anonymous_activity_does_not_show_in_admin_reports(self):
        self.prepare()
        context=self.service.dialog_context(2,'to_giver')
        self.service.send_anonymous(2,context,'Частный текст')
        self.assertEqual(self.service.delivery_report(1),[])
        self.assertNotIn(('telegram','pending'),self.service.delivery_totals(1))
