"""
طبقة LLM: OpenAI أو أي مزوّد متوافق (OpenRouter / Groq / Together / vLLM…).

- تستخدم httpx فقط (بدون SDK ثقيل).
- JSON mode مضمون عبر response_format + إصلاح صبور للمخرجات.
- عند غياب المفتاح: الوضع التجريبي (قوالب محلية ذكية) حتى يعمل النظام كاملاً.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import httpx

from .config import Settings, settings as default_settings
from .models import AgentOutput, Metric
from .roles import Agent, build_schema_hint

log = logging.getLogger("llm")


class LLMError(RuntimeError):
    pass


class RateLimiter:
    """
    منظم معدّل محلي (min-interval) — يمنع تجاوز حدود المزوّد المجاني.
    مثال: Pollinations يسمح برد واحد كل 45 ثانية لكل IP.
    """

    def __init__(self, min_interval: float = 0.0):
        self.min_interval = float(min_interval)
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def wait(self) -> float:
        async with self._lock:
            now = time.monotonic()
            delta = now - self._last
            delay = 0.0
            if delta < self.min_interval:
                delay = self.min_interval - delta
                await asyncio.sleep(delay)
            self._last = time.monotonic()
            return delay

    def remaining(self) -> float:
        """كم ثانية تبقّت قبل السماح بطلب جديد (بدون حجز)."""
        if not self.min_interval:
            return 0.0
        return max(0.0, self.min_interval - (time.monotonic() - self._last))


class Provider:
    """مزوّد متوافق مع OpenAI Chat Completions."""

    def __init__(self, name: str, base_url: str, api_key: str, model: str,
                 *, min_interval: float = 0.0, supports_json_mode: bool = True,
                 timeout: int = 90):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.limiter = RateLimiter(min_interval)
        self.supports_json_mode = supports_json_mode
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self.success = 0
        self.failed = 0
        self.last_error = ""

    @property
    def label(self) -> str:
        return f"{self.name} ({self.model})"

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            self._client = httpx.AsyncClient(
                timeout=self.timeout, headers=headers,
                base_url=self.base_url,
            )
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def chat(self, system: str, user: str, *, temperature: float = 0.6,
                   max_tokens: int = 1200, rate_retries: int = 3) -> str:
        await self.limiter.wait()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self.supports_json_mode:
            payload["response_format"] = {"type": "json_object"}
        client = await self._http()
        for attempt in range(rate_retries + 1):
            resp = await client.post("/chat/completions", json=payload)
            if resp.status_code == 200:
                break
            text = resp.text[:200]
            is_rate = resp.status_code in (402, 429) or "FREE_LIMIT" in text
            if is_rate and attempt < rate_retries:
                # استخرج مدة الانتظار من الرسالة إن وُجدت، وإلا استخدم فاصلنا
                wait = self.limiter.remaining() or self.limiter.min_interval or 20
                wait = min(max(wait, 5), 80)
                log.info("⏳ %s حد معدّل — انتظار %.0fث ثم إعادة المحاولة",
                         self.name, wait)
                await asyncio.sleep(wait)
                self.limiter._last = time.monotonic()  # type: ignore[attr-defined]
                continue
            raise LLMError(f"{self.name} HTTP {resp.status_code}: {text}")
        data = resp.json()
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            raise LLMError(f"{self.name}: استجابة غير متوقعة") from exc


def build_providers(cfg: Settings) -> list[Provider]:
    """
    سلسلة الأولوية: الأسرع/الأجود أولاً.
      1) Groq        — مجاني، سريع جداً (يحتاج مفتاحاً مجانياً)
      2) Gemini      — طبقة مجانية سخية (يحتاج مفتاحاً)
      3) OpenAI      — إن وُجد مفتاح مدفوع
      4) Pollinations— مجاني بلا مفتاح (رد كل 45ث — احتياط أخير)
    """
    chain: list[Provider] = []
    if cfg.groq_api_key:
        chain.append(Provider("Groq", "https://api.groq.com/openai/v1",
                              cfg.groq_api_key, cfg.groq_model,
                              min_interval=0.0, timeout=cfg.llm_timeout))
    if cfg.gemini_api_key:
        chain.append(Provider("Gemini",
                              "https://generativelanguage.googleapis.com/v1beta/openai",
                              cfg.gemini_api_key, cfg.gemini_model,
                              min_interval=0.0, timeout=cfg.llm_timeout))
    if cfg.openai_api_key:
        chain.append(Provider("OpenAI", cfg.openai_base_url,
                              cfg.openai_api_key, cfg.openai_model,
                              min_interval=0.0, timeout=cfg.llm_timeout))
    if cfg.keyless_llm:
        chain.append(Provider("Pollinations", cfg.keyless_base_url, "",
                              cfg.keyless_model,
                              min_interval=cfg.keyless_min_interval,
                              supports_json_mode=False, timeout=120))
    return chain


class LLMClient:
    """واجهة موحّدة فوق سلسلة المزوّدين مع تراجع تلقائي."""

    def __init__(self, cfg: Settings | None = None):
        self.cfg = cfg or default_settings
        self.providers = build_providers(self.cfg)
        self._sem = asyncio.Semaphore(6)

    @property
    def enabled(self) -> bool:
        return bool(self.providers)

    @property
    def pace_seconds(self) -> int:
        """الفاصل الزمني بين تحرير مهام الوكلاء = أكبر فاصل مزوّد."""
        if not self.providers:
            return 0
        return int(max(p.limiter.min_interval for p in self.providers))

    @property
    def slow_mode(self) -> bool:
        """كل المزوّدين محدودون بمعدّل (نموذج مجاني)؟ → نقاش مختصر بجولة واحدة."""
        return bool(self.providers) and all(
            p.limiter.min_interval >= 5 for p in self.providers)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "label": self.cfg.llm_provider_label,
            "providers": [
                {"name": p.name, "model": p.model, "success": p.success,
                 "failed": p.failed, "last_error": p.last_error,
                 "min_interval": p.limiter.min_interval}
                for p in self.providers
            ],
        }

    async def close(self) -> None:
        for p in self.providers:
            await p.close()

    async def chat(self, system: str, user: str, *, json_mode: bool = True,
                   temperature: float = 0.6, max_tokens: int | None = None,
                   retries: int = 1, timeout: float | None = None) -> str:
        if not self.enabled:
            raise LLMError("لا يوجد أي مزوّد نموذج مضبوط — وضع تجريبي فقط")
        errors: list[str] = []
        async with self._sem:
            # استباقياً: إن كان المزوّد البطيء في فترة تبريد، انتظر بدل أن يصطدم
            if len(self.providers) == 1:
                wait = self.providers[0].limiter.remaining()
                if wait > 1:
                    log.info("⏳ انتظار %.0fث قبل طلب النموذج (حد معدّل)", wait)
                    await asyncio.sleep(wait)
            for provider in self.providers:
                for attempt in range(retries + 1):
                    try:
                        text = await provider.chat(
                            system, user, temperature=temperature,
                            max_tokens=max_tokens or self.cfg.llm_max_tokens)
                        provider.success += 1
                        if provider.name != "Pollinations":
                            log.debug("✅ ردّ من %s", provider.label)
                        return text
                    except Exception as exc:  # noqa: BLE001
                        provider.failed += 1
                        provider.last_error = str(exc)[:160]
                        log.warning("⚠️ %s فشل: %s", provider.label, str(exc)[:140])
                        errors.append(str(exc)[:120])
                        # 429/402 = حد معدّل: انتقل للمزوّد التالي فوراً
                        if any(c in str(exc) for c in ("429", "402", "FREE_LIMIT")):
                            break
                        if attempt < retries:
                            await asyncio.sleep(1.5 * (attempt + 1))
        raise LLMError("فشل كل المزوّدين: " + " | ".join(errors[:3]))


# ══════════════════════════════════════════════════════════════════
#  تحليل JSON الصادر من النموذج (صبور مع الأخطاء الشائعة)
# ══════════════════════════════════════════════════════════════════
def _extract_json(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    # إزالة أسوار الماركداون
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # محاولة اقتناص أول كائن JSON متوازن
    start = raw.find("{")
    if start != -1:
        depth = 0
        for i, ch in enumerate(raw[start:], start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(raw[start : i + 1])
                    except json.JSONDecodeError:
                        break
    raise LLMError("تعذّر تحويل مخرجات النموذج إلى JSON")


def parse_agent_output(raw: str) -> AgentOutput:
    data = _extract_json(raw)
    metrics = [
        Metric(
            name=str(m.get("name", "مؤشر")),
            value=str(m.get("value", "-")),
            note=str(m.get("note", "")),
        )
        for m in (data.get("metrics") or [])
        if isinstance(m, dict)
    ]
    points = [str(p) for p in (data.get("points") or []) if str(p).strip()]
    try:
        confidence = int(float(data.get("confidence", 60)))
        if confidence <= 0:      # بعض النماذج تعيد 0 عند عدم اليقين
            confidence = 45
        confidence = max(10, min(100, confidence))
    except (TypeError, ValueError):
        confidence = 60
    return AgentOutput(
        headline=str(data.get("headline") or "بدون عنوان"),
        points=points[:8],
        metrics=metrics[:5],
        recommendation=str(data.get("recommendation") or ""),
        stance=str(data.get("stance") or "متحفظ"),
        confidence=confidence,
    )


# ══════════════════════════════════════════════════════════════════
#  الوضع التجريبي: قوالب محلية (بدون إنترنت)
# ══════════════════════════════════════════════════════════════════
def demo_output(agent: Agent, topic: str) -> AgentOutput:
    t = topic.strip() or "الموضوع المطروح"
    d = agent.demo
    fmt = lambda s: s.replace("{topic}", t)  # noqa: E731
    points = [fmt(p) for p in d["points"]]
    context_line = f"سياق الموضوع المطروح: «{t}» — ما يلي مبني عليه مباشرة."
    if not any(t in p for p in points + [fmt(d["headline"])]):
        points = [context_line, *points]
    return AgentOutput(
        headline=fmt(d["headline"]),
        points=points,
        metrics=[Metric(**{k: fmt(v) for k, v in m.items()}) for m in d["metrics"]],
        recommendation=fmt(d["recommendation"]),
        stance=d["stance"],
        confidence=int(d["confidence"]),
    )


# ══════════════════════════════════════════════════════════════════
#  توليد مساهمة وكيل (LLM أو تجريبي)
# ══════════════════════════════════════════════════════════════════
def build_user_prompt(agent: Agent, topic: str, transcript: str,
                      round_no: int, extra: str = "") -> str:
    return (
        f"الموضوع المطروح على الفريق:\n«{topic}»\n\n"
        f"الجولة: {round_no}\n\n"
        f"ما قيل حتى الآن في النقاش:\n{transcript}\n\n"
        f"تخصصك في هذه الجولة: {agent.focus}\n"
        f"{extra}\n\n"
        f"{build_schema_hint()}"
    )


async def run_agent(
    agent: Agent,
    topic: str,
    transcript: str,
    round_no: int,
    llm: LLMClient | None = None,
    extra: str = "",
) -> tuple[AgentOutput, str, int]:
    """يعيد (المخرجات، المصدر، الزمن بالمللي ثانية)."""
    llm = llm or LLMClient()
    started = time.perf_counter()
    if llm.enabled:
        try:
            # في الوضع البطيء قد ننتظر حتى 75ث + زمن التوليد
            _timeout = 150.0 if getattr(llm, "slow_mode", False) else None
            _call = llm.chat(
                system=agent.system,
                user=build_user_prompt(agent, topic, transcript, round_no, extra),
                temperature=0.65,
            )
            raw = await (asyncio.wait_for(_call, timeout=_timeout)
                         if _timeout else _call)
            out = parse_agent_output(raw)
            ms = int((time.perf_counter() - started) * 1000)
            return out, "llm", ms
        except Exception as exc:  # noqa: BLE001
            log.warning("[%s] فشل LLM (%s) — استخدام الوضع التجريبي", agent.key, exc)
            ms = int((time.perf_counter() - started) * 1000)
            return demo_output(agent, topic), "error", ms
    # محاكاة زمن تفكير واقعي في الوضع التجريبي — يجعل العرض التفاعلي طبيعياً
    await asyncio.sleep(0.2)
    ms = int((time.perf_counter() - started) * 1000)
    return demo_output(agent, topic), "demo", ms


# ══════════════════════════════════════════════════════════════════
#  ملخص المدير النهائي
# ══════════════════════════════════════════════════════════════════
async def manager_summary(topic: str, transcript: str, vote_line: str,
                          llm: LLMClient | None = None) -> tuple[str, str]:
    """يعيد (ملخص نصي، حكم نهائي)."""
    llm = llm or LLMClient()
    fallback_verdict = "نمضي بخطة تنفيذية محدودة (30 يوماً) مع سقف خسارة ومؤشرات نجاح معلنة"
    if not llm.enabled:
        # ملخص محلي منظّم — مبني على مواقف الأعضاء لا على نص النقاش الخام
        return (
            f"<b>ملخص النقاش — {topic}</b>\n"
            "الفريق تناوب على خمس زوايا: السوق، المحتوى، الأدوات، النشر، والأرقام. "
            "أبرز ما استقر عليه النقاش:\n"
            "• <b>الفرصة:</b> زاوية متخصصة ضيقة («أرقام مكشوفة») بدل السوق العام المزدحم.\n"
            "• <b>الخلاف:</b> سرعة الاختبار المدفوع (المسوق) مقابل سقف خسارة صارم (المحاسب).\n"
            "• <b>الشرط المشترك:</b> تثبيت قياس SubID قبل أي دولار إعلاني.\n"
            f"🗳️ {vote_line}",
            fallback_verdict,
        )

    try:
        raw = await llm.chat(
            system=(
                "أنت مدير فريق بوتات استشارية. لخّص النقاش في 6 أسطر كحد أقصى: "
                "أين اتفقوا، أين اختلفوا، وما القرار النهائي. لا تخترع أرقاماً."
            ),
            user=(
                f"الموضوع: {topic}\n\nالنقاش:\n{transcript}\n\nالتصويت: {vote_line}\n\n"
                'أعد JSON: {"summary": "...", "verdict": "..."}'
            ),
            json_mode=True,
            temperature=0.3,
        )
        data = _extract_json(raw)
        return str(data.get("summary", "")), str(data.get("verdict", fallback_verdict))
    except Exception as exc:  # noqa: BLE001
        log.warning("فشل ملخص المدير: %s", exc)
        return (f"<b>ملخص النقاش — {topic}</b>\n{transcript[:1500]}\n\n🗳️ {vote_line}",
                fallback_verdict)
