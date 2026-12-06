import csv
import io
import unittest
from contextlib import closing
import sqlite3

from test_bot_flow import FlowHelpers
from secret_friend.delivery import deliver
from secret_friend.store import Forbidden, GameError, Stale


class BoxTests(FlowHelpers, unittest.TestCase):
    def draw(self, actors=(2,3,4)):
        for actor in actors: self.register(actor)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)

    def test_two_people_form_mutual_pair_and_cannot_remove_one(self):
        self.register(2)
        with self.assertRaises(GameError): self.store.prepare_draw(1)
        self.register(3)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        with self.store.tx() as db:
            pairs=dict(db.execute('SELECT giver,recipient FROM assignments'))
        self.assertEqual(len(pairs),2)
        self.assertTrue(all(giver != recipient and pairs[recipient] == giver for giver,recipient in pairs.items()))
        with self.assertRaises(GameError): self.store.remove(1,next(iter(pairs)))

    def test_box_telegram_and_full_email_then_open_and_export(self):
        for actor in (2,3,4): self.register(actor)
        p=self.service.state(2)[1]
        self.store.set_email(1,p['id'],'recipient@example.test')
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        expected=self.store.result(2)
        jobs=[]
        while True:
            job=self.service.next_delivery()
            if not job: break
            if not job.get('obsolete'):
                jobs.append(job)
                self.service.complete_delivery(job,True)
        tg=next(j for j in jobs if j['participant_id']==p['id'] and j['channel']=='telegram')
        email=next(j for j in jobs if j['participant_id']==p['id'] and j['channel']=='email')
        self.assertNotIn(expected['name'],tg['text'])
        self.assertIn('Узнать',tg['buttons'][0][0]['text'])
        self.assertIn(expected['name'],email['text'])
        self.assertNotIn('buttons',email)
        self.assertEqual(self.store.result(2)['opened'],0)
        self.msg(2,'/start')
        home=self.telegram.messages[-1]
        self.assertNotIn(expected['name'],home[1])
        self.assertTrue(any(b['text']=='Узнать' for row in home[2] for b in row))
        self.click(2,'learn')
        self.assertEqual(self.store.result(2)['opened'],1)
        self.assertIn(expected['name'],self.telegram.messages[-1][1])
        self.click(2,'learn')
        self.assertEqual(self.store.result(2)['opened'],1)
        self.click(1,'admin',username='organizer'); self.click(1,'people','0',username='organizer'); self.click(1,'export',username='organizer')
        rows=list(csv.DictReader(io.StringIO(self.telegram.documents[-1][1].decode('utf-8-sig'))))
        actor_row=next(r for r in rows if r['Имя и фамилия']=='Имя 2')
        self.assertEqual(actor_row['Почта'],'recipient@example.test')
        self.assertEqual(actor_row['Нажал «Узнать»'],'Да')
        self.assertTrue(all(r['Нажал «Узнать»']=='Нет' for r in rows if r['Имя и фамилия']!='Имя 2'))

    def test_reassignment_closes_new_box_and_old_button_is_stale(self):
        self.draw((2,3,4,5))
        current=self.store.result(2)
        self.store.open_result(2,current['version'])
        with self.store.tx() as db:
            recipient=db.execute('SELECT a.recipient FROM assignments a JOIN participants p ON p.id=a.giver WHERE p.telegram_id=2').fetchone()[0]
        self.store.remove(1,recipient)
        self.assertEqual(self.store.result(2)['opened'],0)
        with self.assertRaises(Stale): self.store.open_result(2,current['version'])
        self.assertEqual(self.store.result(2)['opened'],0)
        jobs=[]
        while True:
            job=self.service.next_delivery()
            if not job: break
            if not job.get('obsolete'):
                jobs.append(job); self.service.complete_delivery(job,True)
        changed=next(j for j in jobs if j['kind']=='changed')
        self.assertNotIn(self.store.result(2)['name'],changed['text'])
        self.assertEqual(changed['buttons'][0][0]['text'],'Узнать')

    def test_post_exchange_card_uses_past_tense_and_hides_wishes(self):
        self.draw()
        p=self.service.state(3)[1]
        self.store.edit(3,p['id'],'Участник 3','СЕКРЕТНОЕ ПОЖЕЛАНИЕ',None,'user')
        self.store.finish(1,1)
        current=self.store.result(2)
        self.msg(2,'/start')
        self.assertNotIn(current['name'],self.telegram.messages[-1][1])
        self.click(2,'learn')
        message=self.telegram.messages[-1][1]
        self.assertIn('Обмен подарками состоялся',message)
        self.assertIn('Ты дарил подарок:',message)
        self.assertNotIn('Пожелания:',message)
        self.assertNotIn('СЕКРЕТНОЕ ПОЖЕЛАНИЕ',message)

    def test_admin_only_can_set_or_clear_email(self):
        self.start(2)
        pid=self.store.register(2,'Имя 2',email='ignored@example.test')
        self.assertIsNone(self.service.participant(1,pid)['email'])
        with self.assertRaises(Forbidden): self.store.set_email(2,pid,'bad@example.test')
        self.click(1,'admin',username='organizer'); self.click(1,'people','0',username='organizer')
        self.click(1,'person',str(pid),username='organizer'); self.click(1,'admin_email',str(pid),username='organizer')
        self.msg(1,'friend@example.test',username='organizer'); self.click(1,'email_save',username='organizer')
        self.assertEqual(self.service.participant(1,pid)['email'],'friend@example.test')
        self.store.edit(2,pid,'Имя 2','', 'attacker@example.test','user')
        self.assertEqual(self.service.participant(1,pid)['email'],'friend@example.test')
        self.msg(2,'/start'); self.click(2,'edit',str(pid))
        preview=self.telegram.messages[-1]
        self.assertNotIn('Почта:',preview[1])
        self.assertFalse(any(b['text']=='Почта' for row in preview[2] for b in row))
        self.click(1,'admin_email',str(pid),username='organizer'); self.click(1,'email_clear',username='organizer'); self.click(1,'email_save',username='organizer')
        self.assertIsNone(self.service.participant(1,pid)['email'])

    def test_user_registration_has_no_email_stage(self):
        self.start(2); self.click(2,'register'); self.msg(2,'Имя 2'); self.click(2,'skip')
        text,buttons=self.telegram.messages[-1][1:]
        self.assertIn('Проверьте анкету',text)
        self.assertNotIn('Почта:',text)
        self.assertFalse(any(b['text']=='Почта' for row in buttons for b in row))
        self.click(2,'wizard_save')
        self.assertIsNone(self.service.state(2)[1]['email'])


    def test_manual_registration_still_requires_email(self):
        self.click(1,'admin',username='organizer'); self.click(1,'people','0',username='organizer')
        self.click(1,'manual',username='organizer'); self.msg(1,'Участник без Telegram',username='organizer')
        self.click(1,'skip',username='organizer')
        self.assertIn('почту',self.telegram.messages[-1][1])
        self.assertFalse(any(b['text']=='Пропустить' for row in self.telegram.messages[-1][2] for b in row))
        self.msg(1,'manual@example.test',username='organizer'); self.click(1,'wizard_save',username='organizer')
        participant=next(p for p in self.store.list_participants(1) if p['telegram_id'] is None)
        self.assertEqual(participant['email'],'manual@example.test')

    def test_stale_email_button_cannot_add_email_to_self_registration(self):
        self.start(2); self.click(2,'register'); self.msg(2,'Имя 2'); self.click(2,'skip')
        generation=self.service.state(2)[0]['generation']
        self.bot.process({'callback_query':{'id':'c','from':{'id':2,'username':'user'},'message':{'chat':{'id':2,'type':'private'}},'data':f'{generation}|field|email'}})
        session=self.service.session(2)
        self.assertEqual(session['stage'],'review')
        self.click(2,'wizard_save')
        self.assertIsNone(self.service.state(2)[1]['email'])


class RevealDeclineTests(FlowHelpers, unittest.TestCase):
    def prepare_request(self):
        for actor in (2,3,4,5): self.register(actor)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        while deliver(self.service,self.telegram,self.config): pass
        self.store.finish(1,1)
        recipient=self.service.state(2)[1]
        self.store.set_email(1,recipient['id'],'recipient@example.test')
        with self.store.tx() as db:
            giver=db.execute('SELECT p.telegram_id FROM assignments a JOIN participants p ON p.id=a.giver WHERE a.recipient=?',(recipient['id'],)).fetchone()[0]
        self.assertTrue(self.service.request_reveal(2))
        token=self.service.pending_request(giver)
        return recipient,giver,token

    def test_decline_notifies_only_requester_and_is_idempotent(self):
        recipient,giver,token=self.prepare_request()
        with self.assertRaises(Stale): self.service.decline_reveal(2,token)
        self.assertTrue(self.service.decline_reveal(giver,token))
        self.assertFalse(self.service.decline_reveal(giver,token))
        with self.assertRaises(Stale): self.service.request_context(giver,token)
        notices=[]
        while True:
            job=self.service.next_delivery()
            if not job: break
            if job.get('obsolete'): continue
            if job['kind']=='reveal_declined': notices.append(job)
            self.service.complete_delivery(job,True)
        self.assertEqual({j['channel'] for j in notices},{'telegram','email'})
        self.assertTrue(all(j['participant_id']==recipient['id'] for j in notices))
        self.assertTrue(all('решил не раскрывать' in j['text'] for j in notices))
        self.assertFalse(self.service.request_reveal(2))

    def test_request_message_has_two_buttons_and_stale_accept_cannot_reveal(self):
        recipient,giver,token=self.prepare_request()
        job=None
        while True:
            candidate=self.service.next_delivery()
            if not candidate: break
            if candidate.get('obsolete'): continue
            if candidate['kind']=='reveal_request': job=candidate; break
            self.service.complete_delivery(candidate,True)
        self.assertIsNotNone(job)
        self.assertEqual([x['text'] for x in job['buttons'][0]],['Раскрыть','Не раскрывать'])
        context=self.service.request_context(giver,token)
        self.store.remove(1,recipient['id'])
        with self.assertRaises(Stale):
            self.store.reveal(giver,context['giver'],context['recipient'],context['version'],context['request_token'])
        with self.assertRaises(Stale): self.service.decline_reveal(giver,token)
        self.assertEqual(self.store.result(giver)['revealed'],0)

    def test_decline_then_voluntary_reveal_does_not_send_stale_refusal(self):
        recipient,giver,token=self.prepare_request()
        context=self.service.request_context(giver,token)
        self.service.decline_reveal(giver,token)
        self.store.reveal(giver,context['giver'],context['recipient'],context['version'])
        kinds=[]
        while True:
            job=self.service.next_delivery()
            if not job: break
            if job.get('obsolete'): continue
            kinds.append(job['kind']); self.service.complete_delivery(job,True)
        self.assertNotIn('reveal_declined',kinds)
        self.assertIn('reveal',kinds)

    def test_pressing_decline_button_sends_one_notification(self):
        recipient,giver,token=self.prepare_request()
        request=None
        while True:
            job=self.service.next_delivery()
            if not job: break
            if job.get('obsolete'): continue
            if job['kind']=='reveal_request': request=job; break
            self.service.complete_delivery(job,True)
        self.assertIsNotNone(request)
        self.service.complete_delivery(request,True)
        data=request['buttons'][0][1]['callback_data']
        update={'callback_query':{'id':'callback','from':{'id':giver,'username':'user'},'message':{'chat':{'id':giver,'type':'private'}},'data':data}}
        self.bot.process(update)
        self.bot.process(update)
        while deliver(self.service,self.telegram,self.config): pass
        messages=[text for actor,text,_ in self.telegram.messages if actor==2 and 'решил не раскрывать' in text]
        self.assertEqual(len(messages),1)
        self.assertNotIn('Имя '+str(giver),messages[0])

    def test_pressing_accept_button_requires_confirmation_then_reveals(self):
        recipient,giver,token=self.prepare_request()
        while True:
            job=self.service.next_delivery()
            if not job: self.fail('Просьба не найдена')
            if job.get('obsolete'): continue
            if job['kind']=='reveal_request': break
            self.service.complete_delivery(job,True)
        self.service.complete_delivery(job,True)
        data=job['buttons'][0][0]['callback_data']
        self.bot.process({'callback_query':{'id':'callback','from':{'id':giver,'username':'user'},'message':{'chat':{'id':giver,'type':'private'}},'data':data}})
        with self.store.tx() as db:
            row=db.execute('SELECT status FROM reveal_requests WHERE token=?',(token,)).fetchone()
            self.assertEqual(row['status'],'pending')
        self.click(giver,'yes')
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT status FROM reveal_requests WHERE token=?',(token,)).fetchone()['status'],'accepted')
        while deliver(self.service,self.telegram,self.config): pass
        self.assertTrue(any(actor==2 and 'решил раскрыть' in text for actor,text,_ in self.telegram.messages))

    def test_concurrent_accept_and_decline_are_mutually_exclusive(self):
        import concurrent.futures
        _,giver,token=self.prepare_request()
        context=self.service.request_context(giver,token)
        def accept():
            try:
                self.store.reveal(giver,context['giver'],context['recipient'],context['version'],context['request_token'])
                return 'accepted'
            except Stale:
                return 'stale'
        def decline():
            try:
                return 'declined' if self.service.decline_reveal(giver,token) else 'stale'
            except Stale:
                return 'stale'
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(accept); b=pool.submit(decline)
            outcomes=(a.result(),b.result())
        self.assertIn(outcomes, (('accepted','stale'),('stale','declined')))
        with self.store.tx() as db:
            status=db.execute('SELECT status FROM reveal_requests WHERE token=?',(token,)).fetchone()[0]
            revealed=db.execute('SELECT revealed FROM assignments WHERE giver=?',(context['giver'],)).fetchone()[0]
        self.assertEqual((status,revealed),('accepted',1) if outcomes[0]=='accepted' else ('declined',0))

    def test_malformed_reveal_button_does_not_apply_to_current_pair(self):
        self.draw_for_button_test()
        giver=self.service.state(2)[1]
        self.store.finish(1,1)
        self.bot.process({'callback_query':{'id':'c','from':{'id':2,'username':'user'},'message':{'chat':{'id':2,'type':'private'}},'data':f"1|reveal|{giver['id']}"}})
        self.assertIsNone(self.service.session(2))
        self.assertEqual(self.store.result(2)['revealed'],0)

    def draw_for_button_test(self):
        for actor in (2,3,4): self.register(actor)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
