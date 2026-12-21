"""Public men's Match Centre as a second results source."""
import json,re,time,logging
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
import events

UK=ZoneInfo('Europe/London')
BASE='https://www.chelseafc.com'
CAL=BASE+'/en/api/fixtures/upcoming?pageId=30EGwHPO9uwBCc75RQY6kg'
LOG=logging.getLogger('chelsea')
def key(dt):
    return 'C'+dt.astimezone(UK).strftime('%Y%m%d')

def kickoff(x):
    return datetime.strptime(x['kickoffDate']+' '+x['kickoffTime'],'%a %d %b %Y %H:%M').replace(tzinfo=UK)

def teams(x):
    return [x['matchUp'][side]['clubName'] for side in ('home','away')]

def rows(data):
    for month in data['items']:
        for x in month['items']:
            try:
                path=x['ctas']['matchCentreLink']['url'].removeprefix(BASE).split('?')[0]
                if not re.fullmatch('/en/match/[a-zA-Z0-9_-]+/?',path): continue
                names=teams(x)
                if sum(t in ('Chelsea','Chelsea FC') for t in names)!=1: continue
                yield dict(id=str(x['id']),teams=names,path=path,
                           ts=0 if any(z.get('postponed') or z.get('tbc') for z in (x,x['matchUp'])) else kickoff(x).timestamp())
            except (TypeError,KeyError,ValueError,AttributeError): continue

class Header(HTMLParser):
    match=None
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if attrs.get('data-component')=='MatchCentre':
            self.match=json.loads(attrs['data-props'])['matchHeader']['componentProps']['match']

def parse(page,row):
    parser=Header()
    parser.feed(page)
    return normalize(parser.match,row)

def normalize(x,row):
    if not x or str(x['id'])!=row['id'] or teams(x)!=row['teams']: raise ValueError('Match Centre identity mismatch')
    up=x['matchUp']
    for z in (x,up):
        if z.get('postponed') or z.get('isLive') or z.get('tbc') or z.get('isResult') is False: return
        if z.get('status') not in ('PostMatch',None,''): return
    if not (x.get('status')=='PostMatch' or x.get('isResult') is True): return
    dt=kickoff(x)
    if dt.timestamp()>time.time() or abs(dt.timestamp()-row['ts'])>12*3600: return
    sides=('home','away')
    def score(v):
        if not re.fullmatch(r'[0-9]{1,2}',str(v)): raise ValueError('Missing score')
        return int(v)
    goals=[[],[]]; reds=[[],[]]; scorers={}; extra=False
    scores=[score(up[s]['score']) for s in sides]
    pens=[up[s].get('penaltyScore') for s in sides]
    penalty=None
    if any(v is not None for v in pens) and pens not in ([0,0],['0','0']):
        penalty=tuple(map(score,pens))
        if scores[0]!=scores[1] or penalty[0]==penalty[1]: return
    elif any((up.get('penalties') or {}).get(s) for s in sides): return
    for i,side in enumerate(sides):
        for item in ((up.get('events') or {}).get(side) or {}).get('events') or []:
            kind=item.get('event')
            name=events.clean(item.get('playerName'))
            clock=events.minute(item.get('minute'))
            if not name or not clock: continue
            if clock.isdigit(): clock+='′'
            if events.order(clock)[0] in range(91,121): extra=True
            line=name+'   '+clock
            if kind in ('red-card','second-yellow','second-yellow-card','yellow-red-card'):
                reds[i].append((line,kind!='red-card'))
            elif kind in ('goal','own-goal','penalty-goal'):
                tag=re.search(r' \((OG|P)\)$',name)
                label=tag[0] if tag else {'own-goal':' (OG)','penalty-goal':' (P)'}.get(kind,'')
                who=name[:tag.start()] if tag else name
                goals[i].append(line)
                scorers.setdefault((i,line),[]).append((who,who,clock,label))
    incomplete=list(map(len,goals))!=scores
    if incomplete: goals=[[],[]];scorers={}
    clubs=[dict(displayName=up[s]['clubName'],logo=up[s].get('clubCrestUrl'),abbreviation=up[s].get('clubShortName') or up[s]['clubName'][:3].upper()) for s in sides]
    label='AFTER PENALTIES' if penalty else 'AFTER EXTRA TIME' if extra or up.get('minute')=='AET' else 'FULL-TIME'
    return dict(id=key(dt),club_id=row["id"],date=dt,teams=clubs,score=scores,venue=x.get('venue') or '',league=x.get('competition') or 'Chelsea FC',
                competition={},goals=goals,reds=reds,scorers=scorers,label=label,penalty_score=penalty,
                official=True,incomplete=incomplete,ready=True)

def get(url):
    r=requests.get(url,timeout=(2.5,4),allow_redirects=False)
    if r.status_code!=200: raise ValueError('Chelsea HTTP '+str(r.status_code))
    return r.content.decode('utf-8-sig')

class Source:
    def __init__(self,db):
        self.db=db
        db.execute('CREATE TABLE IF NOT EXISTS club_calendar(id TEXT PRIMARY KEY, ts REAL, payload TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS club_final(id TEXT PRIMARY KEY, page TEXT)')
        seed=Path(__file__).with_name('calendar_seed.json')
        if seed.exists(): self.save(json.loads(seed.read_text()),False)
        final=Path(__file__).with_name('villa_final.json')
        if final.exists():
            x=json.loads(final.read_text(encoding='utf8'))
            db.execute('INSERT OR IGNORE INTO club_final VALUES(?,?)',(x['id'],json.dumps(x)))
        self.revisit={};self.refresh=0;self.delay=0;self.state='ещё не проверен'
    def save(self,items,replace=True):
        for x in items:
            self.db.execute('INSERT OR '+('REPLACE' if replace else 'IGNORE')+' INTO club_calendar VALUES(?,?,?)',(x['id'],x['ts'],json.dumps(x)))
    def recent(self):
        now=time.time()
        # During the final minutes defer slow historical backfills and calendar refreshes.
        active=self.db.execute('SELECT 1 FROM club_calendar WHERE ts BETWEEN ? AND ?',(now-14400,now-5100)).fetchone()
        if now>=self.refresh and not (active and self.refresh):
            try:
                data=list(rows(json.loads(get(CAL))))
                if not data: raise ValueError('empty calendar')
                self.save(data);self.refresh=now+1800
                self.state='календарь обновлён'
            except Exception as e:
                self.refresh=now+900;self.state='календарь из базы · '+str(e)[:80]
                LOG.warning('Chelsea calendar: %s',e)
        out=[]
        for mid,payload,page in self.db.execute('SELECT c.id,c.payload,f.page FROM club_calendar c LEFT JOIN club_final f ON c.id=f.id WHERE c.ts BETWEEN ? AND ? ORDER BY c.ts DESC',(now-14*86400,now-75*60)).fetchall():
            row=json.loads(payload)
            try:
                if active and not page and row["ts"]<now-14400: continue
                if not page and now<max(self.delay,self.revisit.get(mid,0)): continue
                if not page and row['ts']<now-14400: self.revisit[mid]=now+900
                if not re.fullmatch('/en/match/[a-zA-Z0-9_-]+/?',row['path']): continue
                if page:
                    data=json.loads(page)
                else:
                    h=Header()
                    h.feed(get(BASE+row['path']))
                    data=h.match
                m=normalize(data,row)
                if not m: continue
                out.append(m)
                if not page and not m['incomplete']:
                    self.db.execute('INSERT OR REPLACE INTO club_final VALUES(?,?)',(mid,json.dumps(data)))
                self.state='FT · '+' — '.join(row['teams']) if len(out)==1 else self.state
            except Exception as e:
                LOG.warning('Chelsea Match Centre %s: %s',mid,e)
                self.state='ошибка · '+str(e)[:95]
                if re.search('HTTP (30.|401|403|429)',str(e)): self.delay=now+900
        return out
