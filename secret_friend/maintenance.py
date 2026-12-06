"""Offline restoration and administrator recovery, plus online SQLite backup."""
import fcntl
import os
import secrets
import sqlite3
import sys
import tempfile
from pathlib import Path
from .store import INVITE


def main():
    os.umask(0o077)
    db_path = Path(os.environ.get('DB_PATH', '/data/game.sqlite'))
    if len(sys.argv) < 2 or sys.argv[1] not in ('backup','restore','resume','rebind-admin','set-invite'):
        print('Использование: backup | restore --confirm | resume --confirm | rebind-admin --confirm | set-invite --confirm', file=sys.stderr)
        return 2
    action = sys.argv[1]
    if action != 'backup' and sys.argv[2:] != ['--confirm']:
        print('Для операции требуется --confirm.', file=sys.stderr)
        return 2
    lock = None
    if action not in ('backup', 'set-invite'):
        lock = open(str(db_path) + '.lock','a')
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print('Остановите работающий экземпляр бота.', file=sys.stderr)
            return 1
    if action == 'set-invite':
        token = os.environ.get('INITIAL_INVITE', '').strip()
        if not INVITE.fullmatch(token):
            print('Проверьте INITIAL_INVITE в настройках.', file=sys.stderr)
            return 2
        if not db_path.is_file():
            print('База не найдена.', file=sys.stderr)
            return 1
        db = sqlite3.connect(str(db_path), timeout=30, isolation_level=None)
        try:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT version FROM schema_version').fetchone()
            if not row or row[0] != 3:
                raise ValueError('Неподдерживаемая версия базы')
            if db.execute('UPDATE settings SET invite=? WHERE id=1', (token,)).rowcount != 1:
                raise ValueError('Не найдены настройки')
            db.commit()
            print('Пригласительная ссылка обновлена; доступ допущенных пользователей сохранён.')
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
        return 0
    if action == 'resume':
        db = sqlite3.connect(str(db_path))
        try:
            db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('recovery_required','0')")
            db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('skip_pending_updates','1')")
            db.commit()
            print('При следующем запуске ожидающие обновления Telegram будут пропущены.')
        finally: db.close()
        return 0
    if action == 'rebind-admin':
        db = sqlite3.connect(str(db_path))
        try:
            token = secrets.token_urlsafe(32)
            db.execute('UPDATE settings SET admin_id=NULL,invite=? WHERE id=1', (token,))
            db.commit()
            print('Новый секрет приглашения (сохраните в защищённом месте):', token)
            print('Откройте ссылку https://t.me/ИМЯ_БОТА?start=СЕКРЕТ с аккаунта из config.toml.')
        finally: db.close()
        return 0
    fd, temp_path = tempfile.mkstemp(prefix='.secret-friend-', dir=str(db_path.parent) if action == 'restore' else None)
    os.close(fd)
    try:
        if action == 'backup':
            if not db_path.is_file(): raise ValueError('База не найдена')
            source = sqlite3.connect('file:' + str(db_path) + '?mode=ro', uri=True)
            dest = sqlite3.connect(temp_path)
            try: source.backup(dest)
            finally: dest.close(); source.close()
        else:
            with open(temp_path, 'wb') as out:
                while True:
                    chunk = sys.stdin.buffer.read(1024 * 1024)
                    if not chunk: break
                    out.write(chunk)
        db = sqlite3.connect(temp_path)
        try:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or db.execute('SELECT version FROM schema_version').fetchone()[0] != 3:
                raise ValueError('Некорректная или неподдерживаемая резервная копия')
        finally: db.close()
        if action == 'restore':
            db = sqlite3.connect(temp_path)
            try:
                db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('recovery_required','1')")
                db.execute("DELETE FROM confirmations")
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                    db.execute('DELETE FROM sessions')
                db.commit()
            finally: db.close()
        if action == 'backup':
            with open(temp_path, 'rb') as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk: break
                    sys.stdout.buffer.write(chunk)
        else:
            for suffix in ('-wal','-shm','-journal'):
                try: os.unlink(str(db_path) + suffix)
                except FileNotFoundError: pass
            os.replace(temp_path, db_path)
            print('База восстановлена. Проверьте актуальность данных, затем выполните resume --confirm.', file=sys.stderr)
    finally:
        try: os.unlink(temp_path)
        except FileNotFoundError: pass
    return 0


if __name__ == '__main__':
    try: sys.exit(main())
    except (OSError, sqlite3.Error, ValueError, TypeError, IndexError):
        print('Операция не выполнена: проверьте файл и состояние базы.', file=sys.stderr)
        sys.exit(1)
