"""نماذج البيانات المشتركة بين البوتات (Pydantic v2)."""
from __future__ import annotations

import time
import uuid
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class Stance(str, Enum):
    AGREE = "تأييد"
    CAUTIOUS = "امتناع"
    REJECT = "معارضة"
    # مرادفات للتوافق مع أي مخرجات قديمة
    LEGACY_AGREE = "موافق"
    LEGACY_CAUTIOUS = "متحفظ"
    LEGACY_REJECT = "رفض"


class MessageType(str, Enum):
    TASK = "task"          # مهمة موجّهة إلى وكيل
    MESSAGE = "message"    # مساهمة وكيل في النقاش
    VOTE = "vote"          # تصويت
    SYSTEM = "system"      # حدث نظامي (بدء/انتهاء)
    SUMMARY = "summary"    # ملخص المدير


class Metric(BaseModel):
    name: str
    value: str
    note: str = ""


class AgentOutput(BaseModel):
    """مخرجات أي وكيل بعد تحليل الموضوع (تأتي من LLM أو من قوالب الوضع التجريبي)."""
    headline: str
    points: list[str] = Field(default_factory=list)
    metrics: list[Metric] = Field(default_factory=list)
    recommendation: str = ""
    stance: str = Stance.CAUTIOUS.value
    confidence: int = 60
    direction: str = "WAIT"      # BUY | SELL | WAIT — إشارة استراتيجية المحلل
    levels: dict[str, float] = Field(default_factory=dict)  # entry/sl/tp1/tp2/rr

    @property
    def stance_enum(self) -> Stance:
        """تطبيع الموقف: تأييد / معارضة / امتناع."""
        raw = (self.stance or "").strip()
        if raw in ("تأييد", "موافق"):
            return Stance.AGREE
        if raw in ("معارضة", "رفض"):
            return Stance.REJECT
        return Stance.CAUTIOUS

    def as_text(self) -> str:
        """تحويل المخرجات إلى رسالة تيليجرام بتنسيق HTML."""
        lines: list[str] = [f"<b>{self.headline}</b>", ""]
        for i, p in enumerate(self.points, 1):
            lines.append(f"{i}. {p}")
        if self.metrics:
            lines.append("")
            lines.append("<b>📌 مؤشرات:</b>")
            for m in self.metrics:
                note = f" — <i>{m.note}</i>" if m.note else ""
                lines.append(f"• {m.name}: <b>{m.value}</b>{note}")
        if self.direction in ("BUY", "SELL"):
            arrow = "🟢 شراء" if self.direction == "BUY" else "🔴 بيع"
            lv = self.levels or {}
            detail = ""
            if lv.get("entry"):
                detail = (f"\nدخول <b>{lv['entry']:,.2f}</b> · وقف <b>{lv.get('sl', 0):,.2f}</b> · "
                          f"هدف1 <b>{lv.get('tp1', 0):,.2f}</b> · هدف2 <b>{lv.get('tp2', 0):,.2f}</b>"
                          + (f" · R:R {lv['rr']:.2f}" if lv.get("rr") else ""))
            lines += ["", f"<b>🎯 الإشارة:</b> {arrow}{detail}"]
        elif self.direction == "WAIT":
            lines += ["", "<b>🎯 الإشارة:</b> ⚪ لا صفقة من هذه الزاوية"]
        if self.recommendation:
            lines += ["", f"<b>✅ التوصية:</b> {self.recommendation}"]
        lines += [
            "",
            f"<i>الموقف: {self.stance} · الثقة: {self.confidence}%</i>",
        ]
        return "\n".join(lines).strip()


class DebateMessage(BaseModel):
    """أي رسالة تنتقل بين البوتات عبر Redis Queue / PubSub."""
    id: str = Field(default_factory=lambda: _uid("msg"))
    debate_id: str
    sender: str                     # manager | strategist | content | tech | marketer | finance | user
    recipient: str = "*"            # "*" = بث لكل الوكلاء
    msg_type: MessageType = MessageType.TASK
    content: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    reply_to: str | None = None
    round: int = 1
    created_at: float = Field(default_factory=time.time)


class AgentContribution(BaseModel):
    agent_key: str
    agent_name: str
    emoji: str
    output: AgentOutput
    message_id: str
    round: int = 1
    latency_ms: int = 0
    source: Literal["llm", "demo", "error"] = "demo"


class VoteRecord(BaseModel):
    voter: str
    target: str = "proposal"       # ما الذي يُصوَّت عليه (عادةً مقترح المدير)
    choice: Literal["yes", "no", "abstain"]
    reason: str = ""
    created_at: float = Field(default_factory=time.time)


class VoteResult(BaseModel):
    yes: int
    no: int
    abstain: int
    passed: bool
    threshold: float
    detail: list[VoteRecord] = Field(default_factory=list)

    @staticmethod
    def tally(records: list[VoteRecord], threshold: float = 0.5) -> "VoteResult":
        yes = sum(1 for r in records if r.choice == "yes")
        no = sum(1 for r in records if r.choice == "no")
        abstain = sum(1 for r in records if r.choice == "abstain")
        cast = yes + no
        # التعادل لا يُمرّر أبداً — الأغلبية تعني «أكثر من النصف» فعلياً
        passed = bool(cast) and yes > no and (yes / cast) >= threshold
        return VoteResult(
            yes=yes, no=no, abstain=abstain, passed=passed,
            threshold=threshold, detail=records,
        )


class Debate(BaseModel):
    id: str = Field(default_factory=lambda: _uid("debate"))
    topic: str
    requester: str = ""
    chat_id: str = ""
    status: Literal["queued", "running", "voting", "completed", "failed"] = "queued"
    round: int = 1
    max_rounds: int = 3
    created_at: float = Field(default_factory=time.time)
    finished_at: float | None = None
    contributions: list[AgentContribution] = Field(default_factory=list)
    votes: list[VoteRecord] = Field(default_factory=list)
    vote_result: VoteResult | None = None
    summary: str = ""
    verdict: str = ""
    errors: list[str] = Field(default_factory=list)

    def by_agent(self, key: str) -> AgentContribution | None:
        for c in reversed(self.contributions):
            if c.agent_key == key:
                return c
        return None

    def transcript(self, limit: int = 12) -> str:
        """ملخص نصي للمساهمات — يُحقن في برومبت الوكلاء اللاحقين (سياق مشترك)."""
        chunks: list[str] = []
        for c in self.contributions[-limit:]:
            chunks.append(
                f"[{c.agent_name} | جولة {c.round}] {c.output.headline}\n"
                + "\n".join(f"- {p}" for p in c.output.points[:4])
                + f"\n  → الموقف: {c.output.stance} | الثقة: {c.output.confidence}%"
            )
        return "\n\n".join(chunks) if chunks else "لا توجد مساهمات بعد."

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "topic": self.topic,
            "status": self.status,
            "round": self.round,
            "max_rounds": self.max_rounds,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "contributions": [
                {
                    "agent_key": c.agent_key,
                    "agent_name": c.agent_name,
                    "emoji": c.emoji,
                    "headline": c.output.headline,
                    "points": c.output.points,
                    "metrics": [m.model_dump() for m in c.output.metrics],
                    "recommendation": c.output.recommendation,
                    "stance": c.output.stance,
                    "confidence": c.output.confidence,
                    "round": c.round,
                    "latency_ms": c.latency_ms,
                    "source": c.source,
                }
                for c in self.contributions
            ],
            "votes": [v.model_dump() for v in self.votes],
            "vote_result": self.vote_result.model_dump() if self.vote_result else None,
            "summary": self.summary,
            "verdict": self.verdict,
            "errors": self.errors,
        }
