import fcntl
from contextlib import ExitStack
import os
import sqlite3
import sys
import time
from pathlib import Path

from .bot import Bot
from .config import load_config
from .delivery import deliver
from .services import Services
from .store import Store
from .telegram import Telegram, TelegramError


def main():
    with ExitStack() as stack:
        return run(stack)


def run(stack):
    try:
        config = load_config()
        Path(config.db_path).parent.mkdir(parents=True, exist_ok=True)
        os.umask(0o077)
        lock = stack.enter_context(open(config.db_path + '.lock', 'a'))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError('Уже запущен другой экземпляр с этой базой') from None
        store = Store(config.db_path, config.admin, config.invite)
        service = Services(store)
        if config.mail_configured:
            service.retry_email_on_startup()
        telegram = Telegram(config.token)
        me = telegram.call('getMe')
        telegram.call('deleteWebhook', {'drop_pending_updates': False})
        recovery = service.recovery_state()
        if recovery.get('recovery_required') == '1':
            raise ValueError('После восстановления проверьте данные и выполните maintenance resume --confirm')
        if recovery.get('skip_pending_updates') == '1':
            pending = telegram.call('getUpdates', {'offset':-1, 'timeout':0, 'allowed_updates':['message','callback_query']})
            service.skip_updates_complete(pending[-1]['update_id'] + 1 if pending else 0)
        bot = Bot(store, service, telegram, config, me['username'])
    except (sqlite3.Error, RuntimeError):
        print('Ошибка запуска: не удалось проверить базу данных. Данные не удалены.', file=sys.stderr, flush=True)
        return 1
    except (ValueError, TelegramError, OSError) as exc:
        print('Ошибка запуска:', str(exc), file=sys.stderr, flush=True)
        return 1
    print('Бот запущен', flush=True)
    while True:
        try:
            sent = deliver(service, telegram, config)
            updates = telegram.call('getUpdates', {'offset':service.offset(), 'timeout':0 if sent else 3, 'allowed_updates':['message','callback_query']}, timeout=10)
            Path('/tmp/secret-friend-heartbeat').touch()
            for update in updates:
                service.save_offset(update['update_id'] + 1)
                try:
                    bot.process(update)
                except Exception:
                    print('Не удалось обработать обновление; проверьте состояние бота.', file=sys.stderr, flush=True)
        except TelegramError:
            print('Telegram недоступен; повторяем подключение.', file=sys.stderr, flush=True)
            time.sleep(3)
        except Exception:
            print('Ошибка обработки очереди; повторяем попытку.', file=sys.stderr, flush=True)
            time.sleep(3)


if __name__ == '__main__':
    sys.exit(main())
