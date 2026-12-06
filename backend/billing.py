"""One-time YooKassa checkout. Each verified order credits 30 days once."""
import os
from uuid import UUID, uuid4

import requests
from fastapi import Depends, HTTPException
from pydantic import BaseModel
from .features import core


def provider(method, path='', **kwargs):
    credentials = (os.getenv('YOOKASSA_SHOP_ID'), os.getenv('YOOKASSA_SECRET_KEY'))
    if not all(credentials):
        raise HTTPException(503, 'Оплата пока не настроена. Обратитесь в поддержку.')
    try:
        response = requests.request(method, 'https://api.yookassa.ru/v3/payments' + path,
                                    auth=credentials, timeout=(5, 15), **kwargs)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError):
        raise HTTPException(502, 'ЮKassa не подтвердила запрос. Попробуйте ещё раз.')


def reconcile(order, payment):
    with core().database() as q:
        q.execute('SELECT * FROM app_payments WHERE order_id=%s FOR UPDATE', (order,))
        row = q.fetchone()
        if (not row or payment.get('metadata', {}).get('order') != order
                or payment.get('amount') != {'value': '129.00', 'currency': 'RUB'}
                or row['payment_id'] not in (None, payment['id'])):
            raise HTTPException(409, 'Данные платежа не совпадают с заказом')
        if row['status'] == 'succeeded':
            return {'status': 'succeeded'}
        status = payment['status']
        if status == 'succeeded':
            if payment.get('paid') is not True:
                raise HTTPException(409, 'Оплата не подтверждена')
            q.execute('''INSERT INTO app_memberships VALUES(%s,UTC_TIMESTAMP()+INTERVAL 30 DAY)
                         ON DUPLICATE KEY UPDATE expires=GREATEST(expires,UTC_TIMESTAMP())+INTERVAL 30 DAY''',
                      (row['uid'],))
        q.execute('UPDATE app_payments SET payment_id=%s,status=%s WHERE order_id=%s',
                  (payment['id'], status, order))
        return {'status': status, 'url': payment.get('confirmation', {}).get('confirmation_url')}


def install(app):
    m = core()

    @app.post('/api/subscription/checkout')
    def checkout(uid=Depends(m.user)):
        return_url = os.getenv('YOOKASSA_RETURN_URL')
        if not return_url:
            raise HTTPException(503, 'Оплата пока не настроена. Обратитесь в поддержку.')
        with m.database() as q:
            m.lock_user(q, uid)
            q.execute("""SELECT * FROM app_payments WHERE uid=%s AND status='pending'
                         AND (payment_id IS NOT NULL OR created>UTC_TIMESTAMP()-INTERVAL 23 HOUR)
                         ORDER BY created DESC LIMIT 1""", (uid,))
            row = q.fetchone()
            order = row['order_id'] if row else str(uuid4())
            if not row:
                q.execute('INSERT INTO app_payments(order_id,uid,created) VALUES(%s,%s,UTC_TIMESTAMP())',
                          (order, uid))
        if row and row['payment_id']:
            payment = provider('GET', '/' + row['payment_id'])
        else:
            payment = provider('POST', headers={'Idempotence-Key': order}, json={
                'amount': {'value': '129.00', 'currency': 'RUB'}, 'capture': True,
                'confirmation': {'type': 'redirect', 'return_url': return_url},
                'description': 'CarList - Учет Авто — подписка на 30 дней', 'metadata': {'order': order}})
        return reconcile(order, payment)

    @app.get('/api/subscription/status')
    def status(uid=Depends(m.user)):
        with m.database() as q:
            q.execute("""SELECT order_id,payment_id FROM app_payments WHERE uid=%s
                         AND status='pending' AND payment_id IS NOT NULL ORDER BY created DESC LIMIT 1""", (uid,))
            row = q.fetchone()
        if row:
            return reconcile(row['order_id'], provider('GET', '/' + row['payment_id']))
        return {'status': 'no_pending'}

    class EventObject(BaseModel):
        id: UUID
        metadata: dict = {}

    class Notification(BaseModel):
        event: str
        object: EventObject

    @app.post('/api/subscription/webhook')
    def webhook(notice: Notification):
        order = notice.object.metadata.get('order')
        if notice.event in ('payment.succeeded', 'payment.canceled') and isinstance(order, str):
            with m.database() as q:
                q.execute('SELECT order_id FROM app_payments WHERE order_id=%s', (order,))
                if not q.fetchone():
                    return {'ok': True}
            reconcile(order, provider('GET', '/' + str(notice.object.id)))
        return {'ok': True}

