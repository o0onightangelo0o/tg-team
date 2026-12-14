"""
الإعدادات العامة للنظام — تُقرأ من متغيرات البيئة (.env).

كل بوت له توكن مستقل (BotFather) — البوتات تتحدث في مجموعة تيليجرام واحدة،
وكل بوت يرسل رسالته بتوكنه الخاص حتى تظهر الرسالة باسمه وشخصيته.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .env_loader import load_env

# تحميل .env أولاً وقبل أي قراءة — بلا اعتماد على python-dotenv
load_env(override=False)


def _env(key: str, default: str = "") -> str:
    return os.getenv(key, default).strip()


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_bool(key: str, default: bool = False) -> bool:
    return _env(key, str(default)).lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # ─── توكنات البوتات (6 توكنات من BotFather) ────────────────────────────
    manager_token: str = field(default_factory=lambda: _env("MANAGER_TOKEN"))
    # أسماء جديدة للفريق، مع قبول أسماء المتغيرات القديمة كاحتياط
    structure_token: str = field(
        default_factory=lambda: _env("STRUCTURE_TOKEN") or _env("STRATEGIST_TOKEN"))
    liquidity_token: str = field(
        default_factory=lambda: _env("LIQUIDITY_TOKEN") or _env("CONTENT_TOKEN"))
    trend_token: str = field(
        default_factory=lambda: _env("TREND_TOKEN") or _env("TECH_TOKEN"))
    momentum_token: str = field(
        default_factory=lambda: _env("MOMENTUM_TOKEN") or _env("MARKETER_TOKEN"))
    volatility_token: str = field(
        default_factory=lambda: _env("VOLATILITY_TOKEN") or _env("FINANCE_TOKEN"))

    # ─── مجموعة النقاش المشتركة (كل البوتات أعضاء فيها) ───────────────────
    debate_chat_id: str = field(default_factory=lambda: _env("DEBATE_CHAT_ID", ""))

    # ─── مزوّدو النموذج — سلسلة أولوية (كلهم متوافقون مع OpenAI) ─────────
    groq_api_key: str = field(default_factory=lambda: _env("GROQ_API_KEY"))
    groq_model: str = field(default_factory=lambda: _env("GROQ_MODEL", "llama-3.3-70b-versatile"))
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY"))
    gemini_model: str = field(default_factory=lambda: _env("GEMINI_MODEL", "gemini-2.5-flash"))
    # مزوّد مجاني بلا مفتاح إطلاقاً (Pollinations) — بحد رد واحد كل 45 ثانية
    keyless_llm: bool = field(default_factory=lambda: _env_bool("KEYLESS_LLM", True))
    keyless_min_interval: int = field(default_factory=lambda: _env_int("KEYLESS_MIN_INTERVAL", 45))
    keyless_model: str = field(default_factory=lambda: _env("KEYLESS_MODEL", "openai"))
    keyless_base_url: str = field(
        default_factory=lambda: _env("KEYLESS_BASE_URL", "https://text.pollinations.ai/openai"))

    # ─── نموذج اللغة (متوافق مع OpenAI API وأي مزوّد متوافق) ──────────────
    openai_api_key: str = field(default_factory=lambda: _env("OPENAI_API_KEY"))
    openai_base_url: str = field(default_factory=lambda: _env("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    openai_model: str = field(default_factory=lambda: _env("OPENAI_MODEL", "gpt-4o-mini"))
    llm_timeout: int = field(default_factory=lambda: _env_int("LLM_TIMEOUT", 90))
    llm_max_tokens: int = field(default_factory=lambda: _env_int("LLM_MAX_TOKENS", 1200))

    # ─── Redis (ذاكرة مشتركة + نظام Queue + قناة pub/sub) ─────────────────
    redis_url: str = field(default_factory=lambda: _env("REDIS_URL", "redis://localhost:6379/0"))
    redis_required: bool = field(default_factory=lambda: _env_bool("REDIS_REQUIRED", False))

    # ─── Webhooks ─────────────────────────────────────────────────────────
    # مثال: https://my-domain.com  → يصبح webhook البوت: /webhook/manager
    webhook_base_url: str = field(default_factory=lambda: _env("WEBHOOK_BASE_URL", ""))
    webhook_secret: str = field(default_factory=lambda: _env("WEBHOOK_SECRET", "change-me-secret"))
    host: str = field(default_factory=lambda: _env("HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: _env_int("PORT", 8000))

    # ─── منطق النقاش ──────────────────────────────────────────────────────
    max_rounds: int = field(default_factory=lambda: _env_int("MAX_ROUNDS", 3))
    debate_queue_size: int = field(default_factory=lambda: _env_int("DEBATE_QUEUE_SIZE", 50))
    debate_timeout: int = field(default_factory=lambda: _env_int("DEBATE_TIMEOUT", 600))
    vote_threshold: float = field(default_factory=lambda: float(_env("VOTE_THRESHOLD", "0.5")))
    broadcast_to_group: bool = field(default_factory=lambda: _env_bool("BROADCAST_TO_GROUP", True))
    dashboard_token: str = field(default_factory=lambda: _env("DASHBOARD_TOKEN", ""))
    demo_mode: bool = field(default_factory=lambda: _env_bool("DEMO_MODE", False))

    # ─── نمط استقبال التحديثات ────────────────────────────────────────────
    # polling : لا يحتاج دومين ولا HTTPS — الأنسب لـ24/7 على VPS أو جهاز محلي
    # webhook : يحتاج رابطاً عاماً (https) — أقل ضغطاً وأسرع على نطاق واسع
    update_mode: str = field(default_factory=lambda: _env("UPDATE_MODE", "polling").lower())
    poll_timeout: int = field(default_factory=lambda: _env_int("POLL_TIMEOUT", 50))
    poll_retry_max: int = field(default_factory=lambda: _env_int("POLL_RETRY_MAX", 30))
    # استقصاء المدير فقط (البوتات الأخرى تأخذ مهامها من Redis) — يوفّر الحصة
    poll_manager_only: bool = field(
        default_factory=lambda: _env_bool("POLL_MANAGER_ONLY", False))
    auto_register_webhooks: bool = field(
        default_factory=lambda: _env_bool("AUTO_REGISTER_WEBHOOKS", True))
    log_file: str = field(default_factory=lambda: _env("LOG_FILE", "logs/orchestrator.log"))
    admin_ids: str = field(default_factory=lambda: _env("ADMIN_IDS", ""))
    # ─── محرّك الذهب: دورة كل ساعة ────────────────────────────────────────
    # تعليق المدير بالنموذج (يستهلك ردّاً إضافياً؛ السبب الحتمي كافٍ افتراضياً)
    manager_comment_llm: bool = field(
        default_factory=lambda: _env_bool("MANAGER_COMMENT_LLM", False))
    # تتبّع نتائج كل صفقة + مراقب النتائج + التعلّم الذاتي
    watch_outcomes: bool = field(default_factory=lambda: _env_bool("WATCH_OUTCOMES", True))
    outcome_interval: int = field(default_factory=lambda: _env_int("OUTCOME_INTERVAL", 60))
    self_evolve: bool = field(default_factory=lambda: _env_bool("SELF_EVOLVE", True))
    # شارت حي يتحدّث في مكانه (رسالة واحدة مثبّتة) — لا صور جديدة كل مرة
    live_chart: bool = field(default_factory=lambda: _env_bool("LIVE_CHART", True))
    live_chart_interval: int = field(
        default_factory=lambda: _env_int("LIVE_CHART_INTERVAL", 60))
    # تثبيت رسالة الصفقة في أعلى المجموعة تلقائياً
    pin_trade: bool = field(default_factory=lambda: _env_bool("PIN_TRADE", True))
    auto_cycle: bool = field(default_factory=lambda: _env_bool("AUTO_CYCLE", True))
    cycle_minute: int = field(default_factory=lambda: _env_int("CYCLE_MINUTE", 2))
    cycle_timeframe: str = field(default_factory=lambda: _env("CYCLE_TIMEFRAME", "auto"))
    gold_symbol: str = field(default_factory=lambda: _env("GOLD_SYMBOL", "XAUUSD"))
    # ربط تلقائي بالمجموعة: يكفي إضافة المدير للمجموعة — لا حاجة لـDEBATE_CHAT_ID
    auto_bind_chat: bool = field(default_factory=lambda: _env_bool("AUTO_BIND_CHAT", True))

    @property
    def admin_id_set(self) -> set[str]:
        return {x.strip() for x in self.admin_ids.split(",") if x.strip()}

    @property
    def missing_tokens(self) -> list[str]:
        keys = ["manager", "structure", "liquidity", "trend", "momentum", "volatility"]
        return [k for k in keys if not self.token_for(k)]

    @property
    def llm_enabled(self) -> bool:
        """هل يوجد أي مزوّد نموذج (مفتاح أو المزوّد المجاني بلا مفتاح)؟"""
        return bool(self.openai_api_key or self.groq_api_key
                    or self.gemini_api_key or self.keyless_llm)

    @property
    def llm_provider_label(self) -> str:
        if self.groq_api_key:
            return f"Groq ({self.groq_model})"
        if self.gemini_api_key:
            return f"Gemini ({self.gemini_model})"
        if self.openai_api_key:
            return f"OpenAI ({self.openai_model})"
        if self.keyless_llm:
            return "مجاني بلا مفتاح (Pollinations — بطيء)"
        return "وضع تجريبي (قوالب)"

    def token_for(self, bot_key: str) -> str:
        return {
            "manager": self.manager_token,
            "structure": self.structure_token,
            "liquidity": self.liquidity_token,
            "trend": self.trend_token,
            "momentum": self.momentum_token,
            "volatility": self.volatility_token,
            # أسماء قديمة (توافق)
            "strategist": self.structure_token,
            "content": self.liquidity_token,
            "tech": self.trend_token,
            "marketer": self.momentum_token,
            "finance": self.volatility_token,
        }.get(bot_key, "")


settings = Settings()

BASE_DIR = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = BASE_DIR / "dashboard"
