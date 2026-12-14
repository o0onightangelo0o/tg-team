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
from .roles import MANAGER_SYSTEM, GoldAgent as Agent, build_schema_hint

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
                        # أخطاء لا يُجدي معها التكرار: انتقل للمزوّد التالي فوراً
                        # (503/502/504 شائعة جداً في المزوّد المجاني — كانت تُهدر
                        #  وقتاً في إعادة المحاولة وتُبطئ الدورة كلها)
                        fast_fail = ("429", "402", "FREE_LIMIT", "503", "502",
                                     "504", "500", "SERVICE_UNAVAILABLE",
                                     "overloaded", "timed out", "Timeout")
                        if any(c in str(exc) for c in fast_fail):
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
    direction = str(data.get("direction") or "WAIT").upper()
    if direction not in ("BUY", "SELL", "WAIT"):
        direction = "WAIT"
    levels_raw = data.get("levels") or {}
    levels: dict[str, float] = {}
    if isinstance(levels_raw, dict):
        for k in ("entry", "sl", "tp1", "tp2", "rr"):
            try:
                if levels_raw.get(k) is not None:
                    levels[k] = round(float(levels_raw[k]), 2)
            except (TypeError, ValueError):
                pass
    return AgentOutput(
        headline=str(data.get("headline") or "بدون عنوان"),
        points=points[:8],
        metrics=metrics[:5],
        recommendation=str(data.get("recommendation") or ""),
        stance=str(data.get("stance") or "امتناع"),
        confidence=confidence,
        direction=direction,
        levels=levels,
    )


# ══════════════════════════════════════════════════════════════════
#  صياغة الإشارة نصياً — من أرقام حقيقية فقط (لا اختراع)
# ══════════════════════════════════════════════════════════════════
STANCE_MAP = {"BUY": "تأييد", "SELL": "تأييد", "WAIT": "امتناع"}


def narrative_from_signal(agent: Agent, sig) -> AgentOutput:
    """
    تحويل الإشارة الحتمية (Signal) إلى مخرجات عربية جاهزة.
    هذا المسار يعمل دائماً — حتى لو فشل النموذج اللغوي بالكامل،
    فتكون الأرقام أرقام السوق الحقيقية لا أرقاماً مولّدة.
    """
    from .strategies import BUY, SELL

    stance = STANCE_MAP.get(sig.direction, "امتناع")
    if sig.direction in (BUY, SELL):
        headline = (f"{'شراء' if sig.direction == BUY else 'بيع'} من زاوية "
                    f"{agent.strategy_ar.split('(')[0].strip()} "
                    f"بدخول {sig.entry:,.2f} ووقف {sig.sl:,.2f}")
        rec = (f"تنفيذ {'شراء' if sig.direction == BUY else 'بيع'} عند {sig.entry:,.2f}، "
               f"وقف {sig.sl:,.2f}، هدف أول {sig.tp1:,.2f} "
               f"(R:R {sig.rr:.2f})، وأقصى مدة 30 دقيقة.")
    else:
        headline = f"لا صفقة من زاوية {agent.strategy_ar.split('(')[0].strip()} — الشروط لم تكتمل"
        rec = "الامتناع: انتظار تحقق شرط الدخول المذكور في النقاط."

    metrics = [
        Metric(name="الاستراتيجية", value=agent.strategy_ar.split("(")[0].strip(),
               note=agent.key),
        Metric(name="الإشارة", value={"BUY": "شراء", "SELL": "بيع"}.get(sig.direction, "لا صفقة"),
               note=f"ثقة {sig.confidence}%"),
    ]
    if sig.entry:
        metrics.append(Metric(name="وقف الخسارة", value=f"{sig.sl:,.2f}", note="0.6×ATR"))
        metrics.append(Metric(name="الهدف الأول", value=f"{sig.tp1:,.2f}", note=f"R:R {sig.rr:.2f}"))

    return AgentOutput(
        headline=headline,
        points=list(sig.reasons)[:5],
        metrics=metrics[:4],
        recommendation=rec,
        stance=stance,
        confidence=sig.confidence if sig.direction in (BUY, SELL) else 0,
        direction=sig.direction,
        levels=({"entry": round(sig.entry, 2), "sl": round(sig.sl, 2),
                 "tp1": round(sig.tp1, 2), "tp2": round(sig.tp2, 2),
                 "rr": sig.rr} if sig.entry else {}),
    )


# ══════════════════════════════════════════════════════════════════
#  بناء رسالة المهمة (تحقن بيانات السوق + إشارة الاستراتيجية)
# ══════════════════════════════════════════════════════════════════
def build_user_prompt(agent: Agent, market_ctx: str, sig_text: str,
                      transcript: str, round_no: int, extra: str = "") -> str:
    return (
        f"═══ بيانات السوق الحقيقية (اللحظة) ═══\n{market_ctx}\n\n"
        f"═══ ناتج استراتيجيتك محسوباً آلياً على هذه البيانات ═══\n{sig_text}\n\n"
        f"═══ ما قاله زملاؤك في هذه الجولة ═══\n{transcript}\n\n"
        f"تخصصك في هذه الجولة: {agent.focus}\n"
        f"{('تعليمات المدير: ' + extra) if extra else ''}\n\n"
        f"اشرح الإشارة أعلاه بأرقامك أنت، ولا تغيّر اتجاهها ولا مستوياتها.\n\n"
        f"{build_schema_hint()}"
    )


# ══════════════════════════════════════════════════════════════════
#  تشغيل محلل واحد
# ══════════════════════════════════════════════════════════════════
async def run_agent(
    agent: Agent,
    market_ctx: str,
    signal,
    transcript: str,
    round_no: int,
    llm: LLMClient | None = None,
    extra: str = "",
) -> tuple[AgentOutput, str, int]:
    """
    يعيد (المخرجات، المصدر، الزمن ms).
    المسار الآمن: الإشارة الحتمية هي الأساس؛ النموذج اللغوي يشرحها فقط.
    لو فشل النموذج أو أعطى رقماً متناقضاً → نعود للإشارة الحتمية.
    """
    llm = llm or LLMClient()
    started = time.perf_counter()
    base = narrative_from_signal(agent, signal)

    if not llm.enabled:
        await asyncio.sleep(0.2)
        return base, "demo", int((time.perf_counter() - started) * 1000)

    try:
        _timeout = 170.0 if getattr(llm, "slow_mode", False) else 75.0
        raw = await asyncio.wait_for(
            llm.chat(
                system=agent.full_system,
                user=build_user_prompt(agent, market_ctx, signal.as_text(),
                                       transcript, round_no, extra),
                temperature=0.5,
            ),
            timeout=_timeout,
        )
        out = parse_agent_output(raw)
        # قيد صارم: النموذج لا يغيّر اتجاه الاستراتيجية
        if out.direction != base.direction:
            log.warning("[%s] النموذج غيّر الاتجاه (%s→%s) — قُبل اتجاه الاستراتيجية",
                        agent.key, out.direction, base.direction)
            out.direction = base.direction
            out.stance = base.stance
        if base.levels:
            out.levels = base.levels          # الأرقام من السوق لا من النموذج
        if not out.points:
            out.points = base.points
        out.confidence = base.confidence if base.confidence else out.confidence
        ms = int((time.perf_counter() - started) * 1000)
        return out, "llm", ms
    except Exception as exc:  # noqa: BLE001
        log.warning("[%s] فشل النموذج (%s) — إرجاع الإشارة الحتمية", agent.key,
                    str(exc)[:120])
        return base, "error", int((time.perf_counter() - started) * 1000)


# ══════════════════════════════════════════════════════════════════
#  تعليق المدير على النقاش (اختياري — له بديل حتمي)
# ══════════════════════════════════════════════════════════════════
async def manager_comment(transcript: str, consensus_line: str,
                          llm: LLMClient | None = None) -> str:
    """جملة واحدة من المدير تشرح سبب القرار. تعود '' عند التعذّر."""
    llm = llm or LLMClient()
    if not llm.enabled:
        return ""
    try:
        return (await llm.chat(
            system=MANAGER_SYSTEM,
            user=(f"ملخص نقاش الفريق:\n{transcript[:2500]}\n\n"
                  f"قرار الإجماع المحسوب آلياً: {consensus_line}\n\n"
                  'أعد JSON: {"comment": "سطران بالعربية يشرحان سبب القرار وشرط إبطاله"}'),
            json_mode=True, temperature=0.2, max_tokens=300,
        ))
    except Exception as exc:  # noqa: BLE001
        log.warning("فشل تعليق المدير: %s", str(exc)[:100])
        return ""
