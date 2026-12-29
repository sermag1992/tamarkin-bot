import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import AsyncMock
from types import SimpleNamespace
from PIL import Image
from news_parser import NewsItem, PostedStore, load_sources, parse_feed
from editorial import History, score, similar, deduplicate_rank
from approvals import brand_background, publish_pending_item
from telegram_poster import TelegramPoster
from watermark import apply_watermark
from text_hook import RelevanceChecker

class EditorTest(unittest.TestCase):
    def item(self,title="Яндекс запустил новый инструмент рекламы для бизнеса",link="https://a.example/1",source="Test"):
        return NewsItem(title,link,"Инструмент помогает оптимизировать рекламные кампании","h","now",source=source,source_priority=95)
    def test_sources(self):
        items=load_sources()
        self.assertEqual(len(items),10)
        self.assertEqual(len({x["url"] for x in items}),10)
        self.assertTrue(all(x["url"].startswith("https://") for x in items))
    def test_rss(self):
        now=datetime.now(timezone.utc)
        def entry(title,date):
            return f"<item><title>{title}</title><link>https://example.com/{title}</link><pubDate>{date}</pubDate></item>"
        xml="<rss><channel>"+entry("New",format_datetime(now))+entry("Old",format_datetime(now-timedelta(days=5)))+entry("Unknown","")+entry("Future",format_datetime(now+timedelta(days=5)))+"</channel></rss>"
        with TemporaryDirectory() as d:
            items,stats=parse_feed(xml,{"url":"https://example.com","name":"X"},PostedStore(d+"/p.json"),[],[],48)
        self.assertEqual(len(items),1); self.assertEqual(stats["old"],3)
    def test_no_html(self):
        with TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                parse_feed("<html/>",{"name":"x","url":"https://x.ru"},PostedStore(d+"/p"),[],[],48)
    def test_scoring(self):
        self.assertGreaterEqual(score(self.item())[0],90)
        self.assertEqual(score(self.item("Инсайдер показал новый смартфон"))[0],0)
        self.assertEqual(score(self.item("Матч чемпионата"))[0],0)
    def test_duplicates(self):
        a={"title":"Яндекс запустил новый инструмент рекламы для бизнеса","link":"https://a.example/1?utm_source=x"}
        b={"title":"Яндекс запустил новый рекламный инструмент для бизнеса","link":"https://a.example/1"}
        self.assertTrue(similar(a,b))
        self.assertTrue(similar({"title":"Яндекс запустил новый инструмент рекламы для бизнеса"},{"title":"Яндекс для бизнеса запустил новый инструмент рекламы"}))
        self.assertFalse(similar({"title":"Реклама Яндекса"},{"title":"Реклама ВКонтакте"}))
        self.assertEqual(len(deduplicate_rank([self.item()],[a])),0)
    def test_history(self):
        with TemporaryDirectory() as d:
            p=d+"/history.json"
            h=History(p)
            a={"source":"A","link":"https://a.example/a","title":"A"}
            h.remember(a,"skipped")
            self.assertTrue(h.allowed(a,1,1))
            h.remember(a,"published")
            h.put("key",{"fit":False});h.save()
            h2=History(p)
            self.assertFalse(h2.allowed(a,5,1))
            self.assertFalse(h2.verdict("key")["fit"])
    def test_brand(self):
        img=apply_watermark(brand_background())
        with Image.open(io.BytesIO(img)) as im:
            self.assertEqual(im.size,(1200,675))
    def test_wrong_topic(self):
        with self.assertRaises(ValueError): TelegramPoster(None,"test",1)

class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_llm_json_list_and_object(self):
        item=NewsItem("Новости рекламы","https://x.ru","Новый инструмент","h","now")
        verdict={"i":1,"fit":True,"score":90,"reason":"полезно","title":"Новости рекламы","body":"Новый инструмент для бизнеса","why":"Оптимизация"}
        for output in ([verdict], {"verdicts":[verdict]}):
            class Response:
                status=200
                async def __aenter__(self): return self
                async def __aexit__(self, *exc): pass
                async def json(self):
                    return {"choices":[{"message":{"content":json.dumps(output,ensure_ascii=False)}}]}
            session=SimpleNamespace(post=lambda *a,**k:Response())
            result=await RelevanceChecker().check_batch(session,[item])
            self.assertEqual(result[1]["score"],90)
    async def test_english_title_fallback(self):
        item=NewsItem("English guide","https://x.ru","Description","h","now",lang="en")
        verdict={"i":1,"fit":True,"score":84,"reason":"полезно","title":"English guide","body":"Новый инструмент автоматизирует рекламу. Он доступен в кабинете.","why":"Автоматизация"}
        class Response:
            status=200
            async def __aenter__(self): return self
            async def __aexit__(self, *exc): pass
            async def json(self):
                return {"choices":[{"message":{"content":json.dumps([verdict],ensure_ascii=False)}}]}
        result=await RelevanceChecker().check_batch(SimpleNamespace(post=lambda *a,**k:Response()),[item])
        self.assertEqual(result[1]["title"],"Новый инструмент автоматизирует рекламу")
        self.assertEqual(result[1]["body"],"Он доступен в кабинете.")
    async def test_publish_and_limit(self):
        with TemporaryDirectory() as d:
            history=History(d+"/h.json")
            config=SimpleNamespace(MAX_POSTS_PER_DAY=1,MAX_POSTS_PER_SOURCE=2,IMAGE_MODE="brand")
            poster=SimpleNamespace(post=AsyncMock(return_value=True))
            item={"title":"Нейросеть для маркетинга","editorial_body":"Практический инструмент","link":"https://x.ru/1","source":"X"}
            self.assertTrue(await publish_pending_item(None,config,item,None,poster,history))
            self.assertFalse(await publish_pending_item(None,config,item,None,poster,history))
            self.assertEqual(poster.post.await_count,1)
    async def test_failed_publication(self):
        with TemporaryDirectory() as d:
            history=History(d+"/h.json")
            poster=SimpleNamespace(post=AsyncMock(return_value=False))
            config=SimpleNamespace(MAX_POSTS_PER_DAY=5,MAX_POSTS_PER_SOURCE=2,IMAGE_MODE="brand")
            self.assertFalse(await publish_pending_item(None,config,{"title":"Новости ИИ","source":"X","link":"https://x.ru/1"},None,poster,history))
            self.assertEqual(history.records,[])
    async def test_send_to_topic(self):
        bot=SimpleNamespace(send_photo=AsyncMock(),send_message=AsyncMock())
        poster=TelegramPoster(bot,"test",202)
        self.assertTrue(await poster.post("Заголовок","Текст","https://x.ru",brand_background()))
        self.assertEqual(bot.send_photo.await_args.kwargs["message_thread_id"],202)
        self.assertTrue(await poster.post_text("Заголовок","Текст","https://x.ru"))
        self.assertEqual(bot.send_message.await_args.kwargs["message_thread_id"],202)

if __name__=="__main__":
    unittest.main()
