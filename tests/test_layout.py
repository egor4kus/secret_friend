import unittest
from test_bot_flow import FlowHelpers
from secret_friend.delivery import deliver
from secret_friend.telegram import Telegram


class CapturingTelegram(Telegram):
    def __init__(self):
        self.messages = []

    def call(self, method, data=None, timeout=30):
        if method == 'sendMessage':
            self.messages.append(data)
        return True


class MobileLayoutTests(FlowHelpers, unittest.TestCase):
    def test_all_buttons_use_separate_rows_in_menus_and_notifications(self):
        for actor in (2,3,4): self.register(actor)
        self.store.confirm_draw(1,self.store.prepare_draw(1)[0],False)
        self.store.finish(1,1)
        self.service.request_reveal(2)
        client = CapturingTelegram()
        self.bot.tg = client
        self.bot.home(2)
        self.bot.admin(1)
        self.bot.people(1,0)
        while deliver(self.service,client,self.config): pass
        keyboards = [message['reply_markup']['inline_keyboard'] for message in client.messages if 'reply_markup' in message]
        self.assertTrue(keyboards)
        self.assertTrue(all(len(row)==1 for keyboard in keyboards for row in keyboard))
        actions = {button['callback_data'].split('|')[1] for keyboard in keyboards for row in keyboard for button in row}
        self.assertTrue({'chat','reveal_accept','reveal_decline','person'}.issubset(actions))

    def test_long_participant_names_remain_visible_and_selectable(self):
        self.start(2); name = 'Очень длинное имя участника ' * 4
        participant = self.store.register(2,name)
        self.bot.people(1,0)
        text,buttons = self.telegram.messages[-1][1:]
        self.assertIn(name.strip(),text)
        button = next(b for row in buttons for b in row if b['callback_data'].split('|')[1]=='person')
        self.assertLessEqual(len(button['text']),24)
        self.assertEqual(button['callback_data'].split('|')[2],str(participant))
        self.click(1,'person',str(participant),username='organizer')
        self.assertIn(name.strip(),self.telegram.messages[-1][1])
