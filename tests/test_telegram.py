import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from secret_friend.telegram import Telegram, TelegramError


class Handler(BaseHTTPRequestHandler):
    seen = []
    def log_message(self, *args):
        pass
    def do_POST(self):
        content = self.rfile.read(int(self.headers['Content-Length']))
        Handler.seen.append((self.path, content, self.headers['Content-Type']))
        if self.path.endswith('/fail'):
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(json.dumps({'ok':True,'result':{'message_id':1}}).encode())


class TelegramTests(unittest.TestCase):
    def test_api_requests_and_errors(self):
        server = HTTPServer(('127.0.0.1',0),Handler)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            Handler.seen.clear()
            client = Telegram('test')
            client.base = f'http://127.0.0.1:{server.server_port}/bot-test/'
            buttons = [[{'text':'Написать получателю','callback_data':'1|chat|to_recipient'},
                        {'text':'Написать дарителю','callback_data':'1|chat|to_giver'}],
                       [{'text':'Назад','callback_data':'1|home|'}]]
            client.send(42, 'Привет', buttons)
            client.document(42, b'example')
            payload = json.loads(Handler.seen[0][1])
            self.assertEqual(payload['text'],'Привет')
            self.assertEqual(payload['reply_markup']['inline_keyboard'], [[buttons[0][0]], [buttons[0][1]], [buttons[1][0]]])
            self.assertIn(b'example', Handler.seen[1][1])
            with self.assertRaises(TelegramError) as error:
                client.call('fail')
            self.assertEqual(error.exception.code,403)
            self.assertNotIn('bot-test',str(error.exception))
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
