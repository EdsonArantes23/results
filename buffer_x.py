"""One destination only. Never replay an ambiguous createPost."""
import base64
import logging
import os
import sqlite3
import threading
import time
from urllib.parse import urlsplit

import requests

HANDLE = "BluecoreCFC"
GROUP = "https://t.me/ChelseaBluecore"
CREATE = """mutation Publish($post:CreatePostInput!){
 createPost(input:$post){ __typename
 ... on PostActionSuccess { post { id status } }
 ... on MutationError { message }
 }}"""
CHECK = "query Monitor($post:PostInput!){ post(input:$post){id status} }"


def caption(m):
    a, b = [team["displayName"] for team in m["teams"]]
    result = f"{a} {m['score'][0]}–{m['score'][1]} {b}"
    if m.get("penalty_score"):
        x, y = m["penalty_score"]
        result += f" (pens {x}–{y})"
    return f"{m['label']}\n\n{result}\n\n{GROUP}"


class Problem(Exception):
    pass


def reason(exc):
    return str(exc) if isinstance(exc, Problem) else type(exc).__name__


def request(url, **kwargs):
    token = os.getenv("BUFFER_API_KEY", "").strip()
    if not token:
        raise Problem("Нет BUFFER_API_KEY в Bothost")
    headers = kwargs.pop("headers", {})
    headers["Authorization"] = "Bearer " + token
    r = requests.post(url, headers=headers, timeout=(5, 20), allow_redirects=False, **kwargs)
    if not 200 <= r.status_code < 300:
        raise Problem(f"Buffer HTTP {r.status_code}")
    return r.json()


def gql(query, **variables):
    data = request("https://api.buffer.com", json={"query":query, "variables":variables})
    if data.get("errors"):
        raise Problem("Ошибка GraphQL • проверь права ключа и настройки Buffer")
    return data["data"]


def channel():
    orgs = gql("{account{organizations{id}}}")["account"]["organizations"]
    matches = []
    for org in orgs:
        rows = gql("""query Channels($org:OrganizationId!){
          channels(input:{organizationId:$org}){
            id service serviceId name externalLink isDisconnected isLocked
          }}""", org=org["id"])["channels"]
        for c in rows:
            if c["service"] != "twitter" or c["name"].strip().lstrip("@").lower()!=HANDLE.lower():
                continue
            if c["externalLink"]:
                link = urlsplit(c["externalLink"])
                if link.hostname not in ("x.com","twitter.com","www.x.com","www.twitter.com") or link.path.strip("/").lower()!=HANDLE.lower():
                    continue
            if c["isDisconnected"] or c["isLocked"] or not c["serviceId"]:
                raise Problem("Переподключи @BluecoreCFC в Buffer")
            matches.append((org["id"], c["id"], c["serviceId"]))
    if len(matches)!=1:
        raise Problem("Не найден единственный канал X @BluecoreCFC")
    return matches[0]


def upload(org, jpg):
    encoded = base64.b64encode(org.encode()).decode()
    asset = request("https://uploads.buffer.com/uploads",data=jpg,headers={
        "Tus-Resumable":"1.0.0", "Upload-Length":str(len(jpg)),
        "Content-Type":"application/offset+octet-stream",
        "Upload-Metadata":"filename QkxVRUNPUkUuanBn,organizationId "+encoded})
    if asset.get("status")!="ready" or not asset.get("id"):
        raise Problem("Buffer не подтвердил загрузку JPG")
    return asset["id"]


class Publisher:
    def __init__(self, db, path):
        self.path = path
        self.wake = threading.Event()
        db.executescript("""
        CREATE TABLE IF NOT EXISTS x_target(slot INTEGER PRIMARY KEY, channel TEXT, account TEXT, since REAL);
        CREATE TABLE IF NOT EXISTS x_results(game TEXT PRIMARY KEY, created REAL, body TEXT,
         photo BLOB, state TEXT, due REAL, attempts INTEGER DEFAULT 0, remote TEXT, detail TEXT DEFAULT '');
        UPDATE x_results SET state='unknown',detail='Перезапуск при отправке' WHERE state='sending';
        """)

    def enable(self, db):
        org, dest, uid = channel()
        db.execute("INSERT OR REPLACE INTO x_target VALUES(1,?,?,?)",(dest,uid,time.time()))
        return "✅ X включён для новых результатов • @BluecoreCFC"

    def disable(self, db):
        db.execute("DELETE FROM x_target")
        db.execute("UPDATE x_results SET state='cancelled',photo=NULL WHERE state='waiting'")
        return "X выключен. Уже переданные в Buffer посты не отменяются."

    def status(self, db):
        enabled = db.execute("SELECT 1 FROM x_target").fetchone()
        last = db.execute("SELECT game,state,detail,remote FROM x_results ORDER BY created DESC LIMIT 1").fetchone()
        text = "@BluecoreCFC • "+("включён" if enabled else "выключен")
        if last:
            text += "\nПоследний матч " + " · ".join(str(v) for v in last if v)
        return text

    def enqueue(self, db, m, photo):
        row = db.execute("SELECT since FROM x_target").fetchone()
        now = time.time()
        if not row or not 0 <= now-m["date"].timestamp() <= 6*3600:
            return
        db.execute("""INSERT OR IGNORE INTO x_results(game,created,body,photo,state,due)
            VALUES(?,?,?,?,'waiting',?)""",(m["id"],now,caption(m),photo,now))
        self.wake.set()

    def step(self, db):
        now = time.time()
        job = db.execute("""SELECT game,created,body,photo,attempts,remote FROM x_results
            WHERE state IN ('waiting','checking') AND due<=? ORDER BY created LIMIT 1""",(now,)).fetchone()
        if not job:
            return
        game,created,body,photo,n,remote = job
        def finish(state, detail="", delay=0, post=remote):
            db.execute("""UPDATE x_results SET state=?, detail=?, due=?, attempts=attempts+1,
                remote=?, photo=CASE WHEN ?='waiting' THEN photo ELSE NULL END
                WHERE game=? AND state!='cancelled'""",(state,detail,time.time()+delay,post,state,game))
            logging.info("Buffer %s %s %s",game,state,detail)
            if state in ("failed","unknown","expired"):
                return f"⚠️ X @BluecoreCFC • матч {game} • {state} • {detail}. Проверь Buffer → Sent и Queue."
        sending = False
        try:
            if remote:
                post = gql(CHECK,post={"id":remote})["post"]
            else:
                if now-created>3600:
                    return finish("expired","Прошло больше часа")
                org,dest,uid = channel()
                if db.execute("SELECT channel,account FROM x_target").fetchone()!=(dest,uid):
                    return finish("failed","Изменился канал Buffer")
                asset = upload(org,photo)
                if not db.execute("""UPDATE x_results SET state='sending' WHERE game=? AND state='waiting'
                        AND EXISTS(SELECT 1 FROM x_target WHERE channel=? AND account=?)""",(game,dest,uid)).rowcount:
                    return
                sending = True
                result = gql(CREATE,post=dict(channelId=dest,text=body,mode="shareNow",
                    schedulingType="automatic",needsApproval=False,assets=[{"image":{"id":asset}}]))["createPost"]
                if result.get("message"):
                    return finish("failed","Buffer отклонил пост • "+result.get("__typename","MutationError"))
                post = result["post"]
            pid = post["id"]
            if not pid:
                raise Problem("Нет ID публикации")
            state = post["status"]
            if state=="sent":
                return finish("sent","Buffer подтвердил отправку",post=pid)
            if state in ("scheduled","sending") and n<12:
                return finish("checking",state,min(120,10*(n+1)),pid)
            return finish("failed" if state=="error" else "unknown",state,post=pid)
        except Exception as err:
            if sending:
                return finish("unknown",reason(err))
            if n<5:
                return finish("checking" if remote else "waiting",reason(err),30*2**n)
            return finish("unknown" if remote else "failed",reason(err))

    def loop(self, notify):
        db = sqlite3.connect(self.path,isolation_level=None)
        while True:
            self.wake.wait(5)
            self.wake.clear()
            try:
                alert = self.step(db)
                if alert:
                    notify(alert)
            except Exception as exc:
                logging.warning("Buffer worker: %s",type(exc).__name__)

    def start(self, notify):
        threading.Thread(target=self.loop,args=(notify,),daemon=True,name="Buffer").start()
