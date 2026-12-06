"""Private-chat interface. All updates and outgoing deliveries run serially."""
import csv
import io
import secrets
from .store import Forbidden, GameError
from .services import result_card


class Bot:
    def __init__(self, store, service, telegram, config, bot_username):
        self.store, self.service, self.tg, self.config = store, service, telegram, config
        self.bot_username = bot_username

    def button(self, generation, text, action, arg=''):
        return {'text': text, 'callback_data': f'{generation}|{action}|{arg}'}

    def show(self, actor, text, rows):
        generation = self.service.state(actor)[0]['generation']
        self.tg.send(actor, text, [[self.button(generation, *b) for b in row] for row in rows])

    def home(self, actor):
        s, p, wave = self.service.state(actor)
        admin = s['admin_id'] == actor
        if s['state'] == 'deleted':
            rows = [[('Панель организатора','admin')]] if admin else []
            return self.show(actor, 'Игра «Тайный друг» завершена.', rows)
        if s['state'] == 'finished':
            text = 'Обмен подарками состоялся. Спасибо за участие!'
            rows = []
            if p and p['wave_state'] == 'drawn':
                result = self.store.result(actor)
                if result['opened']:
                    text += '\n\n' + result_card(result, finished=True)
                else:
                    text += '\n\n🎁 Твой тайный друг определён!'
                    rows.append([('Узнать','learn',str(result['version']))])
                if result['revealed']:
                    text += '\n\nТы уже раскрыл свою личность получателю.'
                else:
                    request = self.service.pending_request(actor)
                    if request:
                        rows.append([('Раскрыть','reveal_accept',request), ('Не раскрывать','reveal_decline',request)])
                    else:
                        rows.append([('Раскрыть свою личность','reveal',f"{p['id']}:{result['version']}")])
                rows.append([('Попросить дарителя раскрыться','request_reveal')])
                rows.append([('Написать получателю','chat','to_recipient'), ('Написать дарителю','chat','to_giver')])
            session = self.service.session(actor)
            if session and (admin or (p and p['wave_state'] == 'drawn')) and session.get('type') != 'wizard':
                rows.append([('Продолжить начатое','resume')])
            if admin:
                rows.append([('Панель организатора','admin')])
            return self.show(actor, text, rows)
        rows = []
        if p:
            if p['wave_state'] == 'drawn':
                result = self.store.result(actor)
                if result['opened']:
                    text = result_card(result)
                else:
                    text = '🎁 Твой тайный друг определён! Нажми «Узнать».'
                    rows.append([('Узнать','learn',str(result['version']))])
                rows.append([('Написать получателю','chat','to_recipient'), ('Написать дарителю','chat','to_giver')])
            else:
                text = 'Ты зарегистрирован(а) и ожидаешь жеребьёвку.'
                if p['wave_number'] > 1:
                    text += ' Основная жеребьёвка прошла - если наберутся люди на новую волну, запустим'
                text += f"\n\nДругих людей, ожидающих жеребьёвку вместе с тобой: {self.service.waiting_others(actor)}"
                rows.append([('Отказаться от участия','remove',str(p['id']))])
            rows.append([('Изменить анкету','edit',str(p['id']))])
        else:
            text = self.config.welcome
            if wave and wave > 1:
                text += '\n\nЖеребьёвка уже состоялась. Можно записаться в следующую волну; её проведение пока не гарантировано.'
            rows.append([('Зарегистрироваться','register')])
        if self.service.session(actor):
            rows.append([('Продолжить начатое','resume')])
        if admin:
            rows.append([('Панель организатора','admin')])
        self.show(actor, text, rows)

    def admin(self, actor):
        s, _, _ = self.service.state(actor)
        if s['admin_id'] != actor:
            raise Forbidden('Недостаточно прав')
        if s['state'] == 'deleted':
            return self.show(actor, 'Игра завершена.', [[('Открыть новую игру','confirm_open')], [('К моему участию','home')]])
        if s['state'] == 'finished':
            return self.show(actor, 'Обмен подарками состоялся. Данные сохранены.', [[('Участники','people','0'), ('Ошибки отправки','errors')], [('Объявление','announce'), ('Пригласительная ссылка','invite')], [('Завершить игру','confirm_delete')], [('К моему участию','home')]])
        self.show(actor, 'Панель организатора', [[('Участники','people','0'), ('Жеребьёвка','draw')], [('Объявление','announce'), ('Пригласительная ссылка','invite')], [('Ошибки отправки','errors'), ('Обмен подарками состоялся','confirm_finish')], [('Завершить игру','confirm_delete')], [('К моему участию','home')]])

    def people(self, actor, page):
        people = self.store.list_participants(actor)
        page = max(0, min(page, max(0, (len(people)-1)//8)))
        subset = people[page*8:page*8+8]
        text = f"Участников: {len(people)}. Ожидают жеребьёвку: {sum(p['state']=='open' for p in people)}.\nСтраница {page+1} из {max(1,(len(people)+7)//8)}."
        rows = []
        for index, person in enumerate(subset, start=page*8+1):
            text += f"\n{index}. {person['name']}"
            name = ' '.join(person['name'].split())
            short = name if len(name) <= 20 else name[:19] + '…'
            rows.append([(f'{index}. {short}', 'person', str(person['id']))])
        nav = []
        if page: nav.append(('←','people',str(page-1)))
        if (page+1)*8 < len(people): nav.append(('→','people',str(page+1)))
        if nav: rows.append(nav)
        state = self.service.state(actor)[0]['state']
        rows.append(([('Добавить','manual'), ('Скачать список','export')] if state == 'open' else [('Скачать список','export')]))
        rows.append([('Назад','admin')])
        self.show(actor, text, rows)

    def person(self, actor, pid):
        p = self.service.participant(actor, pid)
        text = f"{p['name']}\nВолна {p['wave_number']}: " + ('ожидает' if p['wave_state']=='open' else 'распределена') + '\nКанал: ' + ('Telegram' if p['telegram_id'] else 'почта') + '\nПочта: ' + (p['email'] or 'не указана')
        state = self.service.state(actor)[0]['state']
        rows = [[('Отменить регистрацию','remove',str(pid))]]
        rows.insert(0,[('Написать участнику','direct',str(pid))])
        rows.insert(1,[(('Изменить почту' if p['email'] else 'Добавить почту'),'admin_email',str(pid))])
        if not p['telegram_id'] and state == 'open':
            rows.append([('Изменить анкету','edit',str(pid))])
        if not p['telegram_id'] and state == 'finished' and p['wave_state']=='drawn':
            rows.append([('Раскрыть его личность','reveal',f"{pid}:{p['assignment_version']}")])
        rows.append([('Назад','people','0')])
        self.show(actor, text, rows)

    def wizard(self, actor, mode, participant=None):
        s = {'type':'wizard', 'mode':mode, 'stage':'name', 'name':'', 'wishes':'', 'email':'', 'pid':None, 'field':None, 'nonce':secrets.token_urlsafe(8)}
        if participant:
            s.update(pid=participant['id'], name=participant['name'], wishes=participant['wishes'], email=participant['email'] or '', stage='review')
        self.service.save_session(actor, s)
        self.prompt(actor, s)

    def prompt(self, actor, session):
        typ = session.get('type')
        if typ == 'confirm':
            return self.show(actor, session['question'], [[('Да, подтвердить','yes',session['nonce']), ('Отмена','cancel')]])
        if typ == 'announce':
            if session.get('stage') == 'review':
                return self.show(actor, 'Отправить всем зарегистрированным участникам в Telegram и на указанную почту?\n\n'+session['text'], [[('Отправить','send_announcement',session['nonce']), ('Изменить','announcement_edit')], [('Отмена','cancel')]])
            return self.show(actor, 'Напишите текст объявления (до 3000 символов).', [[('Отмена','cancel')]])
        if typ == 'direct':
            if session.get('stage') == 'review':
                return self.show(actor, 'Отправить сообщение участнику «' + session['name'] + '»?\n\n' + session['text'], [[('Отправить','send_direct',session['nonce']), ('Изменить','direct_edit')], [('Отмена','cancel')]])
            return self.show(actor, 'Напишите сообщение участнику «' + session['name'] + '» (до 3000 символов).', [[('Отмена','cancel')]])
        if typ == 'admin_email':
            if session.get('stage') == 'review':
                return self.show(actor, 'Сохранить почту участника «' + session['name'] + '»: ' + (session['email'] or 'не указана') + '?', [[('Сохранить','email_save',session['nonce'])], [('Отмена','cancel')]])
            rows = [[('Убрать почту','email_clear')]] if session['can_clear'] else []
            rows.append([('Отмена','cancel')])
            return self.show(actor, 'Укажите почту участника «' + session['name'] + '».', rows)
        if typ == 'chat':
            direction = 'тому, кому ты даришь подарок' if session['context']['direction'] == 'to_recipient' else 'твоему дарителю'
            if session.get('stage') == 'review':
                return self.show(actor, 'Отправить сообщение ' + direction + '?\n\n' + session['text'], [[('Отправить','send_chat',session['nonce']), ('Изменить','chat_edit')], [('Отмена','cancel')]])
            return self.show(actor, 'Напиши сообщение ' + direction + '. Бот не добавит твоё имя и Telegram, но ты можешь выдать себя собственным текстом.', [[('Отмена','cancel')]])
        if typ != 'wizard':
            self.service.save_session(actor, None)
            return self.home(actor)
        stage = session['stage']
        is_manual = session['mode'] in ('manual','edit_manual')
        if stage == 'email' and not is_manual:
            session['stage'] = 'review'
            session['email'] = ''
            session['field'] = None
            self.service.save_session(actor,session)
            stage = 'review'
        if stage == 'review':
            text = f"Проверьте анкету:\nИмя: {session['name']}\nПожелания: {session['wishes'] or 'не указаны'}"
            fields = [('Имя','field','name'), ('Пожелания','field','wishes')]
            if is_manual:
                text += '\nПочта: ' + (session['email'] or 'не указана')
                fields.append(('Почта','field','email'))
            return self.show(actor, text, [[('Всё верно','wizard_save',session['nonce'])], fields, [('Отмена','cancel')]])
        text = {'name':'Укажи имя и фамилию, чтобы тебя можно было отличить от других', 'wishes':'Расскажи о пожеланиях (можно заполнить позже)', 'email':'Укажи почту для результата и объявлений'}[stage]
        rows = []
        if stage == 'wishes' or (stage == 'email' and session['mode'] != 'manual' and not (session['mode']=='edit_manual')):
            rows.append([('Пропустить','skip')])
        if stage != 'name': rows.append([('Назад','back')])
        rows.append([('Отмена','cancel')])
        self.show(actor, text, rows)

    def confirm(self, actor, action, question, value=''):
        session = {'type':'confirm','action':action,'value':value,'question':question,'nonce':secrets.token_urlsafe(8)}
        self.service.save_session(actor, session)
        self.prompt(actor, session)

    def wizard_value(self, actor, session, value):
        stage = session['stage']
        if stage == 'name':
            if not value.strip() or len(value) > 200: raise GameError('Укажите имя и фамилию (до 200 символов)')
            session['name'] = value.strip()
        elif stage == 'wishes':
            if len(value) > 3000: raise GameError('Пожелания слишком длинные')
            session['wishes'] = value.strip()
        elif stage == 'email':
            name, wishes, email = self.store._validate(session['name'], session['wishes'], value.strip() or None, session['mode'] in ('manual','edit_manual'))
            session['email'] = email or ''
        else:
            raise GameError('Используйте кнопки для проверки анкеты')
        next_stage = {'name':'wishes','wishes':'email' if session['mode'] in ('manual','edit_manual') else 'review','email':'review'}[stage]
        session['stage'] = 'review' if session.get('field') else next_stage
        session['field'] = None
        self.service.save_session(actor, session)
        self.prompt(actor, session)

    def process(self, update):
        msg = update.get('message')
        callback = update.get('callback_query')
        if callback:
            msg = callback.get('message')
            user = callback.get('from', {})
            try: self.tg.call('answerCallbackQuery', {'callback_query_id':callback['id']})
            except Exception: pass
        else:
            user = msg.get('from', {}) if msg else {}
        if not msg or msg.get('chat', {}).get('type') != 'private':
            return
        actor = user.get('id')
        if not isinstance(actor, int) or msg['chat'].get('id') != actor:
            return
        try:
            text = msg.get('text','') if not callback else ''
            if text == '/start' or text.startswith('/start '):
                token = text.split(maxsplit=1)[1] if ' ' in text else None
                self.store.admit(actor, user.get('username'), token)
                self.service.username(actor, user.get('username'))
                return self.home(actor)
            s, _, _ = self.service.state(actor)
            self.service.username(actor, user.get('username'))
            if callback:
                parts = callback.get('data','').split('|',2)
                if len(parts) != 3 or parts[0] != str(s['generation']):
                    raise GameError('Кнопка устарела. Откройте меню заново')
                return self.action(actor, s, parts[1], parts[2], user.get('username'))
            if text.startswith('/'):
                return self.home(actor)
            session = self.service.session(actor)
            if s['state'] == 'finished' and session and session.get('type') == 'wizard':
                self.service.save_session(actor,None)
                raise GameError('Обмен подарками уже состоялся. Регистрация и изменение анкет закрыты')
            if session and session.get('type') == 'wizard' and session.get('mode') in ('self','edit_self') and session.get('stage') == 'email':
                return self.prompt(actor,session)
            if session and session['type']=='wizard' and session['stage'] != 'review' and text:
                return self.wizard_value(actor, session, text)
            if session and session['type']=='announce' and session['stage']=='text' and text:
                if len(text) > 3000: raise GameError('Объявление слишком длинное')
                session.update(text=text, stage='review')
                self.service.save_session(actor, session)
                return self.prompt(actor, session)
            if session and session['type']=='direct' and session['stage']=='text' and text:
                if len(text) > 3000: raise GameError('Сообщение слишком длинное')
                p = self.service.participant(actor, session['pid'])
                session.update(text=text, stage='review', name=p['name'], version=p['version'])
                self.service.save_session(actor, session)
                return self.prompt(actor, session)
            if session and session['type']=='admin_email' and session['stage']=='text' and text:
                p = self.service.participant(actor, session['pid'])
                _, _, email = self.store._validate(p['name'],p['wishes'],text,p['telegram_id'] is None)
                session.update(email=email or '',stage='review',name=p['name'],version=p['version'])
                self.service.save_session(actor,session)
                return self.prompt(actor,session)
            if session and session['type']=='chat' and session['stage']=='text' and text:
                if len(text) > 3000: raise GameError('Сообщение слишком длинное')
                session.update(text=text, stage='review')
                self.service.save_session(actor, session)
                return self.prompt(actor, session)
            if session:
                return self.prompt(actor, session)
            self.home(actor)
        except Forbidden:
            self.tg.send(actor, 'Нужна действующая пригласительная ссылка. Обратитесь к организатору.')
        except GameError as exc:
            self.tg.send(actor, str(exc))
            try:
                session = self.service.session(actor)
                if session and session.get('type') == 'wizard' and self.service.state(actor)[0]['state'] == 'finished':
                    self.service.save_session(actor, None)
                    session = None
                if session: self.prompt(actor, session)
                else: self.home(actor)
            except GameError:
                pass

    def action(self, actor, state, action, arg, username):
        admin_actions = {'admin','people','person','manual','export','draw','announce','invite','rotate','errors','retry','direct','send_direct','direct_edit','admin_email','email_save','email_clear','confirm_finish','confirm_delete','confirm_open'}
        if action in admin_actions and state['admin_id'] != actor:
            raise Forbidden('Недостаточно прав')
        if state['state'] == 'finished' and action not in {'home','admin','people','person','export','errors','retry','invite','rotate','announce','announcement_edit','send_announcement','remove','resume','field','back','skip','wizard_save','learn','reveal','reveal_accept','reveal_decline','request_reveal','direct','send_direct','direct_edit','admin_email','email_save','email_clear','chat','chat_reply','send_chat','chat_edit','confirm_delete','yes','cancel'}:
            raise GameError('Обмен подарками уже состоялся')
        if state['state'] == 'deleted' and action not in {'home','admin','confirm_open','yes','cancel'}:
            raise GameError('Игра завершена')
        if action == 'home': return self.home(actor)
        if action == 'admin': return self.admin(actor)
        if action == 'cancel':
            self.service.save_session(actor, None)
            return self.home(actor)
        if action == 'resume':
            session = self.service.session(actor)
            if state['state'] == 'finished' and session and session.get('type') == 'wizard':
                self.service.save_session(actor,None)
                raise GameError('Обмен подарками уже состоялся. Регистрация и изменение анкет закрыты')
            return self.prompt(actor, session) if session else self.home(actor)
        if action == 'people': return self.people(actor, int(arg))
        if action == 'person': return self.person(actor, int(arg))
        if action == 'learn':
            if not arg.isdigit(): raise GameError('Кнопка устарела')
            self.store.open_result(actor,int(arg))
            return self.home(actor)
        if action == 'admin_email':
            p = self.service.participant(actor,int(arg))
            session = {'type':'admin_email','stage':'text','pid':p['id'],'name':p['name'],'version':p['version'],'can_clear':p['telegram_id'] is not None,'nonce':secrets.token_urlsafe(8)}
            self.service.save_session(actor,session)
            return self.prompt(actor,session)
        if action == 'email_clear':
            session = self.service.session(actor)
            if not session or session.get('type') != 'admin_email' or not session.get('can_clear'): raise GameError('Действие устарело')
            p = self.service.participant(actor,session['pid'])
            session.update(email='',stage='review',name=p['name'],version=p['version'])
            self.service.save_session(actor,session)
            return self.prompt(actor,session)
        if action == 'email_save':
            session = self.service.session(actor)
            if not session or session.get('type') != 'admin_email' or session.get('stage') != 'review' or not secrets.compare_digest(session.get('nonce',''),arg): raise GameError('Действие устарело')
            self.service.save_session(actor,None)
            self.store.set_email(actor,session['pid'],session['email'] or None,session['version'])
            self.tg.send(actor,'Почта сохранена.')
            return self.person(actor,session['pid'])
        if action == 'reveal_accept':
            context = self.service.request_context(actor,arg)
            return self.confirm(actor,'reveal','Раскрыть личность? Получатель узнает, кто дарил ему подарок.',context)
        if action == 'reveal_decline':
            changed = self.service.decline_reveal(actor,arg)
            self.tg.send(actor,'Отправляем ответ получателю.' if changed else 'Ответ уже отправлен или ожидает отправки.')
            return self.home(actor)
        if action in ('chat','chat_reply'):
            context = self.service.dialog_context(actor,arg) if action == 'chat' else self.service.reply_context(actor,arg)
            session = {'type':'chat','stage':'text','context':context,'nonce':secrets.token_urlsafe(8)}
            self.service.save_session(actor,session)
            return self.prompt(actor,session)
        if action == 'chat_edit':
            session = self.service.session(actor)
            if not session or session.get('type') != 'chat': raise GameError('Действие устарело')
            session['stage'] = 'text'; self.service.save_session(actor,session)
            return self.prompt(actor,session)
        if action == 'send_chat':
            session = self.service.session(actor)
            if not session or session.get('type') != 'chat' or session.get('stage') != 'review' or not secrets.compare_digest(session.get('nonce',''),arg): raise GameError('Действие устарело')
            self.service.save_session(actor,None)
            self.service.send_anonymous(actor,session['context'],session['text'])
            self.tg.send(actor,'Сообщение поставлено в очередь.')
            return self.home(actor)
        if action == 'direct':
            p = self.service.participant(actor, int(arg))
            session = {'type':'direct','stage':'text','pid':p['id'],'name':p['name'],'version':p['version'],'nonce':secrets.token_urlsafe(8)}
            self.service.save_session(actor,session)
            return self.prompt(actor,session)
        if action == 'direct_edit':
            session = self.service.session(actor)
            if not session or session.get('type') != 'direct': raise GameError('Действие устарело')
            session['stage'] = 'text'; self.service.save_session(actor,session)
            return self.prompt(actor,session)
        if action == 'send_direct':
            session = self.service.session(actor)
            if not session or session.get('type') != 'direct' or session.get('stage') != 'review' or not secrets.compare_digest(session.get('nonce',''),arg): raise GameError('Действие устарело')
            self.service.save_session(actor,None)
            self.service.direct(actor,session['pid'],session['version'],session['text'])
            self.tg.send(actor,'Сообщение поставлено в очередь.')
            return self.admin(actor)
        if action == 'request_reveal':
            return self.confirm(actor,'request_reveal','Попросить своего дарителя раскрыться? Решение останется за ним.')
        if action == 'register':
            _, p, _ = self.service.state(actor)
            if p: raise GameError('Вы уже зарегистрированы')
            return self.wizard(actor, 'self')
        if action == 'manual': return self.wizard(actor, 'manual')
        if action == 'edit':
            _, own, _ = self.service.state(actor)
            if own and str(own['id']) == arg:
                return self.wizard(actor, 'edit_self', own)
            if state['admin_id'] != actor: raise Forbidden('Недостаточно прав')
            p = self.service.participant(actor, int(arg))
            if p['telegram_id'] is not None: raise Forbidden('Эту анкету меняет сам участник')
            return self.wizard(actor, 'edit_manual', p)
        if action == 'reveal':
            parts = arg.split(':')
            if len(parts) != 2 or not all(part.isdigit() for part in parts): raise GameError('Кнопка устарела. Откройте меню заново')
            context = self.service.reveal_context(actor,int(parts[0]),int(parts[1]))
            return self.confirm(actor,'reveal','Раскрыть личность? Получатель узнает, кто дарил ему подарок. Отозвать отправленное сообщение нельзя.',context)
        if action == 'remove':
            _, own, _ = self.service.state(actor)
            if own and str(own['id']) == arg:
                p = own
            elif state['admin_id'] == actor:
                p = self.service.participant(actor, int(arg))
            else: raise Forbidden('Недостаточно прав')
            question = 'Отменить регистрацию?'
            if p['wave_state'] == 'drawn': question += ' Один из участников получит другого тайного друга и уведомление.'
            return self.confirm(actor, action, question, arg)
        if action == 'draw':
            token, names = self.store.prepare_draw(actor)
            chunks, chunk = [], ''
            for name in names:
                if len(chunk) + len(name) + 1 > 3000:
                    chunks.append(chunk); chunk = ''
                chunk += name + '\n'
            if chunk: chunks.append(chunk)
            for chunk in chunks:
                self.tg.send(actor, 'Участники этой волны:\n' + chunk)
            question = 'Запустить жеребьёвку? Результаты будут отправлены участникам.'
            if len(names) == 2:
                question += ' При двух участниках они дарят друг другу.'
            return self.confirm(actor, 'draw', question, token)
        if action == 'invite':
            token = self.service.invite(actor)
            return self.show(actor, f'Пригласительная ссылка (не публикуйте её):\nhttps://t.me/{self.bot_username}?start={token}', [[('Заменить ссылку','rotate')], [('Назад','admin')]])
        if action == 'rotate': return self.confirm(actor,'rotate','Заменить ссылку? Старая перестанет допускать новых участников.')
        if action == 'confirm_finish': return self.confirm(actor,'finish','Подтвердить, что обмен подарками состоялся? Новые регистрации и жеребьёвки станут недоступны, данные сохранятся.',str(state['generation']))
        if action == 'confirm_delete': return self.confirm(actor,'delete','Завершить игру и удалить все регистрации, волны, результаты и очередь? Это действие нельзя отменить.',str(state['generation']))
        if action == 'confirm_open': return self.confirm(actor,'open','Открыть новую пустую игру?',str(state['generation']))
        if action == 'errors':
            report = self.service.delivery_report(actor)
            lines = [f"{r['name'][:40]} — {'Telegram' if r['channel']=='telegram' else 'почта'}: {'ошибка' if r['status']=='failed' else 'ожидает'} ({r['n']})" for r in report]
            totals = self.service.delivery_totals(actor)
            summary = []
            for channel, label in (('telegram','Telegram'),('email','Почта')):
                summary.append(f"{label}: принято сервисом — {totals.get((channel,'sent'),0)}, ожидает — {totals.get((channel,'pending'),0)}, ошибка — {totals.get((channel,'failed'),0)}")
            text = '\n'.join(summary) + '\n\nОжидающие и неуспешные отправки:\n' + ('\n'.join(lines[:60]) if lines else 'нет')
            if len(lines)>60: text += f'\nИ ещё {len(lines)-60} записей.'
            return self.show(actor, text, [[('Повторить ошибки','retry')],[('Назад','admin')]])
        if action == 'retry':
            n = self.service.retry_failed(actor)
            self.tg.send(actor, f'Поставлено на повторную отправку: {n}.')
            return self.admin(actor)
        if action == 'announce':
            self.service.save_session(actor, {'type':'announce','stage':'text','nonce':secrets.token_urlsafe(8)})
            return self.prompt(actor,self.service.session(actor))
        if action == 'announcement_edit':
            session = self.service.session(actor)
            if not session or session.get('type') != 'announce': raise GameError('Действие устарело')
            session['stage'] = 'text'; self.service.save_session(actor,session)
            return self.prompt(actor,session)
        if action == 'send_announcement':
            session = self.service.session(actor)
            if state['admin_id'] != actor or not session or session.get('type') != 'announce' or session.get('stage') != 'review' or not secrets.compare_digest(session.get('nonce',''),arg): raise GameError('Действие устарело')
            self.service.save_session(actor,None)
            n = self.service.announce(actor, session['text'])
            self.tg.send(actor, f'Объявление поставлено в очередь для {n} участников.')
            return self.admin(actor)
        if action == 'export':
            people = self.store.list_participants(actor)
            f = io.StringIO(newline=''); writer = csv.writer(f)
            writer.writerow(['Имя и фамилия','Волна','Почта','Нажал «Узнать»'])
            def safe(value):
                value = str(value or '')
                return "'" + value if value.lstrip().startswith(('=','+','-','@','\t','\r')) else value
            for p in people:
                opened = '—' if p['opened'] is None else 'Да' if p['opened'] else 'Нет'
                writer.writerow([safe(p['name']),p['wave'],safe(p['email']),opened])
            self.tg.document(actor, ('\ufeff'+f.getvalue()).encode('utf-8'))
            return self.people(actor,0)
        session = self.service.session(actor)
        if state['state'] == 'finished' and session and session.get('type') == 'wizard':
            self.service.save_session(actor,None)
            raise GameError('Обмен подарками уже состоялся. Регистрация и изменение анкет закрыты')
        if action == 'yes':
            if not session or session.get('type') != 'confirm' or not secrets.compare_digest(session.get('nonce',''),arg): raise GameError('Подтверждение устарело')
            self.service.save_session(actor,None)
            kind, value = session['action'], session['value']
            if kind == 'draw': self.store.confirm_draw(actor,value,self.config.mail_configured); text = 'Жеребьёвка проведена. Результаты отправляются.'
            elif kind == 'remove': self.store.remove(actor,int(value)); text = 'Регистрация отменена.'
            elif kind == 'reveal':
                if not isinstance(value,dict): raise GameError('Подтверждение устарело. Откройте меню заново')
                self.store.reveal(actor,value['giver'],value['recipient'],value['version'],value.get('request_token')); text = 'Уведомление поставлено в очередь.'
            elif kind == 'request_reveal':
                created = self.service.request_reveal(actor)
                text = 'Просьба поставлена в очередь.' if created else 'Просьба этому дарителю уже отправлена или ожидает отправки.'
            elif kind == 'rotate': self.store.rotate_invite(actor); text = 'Ссылка заменена.'
            elif kind == 'finish':
                self.store.finish(actor,int(value)); text = 'Обмен подарками состоялся. Данные сохранены.'
            elif kind == 'delete':
                self.store.delete_game(actor,int(value)); text = 'Игра завершена.'
            elif kind == 'open': self.store.reopen(actor,int(value)); text = 'Новая игра открыта.'
            else: raise GameError('Подтверждение устарело')
            self.tg.send(actor,text)
            return self.home(actor)
        if not session or session.get('type') != 'wizard': raise GameError('Действие устарело')
        if action == 'skip':
            if session['stage'] not in ('wishes','email'): raise GameError('Действие устарело')
            return self.wizard_value(actor,session,'')
        if action == 'back':
            if session['stage'] == 'email': session['stage'] = 'wishes'
            elif session['stage'] == 'wishes': session['stage'] = 'name'
            else: raise GameError('Действие устарело')
            session['field'] = None; self.service.save_session(actor,session)
            return self.prompt(actor,session)
        if action == 'field':
            if session['stage'] != 'review' or arg not in ('name','wishes','email'): raise GameError('Действие устарело')
            if arg == 'email' and session['mode'] not in ('manual','edit_manual'): raise GameError('Кнопка устарела')
            session['stage'] = arg; session['field'] = arg; self.service.save_session(actor,session)
            return self.prompt(actor,session)
        if action == 'wizard_save':
            if session['stage'] != 'review' or not secrets.compare_digest(session.get('nonce',''),arg): raise GameError('Действие устарело')
            is_manual = session['mode'] in ('manual','edit_manual')
            name,wishes,email = self.store._validate(session['name'],session['wishes'],(session['email'] or None) if is_manual else None,is_manual)
            self.service.save_session(actor,None)
            if session['mode'] in ('self','manual'):
                self.store.register(actor,name,wishes,email,username,manual=session['mode']=='manual')
                self.tg.send(actor, 'Готово! Регистрация подтверждена.')
            else:
                self.store.edit(actor,session['pid'],name,wishes,email,username)
                self.tg.send(actor, 'Анкета обновлена.')
            return self.home(actor)
        raise GameError('Кнопка устарела')
