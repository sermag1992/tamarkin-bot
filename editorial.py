"""Conservative, free first-pass ranking and persistent cross-source decisions."""
import json
import logging
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from zoneinfo import ZoneInfo
from pathlib import Path

log = logging.getLogger(__name__)
ZONE = ZoneInfo("Asia/Novosibirsk")
STOP = set("и в на за из как для по о об с со от до к у а но что это не the a an of in on for to and is with by new".split())
TOPIC = re.compile(r"маркет|реклам|бренд|продаж|клиент|контент|нейросет|искусственн.{0,8} интеллект|\bии\b|\bai\b|\bseo\b|чат.?бот|автоматизац|crm|аналитик|конверси|таргет|директ|яндекс|авито|мессенджер|маркетплейс|репутаци|дизайн|growth|marketing|advertis|customer|brand|campaign|conversion|automation|search|agentic|chatgpt|gemini|social media|e-commerce|retail|\bppc\b", re.I)
ACTION = re.compile(r"инструмент|запуст|обнов|новый|новая|кейс|исследован|метрик|тренд|практи|совет|оптимиз|стратег|гайд|внедр|помож|эконом|улучш|guide|launch|rolls? out|update|case study|research|report|strategy|tips|tool|agent|how to|trend|improv",re.I)
NOISE = re.compile(r"слух|утечк|инсайдер|матч чемпионата|футбол|хоккей|спортивн|флагман|калькулятор|\bnpm\b|прошивк|девопс|криптовалют|криминал|происшеств|курс валют|политик|выборы|шоу-бизнес|промокод|розыгрыш|смартфон|процессор|гаджет|смарт.?час|gaming review|leak|rumor|celebrity|smartphone|giveaway",re.I)
SPAM = re.compile(r"заработ[а-я]+ без вложен|гарантированн[а-я]+ доход|100% результат|быстрый заработок|get rich quick",re.I)

def canonical(url):
    p=urlsplit(url)
    q=sorted((k,v) for k,v in parse_qsl(p.query) if not k.lower().startswith("utm_") and k.lower() not in {"fbclid","gclid","yclid","ref"})
    return urlunsplit((p.scheme.lower(),p.netloc.lower().removeprefix("www."),p.path.rstrip("/") or "/",urlencode(q),""))

def words(t):
    return [w for w in re.findall(r"[\w]+",t.lower().replace("ё","е")) if len(w)>2 and w not in STOP]

def similar(a,b):
    if not a or not b: return False
    if a.get("link") and b.get("link") and canonical(a["link"])==canonical(b["link"]): return True
    x,y=words(a.get("original_title",a.get("title",""))),words(b.get("original_title",b.get("title","")))
    if not x or not y: return False
    sx,sy=set(x),set(y)
    return (len(sx&sy)>=3 and len(sx&sy)/min(len(sx),len(sy))>=.75 and len(sx&sy)/len(sx|sy)>=.48) or SequenceMatcher(None," ".join(x)," ".join(y)).ratio()>=.82

def score(item):
    title=item.title
    text=f"{title} {item.summary}"
    if NOISE.search(title) or SPAM.search(text):
        return 0,"информационный шум"
    if not TOPIC.search(text):
        return 0,"вне тематики"
    # Не выдавать эвристику за независимую проверку фактов.
    relevance=20 if TOPIC.search(title) else 12
    practical=26 if ACTION.search(text) else 17
    freshness=20 if item.age_hours<=24 else 12
    novelty=15 # исключение повторов выполняется отдельно
    trust=8 if item.source_priority>=85 else 6
    interest=5 if ACTION.search(title) else 3
    return practical+freshness+relevance+novelty+trust+interest,"локальная оценка"

def deduplicate_rank(items, previous, min_score=75, limit=30, per_source=5):
    out=[]
    counts=Counter()
    for i in items:
        i.score, reason=score(i)
        if i.score<min_score:
            log.info("Отклонено (%s, %d): %s",reason,i.score,i.title)
    for i in sorted(items,key=lambda x:(x.score,x.source_priority,-x.age_hours),reverse=True):
        if i.score<min_score: continue
        entry={"link":i.link,"title":i.title}
        if any(similar(entry,other) for other in previous+ [{"link":n.link,"title":n.title} for n in out]):
            log.info("Дубликат: %s",i.title); continue
        if counts[i.source]>=per_source: continue
        counts[i.source]+=1
        out.append(i)
        if len(out)>=limit: break
    return out

class History:
    def __init__(self,path):
        self.path=Path(path)
        try:
            self.data=json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(self.data,dict): raise ValueError("history должен быть объектом")
        except FileNotFoundError: self.data={}
        self.records=self.data.setdefault("records",[])
        self.cache=self.data.setdefault("cache",{})
        cutoff=(datetime.now(timezone.utc)-timedelta(days=14)).isoformat()
        self.records[:]=[r for r in self.records if r.get("at","")>=cutoff]
        self.data["cache"]={k:v for k,v in self.cache.items() if v.get("at","")>=cutoff}
        self.cache=self.data["cache"]
    def save(self):
        tmp=self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data,ensure_ascii=False,indent=2),encoding="utf-8")
        os.replace(tmp,self.path)
    def remember(self,item,status):
        self.records.append({"title":item.get("original_title",item["title"]),"link":item["link"],"source":item.get("source") or urlsplit(item["link"]).netloc,"status":status,"at":datetime.now(timezone.utc).isoformat()})
        self.save()
    def today_counts(self):
        today=datetime.now(ZONE).date()
        return Counter(r["source"] for r in self.records if r["status"]=="published" and datetime.fromisoformat(r["at"]).astimezone(ZONE).date()==today)
    def allowed(self,item,max_day,max_source):
        counts=self.today_counts()
        return sum(counts.values())<max_day and counts[item.get("source") or urlsplit(item["link"]).netloc]<max_source
    def verdict(self,key):
        return self.cache.get(key,{}).get("verdict")
    def put(self,key,value):
        self.cache[key]={"at":datetime.now(timezone.utc).isoformat(),"verdict":value}
