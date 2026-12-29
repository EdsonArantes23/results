"""BLUECORE | Match Results. Single worker, separate token."""
import json, secrets
from concurrent.futures import ThreadPoolExecutor
import events, chelsea, buffer_x
import os, io, sqlite3, time, sys, logging, hashlib, re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urlparse
import requests
import espn_calendar as cal
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv('DATA_DIR') or ROOT/'data')
BASE = 'https://site.api.espn.com/apis/site/v2/sports/soccer/'
CHAT = int(os.getenv('CHAT_ID','-1005738950966'))
OWNER = int(os.getenv('ADMIN_ID','417850992'))
TOKEN = os.getenv('BOT_TOKEN','').strip()
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(message)s')
log = logging.info

def espn(path):
    try:
        r=requests.get(BASE+path,timeout=(2.5,4))
        r.raise_for_status()
        return r.json()
    except (requests.RequestException,ValueError) as err:
        report(err,'ESPN '+path)
        raise
def number(x):
    if isinstance(x,dict):
        x=x.get('value',x.get('displayValue'))
    if not re.fullmatch(r'\d{1,2}(?:\.0)?',str(x)):
        raise ValueError('score missing')
    return int(float(x))

def parse(e):
    row=cal.fixture(e)
    if not row or not row['league'] or row['ts'] is None or row['status']!='post': return
    c=e['competitions'][0]
    s=c['status']['type']
    if s.get('completed') is not True or s.get('state')!='post':
        return
    detail=str(s.get('shortDetail','')).upper()
    kind=str(s.get('name') or '').upper()
    if not (kind in ('STATUS_FULL_TIME','STATUS_FINAL','STATUS_FINAL_AET','STATUS_FINAL_PEN','STATUS_END_SHOOTOUT','STATUS_FULL_TIME_PEN','STATUS_FULL_TIME_AET') or detail in ('FT','AET','PEN','FT-PENS','FT-PEN','FT-AET')):
        return
    sides={x['homeAway']:x for x in c['competitors']}
    teams=[sides[k] for k in ('home','away')]
    ids=[str(x['team']['id']) for x in teams]
    if '363' not in ids or ids[0]==ids[1]:
        return
    league=e.get('league') or {}
    if not isinstance(league,dict): league={}
    return dict(id=str(e['id']),date=datetime.fromtimestamp(row['ts'],timezone.utc),
        teams=[dict(x['team'],displayName=x['team'].get('displayName') or x['team']['name']) for x in teams],ids=ids,score=[number(x['score']) for x in teams],
        pens=[x.get('shootoutScore') for x in teams],venue=(c.get('venue') or {}).get('fullName',''),
        league=league.get('shortName') or league.get('name') or row['competition'],slug=row['league'],
        league_meta=league,status=kind+' '+detail+' '+s.get('description','').upper(),period=c['status'].get('period',2))

def results():
    now=datetime.now(timezone.utc)
    dates=now.strftime('%Y%m%d')
    out={}
    feeds=[('all/teams/363/schedule?fixture=false&limit=200',''),
           ('eng.1/teams/363/schedule?fixture=false&limit=200','eng.1'),
           ('eng.1/scoreboard?dates='+dates,'eng.1')]
    with ThreadPoolExecutor(max_workers=3) as workers:
        calls=[workers.submit(espn,path) for path,hint in feeds]
    for (path,hint),call in zip(feeds,calls):
        try:
            entries=call.result()['events']
            if not isinstance(entries,list): raise ValueError('events missing')
        except (requests.RequestException,KeyError,ValueError,TypeError) as err:
            report(err,'Results '+path)
            continue
        count=0
        for e in entries:
            if not isinstance(e,dict): continue
            try:
                c=dict(e['competitions'][0])
                if not c.get('status'): c['status']=e.get('status')
                if len(e['competitions'])!=1: continue
                e=dict(e,competitions=[c])
                row=cal.fixture(e,hint)
                if not row or row['status']!='post': continue
                if hint:
                    if row['league']!=hint: continue
                    e=dict(e,league={'slug':hint,'name':cal.LEAGUES[hint]})
                m=parse(e)
                if not m:
                    if row['ts'] and row['ts']>time.time()-7*86400:
                        log('Skipped final id=%s league=%s status=%s',row['mid'],row['league'],c.get('status'))
                    continue
                count+=1
                out.setdefault(m['id'],m)
            except (KeyError,ValueError,TypeError,IndexError,AttributeError,OverflowError) as err:
                log('Incomplete ESPN event %s: %s',e.get('id'),type(err).__name__)
        log('Results %s: %s finals',path.split('?')[0],count)
    if not out: raise ValueError('No confirmed Chelsea results')
    return sorted(out.values(),key=lambda x:x['date'])

def calendar_events():
    """Use the live bot's competition-specific discovery if the main feed fails."""
    try:
        data=espn('all/teams/363/schedule?fixture=true&limit=200')
        cal.parse(data)
        if data['events']: return data['events']
    except (requests.RequestException,ValueError,KeyError,TypeError):
        log('Main calendar unavailable; checking individual competitions')
    out={}; ok=0
    deadline=time.monotonic()+20
    for league in cal.LEAGUES:
        if time.monotonic()>deadline: break
        try:
            data=espn(league+'/teams/363/schedule?fixture=true&limit=200')
            rows=cal.parse(data,league); ok+=1
            ids={r['mid'] for r in rows}
            for e in data['events']:
                if str(e.get('id')) in ids:
                    e=dict(e); e.setdefault('league',{'slug':league,'name':cal.LEAGUES[league]}); out[str(e['id'])]=e
        except (requests.RequestException,ValueError,KeyError,TypeError):
            log('Calendar unavailable: %s',league)
    if not ok: raise ValueError('All calendars unavailable')
    return list(out.values())

def fixtures():
    events=calendar_events()
    out={}
    for e in events:
        try:
            r=cal.fixture(e)
            if not r or r['status'] not in ('pre','in'): continue
            c=e['competitions'][0]
            date=datetime.fromtimestamp(r['ts'],ZoneInfo('UTC')) if r['ts'] is not None else None
            out[r['mid']]=dict(id=r['mid'],date=date,live=r['status']=='in',name=r['home']+' — '+r['away'],league=r['competition'],venue=(c.get('venue') or {}).get('fullName',''),tbd=date is None)
        except (KeyError,ValueError,TypeError,IndexError): continue
    return sorted(out.values(),key=lambda m:(m['date'] is None,m['date']))

def fixture_text(m):
    date=m['date']
    when=date.astimezone(ZoneInfo('Europe/London')).strftime('%d.%m.%Y %H:%M %Z') if date else 'TBC'
    return f"{m['name']}\n{when}{' (время уточняется)' if m['tbd'] else ''} | {m['league']}\n{m['venue'] or 'Стадион уточняется'}"+(' | LIVE' if m['live'] else '')

def interval(games,now):
    if any(m['live'] or m['date'] is not None and -4*3600 <= m['date'].timestamp()-now <= 0 for m in games): return 60
    if any(m['date'] is not None and 0 < m['date'].timestamp()-now <= 3600 for m in games): return 300
    return 1800

def details(m):
    if m.get('official'): return m
    backup=m.get('backup')
    result=espn_details(m)
    if backup and (result.get('incomplete') or not result.get('ready')):
        if backup['score']==result['score'] and not backup['incomplete']:
            return dict(backup,id=m['id'],competition=m.get('league_meta',{}))
    if backup:
        for i in range(2):
            if not result['reds'][i]: result['reds'][i]=backup['reds'][i]
    return result

def espn_details(m):
    m.update(scorers={},incomplete=False,reds=[[],[]],goals=[[],[]],competition=m.get('league_meta',{}),label='FULL-TIME',penalty_score=None,ready=True)
    try:
        d=espn(m['slug']+'/summary?event='+m.get('espn_id',m['id']))
        h=d['header']
        if str(h['id'])!=m.get('espn_id',m['id']):
            m['ready']=False
            return m
        sides=h['competitions'][0]['competitors']
        if sides and {str(x.get('id') or x.get('team',{}).get('id')) for x in sides}!=set(m['ids']): 
            m['ready']=False
            return m
        hs=h['competitions'][0].get('status')
        if hs and (cal.status({'status':hs})!='post' or hs.get('type',{}).get('completed') is False):
            m['ready']=False
            return m
        m['competition']=h.get('league') or m['competition']
        m['incomplete']=not isinstance(d.get('keyEvents'),list)
        if hs:
            t=hs.get('type') or {}
            if t.get('state') in ('pre','in'):
                m['ready']=False
                return m
            m['status']+=' '+' '.join(str(t.get(k,'')) for k in ('name','shortDetail','description')).upper()
            m['period']=max(int(m['period'] or 0),int(hs.get('period') or 0))
        for x in h['competitions'][0]['competitors']:
            team=x.get('team') or {}
            idx=m['ids'].index(str(x.get('id') or team.get('id')))
            if x.get('score') is not None and number(x['score'])!=m['score'][idx]:
                m['ready']=False
                return m
            for k in ('logo','logos'):
                if team.get(k): m['teams'][idx][k]=team[k]
            if x.get('shootoutScore') is not None:
                m['pens'][idx]=x['shootoutScore']
        m['goals'],m['reds']=events.collect(d,m['ids'],m['scorers'])
    except Exception as err:
        m['incomplete']=True
        log('Limited summary %s: %s',m['id'],type(err).__name__)
        m['goals']=[[],[]]
    if list(map(len,m['goals']))!=m['score']:
        m['incomplete']=True
        m['goals']=[[],[]]
    if any(k in m['status'] for k in ['PEN','SHOOTOUT']) or m['period']==5 or any(x not in (None,'0',0) for x in m['pens']):
        try:
            a,b=map(number,m['pens'])
            if a==b: raise ValueError()
            m['label']='AFTER PENALTIES'
            m['penalty_score']=(a,b)
        except ValueError:
            tally=re.findall(r'\((\d+)\)',m['status'])
            m['label']='AFTER PENALTIES'
            if len(tally)==2 and tally[0]!=tally[1]: m['penalty_score']=tuple(map(int,tally))
            else: m['ready']=False
    elif 'AET' in m['status'] or 'EXTRA TIME' in m['status'] or m['period']==4:
        m['label']='AFTER EXTRA TIME'
    return m

def logo(team):
    for link in (team.get('logos') or [{'href':team.get('logo')}])[:2]:
        img=fetch_logo(link.get('href'))
        if img is not None:
            return img
    if str(team.get('id','')).isdigit():
        return fetch_logo('https://a.espncdn.com/i/teamlogos/soccer/500/'+str(team['id'])+'.png')
    return None

def fetch_logo(url):
    if not url or urlparse(url).hostname not in ('a.espncdn.com','img.chelseafc.com','clublogos.stadion.io') or not url.startswith('https://'):
        return
    path=DATA/(hashlib.sha256(url.encode()).hexdigest()+'.png')
    try:
        if not path.exists() or time.time()-path.stat().st_mtime>2592000:
            r=requests.get(url,timeout=(2,3),allow_redirects=False)
            r.raise_for_status()
            im=Image.open(io.BytesIO(r.content))
            im.load()
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(r.content)
    except Exception:
        log('Using fallback for %s',url)
    if path.exists():
        try: return Image.open(path).convert('RGBA')
        except OSError: path.unlink(missing_ok=True)

def contrast_badge(image,size):
    if image is None:
        return None
    a=image.convert('RGBA')
    if not a.getchannel('A').getbbox():
        return None
    a.thumbnail((size,size),Image.Resampling.LANCZOS)
    mask=a.getchannel('A').point(lambda alpha: 255 if alpha>150 else 0)
    hist=a.convert('L').histogram(mask)
    if not sum(hist):
        return None
    dark=sum(hist[:85])/sum(hist)
    if dark>=0.5:
        rim=Image.new('RGBA',(a.width+6,a.height+6),'white')
        alpha=Image.new('L',rim.size)
        alpha.paste(a.getchannel('A'),(3,3))
        rim.putalpha(alpha.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(.55)))
        rim.alpha_composite(a,(3,3))
        return rim
    return a

def caption(m):
    names=[team['displayName'] for team in m['teams']]
    score=f"{names[0]} {m['score'][0]}–{m['score'][1]} {names[1]}"
    kickoff=m['date'].astimezone(ZoneInfo('Europe/London'))
    months=('January','February','March','April','May','June',
            'July','August','September','October','November','December')
    date=f"{kickoff.day} {months[kickoff.month-1]} {kickoff.year}"
    title=[m['label'],score]
    if m.get('penalty_score'):
        a,b=m['penalty_score']
        title.append(f"{names[int(a<b)]} win {max(a,b)}–{min(a,b)} on penalties.")
    title.append(f"🏆 Tournament · {m['league']}")
    venue=(m.get('venue') or '').strip()
    if venue:
        title.append(f"🏟️ Stadium · {venue}")
    title.append(f"📅 Date · {date}")
    sections=[]
    for i,name in enumerate(names):
        lines=['⚽ '+s for s in events.grouped(m,i)]
        lines.extend(('🟨🟥 ' if second else '🟥 ')+events.clean(s)
                     for s,second in m.get('reds',[[],[]])[i])
        if lines:
            sections.append([name]+lines)
    if sum(m['score']) and not any(m['goals']):
        title.append('Scorer details unavailable.')
    def format_text(header,blocks):
        return '\n\n'.join('\n'.join(block) for block in [header]+blocks)
    def fits(text):
        return len(text.encode('utf-16-le'))<=2048
    full=format_text(title,sections)
    if fits(full): return full
    title=[line for line in title if not line.startswith('🏟️ Stadium · ')]
    full=format_text(title,sections)
    if fits(full): return full
    # Keep whole lines from both teams, with dismissals first if space is tight.
    note='Full event list on the image.'
    blocks=[[s[0]] for s in sections]
    for s in sections:
        s[1:]=sorted(s[1:],key=lambda line:line.startswith('⚽'))
    for j in range(1,max(map(len,sections),default=1)):
        for i,s in enumerate(sections):
            if j<len(s):
                blocks[i].append(s[j])
                if not fits(format_text(title,blocks+[[note]])):
                    blocks[i].pop()
    text=format_text(title,[s for s in blocks if len(s)>1]+[[note]])
    return text if fits(text) else score[:450]

def preview(m):
    m=details(m)
    if not m.get('ready',True):
        return tg('sendMessage',chat_id=OWNER,text='ESPN ещё не подтвердил все данные матча.')
    return tg('sendPhoto',card(m),chat_id=OWNER,caption=caption(m))

def card(m):
    cols=events.columns(m)
    rows=max(map(len,cols))
    height=max(800,625+rows*43+10)
    im=Image.new('RGB',(1200,height),'#041335')
    dr=ImageDraw.Draw(im)
    for y in range(height):
        t=max(0,1-abs(y-340)/430)
        dr.line((0,y,1200,y),fill=(3,13+int(t*36),40+int(t*83)))
    blue='#35caff'
    for n in range(2):
        for x,w,col in [(36,71,'#074bd1'),(116,6,blue),(143,28,'#106dfa'),(193,45,'#06276e'),(260,2,'#2464b8')]:
            dr.polygon([(x,0),(x+w,0),(-290+w+x,400),(x-290,400)],fill=col)
        im=im.transpose(Image.Transpose.ROTATE_180)
        dr=ImageDraw.Draw(im)
    def txt(x,y,v,size,width,color='white',italic=False):
        path=ROOT/('BarlowCondensed_700Bold'+('_Italic' if italic else '')+'.ttf')
        while True:
            f=ImageFont.truetype(str(path) if path.exists() else ('/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-BoldOblique.ttf' if italic else '/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf'),size)
            if dr.textlength(v,f)<=width or size<=15: break
            size-=1
        while dr.textlength(v,f)>width: v=v[:-2]+'…'
        dr.text((x,y),v,font=f,anchor='mm',fill=color)
    def badge(obj,x,y,size):
        a=contrast_badge(obj,size)
        if a is None: return False
        a.thumbnail((size,size),Image.Resampling.LANCZOS)
        im.paste(a,(x-a.width//2,y-a.height//2),a)
        return True
    txt(600,57,'CHELSEA FC    /    BLUECORE',43,760,blue,True)
    txt(600,119,'M A T C H   R E S U L T',29,600)
    p=[(60,210),(1172,210),(1172,425),(1140,470),(28,470),(28,255),(60,210)]
    glow=Image.new('RGB',im.size)
    ImageDraw.Draw(glow).line(p,'#008dff',18)
    from PIL import ImageChops
    im=ImageChops.add(im,glow.filter(ImageFilter.GaussianBlur(14)))
    dr=ImageDraw.Draw(im)
    dr.polygon(p,'#062567',blue,width=3)
    dr.polygon([(470,212),(780,212),(730,468),(420,468)],'#020e30')
    dr.polygon([(445,174),(775,174),(755,246),(425,246)],'#0754ce',blue,width=3)
    txt(600,208,m['label'],43,294,'white',True)
    if m.get('penalty_score'):
        txt(600,315,'%s - %s'%tuple(m['score']),120,282,'white',True)
        txt(600,406,'PEN  %s - %s'%tuple(m['penalty_score']),43,245,blue,True)
    else:
        txt(600,347,'%s - %s'%tuple(m['score']),139,282,'white',True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        badges=list(pool.map(logo,m['teams']))
    for j,x in enumerate([238,962]):
        team=m['teams'][j]
        if not badge(badges[j],x,309,144):
            txt(x,307,team.get('abbreviation','FC'),76,232,blue)
        txt(x,419,team['displayName'].upper(),47,347,'white',True)
    events.render(dr,cols)
    if rows:
        dr.line((600,505,600,489+43*rows),'#4778af',2)
    else:
        txt(600,573,'F I N A L   S C O R E',29,480,blue)
    dr.line((95,height-127,1105,height-127),'#4477af',2)
    comp=m['competition']
    mark=None
    for link in comp.get('logos') or []:
        mark=fetch_logo(link.get('href'))
        if mark is not None: break
    if mark is None and str(comp.get('alternateId','')).isdigit():
        mark=fetch_logo('https://a.espncdn.com/i/leaguelogos/soccer/500/'+str(comp['alternateId'])+'.png')
    if mark is not None:
        dr.ellipse((92,height-100,168,height-24),'white')
        mark.thumbnail((62,62),Image.Resampling.LANCZOS)
        im.paste(mark,(130-mark.width//2,height-62-mark.height//2),mark)
    txt(330,height-64,m['league'].upper(),32,300)
    txt(600,height-64,m['date'].astimezone(ZoneInfo('Europe/London')).strftime('%d %b %Y').upper(),32,205,blue)
    txt(914,height-64,(m['venue'] or 'BLUECORE').upper(),32,380)
    buf=io.BytesIO()
    im.save(buf,'JPEG',quality=94,subsampling=0)
    return buf.getvalue()

class Rejected(Exception):
    pass

def tg(method,photo=None,**fields):
    files={'photo':('BLUECORE.jpg',photo,'image/jpeg')} if photo else None
    try:
        r=requests.post(f'https://api.telegram.org/bot{TOKEN}/{method}',data=fields,files=files,timeout=(3,fields['timeout']+3) if method=='getUpdates' else (7,45))
        data=r.json()
    except Exception as err:
        report(err,'Telegram '+method)
        raise
    if not data.get('ok'):
        if 400<=data.get('error_code',0)<500:
            raise Rejected(data.get('description','Telegram rejected request'))
        raise RuntimeError(f'Telegram {method} HTTP {r.status_code}')
    return data['result']

def topic_number(value):
    from urllib.parse import urlsplit, parse_qs
    if not value.isascii() or not value.isdigit():
        url=urlsplit(value if '://' in value else 'https://'+value)
        if url.scheme!='https' or url.hostname!='t.me':
            raise ValueError('Нужна ссылка t.me на сообщение в теме.')
        parts=url.path.strip('/').split('/')
        if parts[0]=='c':
            if len(parts)<3 or '-100'+parts[1]!=str(CHAT):
                raise ValueError('Ссылка из другой группы. Проверь CHAT_ID.')
            parts=parts[2:]
        else:
            group=tg('getChat',chat_id=CHAT)
            if group.get('id')!=CHAT or parts[0].lower()!=str(group.get('username','')).lower():
                raise ValueError('Ссылка из другой группы. Проверь CHAT_ID.')
            parts=parts[1:]
        query=parse_qs(url.query)
        if 'comment' in query or len(parts) not in (1,2) or not all(re.fullmatch('[0-9]+',v) for v in parts):
            raise ValueError('Нужна ссылка на сообщение в теме.')
        values=query.get('thread',[])+([parts[0]] if len(parts)==2 else [])
        if len(set(values))!=1:
            raise ValueError('В ссылке нет однозначного ID темы. Пришли /topic и номер темы или используй /bind внутри темы.')
        value=values[0]
    if not re.fullmatch('[0-9]{1,10}',value) or not 1<int(value)<2**31:
        raise ValueError('Нужен ID отдельной темы от 2. General исключён.')
    return int(value)

class Bot:
    def __init__(self,path):
        self.db=sqlite3.connect(path,isolation_level=None)
        self.db.execute('CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY,v TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS games(id TEXT PRIMARY KEY,status TEXT)')
        self.x=buffer_x.Publisher(self.db,path)
        self.club=chelsea.Source(self.db)
        self.db.execute('CREATE TABLE IF NOT EXISTS match_ids(day TEXT PRIMARY KEY, game TEXT UNIQUE)')
        if not self.get('upgrade19'): self.put('upgrade19',int(time.time()))
        self.source='—'
    def combined(self):
        # SQLite remains on the owning thread. Only network reads run in parallel.
        with ThreadPoolExecutor(max_workers=1) as pool:
            task=pool.submit(results)
            try: official=self.club.recent()
            except Exception as err:
                report(err,'Chelsea');official=[]
        try: primary=task.result()
        except Exception as err:
            report(err,'ESPN results');primary=[]
        games={}
        for m in primary+official:
            day=chelsea.key(m['date'])
            original=m['id']
            if m.get('club_id')=='7De8xGXpuVZY8CT1LKHCGV' and day=='C20261221':
                original='401879202'  # verified matching ESPN fixture in v1.8
            if not m.get('official'): m['espn_id']=original
            self.db.execute('INSERT OR IGNORE INTO match_ids VALUES(?,?)',(day,original))
            saved=self.db.execute('SELECT game FROM match_ids WHERE day=?',(day,)).fetchone()
            m['id']=saved[0] if saved else original
            if original!=m['id'] and self.status(original) and not self.status(m['id']):
                self.db.execute('INSERT OR IGNORE INTO games VALUES(?,?)',(m['id'],self.status(original)))
            if m.get('official') and day in games:
                other=games[day]
                if (other['score']==m['score'] and abs((other['date']-m['date']).total_seconds())<10800
                    and other['ids'].index('363')==next(i for i,t in enumerate(m['teams']) if t['displayName'] in ('Chelsea','Chelsea FC'))):
                    other['backup']=m
                else: log('Chelsea and ESPN differ for %s; keeping ESPN',day)
                continue
            games[day]=m
        if not games:
            self.source='нет данных'
            raise ValueError('No confirmed finals from ESPN or Chelsea')
        ordered=sorted(games.values(),key=lambda m:m['date'])
        self.source='Chelsea Official' if ordered[-1].get('official') else 'ESPN'
        log('Latest final source=%s, Chelsea=%s',self.source,self.club.state)
        return ordered
    def get(self,k):
        r=self.db.execute('SELECT v FROM state WHERE k=?',(k,)).fetchone()
        return int(r[0]) if r else 0
    def put(self,k,v):
        self.db.execute('INSERT OR REPLACE INTO state VALUES (?,?)',(k,str(v)))
    def status(self,id):
        row=self.db.execute('SELECT status FROM games WHERE id=?',(id,)).fetchone()
        return row[0] if row else ''
    def publish(self,m,manual=False):
        if not self.get('topic') or self.get('chat')!=CHAT: return
        id=m['id']
        previous=self.status(id)
        if previous and not (manual and previous in ('history','pending')): return
        if not manual and self.get('delay_'+id)>time.time(): return
        key_ft='first_ft_'+id
        if not self.get(key_ft):
            self.put(key_ft,int(time.time()))
            log('First final observed id=%s at=%s',id,self.get(key_ft))
        m=details(m)
        now=int(time.time())
        if m['incomplete']:
            key='summary_wait_'+id
            if not self.get(key):
                self.put(key,self.get(key_ft))
            if not manual and now-self.get(key)<60:
                self.put('urgent_until',now+90)
                log('Waiting for event list: %s',id)
                return
        if not m.get('ready',True):
            self.put('urgent_until',now+90)
            log('Waiting for consistent final data: %s',id)
            return
        photo=card(m)
        text=caption(m)
        if previous:
            if not self.db.execute("UPDATE games SET status='pending' WHERE id=? AND status=?",(id,previous)).rowcount: return
        elif not self.db.execute("INSERT OR IGNORE INTO games VALUES (?,'pending')",(id,)).rowcount: return
        if not manual:
            try:
                self.x.enqueue(self.db,m,photo)
            except Exception as exc:
                log("X enqueue error %s",type(exc).__name__)
        try:
            msg=tg('sendPhoto',photo,chat_id=CHAT,message_thread_id=self.get('topic'),caption=text)
        except (Rejected,requests.ConnectTimeout):
            if previous: self.db.execute('UPDATE games SET status=? WHERE id=?',(previous,id))
            else: self.db.execute('DELETE FROM games WHERE id=?',(id,))
            self.put('delay_'+id,now+120)
            raise
        except Exception:
            self.put('alert_'+id,0)
            log('UNCERTAIN %s: check topic and use /retry %s only if absent',id,id)
            raise
        self.db.execute('UPDATE games SET status=? WHERE id=?',('sent:'+str(msg['message_id']),id))
        elapsed=max(0,int(time.time())-self.get(key_ft))
        self.put('last_lag',elapsed)
        self.put('last_delivery',int(time.time()))
        self.put('urgent_until',0)
        log('Sent %s source=%s first_final_to_telegram=%ss',id,'Chelsea' if m.get('official') else 'ESPN',elapsed)
        return True
    def tick(self):
        if self.get('chat')!=CHAT or not self.get('topic'): return
        for (mid,) in self.db.execute("SELECT id FROM games WHERE status='pending'").fetchall():
            if not self.get('alert_'+mid):
                try:
                    tg('sendMessage',chat_id=OWNER,text=f'⚠️ Доставка матча {mid} не подтверждена. Проверь тему. Если пост есть — /ack {mid}. Если нет — /recover')
                    self.put('alert_'+mid,1)
                except Exception as err: report(err,'pending alert')
        matches=self.combined()
        self.put('last_result',int(matches[-1]['date'].timestamp()))
        log('Newest match %s %s state=%s topic=%s',matches[-1]['id'],matches[-1]['date'],self.status(matches[-1]['id']) or 'new',self.get('topic'))
        for m in reversed(matches):
            if max(self.get('start')-6*3600,time.time()-3*86400)<=m['date'].timestamp()<=time.time():
                # No prior ESPN identity for a pre-upgrade match during a total outage.
                if (m.get('official') and m['id'].startswith('C') and m['date'].timestamp()<self.get('upgrade19')
                    and not self.status(m['id']) and self.db.execute("SELECT 1 FROM games WHERE status!='history' AND id NOT LIKE 'C%' AND id NOT IN (SELECT game FROM match_ids)").fetchone()):
                    log('Unmapped earlier delivery, use /recover for %s',m['id'])
                    if not self.get('check_'+m['id']):
                        tg('sendMessage',chat_id=OWNER,text='Chelsea подтвердил результат. Проверь тему перед досылкой через /recover — в старой базе есть несопоставленные матчи.')
                        self.put('check_'+m['id'],1)
                    continue
                try: self.publish(m)
                except Exception as err:
                    report(err,'Auto publish '+m['id'])
                    self.put('fast_until',int(time.time())+300)

    def cadence(self,now):
        if self.get('urgent_until')>now: return 15
        starts=[v for v, in self.db.execute('SELECT ts FROM club_calendar WHERE ts BETWEEN ? AND ?',(now-14400,now+600))]
        starts.append(self.get('espn_start'))
        delay=600
        for ts in starts:
            age=now-ts
            if not ts or age>14400 or age < -600: continue
            day=chelsea.key(datetime.fromtimestamp(ts,timezone.utc))
            row=self.db.execute('SELECT game FROM match_ids WHERE day=?',(day,)).fetchone()
            if row and self.status(row[0]): continue
            if age>=85*60: return 15
            delay=min(delay,60 if age>=0 else 300,max(1,int(85*60-age)))
        if self.get('fast_until')>now: delay=min(delay,60)
        return delay

    def poll(self):
        started=time.monotonic()
        try:
            self.tick()
            self.put('checked',int(time.time()))
        except Exception as err:
            report(err,'results cycle')
            self.put('fast_until',int(time.time())+120)
        now=time.time()
        if self.cadence(now)>15 and now>=self.get('fixtures_due'):
            self.put('fixtures_due',int(now)+600)
            try:
                games=fixtures()
                for game in games:
                    dt=game.get('date')
                    if dt and now-14400<=dt.timestamp()<=now+3600:
                        if not now-14400<=self.get('espn_start')<=now or dt.timestamp()<=now:
                            self.put('espn_start',int(dt.timestamp()))
                        break
                    if game['live'] and not dt: self.put('urgent_until',int(now)+660)
            except Exception as err: report(err,'fixtures')
        delay=self.cadence(time.time())
        self.put('cadence',delay)
        return max(started+delay,time.monotonic()+1)

    def recovery(self):
        if self.get('chat')!=CHAT or not self.get('topic'):
            return tg('sendMessage',chat_id=OWNER,text='Сначала привяжи тему результатов через /topic.')
        games=self.combined()[-10:][::-1]
        nonce=secrets.randbits(48)+1
        self.put('recover_nonce',nonce)
        self.put('recover_topic',self.get('topic'))
        self.put('recover_until',int(time.time())+600)
        lines=[]; buttons=[]
        for m in games:
            mid=m['id']
            status=self.status(mid)
            title=m['date'].astimezone(chelsea.UK).strftime('%d.%m')+' '+' — '.join(t['displayName'] for t in m['teams'])
            label={'pending':'доставка неясна','history':'архив','':'нет отметки','confirmed':'подтверждено'}.get(status,'отправлено')
            src='Chelsea' if m.get('official') else 'ESPN'
            lines.append(f'{title} · {src} · {mid} · {label}')
            if status in ('pending','history',''):
                buttons.append([dict(text='Отправить '+title,callback_data=f'restore:{nonce}:{mid}')])
        message=f"Тема {self.get('topic')}. Проверь, что поста нет. Нажатие сразу опубликует выбранный результат. Кнопки действуют 10 минут.\n\n"+'\n'.join(lines)
        extra={'reply_markup':json.dumps({'inline_keyboard':buttons})} if buttons else {}
        tg('sendMessage',chat_id=OWNER,text=message,**extra)

    def bind(self,topic):
        if self.get('topic')!=topic or self.get('chat')!=CHAT:
            try:
                games=self.combined()
            except Exception:
                tg('sendMessage',chat_id=OWNER,text='Источники не вернули архив. Привязка не изменена, повтори позже.')
                return
            self.db.execute('BEGIN IMMEDIATE')
            try:
                self.db.executemany("INSERT OR IGNORE INTO games VALUES (?,'history')",[(m['id'],) for m in games])
                self.put('start',int(time.time()))
                self.put('chat',CHAT)
                self.put('topic',topic)
                self.db.execute('COMMIT')
            except Exception:
                self.db.execute('ROLLBACK')
                raise
        self.put('nonce',0)
        log('Bound topic %s',topic)
        tg('sendMessage',chat_id=OWNER,text=f'✅ Сохранено. Группа {CHAT}, тема {topic}. Архив не публикую. /status')

    def request_topic(self,topic):
        nonce=secrets.randbits(52)+1
        self.put('nonce',nonce)
        self.put('proposal',topic)
        self.put('proposal_chat',CHAT)
        self.put('expires',int(time.time())+600)
        buttons=[[{'text':'✅ Привязать','callback_data':f'bind:{nonce}'},
                  {'text':'Отмена','callback_data':f'cancel:{nonce}'}]]
        tg('sendMessage',chat_id=OWNER,text=f'Направлять результаты в группу {CHAT}, тема {topic}? Проверь номер. Доступ к публикации не проверялся. Кнопки действуют 10 минут.',reply_markup=json.dumps({'inline_keyboard':buttons}))

    def handle(self,u,username):
        cb=u.get('callback_query')
        if cb:
            if cb.get('from',{}).get('id')!=OWNER or cb.get('message',{}).get('chat',{}).get('id')!=OWNER: return
            tg('answerCallbackQuery',callback_query_id=cb['id'])
            data=cb.get('data','')
            if re.fullmatch(r'restore:[0-9]+:C?[0-9]+',data):
                _,nonce,mid=data.split(':')
                if (int(nonce)!=self.get('recover_nonce') or not int(nonce) or self.get('recover_until')<time.time()
                    or self.get('recover_topic')!=self.get('topic') or self.get('chat')!=CHAT):
                    return tg('sendMessage',chat_id=OWNER,text='Кнопка устарела. Повтори /recover.')
                self.put('recover_nonce',0)
                match=next((m for m in self.combined()[-10:] if m['id']==mid),None)
                sent=match and self.publish(match,manual=True)
                return tg('sendMessage',chat_id=OWNER,text='✅ Результат отправлен.' if sent else 'Не отправлено. Проверь статус матча через /recover.')
            if re.fullmatch(r'(bind|cancel):[0-9]+',data):
                nonce=self.get('nonce')
                if self.get('proposal_chat')!=CHAT or not nonce or str(nonce)!=data.split(':')[1] or time.time()>self.get('expires'):
                    tg('sendMessage',chat_id=OWNER,text='Запрос устарел. Повтори /topic.')
                elif data.startswith('cancel'):
                    self.put('nonce',0)
                    tg('sendMessage',chat_id=OWNER,text='Отменено.')
                else:
                    self.bind(self.get('proposal'))
                return
            if re.fullmatch(r'test:C?\d+',data):
                m=next((m for m in self.combined() if m['id']==data[5:]),None)
                if m: preview(m)
                else: tg('sendMessage',chat_id=OWNER,text='Матч больше не доступен в списке результатов.')
            return
        msg=u.get('message',{})
        sender=msg.get('sender_chat') or {}
        if sender:
            if (sender.get('id')==CHAT and msg.get('chat',{}).get('id')==CHAT
                and msg.get('text','').strip().lower() in ('/bind','/bind@'+username.lower())
                and msg.get('is_topic_message') and msg.get('message_thread_id',0)>1
                and time.time()-msg.get('date',time.time())<=600):
                self.request_topic(msg['message_thread_id'])
            return
        if msg.get('from',{}).get('id')!=OWNER: return
        if time.time()-msg.get('date',time.time())>600: return
        args=msg.get('text','').split()
        if not args: return
        cmd,_,target=args[0].partition('@')
        if target and target.lower()!=username.lower(): return
        chat=msg['chat']['id']
        if chat==OWNER and cmd in ('/topic','/bind'):
            if len(args)!=2:
                tg('sendMessage',chat_id=OWNER,text='Скопируй ссылку на сообщение внутри Match Results и пришли /topic ССЫЛКА или /topic НОМЕР_ТЕМЫ.')
                return
            try:
                topic=topic_number(args[1])
            except (ValueError,Rejected) as err:
                tg('sendMessage',chat_id=OWNER,text=str(err))
                return
            self.request_topic(topic)
        elif cmd=='/bind':
            if chat!=CHAT:
                tg('sendMessage',chat_id=OWNER,text=f'Группа {chat} отличается от CHAT_ID {CHAT}.')
            elif not msg.get('is_topic_message') or msg.get('message_thread_id',0)<=1:
                tg('sendMessage',chat_id=OWNER,text='Команда пришла без отдельной темы. Используй /topic в личке.')
            else:
                self.bind(msg['message_thread_id'])
        elif chat==OWNER:
            if cmd in ('/xcheck','/xon','/xoff','/xstatus','/xpreview'):
                try:
                    if cmd=='/xpreview':
                        m=details(self.combined()[-1])
                        if not m.get('ready',True):
                            raise buffer_x.Problem('Результат пока не подтверждён')
                        return tg('sendPhoto',card(m),chat_id=OWNER,caption=buffer_x.caption(m))
                    if cmd=='/xcheck':
                        buffer_x.channel()
                        answer='✅ Buffer видит X @BluecoreCFC. Публикаций не было.'
                    elif cmd=='/xon': answer=self.x.enable(self.db)
                    elif cmd=='/xoff': answer=self.x.disable(self.db)
                    else: answer=self.x.status(self.db)
                except Exception as exc:
                    answer='⚠️ X • '+buffer_x.reason(exc)
                return tg('sendMessage',chat_id=OWNER,text=answer)
            if cmd=='/recover': return self.recovery()
            if cmd=='/test':
                games=list(reversed(self.combined()))
                if len(args)==1:
                    buttons=[[dict(text=m['date'].strftime('%d.%m')+' '+ ' — '.join(t['displayName'] for t in m['teams']),callback_data='test:'+m['id'])] for m in games[:10]]
                    tg('sendMessage',chat_id=OWNER,text='Выберите завершённый матч. Только личный тест.',reply_markup=json.dumps({'inline_keyboard':buttons}))
                elif len(args)==2 and args[1].isdigit() and 1<=int(args[1])<=10:
                    for m in games[:int(args[1])]:
                        preview(m)
                else: tg('sendMessage',chat_id=OWNER,text='/test или /test 1–10')
            elif cmd in ('/next','/fixtures'):
                games=fixtures()
                tg('sendMessage',chat_id=OWNER,text='\n\n'.join(map(fixture_text,games[:1 if cmd=='/next' else 5])) or 'Нет доступных предстоящих матчей ESPN.')
            elif cmd=='/preview':
                m=self.combined()[-1]
                preview(m)
            elif cmd=='/retry' and len(args)==2 and self.status(args[1])=='pending':
                m=next((m for m in self.combined() if m['id']==args[1]),None)
                if m and self.get('topic') and self.get('chat')==CHAT:
                    sent=self.publish(m,manual=True)
                    tg('sendMessage',chat_id=OWNER,text='✅ Отправлено' if sent else 'Матч пока не готов.')
                else: self.recovery()
            elif cmd in ('/start','/status'):
                lag=str(self.get('last_lag'))+' с' if self.get('last_delivery') else 'пока нет'
                upcoming='см. /next'
                latest=self.get('last_result')
                last_date=datetime.fromtimestamp(latest,ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y %H:%M МСК') if latest else 'нет данных'
                pending=', '.join(x[0] for x in self.db.execute("SELECT id FROM games WHERE status='pending'"))
                tg('sendMessage',chat_id=OWNER,text=f"BLUECORE | Results 1.11\nX • {self.x.status(self.db)}\n/xcheck /xpreview /xon /xoff /xstatus\nИнтервал результатов: {self.cadence(time.time())} с\nОт обнаружения FT до Telegram: {lag}\nИсточник последнего результата: {self.source}\nChelsea: {self.club.state}\nПоследняя игра (начало): {last_date}\n/recover — проверить и дослать матч\nГруппа: {CHAT}\n/topic — выбрать тему\nТема: {self.get('topic') or 'не привязана'}\nПроверить вручную: {pending or 'нет'}\n/preview — последняя игра\n/test — архив\n/next — ближайший матч\n/fixtures — расписание\nСледующий: {upcoming}\nПоследняя проверка: {datetime.fromtimestamp(self.get('checked'),ZoneInfo('Europe/London')).isoformat(timespec='minutes') if self.get('checked') else 'ещё не было'}\nВ теме результатов: /bind@{username}")
            elif cmd=='/ack' and len(args)==2:
                cur=self.db.execute("UPDATE games SET status='confirmed' WHERE id=? AND status='pending'",(args[1],))
                tg('sendMessage',chat_id=OWNER,text='Получение подтверждено.' if cur.rowcount else 'Нет такого ожидающего матча.')
            elif cmd=='/unbind':
                self.put('nonce',0)
                self.put('topic',0)
                tg('sendMessage',chat_id=OWNER,text='Публикации остановлены.')

def report(err,stage='worker'):
    detail=str(err).replace(TOKEN or 'TOKEN','***')
    detail=re.sub(r'bot[0-9]+:[A-Za-z0-9_-]+','bot***',detail)
    log('%s | %s | %s',stage,type(err).__name__,detail[:350])

def run():
    if '--preview' in sys.argv:
        Path('BLUECORE.jpg').write_bytes(card(details(results()[-1])))
        return
    if not TOKEN: sys.exit('Set BOT_TOKEN')
    DATA.mkdir(exist_ok=True,parents=True)
    bot=Bot(DATA/'results.sqlite')
    bot.x.start(lambda text: tg('sendMessage',chat_id=OWNER,text=text))
    log('BLUECORE Results 1.11 | topic=%s',bot.get('topic'))
    username=None
    due=0
    while True:
        try:

            if time.monotonic()>=due:
                due=bot.poll()
            if not username:
                username=tg('getMe')['username']
                log('Ready @%s, topic %s',username,bot.get('topic'))
            if time.monotonic()>=due: continue
            wait=min(20,max(0,int(due-time.monotonic())))
            if not wait:
                time.sleep(max(0,due-time.monotonic()))
                continue
            for u in tg('getUpdates',offset=bot.get('offset'),timeout=wait,allowed_updates='["message","callback_query"]'):
                bot.put('offset',u['update_id']+1)
                try:
                    bot.handle(u,username)
                    if bot.get('start')>=time.time()-30: due=0
                except Exception as err:
                    report(err)
                    try: tg('sendMessage',chat_id=OWNER,text='Ошибка команды. Проверьте логи и /status.')
                    except Exception: pass
        except Exception as err:
            report(err)
            time.sleep(max(1,min(5,due-time.monotonic())))

if __name__=='__main__':
    run()
