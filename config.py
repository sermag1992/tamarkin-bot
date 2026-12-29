import os
from dataclasses import dataclass
from typing import List

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


@dataclass(frozen=True)
class Config:
    TELEGRAM_BOT_TOKEN: str
    TELEGRAM_API_BASE: str
    TELEGRAM_CHANNEL_ID: str
    RSS_URLS: str
    IMAGE_MODE: str
    POSTED_JSON_PATH: str
    LOG_LEVEL: str
    OPENAI_API_KEY: str
    OPENAI_IMAGE_MODEL: str
    OPENAI_IMAGE_SIZE: str
    KEYWORDS: List[str]
    STOPWORDS: List[str]
    MAX_NEWS_AGE_HOURS: int
    CHECK_INTERVAL_MINUTES: int
    TEXT_HOOK_ENABLED: bool
    LLM_FILTER_ENABLED: bool
    PENDING_JSON_PATH: str
    CANDIDATES_PER_RUN: int
    MAX_PENDING: int
    PENDING_TTL_HOURS: int
    TELEGRAM_TOPIC_ID: int = 202
    MIN_NEWS_SCORE: int = 75
    MAX_POSTS_PER_DAY: int = 5
    MAX_POSTS_PER_SOURCE: int = 2

    @classmethod
    def from_env(cls) -> "Config":
        required = {
            "TELEGRAM_BOT_TOKEN": os.getenv("TELEGRAM_BOT_TOKEN"),
            "TELEGRAM_CHANNEL_ID": os.getenv("TELEGRAM_CHANNEL_ID"),
        }
        missing = [k for k, v in required.items() if not v]
        if missing:
            raise ValueError(
                f"Отсутствуют обязательные переменные окружения: {', '.join(missing)}"
            )

        default_keywords = "AI,ИИ,искусственный интеллект,маркетинг,реклама,бренд,SEO,трафик,конверсия,бизнес,продажи,автоматизация,ChatGPT,OpenAI,агент"
        default_stopwords = "курс валют,спорт,шоу-бизнес,происшествия,выборы,погода"

        keywords_raw = os.getenv("KEYWORDS", "")
        stopwords_raw = os.getenv("STOPWORDS") or default_stopwords
        max_age_raw = os.getenv("MAX_NEWS_AGE_HOURS") or "48"
        interval_raw = os.getenv("CHECK_INTERVAL_MINUTES") or "60"

        posted_path = os.getenv("POSTED_JSON_PATH") or "posted.json"
        if not os.path.isabs(posted_path):
            posted_path = os.path.join(BASE_DIR, posted_path)
        pending_path = os.getenv("PENDING_JSON_PATH") or "pending.json"
        if not os.path.isabs(pending_path):
            pending_path = os.path.join(BASE_DIR, pending_path)

        api_base = (os.getenv("TELEGRAM_API_BASE") or "https://api.telegram.org").rstrip("/")

        topic_id = int(os.getenv("TELEGRAM_TOPIC_ID") or "202")
        if topic_id != 202:
            raise ValueError("TELEGRAM_TOPIC_ID должен указывать на отдельную тему форума")

        return cls(
            TELEGRAM_BOT_TOKEN=required["TELEGRAM_BOT_TOKEN"],
            TELEGRAM_API_BASE=api_base,
            TELEGRAM_CHANNEL_ID=required["TELEGRAM_CHANNEL_ID"],
            TELEGRAM_TOPIC_ID=topic_id,
            RSS_URLS=os.getenv("RSS_URLS") or "",
            IMAGE_MODE=(os.getenv("IMAGE_MODE") or "pollinations").lower(),
            POSTED_JSON_PATH=posted_path,
            LOG_LEVEL=os.getenv("LOG_LEVEL") or "INFO",
            OPENAI_API_KEY=os.getenv("OPENAI_API_KEY") or "",
            OPENAI_IMAGE_MODEL=os.getenv("OPENAI_IMAGE_MODEL") or "gpt-image-1",
            OPENAI_IMAGE_SIZE=os.getenv("OPENAI_IMAGE_SIZE") or "1024x1024",
            KEYWORDS=[k.strip() for k in keywords_raw.split(",") if k.strip()],
            STOPWORDS=[k.strip() for k in stopwords_raw.split(",") if k.strip()],
            MAX_NEWS_AGE_HOURS=int(max_age_raw),
            CHECK_INTERVAL_MINUTES=int(interval_raw),
            TEXT_HOOK_ENABLED=(os.getenv("TEXT_HOOK_ENABLED") or "1")
            .strip()
            .lower()
            in ("1", "true", "yes", "on"),
            LLM_FILTER_ENABLED=(os.getenv("LLM_FILTER_ENABLED") or "1")
            .strip()
            .lower()
            in ("1", "true", "yes", "on"),
            PENDING_JSON_PATH=pending_path,
            CANDIDATES_PER_RUN=int(os.getenv("CANDIDATES_PER_RUN") or "3"),
            MAX_PENDING=int(os.getenv("MAX_PENDING") or "5"),
            PENDING_TTL_HOURS=int(os.getenv("PENDING_TTL_HOURS") or "24"),
            MIN_NEWS_SCORE=int(os.getenv("MIN_NEWS_SCORE") or "75"),
            MAX_POSTS_PER_DAY=int(os.getenv("MAX_POSTS_PER_DAY") or "5"),
            MAX_POSTS_PER_SOURCE=int(os.getenv("MAX_POSTS_PER_SOURCE") or "2"),
        )
