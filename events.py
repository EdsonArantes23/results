"""Normalize ESPN key events and supplementary commentary."""
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from PIL import ImageFont

def clean(value):
    return ' '.join(unicodedata.normalize('NFC',str(value or '')).split())

def minute(raw):
    return re.sub(r"['′]\s*\+",'+',clean(raw)).replace("'",'′')

def order(text):
    match=re.search(r'(\d+)(?:\+(\d+))?′',text)
    return (int(match[1]),int(match[2] or 0)) if match else (999,0)

def collect(data,ids,scorers=None):
    goals=[[],[]]
    cards=[{},{}]
    cancelled=set()
    seen=set()
    entries=[(e,{}) for e in data.get('keyEvents') or []]
    entries.extend((c.get('play') or {},c) for c in data.get('commentary') or [] if isinstance(c,dict))
    for e,c in entries:
        try:
            if e.get('shootout') or str((e.get('period') or {}).get('number'))=='5': continue
            typ=e.get('type') or {}
            category=re.sub('[-_]+',' ',str(typ.get('text',''))+' '+str(typ.get('type',''))).lower()
            text=' '.join(str(v or '') for v in (e.get('shortText'),e.get('text'),c.get('text'))).lower()
            team=str(e['team']['id'])
            side=ids.index(team)
            player=e['participants'][0]['athlete']
            name=clean(player.get('fullName') or player.get('displayName') or player.get('name'))
            if not name: continue
            clock=minute((e.get('clock') or {}).get('displayValue') or (c.get('time') or {}).get('displayValue'))
            if clock.isdigit(): clock+='′'
            who=str(player.get('id') or name.casefold())
            second=bool(re.search(r'\b(?:second|2nd) (?:yellow|bookable)|yellow red|yellowred',category+' '+text))
            red='red card' in category or 'redcard' in category or bool(re.search(r'(?:shown|receives|given) (?:a |the )?red card|sent off',text))
            revoked=any(e.get(k) is True for k in ('cancelled','canceled','overturned','rescinded')) or e.get('valid') is False
            if 'red card' in category+' '+text and re.search(r'no red card|(?:red card.*(?:overturned|rescinded|cancelled|canceled|reversed|downgraded))|(?:overturns|rescinds) .*red card',text):
                revoked=True
                red=True
            if red or second:
                key=(side,who)
                if revoked:
                    cancelled.add((key,clock))
                    continue
                old=cards[side].get(who)
                if not old or (second and not old[2]) or (not old[1] and clock):
                    cards[side][who]=(name,clock,second or bool(old and old[2]))
                continue
            if c or revoked or not e.get('scoringPlay') or not clock: continue
            event_id=e.get('id') or (team,who,clock,category)
            if event_id in seen: continue
            seen.add(event_id)
            tag=' (OG)' if 'own' in category else ' (P)' if 'penalty' in category else ''
            line=name+tag+'   '+clock
            goals[side].append(line)
            if scorers is not None:
                scorers.setdefault((side,line),[]).append((who,name,clock,tag))
        except (ValueError,TypeError,AttributeError,KeyError,IndexError):
            continue
    reds=[[],[]]
    for i,group in enumerate(cards):
        goals[i].sort(key=order)
        for who,(name,clock,second) in group.items():
            if any(k==(i,who) and (not t or t==clock or order(t)>=order(clock)) for k,t in cancelled): continue
            reds[i].append((name+'   '+clock,second))
        reds[i].sort(key=lambda row:order(row[0]))
    return goals,reds

@lru_cache
def font(size):
    return ImageFont.truetype(str(Path(__file__).with_name('BarlowCondensed_700Bold.ttf')),size)

def wrap(value,width=480):
    value=clean(value)
    for size in (34,32,30,28):
        f=font(size)
        if f.getlength(value)<=width: return [(value,size)]
    lines=[]
    while value:
        end=len(value)
        if f.getlength(value)>width:
            lo,hi=1,len(value)
            while lo<hi:
                mid=(lo+hi+1)//2
                if f.getlength(value[:mid])<=width: lo=mid
                else: hi=mid-1
            end=value.rfind(' ',0,lo+1)
            if end<=0: end=lo
        lines.append((value[:end],size))
        value=value[end:].lstrip()
    return lines

def grouped(m,i):
    # Count raw goals first. Group only at display time, independently per side.
    groups={}
    offsets={}
    for line in m['goals'][i]:
        key=(i,line)
        index=offsets.get(key,0)
        offsets[key]=index+1
        items=m.get('scorers',{}).get(key,[])
        if index>=len(items):
            groups[('raw',len(groups))]=(line,[])
            continue
        who,name,clock,tag=items[index]
        groups.setdefault(who,(name,[]))[1].append(clock+tag)
    return [name+' '+', '.join(times) if times else name for name,times in groups.values()]

def columns(m):
    result=[]
    for i in range(2):
        lines=[]
        entries=[(s,0) for s in grouped(m,i)]
        entries.extend((s,2 if second else 1) for s,second in m.get('reds',[[],[]])[i])
        for s,kind in entries:
            for n,(line,size) in enumerate(wrap(s)):
                lines.append((line,size,kind if not n else 0))
        result.append(lines)
    return result

def render(draw,cols):
    for i,lines in enumerate(cols):
        for j,(line,size,kind) in enumerate(lines):
            y=513+43*j
            f=font(size)
            x=308+584*i+(19 if kind else 0)
            if kind:
                left=round(x-f.getlength(line)/2)-26
                if kind==2:
                    draw.rounded_rectangle((left-11,y-15,left+4,y+7),2,'#ffd13c')
                draw.rounded_rectangle((left,y-10,left+15,y+12),2,'#ff334d')
            draw.text((x,y),line,fill='white',font=f,anchor='mm')
