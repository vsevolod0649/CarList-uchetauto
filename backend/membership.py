"""Account roles, paid access and shared support inbox."""
from datetime import timezone
import logging
import re
from fastapi import Depends, HTTPException
from pydantic import Field
from .features import core

OWNER = '+79148566734'
PERMANENT_ADMINS = (OWNER, '+79999999999')


def initialize(q):
    q.execute('CREATE TABLE IF NOT EXISTS app_admins (phone VARCHAR(12) PRIMARY KEY)')
    q.executemany('INSERT IGNORE INTO app_admins (phone) VALUES (%s)', [(phone,) for phone in PERMANENT_ADMINS])
    q.execute('CREATE TABLE IF NOT EXISTS app_memberships (uid INT PRIMARY KEY, expires DATETIME NOT NULL)')
    q.execute('''CREATE TABLE IF NOT EXISTS app_payments (
        order_id CHAR(36) PRIMARY KEY, uid INT NOT NULL, payment_id VARCHAR(64) UNIQUE,
        status VARCHAR(16) NOT NULL DEFAULT 'pending', created DATETIME NOT NULL,
        INDEX(uid,status))''')
    q.execute('''CREATE TABLE IF NOT EXISTS app_messages (
        id BIGINT PRIMARY KEY AUTO_INCREMENT, uid INT NOT NULL, sender INT NOT NULL,
        staff BOOLEAN NOT NULL, body VARCHAR(2000) NOT NULL, sent DATETIME NOT NULL,
        INDEX(uid,id)) DEFAULT CHARSET=utf8mb4''')
    q.execute('''CREATE TABLE IF NOT EXISTS app_chat_reads (
        admin_id INT NOT NULL, uid INT NOT NULL, last_id BIGINT NOT NULL,
        PRIMARY KEY(admin_id,uid))''')


def expiry(q, uid):
    q.execute('SELECT expires FROM app_memberships WHERE uid=%s AND expires>UTC_TIMESTAMP()', (uid,))
    row = q.fetchone()
    return row['expires'].replace(tzinfo=timezone.utc) if row else None


def has_access(q, uid):
    return is_admin(q, uid) or bool(expiry(q, uid))


def require_paid(q, uid):
    if not has_access(q, uid):
        raise HTTPException(403, 'Эта функция доступна по подписке.')


def is_admin(q, uid):
    q.execute("""SELECT a.phone FROM users u JOIN app_admins a
                 ON a.phone=CONCAT('+7',RIGHT(u.phone,10)) WHERE u.id_user=%s""", (uid,))
    return bool(q.fetchone())


def require_admin(q, uid):
    if not is_admin(q, uid):
        raise HTTPException(403, 'Требуются права администратора')


def install(app):
    m = core()

    class Message(m.Input):
        body: str = Field(min_length=1, max_length=2000)

    @app.get('/api/admin/accounts')
    def accounts(search: str = '', uid=Depends(m.user)):
        with m.database() as q:
            require_admin(q, uid)
            digits = re.sub(r'\D', '', search)
            rows = []
            if 3 <= len(digits) <= 11:
                if len(digits) == 11 and digits[0] in '78':
                    digits = digits[1:]
                q.execute('SELECT id_user,phone FROM users WHERE phone LIKE %s ORDER BY phone,id_user LIMIT 21',
                          ('%' + digits + '%',))
                rows = q.fetchall()
            return {'accounts': rows[:20], 'more': len(rows) > 20, 'current': uid, 'owner': OWNER,
                    'permanent_admins': PERMANENT_ADMINS}

    def lock_accounts(q, ids):
        rows = {}
        for account_id in sorted(set(ids)):
            q.execute('SELECT phone FROM users WHERE id_user=%s FOR UPDATE', (account_id,))
            row = q.fetchone()
            if not row:
                raise HTTPException(404, 'Аккаунт не найден. Обновите список.')
            rows[account_id] = '+7' + row['phone'][-10:]
        return rows

    @app.post('/api/admin/accounts/{source}/transfer/{target}')
    def transfer_account(source: int, target: int, uid=Depends(m.user)):
        with m.database() as q:
            require_admin(q, uid)
            if source == target:
                raise HTTPException(400, 'Выберите два разных аккаунта')
            phones = lock_accounts(q, (source, target))
            if phones[source] == OWNER and source != uid:
                raise HTTPException(403, 'Данные основного администратора может переносить только он сам')
            for table in ('autos', 'app_photos'):
                q.execute(f'UPDATE {table} SET id_user=%s WHERE id_user=%s', (target, source))
            q.execute('UPDATE app_payments SET uid=%s WHERE uid=%s', (target, source))
            q.execute('SELECT expires FROM app_memberships WHERE uid=%s AND expires>UTC_TIMESTAMP() FOR UPDATE', (source,))
            subscription = q.fetchone()
            if subscription:
                q.execute('''INSERT INTO app_memberships(uid,expires) VALUES(%s,%s)
                             ON DUPLICATE KEY UPDATE expires=TIMESTAMPADD(SECOND,
                             TIMESTAMPDIFF(SECOND,UTC_TIMESTAMP(),VALUES(expires)),
                             GREATEST(expires,UTC_TIMESTAMP()))''', (target, subscription['expires']))
            q.execute('DELETE FROM app_memberships WHERE uid=%s', (source,))
            q.execute('UPDATE app_messages SET sender=%s WHERE uid=%s AND staff=0', (target, source))
            q.execute('UPDATE app_messages SET uid=%s WHERE uid=%s', (target, source))
            if q.rowcount:
                # Reopen the merged thread so older incoming messages cannot be skipped.
                q.execute('DELETE FROM app_chat_reads WHERE uid IN (%s,%s)', (source, target))
        return {'ok': True}

    @app.delete('/api/admin/accounts/{source}')
    def delete_account(source: int, uid=Depends(m.user)):
        with m.database() as q:
            require_admin(q, uid)
            phone = lock_accounts(q, (source,))[source]
            if source == uid or phone in PERMANENT_ADMINS:
                raise HTTPException(400, 'Нельзя удалить свой аккаунт или аккаунт постоянного администратора')
            q.execute('SELECT id_auto FROM autos WHERE id_user=%s FOR UPDATE', (source,))
            for car in q.fetchall():
                m.remove_car_data(q, car['id_auto'])
            q.execute('SELECT path FROM app_photos WHERE id_user=%s FOR UPDATE', (source,))
            photos = q.fetchall()
            q.execute('DELETE s FROM app_push_sent s JOIN app_push p ON p.id=s.subscription_id WHERE p.id_user=%s', (source,))
            for table in ('app_push', 'app_photos'):
                q.execute(f'DELETE FROM {table} WHERE id_user=%s', (source,))
            for table in ('app_payments', 'app_memberships', 'app_messages'):
                q.execute(f'DELETE FROM {table} WHERE uid=%s', (source,))
            q.execute('DELETE FROM app_chat_reads WHERE uid=%s OR admin_id=%s', (source, source))
            q.execute('DELETE FROM app_admins WHERE phone=%s', (phone,))
            q.execute('DELETE FROM users WHERE id_user=%s', (source,))
        with m.LOCK:
            m.CODES.pop(phone, None)
            for token, session in list(m.SESSIONS.items()):
                if session[0] == source:
                    del m.SESSIONS[token]
        for photo in photos:
            match = re.fullmatch(r'/api/photos/([a-f0-9]{32}\.jpg)', photo['path'])
            if match:
                try:
                    (m.ROOT / 'uploads' / match[1]).unlink(missing_ok=True)
                except OSError:
                    logging.exception('Не удалось удалить файл фотографии %s', match[1])
        return {'ok': True}

    @app.get('/api/admin/unread')
    def unread(uid=Depends(m.user)):
        with m.database() as q:
            require_admin(q, uid)
            q.execute('''SELECT COUNT(*) AS unread FROM app_messages m
                         LEFT JOIN app_chat_reads r ON r.uid=m.uid AND r.admin_id=%s
                         WHERE m.staff=0 AND m.id>COALESCE(r.last_id,0)''', (uid,))
            return q.fetchone()

    @app.get('/api/admin')
    def admin_panel(uid=Depends(m.user)):
        with m.database() as q:
            require_admin(q, uid)
            q.execute('SELECT phone FROM app_admins ORDER BY phone')
            admins = [r['phone'] for r in q.fetchall()]
            q.execute('''SELECT u.id_user AS uid, u.phone, MAX(m.id) AS latest, MAX(m.sent) AS latest_at,
                         SUM(m.staff=0 AND m.id>COALESCE(r.last_id,0)) AS unread
                         FROM app_messages m JOIN users u ON m.uid=u.id_user
                         LEFT JOIN app_chat_reads r ON r.uid=m.uid AND r.admin_id=%s
                         GROUP BY u.id_user,u.phone ORDER BY latest_at DESC, latest DESC''', (uid,))
            chats = q.fetchall()
            for chat in chats:
                chat['latest_at'] = chat['latest_at'].replace(tzinfo=timezone.utc)
            return {'admins': admins, 'chats': chats, 'owner': OWNER, 'permanent_admins': PERMANENT_ADMINS}

    @app.put('/api/admin/roles')
    @app.delete('/api/admin/roles')
    def role(d: m.Phone, request: m.Request, uid=Depends(m.user)):
        with m.database() as q:
            require_admin(q, uid)
            if request.method == 'PUT':
                q.execute('INSERT IGNORE INTO app_admins VALUES (%s)', (d.phone,))
            else:
                if d.phone in PERMANENT_ADMINS:
                    raise HTTPException(400, 'Права этого администратора постоянны')
                q.execute('DELETE FROM app_admins WHERE phone=%s', (d.phone,))
        return {'ok': True}

    def messages(q, target):
        q.execute('SELECT id,staff,body,sent FROM app_messages WHERE uid=%s ORDER BY id', (target,))
        rows = q.fetchall()
        for row in rows:
            row['sent'] = row['sent'].replace(tzinfo=timezone.utc)
        return rows

    def send(q, target, sender, staff, body):
        q.execute('INSERT INTO app_messages(uid,sender,staff,body,sent) VALUES(%s,%s,%s,%s,UTC_TIMESTAMP())',
                  (target, sender, staff, body))
        return {'id': q.lastrowid}

    @app.get('/api/support')
    def inbox(uid=Depends(m.user)):
        with m.database() as q:
            return messages(q, uid)

    @app.post('/api/support')
    def contact(d: Message, uid=Depends(m.user)):
        with m.database() as q:
            m.lock_user(q, uid)
            return send(q, uid, uid, False, d.body)

    @app.get('/api/admin/chats/{target}')
    def conversation(target: int, uid=Depends(m.user)):
        with m.database() as q:
            require_admin(q, uid)
            return messages(q, target)

    @app.post('/api/admin/chats/{target}')
    def reply(target: int, d: Message, uid=Depends(m.user)):
        with m.database() as q:
            require_admin(q, uid)
            lock_accounts(q, (uid, target))
            q.execute('SELECT id FROM app_messages WHERE uid=%s LIMIT 1 FOR UPDATE', (target,))
            if not q.fetchone():
                raise HTTPException(404, 'Обращение не найдено')
            return send(q, target, uid, True, d.body)

    @app.put('/api/admin/chats/{target}/read/{message_id}')
    def mark_read(target: int, message_id: int, uid=Depends(m.user)):
        with m.database() as q:
            require_admin(q, uid)
            q.execute('''INSERT INTO app_chat_reads(admin_id,uid,last_id)
                         SELECT %s,uid,id FROM app_messages WHERE uid=%s AND id=%s AND staff=0
                         ON DUPLICATE KEY UPDATE last_id=GREATEST(last_id,VALUES(last_id))''',
                      (uid, target, message_id))
        return {'ok': True}
