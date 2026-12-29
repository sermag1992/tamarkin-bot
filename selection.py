import logging
from editorial import deduplicate_rank
from news_parser import fetch_news
from text_hook import RelevanceChecker

logger=logging.getLogger(__name__)

async def select_news(session,config,store,history,pending):
    news=await fetch_news(session,config.RSS_URLS,store,config.KEYWORDS,config.STOPWORDS,config.MAX_NEWS_AGE_HOURS)
    seen=pending.hashes()
    candidates=deduplicate_rank([i for i in news if i.news_hash not in seen],history.records+pending.items,config.MIN_NEWS_SCORE)
    uncached=[i for i in candidates if history.verdict(i.news_hash) is None]
    calls=0
    if config.LLM_FILTER_ENABLED and uncached:
        # One attempt per run; cache successful positive AND negative decisions.
        calls=1
        try:
            verdicts=await RelevanceChecker().check_batch(session,uncached[:20],history.records+pending.items)
            for n,i in enumerate(uncached[:20],1):
                if n in verdicts: history.put(i.news_hash,verdicts[n])
            history.save()
        except Exception as exc:
            logger.warning("LLM недоступен, только строгая локальная оценка русских новостей (%s)",type(exc).__name__)
    eligible=[]
    for i in candidates:
        v=history.verdict(i.news_hash) if config.LLM_FILTER_ENABLED else None
        if v:
            if not v["fit"] or v["score"]<config.MIN_NEWS_SCORE:
                logger.info("LLM отклонил: %s (%s: %s)",i.title,v["score"],v["reason"]);continue
            i.score=v["score"]
            i.editorial_title=v["title"]
            i.editorial_body=v["body"] + ("\n\n💡 Почему это важно: "+v["why"] if v["why"] else "")
        else:
            # No English publication without validated Russian rendering. Fallback only strong Russian candidates.
            if i.lang!="ru" or i.score<max(90,config.MIN_NEWS_SCORE):
                logger.info("Отложено без редакторского вердикта: %s",i.title); continue
            i.editorial_title=i.title
            i.editorial_body="Подробнее — по ссылке на материал."
        eligible.append(i)
    eligible.sort(key=lambda i:(i.score,i.source_priority,-i.age_hours),reverse=True)
    logger.info("Редакция: получено %d; первичный отбор %d; готовы %d; LLM-запросов %d",len(news),len(candidates),len(eligible),calls)
    return eligible
