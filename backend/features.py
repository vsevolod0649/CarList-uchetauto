"""Uploads, automatic metrics and persistent Web Push delivery."""
import io
import json
import logging
import os
import secrets
import threading
from datetime import datetime, timezone
from urllib.parse import urlparse
from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field


def core():
    from . import main
    return main


def initialize_features():
    with core().database() as q:
        q.execute('CREATE TABLE IF NOT EXISTS app_migrations (name VARCHAR(80) PRIMARY KEY)')
        q.execute("SELECT name FROM app_migrations WHERE name='reminders_utc'")
        if not q.fetchone():
            q.execute('SELECT id_napom,datetime_n FROM napoms')
            for row in q.fetchall():
                if row['datetime_n']:
                    utc=row['datetime_n'].astimezone(timezone.utc).replace(tzinfo=None)
                    q.execute('UPDATE napoms SET datetime_n=%s WHERE id_napom=%s',(utc,row['id_napom']))
            q.execute("INSERT INTO app_migrations VALUES('reminders_utc')")
        q.execute('CREATE TABLE IF NOT EXISTS app_photos (path VARCHAR(200) PRIMARY KEY, id_user INT)')
        q.execute('CREATE TABLE IF NOT EXISTS app_push (id INT AUTO_INCREMENT PRIMARY KEY, id_user INT, endpoint TEXT, subscription TEXT, UNIQUE KEY endpoint_hash (endpoint(255)))')
        q.execute("SHOW COLUMNS FROM app_push LIKE 'enabled_at'")
        if not q.fetchone():
            q.execute('ALTER TABLE app_push ADD COLUMN enabled_at DATETIME(6) NULL')
            q.execute('UPDATE app_push SET enabled_at=%s',(datetime.now(timezone.utc).replace(tzinfo=None),))
        q.execute('CREATE TABLE IF NOT EXISTS app_push_sent (subscription_id INT, reminder_id INT, scheduled_at DATETIME, PRIMARY KEY(subscription_id,reminder_id))')


def save_details(q,cid,rid,d):
    q.execute('UPDATE app_record_details SET mileage=%s, category=%s WHERE kind=%s AND record_id=%s',(d.mileage,'full' if d.full_tank else '',d.kind,rid))
    if d.mileage is not None:
        q.execute('UPDATE autos SET probeg=GREATEST(COALESCE(probeg,0),%s) WHERE id_auto=%s',(d.mileage,cid))
    if d.kind=='reminder':
        q.execute('DELETE FROM app_push_sent WHERE reminder_id=%s',(rid,))


def auto_metrics(records,history,start=None,end=None):
    points=[(r['date'],r['mileage']) for r in records if r.get('date') and r.get('mileage') is not None]
    points += [(h['recorded_at'],h['mileage']) for h in history if (not start or h['recorded_at']>=start) and (not end or h['recorded_at']<=end)]
    points.sort()
    distance=points[-1][1]-points[0][1] if len(points)>1 else 0
    # Cost numerator covers the same observed interval as its odometer denominator.
    costs=sum(float(r.get('amount') or 0) for r in records if points and r.get('date') and points[0][0]<=r['date']<=points[-1][0])
    fuels=sorted((r for r in records if r['kind']=='fuel'),key=lambda r:(str(r['date']),r['id']))
    anchor=None; liters=0; used=0; km=0
    for r in fuels:
        mileage=r.get('mileage')
        if anchor is not None: liters+=float(r['obem'])
        if r.get('category')=='full' and mileage is not None:
            if anchor is not None and mileage>anchor:
                used+=liters;km+=mileage-anchor
            anchor=mileage;liters=0
    return {'distance':max(0,distance),'cost_per_km':round(costs/distance,2) if distance>0 else None,'consumption':round(used/km*100,2) if km else None,'fuel_distance':km,'from':points[0][0] if points else None,'to':points[-1][0] if points else None}


class Subscription(BaseModel):
    endpoint:str=Field(max_length=2048)
    keys:dict[str,str]


def install(app):
    m=core()
    @app.post('/api/photos',status_code=201)
    async def upload(request:Request,uid=Depends(m.user)):
        from PIL import Image, ImageOps, UnidentifiedImageError
        raw=bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw)>8*1024*1024: raise HTTPException(413,'Фото должно быть не больше 8 МБ')
        try:
            with Image.open(io.BytesIO(raw)) as im:
                if im.format not in ('JPEG','PNG','WEBP') or im.width*im.height>25000000: raise ValueError()
                im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((1920,1920))
                out=io.BytesIO();im.save(out,format='JPEG',quality=88)
        except (UnidentifiedImageError, ValueError, OSError, Image.DecompressionBombError):
            raise HTTPException(400,'Выберите JPEG, PNG или WebP до 25 мегапикселей')
        name=secrets.token_hex(16)+'.jpg';path='/api/photos/'+name
        folder=m.ROOT/'uploads';folder.mkdir(exist_ok=True)
        with m.database() as q:
            m.lock_user(q,uid)
            q.execute('INSERT INTO app_photos VALUES(%s,%s)',(path,uid))
            (folder/name).write_bytes(out.getvalue())
        return {'path':path}

    @app.get('/api/photos/{name}')
    def photo(name:str,uid=Depends(m.user)):
        if not m.re.fullmatch(r'[a-f0-9]{32}\.jpg',name): raise HTTPException(404)
        with m.database() as q:
            q.execute('SELECT path FROM app_photos WHERE path=%s AND id_user=%s',('/api/photos/'+name,uid))
            if not q.fetchone():raise HTTPException(404)
        return FileResponse(m.ROOT/'uploads'/name,media_type='image/jpeg')

    class PhotoInput(BaseModel):
        photo:str=Field(max_length=200)

    @app.patch('/api/cars/{cid}/photo')
    def change_photo(cid:int,d:PhotoInput,uid=Depends(m.user)):
        with m.database() as q:
            m.owned(q,cid,uid)
            q.execute('SELECT path FROM app_photos WHERE path=%s AND id_user=%s',(d.photo,uid))
            if not q.fetchone():raise HTTPException(400,'Фотография не найдена')
            q.execute('UPDATE autos SET photo=%s WHERE id_auto=%s',(d.photo,cid))
        return {'ok':True}

    @app.get('/sw.js')
    def sw():return FileResponse(m.FRONTEND/'sw.js',media_type='application/javascript')

    @app.get('/api/push/config')
    def config(uid=Depends(m.user)):
        return {'public_key':os.getenv('VAPID_PUBLIC_KEY','') if os.getenv('VAPID_PRIVATE_KEY') and os.getenv('VAPID_SUBJECT') else ''}

    @app.post('/api/push/subscribe')
    def subscribe(d:Subscription,uid=Depends(m.user)):
        u=urlparse(d.endpoint)
        allowed={'fcm.googleapis.com','updates.push.services.mozilla.com','web.push.apple.com'}
        if u.scheme!='https' or u.hostname not in allowed or u.port not in (None,443) or u.username or u.password:
            raise HTTPException(400,'Неподдерживаемый сервис push')
        if set(d.keys)!={'auth','p256dh'} or any(not 16<=len(v)<=256 for v in d.keys.values()):raise HTTPException(400,'Некорректная подписка')
        with m.database() as q:
            from .membership import require_paid
            m.lock_user(q,uid)
            require_paid(q,uid)
            q.execute('INSERT INTO app_push(id_user,endpoint,subscription,enabled_at) VALUES(%s,%s,%s,%s) ON DUPLICATE KEY UPDATE enabled_at=IF(id_user=VALUES(id_user),enabled_at,VALUES(enabled_at)),id_user=VALUES(id_user),subscription=VALUES(subscription)',(uid,d.endpoint,json.dumps(d.model_dump()),datetime.now(timezone.utc).replace(tzinfo=None)))
        return {'ok':True}

    @app.post('/api/push/unsubscribe')
    def unsubscribe(d:Subscription,uid=Depends(m.user)):
        with m.database() as q:q.execute('DELETE FROM app_push WHERE id_user=%s AND endpoint=%s',(uid,d.endpoint))
        return {'ok':True}


def deliver_due():
    from pywebpush import webpush, WebPushException
    m=core()
    with m.database() as q:
        q.execute('''SELECT p.id AS sid,p.subscription,n.id_napom,n.datetime_n,n.descip
          FROM app_push p JOIN users u ON u.id_user=p.id_user
          LEFT JOIN app_admins admin ON admin.phone=CONCAT('+7',RIGHT(u.phone,10))
          LEFT JOIN app_memberships sub ON sub.uid=p.id_user AND sub.expires>UTC_TIMESTAMP()
          JOIN autos a ON a.id_user=p.id_user JOIN napoms n ON n.id_auto=a.id_auto
          LEFT JOIN app_push_sent s ON s.subscription_id=p.id AND s.reminder_id=n.id_napom
          WHERE (admin.phone IS NOT NULL OR sub.uid IS NOT NULL) AND n.datetime_n>=p.enabled_at AND n.datetime_n<=%s AND (s.scheduled_at IS NULL OR s.scheduled_at<>n.datetime_n) LIMIT 100''',(datetime.now(timezone.utc).replace(tzinfo=None),))
        pending=q.fetchall()
    for r in pending:
        try:
            webpush(subscription_info=json.loads(r['subscription']),data=json.dumps({'title':'CarList - Учет Авто','body':r['descip'],'tag':f"reminder-{r['id_napom']}"}),vapid_private_key=os.environ['VAPID_PRIVATE_KEY'],vapid_claims={'sub':os.environ['VAPID_SUBJECT']},timeout=10,ttl=86400)
            with m.database() as q:q.execute('REPLACE INTO app_push_sent VALUES(%s,%s,%s)',(r['sid'],r['id_napom'],r['datetime_n']))
        except WebPushException as e:
            if e.response is not None and e.response.status_code in (404,410):
                with m.database() as q:q.execute('DELETE FROM app_push WHERE id=%s',(r['sid'],))
            else:logging.warning('Push delivery failed for subscription %s',r['sid'])


def start_worker():
    stop=threading.Event()
    def work():
        while not stop.is_set():
            if all(os.getenv(k) for k in ('VAPID_PRIVATE_KEY','VAPID_PUBLIC_KEY','VAPID_SUBJECT')):
                try:deliver_due()
                except Exception:logging.exception('Reminder worker failed; retrying')
            stop.wait(15)
    thread=threading.Thread(target=work,daemon=True);thread.start()
    return stop,thread
