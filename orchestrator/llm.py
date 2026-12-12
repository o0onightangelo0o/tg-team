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


# ══════════════════════════════════════════════════════════════════
#  عميل متوافق مع OpenAI Chat Completions
# ══════════════════════════════════════════════════════════════════
class LLMClient:
    def __init__(self, cfg: Settings | None = None):
        self.cfg = cfg or default_settings
        self._client: httpx.AsyncClient | None = None
        self._sem = asyncio.Semaphore(6)  # سقف التزامن لحماية حدود الـ API

    @property
    def enabled(self) -> bool:
        return self.cfg.llm_enabled

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.cfg.openai_base_url.rstrip("/"),
                timeout=self.cfg.llm_timeout,
                headers={"Authorization": f"Bearer {self.cfg.openai_api_key}"},
            )
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def chat(
        self,
        system: str,
        user: str,
        *,
        json_mode: bool = True,
        temperature: float = 0.6,
        max_tokens: int | None = None,
        retries: int = 2,
    ) -> str:
        if not self.enabled:
            raise LLMError("OPENAI_API_KEY غير مضبوط — الوضع التجريبي فقط")

        payload: dict[str, Any] = {
            "model": self.cfg.openai_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens or self.cfg.llm_max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        last_exc: Exception | None = None
        async with self._sem:
            for attempt in range(retries + 1):
                try:
                    client = await self._http()
                    resp = await client.post("/chat/completions", json=payload)
                    if resp.status_code in (429, 500, 502, 503, 504):
                        raise LLMError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                    resp.raise_for_status()
                    data = resp.json()
                    return data["choices"][0]["message"]["content"]
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    if attempt < retries:
                        wait = 1.5 * (attempt + 1)
                        log.warning("LLM فشل (محاولة %d): %s — إعادة بعد %.1fث",
                                    attempt + 1, exc, wait)
                        await asyncio.sleep(wait)
        raise LLMError(f"فشل الاتصال بالنموذج: {last_exc}")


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
        confidence = max(0, min(100, int(float(data.get("confidence", 60)))))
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
            raw = await llm.chat(
                system=agent.system,
                user=build_user_prompt(agent, topic, transcript, round_no, extra),
                temperature=0.65,
            )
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
