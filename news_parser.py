import asyncio
import hashlib
import html as html_mod
import json
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from typing import List, Optional
from urllib.parse import urlsplit, urljoin
from pathlib import Path

import aiohttp

from image_generator import retry_async

logger = logging.getLogger(__name__)

RSS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}


@dataclass
class NewsItem:
    title: str
    link: str
    summary: str
    news_hash: str
    fetched_at: str
    image_url: Optional[str] = None
    published_at: Optional[str] = None
    source: str = ""
    lang: str = "ru"
    source_priority: int = 80
    age_hours: float = 0
    score: int = 0
    image_allowed: bool = False


class PostedStore:
    def __init__(self, json_path: str = "posted.json") -> None:
        self.json_path = json_path
        self._posted: set = self._load()

    def _load(self) -> set:
        try:
            with open(self.json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return set(data) if isinstance(data, list) else set()
        except (FileNotFoundError, json.JSONDecodeError):
            return set()

    def save(self) -> None:
        with open(self.json_path, "w", encoding="utf-8") as f:
            json.dump(sorted(self._posted), f, ensure_ascii=False, indent=2)

    def is_posted(self, news_hash: str) -> bool:
        return news_hash in self._posted

    def mark_posted(self, news_hash: str) -> None:
        self._posted.add(news_hash)


def _hash_title(title: str) -> str:
    return hashlib.sha256(title.encode("utf-8")).hexdigest()


def _clean_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_mod.unescape(text)  # &#039; → ' и т.п.
    return re.sub(r"\s+", " ", text).strip()


def _summarize(text: str, max_sentences: int = 3) -> str:
    text = _clean_html(text)
    if not text:
        return ""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    return " ".join(sentences[:max_sentences])


def _truncate_title(title: str, limit: int = 100) -> str:
    """Обрезка заголовка до limit символов по границе слова."""
    if len(title) <= limit:
        return title
    cut = title[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-–—")
    return (cut + "…")[:limit]


def _looks_like_image(url: str) -> bool:
    return any(ext in url.lower() for ext in (".jpg", ".jpeg", ".png", ".webp"))


def _extract_image_url(item, description: str = "") -> Optional[str]:
    """Обложка статьи: media:content → enclosure → первая картинка в description."""
    ns = {"media": "http://search.yahoo.com/mrss/"}
    media = item.find("media:content", ns)
    if media is not None:
        url = media.get("url")
        if url:
            return url
    enclosure = item.find("enclosure")
    if enclosure is not None:
        url = enclosure.get("url")
        etype = (enclosure.get("type") or "").lower()
        if url and (etype.startswith("image/") or _looks_like_image(url) or not etype):
            return url
    img = re.search(r'<img[^>]+src="([^"]+)"', description or "")
    if img:
        return img.group(1)
    return None


def _parse_pub_date(item) -> Optional[str]:
    pub_date = item.findtext("pubDate")
    if not pub_date:
        return None
    try:
        dt = parsedate_to_datetime(pub_date)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except Exception:
        return None


def _is_recent(published_at: Optional[str], max_hours: int) -> bool:
    if not published_at:
        return False
    try:
        dt = datetime.fromisoformat(published_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - dt
        return timedelta(hours=-2) <= age <= timedelta(hours=max_hours)
    except Exception:
        return False


def _matches_filter(title: str, summary: str, keywords: List[str], stopwords: List[str]) -> bool:
    """Пустой список keywords = фильтр по ключевым словам отключён (решает LLM)."""
    text = f"{title} {summary}".lower()
    if keywords and not any(kw.lower() in text for kw in keywords):
        return False
    if any(sw.lower() in text for sw in stopwords):
        return False
    return True



def load_sources():
    path=Path(__file__).with_name("sources.json")
    return [s for s in json.loads(path.read_text(encoding="utf-8")) if s.get("enabled")]

def parse_feed(xml_text, source, store, keywords, stopwords, max_age_hours):
    root=ET.fromstring(xml_text)
    entries=root.findall(".//item")
    if not entries and root.tag.split("}")[-1] != "rss":
        entries=root.findall(".//{http://www.w3.org/2005/Atom}entry")
    # RSS and Atom fallback. Do not equate HTML/blocked page to empty RSS.
    if root.tag.split("}")[-1] not in ("rss","feed","RDF"):
        raise ValueError("not RSS/Atom")
    result=[]
    report={"received":len(entries),"old":0,"duplicate":0,"filtered":0,"accepted":0}
    for item in entries:
        fields={e.tag.split("}")[-1]:e for e in item}
        def value(*keys):
            return next((fields[k].text for k in keys if k in fields and fields[k].text),"")
        title=_clean_html(value("title"))
        link=value("link")
        if not link:
            link=next((e.get("href","") for e in item if e.tag.split("}")[-1]=="link" and e.get("rel","alternate")=="alternate"),"")
        link=urljoin(source["url"],link) if link else ""
        if not title or urlsplit(link).scheme not in ("http","https"):
            report["filtered"]+=1; continue
        raw_date=value("pubDate","published","updated","date")
        try:
            try: dt=parsedate_to_datetime(raw_date)
            except (ValueError,TypeError): dt=datetime.fromisoformat(raw_date.replace("Z","+00:00"))
            if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
            published_at=dt.astimezone(timezone.utc).isoformat()
        except (ValueError,TypeError,AttributeError): published_at=None
        if not _is_recent(published_at,max_age_hours):
            report["old"]+=1; continue
        description=value("description","summary","encoded","content")
        news_hash=_hash_title(title)
        if store.is_posted(news_hash):
            report["duplicate"]+=1; continue
        if not _matches_filter(title,description,keywords,stopwords):
            report["filtered"]+=1; continue
        summary=(_summarize(description) or title)[:650]
        img=_extract_image_url(item,description)
        result.append(NewsItem(_truncate_title(title,180),link,summary,news_hash,
                    datetime.now(timezone.utc).isoformat(),img,published_at,
                    source["name"],source.get("lang","ru"),source.get("priority",80),
                    max(0,(datetime.now(timezone.utc)-dt).total_seconds()/3600)))
        result[-1].image_allowed=bool(source.get("allow_image",False))
        report["accepted"]+=1
    return result,report

@retry_async(retries=2, base_delay=1.0)
async def _fetch_rss_text(session, rss_url):
    async with session.get(rss_url,headers={"User-Agent":"TamarkinMarketingBot/2.0 RSS reader"},timeout=aiohttp.ClientTimeout(total=70)) as response:
        response.raise_for_status()
        data=bytearray()
        async for chunk in response.content.iter_chunked(65536):
            data.extend(chunk)
            if len(data)>6*1024*1024: raise ValueError("RSS too large")
        return bytes(data)

async def fetch_news(session,rss_urls,store,keywords,stopwords,max_age_hours):
    configured=load_sources()
    known={s["url"]:s for s in configured}
    sources=([known.get(u.strip(),{"name":urlsplit(u).netloc,"url":u.strip(),"lang":"ru","priority":75}) for u in rss_urls.split(",") if u.strip()] if rss_urls else configured)
    sem=asyncio.Semaphore(5)
    async def one(s):
        async with sem:
            try:
                raw=await _fetch_rss_text(session,s["url"])
                items,stats=parse_feed(raw,s,store,keywords,stopwords,max_age_hours)
                logger.info("RSS %s: %s%s",s["name"],stats," — нет свежих материалов" if not items else "")
                return items,True
            except Exception as exc:
                logger.warning("RSS %s недоступна: %s",s["name"],exc)
                return [],False
    responses=await asyncio.gather(*(one(s) for s in sources))
    ok=sum(success for _,success in responses)
    items=[i for group,_ in responses for i in group]
    logger.info("RSS: %s/%s успешно; свежих: %s; ошибок: %s",ok,len(sources),len(items),len(sources)-ok)
    if not ok: raise RuntimeError("Все RSS недоступны")
    return sorted(items,key=lambda x:x.published_at or "",reverse=True)
