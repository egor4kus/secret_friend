"""Minimal Telegram Bot API client. Never logs requests or response bodies."""
import json
import urllib.error
import urllib.request
import uuid


class TelegramError(Exception):
    def __init__(self, code=0):
        super().__init__('Telegram request failed')
        self.code = code


class Telegram:
    def __init__(self, token):
        self.base = 'https://api.telegram.org/bot' + token + '/'

    def call(self, method, data=None, timeout=30):
        req = urllib.request.Request(self.base + method, data=json.dumps(data or {}).encode(), headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as e:
            code = e.code
            e.close()
            raise TelegramError(code) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise TelegramError() from None
        if not payload.get('ok'):
            raise TelegramError(payload.get('error_code', 0))
        return payload.get('result')

    def send(self, chat, text, buttons=None):
        data = {'chat_id': chat, 'text': text}
        if buttons:
            # A full-width row prevents Telegram from truncating labels on phones.
            data['reply_markup'] = {'inline_keyboard': [[button] for row in buttons for button in row]}
        return self.call('sendMessage', data)

    def document(self, chat, content):
        boundary = uuid.uuid4().hex
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="participants.csv"\r\nContent-Type: text/csv; charset=utf-8\r\n\r\n').encode() + content + f'\r\n--{boundary}--\r\n'.encode()
        req = urllib.request.Request(self.base + 'sendDocument', data=body, headers={'Content-Type': 'multipart/form-data; boundary=' + boundary})
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                if not json.load(response).get('ok'):
                    raise TelegramError()
        except urllib.error.HTTPError as e:
            code = e.code
            e.close()
            raise TelegramError(code) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise TelegramError() from None
