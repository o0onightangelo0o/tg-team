"""
البوت الرئيسي (Manager) — مدير الأوركسترا.

مسؤولياته:
  1. استلام موضوع جديد من المستخدم (تيليجرام أو HTTP).
  2. إنشاء نقاش + توجيه الأدوار بالترتيب الاستراتيجي (Pipeline).
  3. الانتظار على الناقل (Pub/Sub) لمساهمات الوكلاء + جمع الإحصاءات.
  4. عند اختلاف الآراء: جولة نقاش ثانية (Rebuttal) يُحقن فيها الخلاف نفسه.
  5. التصويت النهائي (Majority Vote) + حسم التعادل برأي المدير.
  6. إصدار الملخص والحكم النهائي ونشره في المجموعة.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

from .agent_worker import AgentWorker, tally_votes
from .config import Settings, settings as default_settings
from .llm import LLMClient, manager_summary
from .models import (
    Debate, DebateMessage, MessageType, Stance, VoteRecord,
)
from .roles import AGENTS_BY_KEY, DEBATE_ORDER, MANAGER_EMOJI, MANAGER_NAME, Agent
from .store import Store
from .telegram_client import TelegramBot, TelegramError

log = logging.getLogger("manager")


class Manager:
    def __init__(
        self,
        store: Store,
        workers: dict[str, AgentWorker],
        telegram: TelegramBot | None = None,
        llm: LLMClient | None = None,
        cfg: Settings | None = None,
    ):
        self.store = store
        self.workers = workers
        self.tg = telegram
        # قناة أوامر التحكم: توكن المدير، وإلا توكن أول وكيل متاح
        self.help_bot = telegram or next(
            (w.tg for w in workers.values() if w.tg), None)
        self.llm = llm or LLMClient(cfg)
        self.cfg = cfg or default_settings
        self._running: dict[str, asyncio.Task] = {}
        self.stats: dict[str, Any] = {"debates": 0, "failed": 0, "votes_passed": 0}

    # ══════════════════════════════════════════════════════════════
    #  ربط المجموعة (تلقائي عند الإضافة)
    # ══════════════════════════════════════════════════════════════
    async def resolve_chat_id(self) -> str:
        """المجموعة الفعّالة: من الإعدادات، أو آخر مجموعة رُبطت تلقائياً."""
        if self.cfg.debate_chat_id:
            return self.cfg.debate_chat_id
        return await self.store.get_binding("chat_id") or ""

    async def bind_chat(self, chat_id: str, title: str = "") -> bool:
        """يحفظ المجموعة كوجهة النقاش. يعيد True إذا كان الربط جديداً."""
        prev = await self.store.get_binding("chat_id")
        await self.store.set_binding("chat_id", str(chat_id))
        if title:
            await self.store.set_binding("chat_title", title)
        log.info("🔗 ربط المجموعة: %s (%s)", chat_id, title or "—")
        return prev != str(chat_id)

    async def unbind_chat(self) -> None:
        await self.store.set_binding("chat_id", "")

    # ══════════════════════════════════════════════════════════════
    #  نقطة الدخول: موضوع جديد
    # ══════════════════════════════════════════════════════════════
    async def start_debate(
        self,
        topic: str,
        chat_id: str = "",
        requester: str = "",
        *,
        background: bool = True,
    ) -> Debate:
        # في الوضع البطيء (نموذج مجاني بلا مفتاح) نجعلها جولة واحدة
        rounds = 1 if getattr(self.llm, "slow_mode", False) else self.cfg.max_rounds
        debate = Debate(
            topic=topic.strip(),
            requester=requester,
            chat_id=chat_id or await self.resolve_chat_id(),
            max_rounds=rounds,
            status="queued",
        )
        await self.store.save_debate(debate)
        self.stats["debates"] += 1
        log.info("🎬 نقاش جديد %s — «%s»", debate.id, debate.topic)

        if background:
            task = asyncio.create_task(self._run(debate.id), name=f"debate-{debate.id}")
            self._running[debate.id] = task
        else:
            await self._run(debate.id)
        return debate

    async def wait(self, debate_id: str, timeout: int = 600) -> Debate | None:
        task = self._running.get(debate_id)
        if task:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            except asyncio.TimeoutError:
                log.warning("انتهت مهلة انتظار النقاش %s", debate_id)
        self._running.pop(debate_id, None)
        return await self.store.get_debate(debate_id)

    # ══════════════════════════════════════════════════════════════
    #  تنفيذ النقاش الكامل
    # ══════════════════════════════════════════════════════════════
    async def _run(self, debate_id: str) -> None:
        started = time.perf_counter()
        try:
            debate = await self._require(debate_id)
            await self._announce_opening(debate)

            # ── الجولة 1: التوجيه التسلسلي (كل وكيل يبني على من سبقه) ──
            await self.store.update_debate_fields(debate_id, status="running", round=1)
            await self._run_round(debate_id, round_no=1)

            # ── الجولة 2 عند وجود خلاف جوهري ─────────────────────────
            debate = await self._require(debate_id)
            if debate.max_rounds >= 2 and self._has_conflict(debate):
                await self.store.update_debate_fields(debate_id, round=2)
                await self._post_manager_note(
                    debate,
                    "⚠️ <b>خلاف جوهري بين الأعضاء</b>\n"
                    f"{self._conflict_digest(debate)}\n\n"
                    "الجولة الثانية: كل عضو يدافع عن موقفه أو يعدّله بناءً على الحجج المعروضة.",
                )
                await self._run_round(
                    debate_id, round_no=2,
                    instruction=(
                        "هذه جولة نقد متبادل. راجع موقفك في ضوء ما قاله زملاؤك: "
                        "إمّا دافع عنه برقم جديد، أو عدّله واذكر سبب التعديل صراحةً. "
                        "التركيز على مواضع الخلاف فقط."
                    ),
                )

            # ── التصويت النهائي ───────────────────────────────────────
            await self.store.update_debate_fields(debate_id, status="voting")
            result = await tally_votes(self.store, debate_id, self.cfg.vote_threshold)
            if result.yes == result.no and result.yes > 0:
                # حسم التعادل برأي المدير: يميل للحذر (المحاسب + المحلل)
                result = result.model_copy(update={"passed": False, "threshold": result.threshold})
            await self.store.update_debate_fields(
                debate_id, vote_result=result, votes=result.detail,
            )
            if result.passed:
                self.stats["votes_passed"] += 1

            # ── الملخص والحكم ─────────────────────────────────────────
            debate = await self._require(debate_id)
            vote_line = self._vote_line(result)
            summary, verdict = await manager_summary(
                debate.topic, debate.transcript(), vote_line, self.llm,
            )
            await self.store.update_debate_fields(
                debate_id,
                summary=summary,
                verdict=verdict,
                status="completed",
                finished_at=time.time(),
            )
            debate = await self._require(debate_id)
            await self._post_final(debate, verdict, vote_line)
            log.info("🏁 النقاش %s اكتمل في %.1fث — التصويت: %s",
                     debate_id, time.perf_counter() - started, vote_line)

        except asyncio.CancelledError:
            await self.store.update_debate_fields(debate_id, status="failed")
            raise
        except Exception as exc:  # noqa: BLE001
            self.stats["failed"] += 1
            log.exception("فشل النقاش %s: %s", debate_id, exc)
            await self.store.update_debate_fields(debate_id, status="failed")
            debate = await self.store.get_debate(debate_id)
            if debate:
                debate.errors.append(str(exc))
                await self.store.save_debate(debate)

    # ══════════════════════════════════════════════════════════════
    #  جولة واحدة: توجيه + انتظار
    # ══════════════════════════════════════════════════════════════
    async def _run_round(
        self, debate_id: str, round_no: int, instruction: str = "",
    ) -> None:
        debate = await self._require(debate_id)
        expected = {a.key for a in DEBATE_ORDER}
        received: set[str] = set()

        # 1) ابذر المهام — وفي الوضع البطيء حرّرها بمعدّل المدى حتى لا تتسابق
        slow = getattr(self.llm, "slow_mode", False)
        pace = getattr(self.llm, "pace_seconds", 0) if slow else 0

        async def release_tasks() -> None:
            for agent in DEBATE_ORDER:
                await self.store.enqueue(agent.key, DebateMessage(
                    debate_id=debate_id,
                    sender="manager",
                    recipient=agent.key,
                    msg_type=MessageType.TASK,
                    content=debate.topic,
                    payload={"instruction": instruction, "round": round_no},
                    round=round_no,
                ))
                if pace:
                    await asyncio.sleep(pace)

        releaser = asyncio.create_task(release_tasks())

        # 2) استمع للمساهمات (مع سقف يسمح بإكمال المساهمات المتأخرة)
        timeout = self.cfg.debate_timeout
        if slow:
            timeout = max(timeout, int(pace * len(DEBATE_ORDER) + 180))
        await self._collect_round(debate_id, round_no, expected, received, timeout)
        if not releaser.done():
            releaser.cancel()

        # 3) شخّص المتأخرين
        missing = expected - received
        if missing:
            log.warning("أعضاء لم يساهموا في الجولة %d: %s", round_no, missing)

    async def _collect_round(self, debate_id: str, round_no: int,
                             expected: set[str], received: set[str],
                             timeout: int | None = None) -> None:
        """يستمع على الناقل حتى تصل كل المساهمات أو تنتهي المهلة."""
        deadline = asyncio.get_event_loop().time() + (timeout or self.cfg.debate_timeout)
        async for msg in self.store.subscribe("manager"):  # type: ignore[misc]
            if msg.debate_id != debate_id or msg.round != round_no:
                continue
            if msg.sender in expected and msg.msg_type == MessageType.MESSAGE:
                received.add(msg.sender)
                log.info("📥 جولة %d: وصلت مساهمة %s (%d/%d)",
                         round_no, msg.sender, len(received), len(expected))
            if received >= expected:
                return
            if asyncio.get_event_loop().time() > deadline:
                log.warning("انتهت مهلة الجولة %d: %s مفقود",
                            round_no, expected - received)
                return

    # ══════════════════════════════════════════════════════════════
    #  تحليل الخلاف
    # ══════════════════════════════════════════════════════════════
    @staticmethod
    def _has_conflict(debate: Debate) -> bool:
        stances = {c.agent_key: c.output.stance_enum for c in debate.contributions}
        if len(stances) < 2:
            return False
        values = set(stances.values())
        # خلاف = وجود موقفين متعارضين فعلياً، وليس صفاً واحداً من المتحفظين
        return Stance.AGREE in values and (Stance.REJECT in values or
                                           sum(1 for v in values if v is Stance.CAUTIOUS) >= 1)

    @staticmethod
    def _conflict_digest(debate: Debate) -> str:
        rows = []
        for c in debate.contributions:
            rows.append(f"• {c.emoji} <b>{c.agent_name}</b>: {c.output.stance} — {c.output.headline}")
        return "\n".join(rows)

    # ══════════════════════════════════════════════════════════════
    #  رسائل المدير في المجموعة
    # ══════════════════════════════════════════════════════════════
    async def _announce_opening(self, debate: Debate) -> None:
        roster = "\n".join(
            f"{a.emoji} <b>{a.name_ar}</b> — {a.title_ar}" for a in DEBATE_ORDER
        )
        text = (
            f"{MANAGER_EMOJI} <b>{MANAGER_NAME}</b>\n"
            f"➖➖➖➖➖➖➖➖\n"
            f"📌 <b>موضوع النقاش:</b> {debate.topic}\n\n"
            f"<b>الفريق المشارك:</b>\n{roster}\n\n"
            f"🎯 <b>خط سير النقاش:</b> تحليل السوق 📊 → زوايا المحتوى ✍️ → "
            f"الأدوات التقنية 🛠️ → خطة النشر 📣 → الأرقام والميزانية 💰 → تصويت → قرار نهائي.\n"
            f"<i>معرّف النقاش: {debate.id}</i>"
        )
        if getattr(self.llm, "slow_mode", False):
            text += (
                "\n\n⏳ <b>الوضع البطيء مفعّل</b> — النموذج المجاني يسمح برد واحد "
                "كل ~45 ثانية، فسيستغرق النقاش 4–5 دقائق. الفريق يعمل الآن، "
                "وستصل الرسائل تباعاً."
            )
        await self._send(debate, text)

    async def _post_manager_note(self, debate: Debate, text: str) -> None:
        await self._send(debate, f"{MANAGER_EMOJI} <b>{MANAGER_NAME}</b>\n➖➖➖➖➖➖➖➖\n{text}")

    async def _post_final(self, debate: Debate, verdict: str, vote_line: str) -> None:
        per_agent = "\n".join(
            f"{c.emoji} {c.agent_name}: {c.output.stance} ({c.output.confidence}%)"
            for c in debate.contributions if c.round == debate.contributions[-1].round
        ) if debate.contributions else ""
        text = (
            f"{MANAGER_EMOJI} <b>{MANAGER_NAME} — القرار النهائي</b>\n"
            f"➖➖➖➖➖➖➖➖\n"
            f"📌 <b>الموضوع:</b> {debate.topic}\n\n"
            f"<b>مواقف الأعضاء:</b>\n{per_agent}\n\n"
            f"🗳️ <b>نتيجة التصويت:</b> {vote_line}\n\n"
            f"<b>📝 الملخص:</b>\n{debate.summary or '—'}\n\n"
            f"<b>⚖️ الحكم النهائي:</b> {verdict}\n\n"
            f"<i>عدد المساهمات: {len(debate.contributions)} · النقاش: {debate.id}</i>"
        )
        await self._send(debate, text)

    @staticmethod
    def _vote_line(result) -> str:
        status = "✅ مُرِّر" if result.passed else "❌ لم يُمرَّر (أو تعادل)"
        return (f"{status} — موافق {result.yes} / رافض {result.no} / "
                f"ممتنع {result.abstain} (الحد: {int(result.threshold * 100)}%)")

    async def _send(self, debate: Debate, text: str) -> None:
        if not (self.tg and self.cfg.broadcast_to_group and debate.chat_id):
            return
        try:
            await self.tg.send_message(debate.chat_id, text)
        except TelegramError as exc:
            log.warning("فشل إرسال رسالة المدير: %s", exc)

    # ══════════════════════════════════════════════════════════════
    #  أدوات التحكم
    # ══════════════════════════════════════════════════════════════
    async def cancel(self, debate_id: str) -> bool:
        task = self._running.pop(debate_id, None)
        if task:
            task.cancel()
            await self.store.update_debate_fields(debate_id, status="failed")
            return True
        return False

    async def _require(self, debate_id: str) -> Debate:
        debate = await self.store.get_debate(debate_id)
        if debate is None:
            raise KeyError(f"نقاش غير موجود: {debate_id}")
        return debate

    # ══════════════════════════════════════════════════════════════
    #  الفحص الذاتي (/verify) — يشخّص كل سبب يمنع البوتات من العمل
    # ══════════════════════════════════════════════════════════════
    async def self_check(self, chat_id: str | None = None) -> str:
        rows: list[str] = ["🔍 <b>فحص جاهزية النظام</b>", "➖➖➖➖➖➖➖➖"]
        ok_icon, bad_icon, warn_icon = "✅", "❌", "⚠️"

        # 1) التوكنات
        missing = self.cfg.missing_tokens
        rows.append(f"{ok_icon if not missing else bad_icon} التوكنات: "
                    + ("الستة مضبوطة" if not missing else f"ناقص: {', '.join(missing)}"))

        # 2) النموذج
        label = getattr(self.llm, "cfg", self.cfg).llm_provider_label
        slow = getattr(self.llm, "slow_mode", False)
        if self.cfg.llm_enabled:
            rows.append(f"{ok_icon} النموذج: {label}"
                        + ("  ⏳ (بطيء — رّد كل45ث)" if slow else "  ⚡ (سريع)"))
            if slow:
                rows.append("   💡 أضف GROQ_API_KEY مجاناً (console.groq.com/keys) "
                            "لتصبح الردود فورية وأفضل جودة")
        else:
            rows.append(f"{warn_icon} النموذج: وضع تجريبي (قوالب)")

        # 3) التخزين
        store_name = type(self.store).__name__
        rows.append(
            f"{ok_icon if store_name == 'RedisStore' else warn_icon} التخزين: {store_name}"
            + ("" if store_name == "RedisStore"
               else " — للحالة الدائمة (24/7) استخدم Redis"))

        # 4) المجموعة + الصلاحيات
        target = chat_id or await self.resolve_chat_id()
        bound = await self.store.get_binding("chat_id")
        if bound and not self.cfg.debate_chat_id:
            title_b = await self.store.get_binding("chat_title") or ""
            rows.append(f"{ok_icon} المجموعة (ربط تلقائي): «{title_b or '—'}» "
                        f"(<code>{bound}</code>)")
        if not target:
            rows.append(f"{warn_icon} المجموعة: غير مربوطة — أضف المدير للمجموعة "
                        "أو أرسل /bind من داخلها")
        elif self.tg:
            try:
                chat = await self.tg.get_chat(target)
                title = chat.get("title", "—")
                rows.append(f"{ok_icon} المجموعة: «{title}» (<code>{target}</code>)")
                me = await self.tg.get_me()
                member = await self.tg.get_chat_member(target, int(me["id"]))
                status = member.get("status")
                if status in ("administrator", "creator"):
                    rows.append(f"{ok_icon} المدير مشرف في المجموعة")
                else:
                    rows.append(f"{warn_icon} المدير ليس مشرفاً ({status}) — "
                                "الأفضل ترقيته ليُثبَّت آخر تقرير ولا تُحذف رسائله")
            except Exception as exc:  # noqa: BLE001
                rows.append(f"{bad_icon} تعذّر الوصول للمجموعة: {str(exc)[:120]}")
        else:
            rows.append(f"{bad_icon} توكن المدير غير مضبوط — لا يمكن فحص المجموعة")

        # 5) الوكلاء
        running = sum(1 for w in self.workers.values() if w._running)  # noqa: SLF001
        rows.append(f"{ok_icon if running == 5 else bad_icon} الوكلاء العاملون: {running}/5")

        # 6) المهام المتراكمة
        depth = await self.store.queue_depth()
        if depth:
            rows.append("📥 طوابير: " + " · ".join(f"{k}={v}" for k, v in depth.items()))

        # 7) الإحصاءات
        rows.append(f"📊 نقاشات: {self.stats['debates']} · فاشلة: {self.stats['failed']} · "
                    f"تصويتات مُرَّرة: {self.stats['votes_passed']}")
        return "\n".join(rows)

    def roster(self) -> list[dict[str, Any]]:
        return [
            {
                "key": a.key,
                "name": a.name_ar,
                "title": a.title_ar,
                "emoji": a.emoji,
                "order": a.order,
                **self.workers[a.key].status(),
            }
            for a in DEBATE_ORDER
        ]
