"""CarList - Учет Авто: компактный FastAPI + MySQL backend."""
import hashlib
import io
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager, asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from datetime import date as Date
from decimal import Decimal
from pathlib import Path
from typing import Literal
from xml.sax.saxutils import escape

from . import membership, billing
import pymysql
from fastapi import FastAPI, HTTPException, Request, Response, Depends
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / 'frontend'
PRODUCTION = os.getenv('APP_ENV') == 'production'
app = FastAPI(title='CarList - Учет Авто', version='1.0',
              docs_url=None if PRODUCTION else '/docs',
              redoc_url=None if PRODUCTION else '/redoc',
              openapi_url=None if PRODUCTION else '/openapi.json')
LOCK = threading.Lock()
CODES, SESSIONS, LIMITS = {}, {}, {}
KINDS = {'fuel': ('zapravki','id_zapravka','date_z','Заправка'), 'service': ('tos','id_to','date_to','ТО'), 'repair': ('remonts','id_remont','date_r','Ремонт'), 'expense': ('rashods','id_rashod',None,'Расход'), 'document': ('documents','id_document',None,'Документ'), 'reminder': ('napoms','id_napom','datetime_n','Напоминание')}

@contextmanager
def database():
    c = pymysql.connect(host=os.getenv('DB_HOST','localhost'), port=int(os.getenv('DB_PORT','3306')), user=os.getenv('DB_USER','root'), password=os.getenv('DB_PASSWORD','root'), database=os.getenv('DB_NAME','uchetauto'), charset='utf8mb4', cursorclass=pymysql.cursors.DictCursor, connect_timeout=5)
    try:
        yield c.cursor()
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def initialize():
    from .features import initialize_features
    initialize_features()
    # Only supplementary tables; existing business tables and data stay intact.
    with database() as q:
        membership.initialize(q)
        q.execute('CREATE TABLE IF NOT EXISTS app_mileage_history (id INT AUTO_INCREMENT PRIMARY KEY, id_auto INT, recorded_at DATE, mileage INT, INDEX(id_auto))')
        q.execute('CREATE TABLE IF NOT EXISTS app_record_details (kind VARCHAR(20), record_id INT, id_auto INT, recorded_at DATE, mileage INT, category VARCHAR(100), target_mileage INT, done TINYINT DEFAULT 0, PRIMARY KEY(kind, record_id))')

@asynccontextmanager
async def lifespan(app):
    if PRODUCTION and (os.getenv('COOKIE_SECURE') != '1' or not os.getenv('DB_PASSWORD') or os.getenv('DB_USER', 'root') == 'root'):
        raise RuntimeError('Production requires COOKIE_SECURE=1 and a dedicated database user/password')
    initialize()
    from .features import start_worker
    stop, worker = start_worker()
    yield
    stop.set()
    worker.join(timeout=12)

app.router.lifespan_context = lifespan

@app.exception_handler(pymysql.Error)
async def db_error(request, exc):
    return JSONResponse(status_code=503, content={'detail':'База данных недоступна. Проверьте MySQL и настройки подключения.'})

@app.middleware('http')
async def security(request: Request, call_next):
    if request.method not in ('GET','HEAD','OPTIONS'):
        origin = request.headers.get('origin')
        if origin and origin != str(request.base_url).rstrip('/'):
            return JSONResponse(status_code=403, content={'detail':'Недопустимый источник запроса'})
    response = await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Cache-Control']='no-store'
    return response

def user(request: Request):
    token = request.cookies.get('session','')
    with LOCK:
        session = SESSIONS.get(token)
        if not session or session[1] < time.time():
            SESSIONS.pop(token,None)
            raise HTTPException(401,'Войдите в аккаунт')
    return session[0]

class Input(BaseModel):
    model_config=ConfigDict(str_strip_whitespace=True, extra='forbid', allow_inf_nan=False)

class Phone(Input):
    phone: str
    @field_validator('phone')
    @classmethod
    def normalize(cls,v):
        v=re.sub(r'[\s()+-]','',v)
        if not re.fullmatch(r'[78]\d{10}',v): raise ValueError('Введите российский номер из 11 цифр')
        return '+7'+v[1:]

class Login(Phone):
    code: str = Field(pattern=r'^[0-9]{4}$')

@app.post('/api/auth/code')
def code(data: Phone, request: Request):
    if PRODUCTION:
        raise HTTPException(503, 'CarList скоро откроется. Подключаем вход по звонку.')
    if request.client.host not in ('127.0.0.1','::1','testclient'):
        raise HTTPException(403,'Вход доступен только на компьютере сервера.')
    now=time.time()
    with LOCK:
        for key in list(CODES):
            if CODES[key][1]<now: CODES.pop(key,None)
        for key in list(LIMITS):
            if LIMITS[key]<now-60: LIMITS.pop(key,None)
        if LIMITS.get(data.phone,0)>now-30: raise HTTPException(429,'Повторите запрос через 30 секунд')
        value=f'{secrets.randbelow(10000):04d}'
        CODES[data.phone]=[hashlib.sha256(value.encode()).hexdigest(),now+300,0]
        LIMITS[data.phone]=now
    print(f'[AUTH] phone={data.phone} code={value} expires_in=300s', flush=True)
    return {'demo_code':value,'message':'Тестовый режим: звонок не выполняется. Код действует 5 минут.'}

@app.post('/api/auth/login')
def login(data: Login, response: Response):
    if PRODUCTION:
        raise HTTPException(503, 'Вход по звонку пока недоступен.')
    with LOCK:
        item=CODES.get(data.phone)
        if not item or item[1]<time.time() or item[2]>=5: raise HTTPException(400,'Запросите новый код')
        item[2]+=1
        if not secrets.compare_digest(item[0],hashlib.sha256(data.code.encode()).hexdigest()): raise HTTPException(400,'Неверный код')
        CODES.pop(data.phone)
    with database() as q:
        q.execute('SELECT * FROM users WHERE phone IN (%s,%s) ORDER BY id_user LIMIT 1 FOR UPDATE',(data.phone,'8'+data.phone[2:]))
        account=q.fetchone()
        if not account:
            q.execute('INSERT INTO users(phone) VALUES (%s)',(data.phone,)); uid=q.lastrowid
        else: uid=account['id_user']
        token=secrets.token_urlsafe(32)
        with LOCK:
            for key in list(SESSIONS):
                if SESSIONS[key][1]<time.time(): SESSIONS.pop(key,None)
            SESSIONS[token]=(uid,time.time()+86400)
    response.set_cookie('session',token,httponly=True,samesite='strict',secure=os.getenv('COOKIE_SECURE')=='1',max_age=86400)
    return {'ok':True}

@app.post('/api/auth/logout')
def logout(request: Request,response: Response):
    with LOCK: SESSIONS.pop(request.cookies.get('session',''),None)
    response.delete_cookie('session')
    return {'ok':True}

def lock_user(q, uid):
    q.execute('SELECT phone FROM users WHERE id_user=%s FOR UPDATE', (uid,))
    row = q.fetchone()
    if not row:
        raise HTTPException(401, 'Войдите в аккаунт')
    return row

def owned(q, car_id, uid):
    q.execute('SELECT * FROM autos WHERE id_auto=%s AND id_user=%s FOR UPDATE',(car_id,uid))
    car=q.fetchone()
    if not car: raise HTTPException(404,'Автомобиль не найден')
    return car

class Car(Input):
    marka: str=Field(min_length=1,max_length=20)
    model: str=Field(min_length=1,max_length=40)
    year: int=Field(ge=1886,le=date.today().year+1)
    number: str=Field(min_length=1,max_length=9)
    probeg: int=Field(ge=0,le=2000000000)
    photo: str=Field(default='',max_length=200)
    @field_validator('photo')
    @classmethod
    def photo_url(cls,v):
        if v and not re.fullmatch(r'/api/photos/[a-f0-9]{32}\.jpg',v): raise ValueError('Загрузите фотографию файлом')
        return v

@app.get('/api/me')
def me(uid=Depends(user)):
    with database() as q:
        q.execute('SELECT phone FROM users WHERE id_user=%s',(uid,)); account=q.fetchone()
        if not account: raise HTTPException(401,'Войдите в аккаунт')
        q.execute('SELECT * FROM autos WHERE id_user=%s ORDER BY id_auto',(uid,)); cars=q.fetchall()
        return {'phone':account['phone'],'cars':cars, 'is_admin':membership.is_admin(q,uid),
                'expires':membership.expiry(q,uid)}

@app.post('/api/cars',status_code=201)
def add_car(data:Car,uid=Depends(user)):
    with database() as q:
        if data.photo:
            q.execute('SELECT id_user FROM app_photos WHERE path=%s AND id_user=%s',(data.photo,uid))
            if not q.fetchone(): raise HTTPException(400,'Фотография не найдена')
        q.execute('INSERT INTO autos(id_user,marka,model,year,number,probeg,photo) VALUES(%s,%s,%s,%s,%s,%s,%s)',(uid,data.marka,data.model,data.year,data.number.upper(),data.probeg,data.photo))
        cid=q.lastrowid
        q.execute('INSERT INTO app_mileage_history(id_auto,recorded_at,mileage) VALUES(%s,%s,%s)',(cid,date.today(),data.probeg))
    return {'id':cid}

class CarEdit(Car):
    photo: str | None = None

@app.put('/api/cars/{cid}')
def edit_car(cid:int,data:CarEdit,uid=Depends(user)):
    with database() as q:
        car=owned(q,cid,uid)
        if data.probeg<(car['probeg'] or 0): raise HTTPException(400,'Новый пробег не может быть меньше текущего')
        photo=car.get('photo') if data.photo is None else data.photo
        if data.photo:
            q.execute('SELECT path FROM app_photos WHERE path=%s AND id_user=%s',(data.photo,uid))
            if not q.fetchone(): raise HTTPException(400,'Фотография не найдена')
        q.execute('UPDATE autos SET marka=%s,model=%s,year=%s,number=%s,probeg=%s,photo=%s WHERE id_auto=%s',(data.marka,data.model,data.year,data.number.upper(),data.probeg,photo,cid))
        if data.probeg != car['probeg']:
            q.execute('INSERT INTO app_mileage_history(id_auto,recorded_at,mileage) VALUES(%s,%s,%s)',(cid,date.today(),data.probeg))
    return {'ok':True}

class Mileage(Input):
    probeg:int=Field(ge=0,le=2000000000)

@app.patch('/api/cars/{cid}/mileage')
def mileage(cid:int,data:Mileage,uid=Depends(user)):
    with database() as q:
        car=owned(q,cid,uid)
        if data.probeg<(car['probeg'] or 0): raise HTTPException(400,'Новый пробег не может быть меньше текущего')
        q.execute('INSERT INTO app_mileage_history(id_auto,recorded_at,mileage) VALUES(%s,%s,%s)',(cid,date.today(),data.probeg))
        q.execute('UPDATE autos SET probeg=%s WHERE id_auto=%s',(data.probeg,cid))
    return {'ok':True}

def remove_car_data(q, cid):
    q.execute('''DELETE s FROM app_push_sent s JOIN napoms n ON n.id_napom=s.reminder_id
                 WHERE n.id_auto=%s''', (cid,))
    for table in [x[0] for x in KINDS.values()]+['app_record_details','app_mileage_history']:
        q.execute(f'DELETE FROM `{table}` WHERE id_auto=%s',(cid,))
    q.execute('DELETE FROM autos WHERE id_auto=%s',(cid,))

@app.delete('/api/cars/{cid}')
def delete_car(cid:int,uid=Depends(user)):
    with database() as q:
        owned(q,cid,uid)
        remove_car_data(q,cid)
    return {'ok':True}

class Record(Input):
    kind:Literal['fuel','service','repair','expense','document','reminder']
    date:Date=Field(default_factory=Date.today)
    amount:Decimal=Field(default=0,ge=0,le=99999999,max_digits=10,decimal_places=2)
    description:str=Field(default='',max_length=400)
    fuel_type:Literal['АИ-92','АИ-95','АИ-98','АИ-100','ДТ','Газ']='АИ-95'
    volume:Decimal=Field(default=0,ge=0,le=9999,max_digits=7,decimal_places=2)
    price:Decimal=Field(default=0,ge=0,le=9999,max_digits=7,decimal_places=2)
    document_type:Literal['ОСАГО','КАСКО','СТС','ПТС']='ОСАГО'
    seria:int=Field(default=0,ge=0,le=2147483647)
    number:int=Field(default=0,ge=0,le=2147483647)
    expires:Date|None=None
    remind_at:datetime|None=None
    mileage:int|None=Field(default=None,ge=0,le=2000000000)
    full_tank:bool=False
    fuel_mode:Literal['volume','amount']='volume'
    @model_validator(mode='after')
    def valid(self):
        if self.kind=='fuel':
            if self.price<=0: raise ValueError('Цена должна быть больше нуля')
            if self.fuel_mode=='amount':
                self.volume=(self.amount/self.price).quantize(Decimal('.01'))
            else: self.amount=(self.volume*self.price).quantize(Decimal('.01'))
            if not 0<self.volume<=9999 or not 0<self.amount<=99999999: raise ValueError('Проверьте объём и сумму заправки')
        if self.kind in ('service','repair','expense','reminder') and not self.description: raise ValueError('Добавьте описание')
        if self.kind=='document' and (not self.expires or self.expires<self.date): raise ValueError('Проверьте срок действия документа')
        if self.kind=='reminder':
            if not self.remind_at or self.remind_at.tzinfo is None or self.remind_at<datetime.now(timezone.utc)-timedelta(minutes=1): raise ValueError('Выберите будущее время с часовым поясом')
            self.remind_at=self.remind_at.astimezone(timezone.utc)
        return self

def record_values(d):
    if d.kind=='fuel': return ['date_z','type','obem','price','amount'],[d.date,d.fuel_type,d.volume,d.price,d.amount]
    if d.kind in ('service','repair'): return [KINDS[d.kind][2],'amount','descip'],[d.date,d.amount,d.description]
    if d.kind=='expense': return ['amount','descip'],[d.amount,d.description]
    if d.kind=='document': return ['type','seria','number','ot','do'],[d.document_type,d.seria,d.number,d.date,d.expires]
    return ['datetime_n','descip'],[d.remind_at.replace(tzinfo=None),d.description]

@app.post('/api/cars/{cid}/records',status_code=201)
def add_record(cid:int,data:Record,uid=Depends(user)):
    columns,values=record_values(data); table,pk,*_=KINDS[data.kind]
    with database() as q:
        owned(q,cid,uid)
        if data.kind == 'reminder': membership.require_paid(q,uid)
        q.execute(f'INSERT INTO `{table}` (id_auto,'+','.join(f'`{c}`' for c in columns)+') VALUES ('+','.join(['%s']*(len(values)+1))+')',[cid]+values)
        rid=q.lastrowid
        q.execute('INSERT INTO app_record_details(kind,record_id,id_auto,recorded_at) VALUES(%s,%s,%s,%s)',(data.kind,rid,cid,data.date))
        from .features import save_details
        save_details(q,cid,rid,data)
    return {'id':rid}

@app.put('/api/cars/{cid}/records/{rid}')
def edit_record(cid:int,rid:int,data:Record,uid=Depends(user)):
    columns,values=record_values(data); table,pk,*_=KINDS[data.kind]
    with database() as q:
        owned(q,cid,uid)
        if data.kind == 'reminder': membership.require_paid(q,uid)
        q.execute(f'SELECT `{pk}` FROM `{table}` WHERE `{pk}`=%s AND id_auto=%s',(rid,cid))
        if not q.fetchone(): raise HTTPException(404,'Запись не найдена')
        q.execute(f'UPDATE `{table}` SET '+','.join(f'`{c}`=%s' for c in columns)+f' WHERE `{pk}`=%s AND id_auto=%s',values+[rid,cid])
        q.execute('INSERT INTO app_record_details(kind,record_id,id_auto,recorded_at) VALUES(%s,%s,%s,%s) ON DUPLICATE KEY UPDATE recorded_at=VALUES(recorded_at)',(data.kind,rid,cid,data.date))
        from .features import save_details
        save_details(q,cid,rid,data)
    return {'ok':True}

@app.delete('/api/cars/{cid}/records/{kind}/{rid}')
def delete_record(cid:int,kind:str,rid:int,uid=Depends(user)):
    if kind not in KINDS: raise HTTPException(404,'Категория не найдена')
    table,pk,*_=KINDS[kind]
    with database() as q:
        owned(q,cid,uid)
        if kind == 'reminder': membership.require_paid(q,uid)
        q.execute(f'DELETE FROM `{table}` WHERE `{pk}`=%s AND id_auto=%s',(rid,cid))
        if not q.rowcount: raise HTTPException(404,'Запись не найдена')
        q.execute('DELETE FROM app_record_details WHERE kind=%s AND record_id=%s AND id_auto=%s',(kind,rid,cid))
    return {'ok':True}

def dashboard(cid,uid,start=None,end=None):
    if start and end and start>end: raise HTTPException(400,'Начало периода позже окончания')
    records=[]; documents=[]; reminders=[]
    with database() as q:
        car=owned(q,cid,uid)
        paid = membership.has_access(q,uid)
        for kind,(table,pk,dt,label) in KINDS.items():
            if kind == 'reminder' and not paid: continue
            q.execute(f'SELECT t.*, m.recorded_at, m.mileage, m.category FROM `{table}` t LEFT JOIN app_record_details m ON m.kind=%s AND m.record_id=t.`{pk}` WHERE t.id_auto=%s',(kind,cid))
            for r in q.fetchall():
                r['id']=r[pk]; r['kind']=kind
                if kind=='document':
                    r['expired']=bool(r['do'] and r['do']<date.today()); documents.append(r); continue
                if kind=='reminder':
                    r['datetime_n']=r['datetime_n'].replace(tzinfo=timezone.utc) if r['datetime_n'] else None
                    r['due']=bool(r['datetime_n'] and r['datetime_n']<=datetime.now(timezone.utc)); reminders.append(r); continue
                day=r.get(dt) if dt else r.get('recorded_at')
                r['date']=day; r['description']=r.get('descip') or f"{r.get('type','')} · {r.get('obem',0):g} л"
                # Legacy undated expenses only appear in the all-time view.
                if start and (not day or day<start): continue
                if end and (not day or day>end): continue
                records.append(r)
        history = []
        if paid:
            q.execute('SELECT recorded_at,mileage FROM app_mileage_history WHERE id_auto=%s ORDER BY recorded_at,id',(cid,))
            history=q.fetchall()
    records.sort(key=lambda r: (str(r['date'] or ''),r['id']),reverse=True)
    totals={k:round(sum(float(r.get('amount') or 0) for r in records if r['kind']==k),2) for k in ('fuel','service','repair','expense')}
    reminders.sort(key=lambda r:str(r['datetime_n']))
    total=round(sum(totals.values()),2)
    from .features import auto_metrics
    automatic=auto_metrics(records,history,start,end) if paid else None
    return dict(automatic=automatic,car=car,records=records,documents=documents,reminders=reminders,totals=totals if paid else None,total=total if paid else None,liters=round(sum(float(r['obem']) for r in records if r['kind']=='fuel'),2) if paid else None,history=history)

@app.get('/api/cars/{cid}')
def get_car(cid:int,start:date|None=None,end:date|None=None,uid=Depends(user)):
    return dashboard(cid,uid,start,end)

@app.get('/api/cars/{cid}/report.pdf')
def report(cid:int,start:date|None=None,end:date|None=None,uid=Depends(user)):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer
    data=dashboard(cid,uid,start,end)
    font=next((p for p in [Path(os.getenv('PDF_FONT','')),Path('C:/Windows/Fonts/arial.ttf'),Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')] if p.is_file()),None)
    if not font: raise HTTPException(503,'Укажите PDF_FONT — путь к TTF со шрифтом кириллицы')
    pdfmetrics.registerFont(TTFont('AutoFont',str(font)))
    styles=getSampleStyleSheet()
    for s in styles.byName.values(): s.fontName='AutoFont'
    c=data['car']; parts=[Paragraph(escape(f"CarList - Учет Авто • {c['marka']} {c['model']}"),styles['Title']),Spacer(1,16),Paragraph(escape(f"Период: {start or 'всё время'} — {end or 'сегодня'}. Пробег: {c['probeg']} км."),styles['Normal']),Spacer(1,12)]
    for r in data['records']:
        parts.extend([Paragraph(escape(f"{r['date'] or 'Дата не указана'} | {KINDS[r['kind']][3]} | {r['description']} | {float(r['amount'] or 0):,.2f} руб."),styles['Normal']),Spacer(1,8)])
    report_total=sum(r['amount'] or 0 for r in data['records'])
    parts.append(Paragraph(f"Всего расходов: {report_total:,.2f} руб.",styles['Heading2']))
    out=io.BytesIO(); SimpleDocTemplate(out,title='Отчёт CarList - Учет Авто').build(parts)
    return Response(out.getvalue(),media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="auto-{cid}.pdf"'})

@app.get('/api/public-config')
def public_config():
    return {'login_available': not PRODUCTION, 'name': 'CarList - Учет Авто'}

@app.get('/healthz', include_in_schema=False)
def health():
    with database() as q:
        q.execute('SELECT 1')
    return {'status': 'ok'}

@app.get('/',include_in_schema=False)
def index(): return FileResponse(FRONTEND/'index.html')


@app.get('/account.js',include_in_schema=False)
def account_script(): return FileResponse(FRONTEND/'account.js',media_type='application/javascript')

@app.get('/ui.js',include_in_schema=False)
def ui(): return FileResponse(FRONTEND/'ui.js',media_type='application/javascript')

@app.get('/style.css',include_in_schema=False)
def css(): return FileResponse(FRONTEND/'style.css',media_type='text/css')

from .features import install
install(app)
membership.install(app)
billing.install(app)
