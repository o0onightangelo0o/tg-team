"""
عامل الوكيل (Agent Worker) — قلب نظام النقاش.

كل بوت متخصص يعمل كـ asyncio Task مستقل:
  1. يسحب مهمته من queue:<bot> (Redis List / InMemory Queue)
  2. يبني السياق المشترك من النقاش (transcript) + بيانات السوق المتراكمة
  3. يستدعي LLM بشخصيته الخاصة → AgentOutput
  4. ينشر مساهمته على الناقل (Pub/Sub) فيلتقطها المدير
  5. يرسل الرسالة إلى مجموعة تيليجرام بتوكنه الخاص (اسمه وصورته)
  6. يصوّت على المقترح وفق مخرجاته (موافق / رفض / امتناع)
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .config import Settings, settings as default_settings
from .llm import LLMClient, run_agent
from .models import (
    AgentContribution, Debate, DebateMessage, MessageType, Stance, VoteRecord, VoteResult,
)
from .roles import GoldAgent as Agent
from .store import Store
from .telegram_client import TelegramBot, TelegramError

log = logging.getLogger("agent")


class AgentWorker:
    def __init__(
        self,
        agent: Agent,
        store: Store,
        telegram: TelegramBot | None = None,
        llm: LLMClient | None = None,
        cfg: Settings | None = None,
    ):
        self.agent = agent
        self.store = store
        self.tg = telegram
        self.llm = llm or LLMClient(cfg)
        self.cfg = cfg or default_settings
        self._task: asyncio.Task | None = None
        self._running = False
        self.processed = 0

    # ══════════════════════════════════════════════════════════════
    #  حلقة العمل
    # ══════════════════════════════════════════════════════════════
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name=f"worker-{self.agent.key}")
        log.info("▶️  %s بدأ العمل", self.agent.name_ar)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        log.info("⏹️  %s توقف", self.agent.name_ar)

    async def _loop(self) -> None:
        while self._running:
            try:
                message = await self.store.dequeue(self.agent.key, timeout=2)
                if message is None:
                    continue
                # منع المعالجة المزدوجة (Webhook قد يعيد الإرسال)
                if not await self.store.mark_seen(message.id):
                    log.debug("[%s] رسالة مكررة: %s", self.agent.key, message.id)
                    continue
                await self.handle(message)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("[%s] خطأ في الحلقة: %s", self.agent.key, exc)
                await asyncio.sleep(1)

    # ══════════════════════════════════════════════════════════════
    #  معالجة مهمة واحدة
    # ══════════════════════════════════════════════════════════════
    async def handle(self, message: DebateMessage) -> AgentContribution | None:
        """مسار الطابور (توافق خلفي): يستخرج الإشارة المحسوبة من المهمة."""
        if message.msg_type not in (MessageType.TASK, MessageType.MESSAGE):
            return None
        debate = await self.store.get_debate(message.debate_id)
        if debate is None:
            return None
        payload = message.payload or {}
        ctx = payload.get("market_ctx", "")
        sig_key = payload.get("signal_key", "")
        from .market import GoldDataFeed
        from .strategies import STRATEGIES, Signal
        try:
            snap = await GoldDataFeed().snapshot()
            sig = STRATEGIES.get(sig_key, lambda s: Signal(sig_key, sig_key))(snap)
            if not ctx:
                ctx = snap.as_prompt_context()
        except Exception:  # noqa: BLE001
            sig = Signal(sig_key or self.agent.key, self.agent.strategy_ar)
        return await self.contribute(debate, ctx, sig,
                                     payload.get("transcript", "أنت أول من يتحدث."),
                                     round_no=message.round)

    async def contribute(
        self, debate: Debate, market_ctx: str, sig, transcript: str,
        round_no: int = 1,
    ) -> AgentContribution | None:
        """
        مشاركة واحدة في النقاش:
          إشارة محسوبة مسبقاً → صياغة عربية (نموذج أو حتمي) → حفظ → إرسال → تصويت
        """
        if self.tg and self.cfg.broadcast_to_group and debate.chat_id:
            await self.tg.send_typing(debate.chat_id)

        output, source, ms = await run_agent(
            self.agent, market_ctx, sig, transcript, round_no, llm=self.llm,
        )

        contribution = AgentContribution(
            agent_key=self.agent.key,
            agent_name=self.agent.name_ar,
            emoji=self.agent.emoji,
            output=output,
            message_id=f"msg-{self.agent.key}-{int(time.time() * 1000) % 1000000}",
            round=round_no,
            latency_ms=ms,
            source=source,  # type: ignore[arg-type]
        )

        # 1) حفظ في الذاكرة المشتركة
        await self._persist_contribution(debate.id, contribution)
        # 2) إرسال بتوكن هذا البوت (اسمه وصورته في تيليجرام)
        if self.tg and self.cfg.broadcast_to_group and debate.chat_id:
            await self._send_to_group(debate, contribution)
        # 3) تصويت
        await self._cast_vote(debate, contribution)
        # 4) نشر على الناقل (لدعم الواجهات/Dashboard)
        try:
            await self.store.publish(DebateMessage(
                debate_id=debate.id, sender=self.agent.key,
                msg_type=MessageType.MESSAGE, content=output.headline,
                payload={"direction": output.direction, "stance": output.stance,
                         "confidence": output.confidence, "source": source},
                round=round_no,
            ))
        except Exception:  # noqa: BLE001
            pass

        self.processed += 1
        log.info("✅ [%s] جولة %d — %s · %.0fms (%s)", self.agent.key, round_no,
                 output.direction, ms, source)
        return contribution

    # ══════════════════════════════════════════════════════════════
    #  بناء السياق المشترك
    # ══════════════════════════════════════════════════════════════
    @staticmethod
    def _market_digest(debate: Debate) -> str:
        """يجمع كل المؤشرات الرقمية التي ذكرها الفريق — «قاعدة بيانات السوق» الحيّة."""
        rows: list[str] = []
        for c in debate.contributions:
            for m in c.output.metrics:
                rows.append(f"• {m.name}: {m.value} (من {c.agent_name})")
        return "\n".join(rows[:14])

    # ══════════════════════════════════════════════════════════════
    #  مساعدات
    # ══════════════════════════════════════════════════════════════
    async def _persist_contribution(self, debate_id: str, c: AgentContribution) -> None:
        debate = await self.store.get_debate(debate_id)
        if not debate:
            return
        debate.contributions.append(c)
        await self.store.save_debate(debate)

    async def _send_to_group(self, debate: Debate, c: AgentContribution) -> None:
        assert self.tg is not None
        header = (
            f"{self.agent.emoji} <b>{self.agent.name_ar}</b>\n"
            f"<i>استراتيجية: {self.agent.strategy_ar} · جولة {c.round}</i>\n"
            f"➖➖➖➖➖➖➖➖\n"
        )
        try:
            await self.tg.send_message(debate.chat_id, header + c.output.as_text())
        except TelegramError as exc:
            log.warning("فشل إرسال رسالة %s: %s", self.agent.key, exc)

    async def _cast_vote(self, debate: Debate, c: AgentContribution) -> None:
        """
        منطق التصويت الداخلي:
        - موافق  : الموقف «موافق» أو (متحفظ + ثقة ≥ 70)
        - رفض    : الموقف «رفض» أو (متحفظ + ثقة < 45)
        - امتناع : ما عدا ذلك (محايد/بيانات غير كافية)
        """
        stance = c.output.stance_enum
        _conf = c.output.confidence
        direction = (c.output.direction or "WAIT").upper()
        if direction in ("BUY", "SELL"):
            choice, reason = "yes", c.output.recommendation or c.output.headline
        elif stance.value == Stance.REJECT:
            choice, reason = "no", c.output.headline
        else:
            choice, reason = "abstain", "استراتيجيتي لا تعطي إشارة دخول الآن"

        try:
            await self.store.add_vote(debate.id, VoteRecord(
                voter=self.agent.key, target="gold_scalp", choice=choice, reason=reason,
            ))
        except Exception:  # noqa: BLE001
            pass

    # ══════════════════════════════════════════════════════════════
    #  عرض الحالة
    # ══════════════════════════════════════════════════════════════
    def status(self) -> dict[str, Any]:
        return {
            "key": self.agent.key,
            "name": self.agent.name_ar,
            "emoji": self.agent.emoji,
            "strategy": self.agent.strategy_ar,
            "running": self._running,
            "processed": self.processed,
        }


async def tally_votes(store: Store, debate_id: str,
                      threshold: float = 0.5) -> VoteResult:
    votes = await store.get_votes(debate_id)
    return VoteResult.tally(votes, threshold)
