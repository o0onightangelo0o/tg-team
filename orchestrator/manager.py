"""
مدير مكتب الذهب — عقل الأوركسترا.

دورة العمل الكاملة (كل ساعة تلقائياً، أو بالأمر /run):
  1. يُقرّر الفريم الأنسب بنفسه (1m / 5m / 15m) حسب تقلب السوق.
  2. يجلب بيانات الذهب الحقيقية (Kraken → Gate → OKX حسب التوفر).
  3. يرسم الشارت بنفسه ويرسله للمجموعة.
  4. يحسب الاستراتيجيات الخمس آلياً (أرقام حقيقية، لا تخمين).
  5. يفتح نقاشاً: كل محلل يشرح إشارته ويصوّت.
  6. يحسب الإجماع بقواعد صارمة + حق النقض لمحلل التقلب.
  7. يصدر **قراراً واحداً**: صفقة سكالب كاملة، أو «لا تداول» مع السبب.

مبدأ التصميم: كل قرار قابل للتفسير بأرقام السوق. لا يوجد مسار ينتج
صفقة بلا إجماع، ولا مسار يخترع سعراً.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from .chart import render_chart
from .config import Settings, settings as default_settings
from .llm import LLMClient, manager_comment
from .market import GoldDataFeed, MarketSnapshot
from .models import Debate
from .roles import (
    AGENTS_BY_KEY, DEBATE_ORDER, MANAGER_EMOJI,
    MANAGER_NAME,
)
from .evolve import Evolver
from .store import Store
from .tracker import TradeTracker
from .strategies import MAX_HOLD_MIN, Consensus, Signal, evaluate_all, reach_consensus
from .telegram_client import TelegramBot, TelegramError

log = logging.getLogger("manager")


@dataclass
class TradeDecision:
    """سجل القرار — يُحفظ لكل ساعة (سجل أداء قابل للمراجعة)."""
    id: str
    ts: float
    timeframe: str
    price: float
    source: str
    direction: str
    trade: bool
    entry: float = 0.0
    sl: float = 0.0
    tp1: float = 0.0
    tp2: float = 0.0
    rr: float = 0.0
    confidence: int = 0
    reason: str = ""
    votes: dict[str, str] = field(default_factory=dict)
    session: str = ""
    comment: str = ""
    hold_min: float = 30.0        # أقصى مدة حمل — من معاملات الأعضاء

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class Manager:
    def __init__(
        self,
        store: Store,
        workers: dict[str, Any] | None = None,
        telegram: TelegramBot | None = None,
        llm: LLMClient | None = None,
        cfg: Settings | None = None,
    ):
        self.store = store
        self.workers = workers or {}
        self.tg = telegram
        self.help_bot = telegram or next(
            (w.tg for w in self.workers.values() if getattr(w, "tg", None)), None)
        self.llm = llm or LLMClient(cfg)
        self.cfg = cfg or default_settings
        self.feed = GoldDataFeed()
        self.tracker = TradeTracker()
        self.evolver = Evolver()
        self.evolver.enabled = bool(getattr(self.cfg, "self_evolve", True))
        # ربط المخزن: التعلّم وسجل الصفقات يبقيان بعد إعادة التشغيل
        self.tracker.store = store
        self.evolver.store = store
        self.history: list[TradeDecision] = []
        self.stats: dict[str, Any] = {
            "rounds": 0, "trades": 0, "no_trades": 0,
            "failed": 0, "last_round": 0.0,
        }
        self._cycle_lock = asyncio.Lock()

    # ══════════════════════════════════════════════════════════════
    #  ربط المجموعة
    # ══════════════════════════════════════════════════════════════
    async def resolve_chat_id(self) -> str:
        if self.cfg.debate_chat_id:
            return self.cfg.debate_chat_id
        return await self.store.get_binding("chat_id") or ""

    async def bind_chat(self, chat_id: str, title: str = "") -> bool:
        prev = await self.store.get_binding("chat_id")
        await self.store.set_binding("chat_id", str(chat_id))
        if title:
            await self.store.set_binding("chat_title", title)
        log.info("🔗 ربط المجموعة: %s (%s)", chat_id, title or "—")
        return prev != str(chat_id)

    async def unbind_chat(self) -> None:
        await self.store.set_binding("chat_id", "")

    # ══════════════════════════════════════════════════════════════
    #  الدورة الكاملة
    # ══════════════════════════════════════════════════════════════
    async def run_cycle(self, chat_id: str = "", trigger: str = "schedule",
                        timeframe: str = "") -> TradeDecision:
        """دورة تحليل سكالب واحدة كاملة. محصّنة ضد التزامن (قفل واحد)."""
        async with self._cycle_lock:
            started = time.perf_counter()
            target = chat_id or await self.resolve_chat_id()
            self.stats["rounds"] += 1
            self.stats["last_round"] = time.time()
            self._last_price = 0.0

            try:
                # ① بيانات السوق الحقيقية
                snap = await self.feed.snapshot(force=True)
                self._last_price = snap.price
                tf = (timeframe
                      or (self.cfg.cycle_timeframe
                          if self.cfg.cycle_timeframe in ("1m", "5m", "15m")
                          else self.feed.chart_timeframe(snap)))

                # ② الشارت + مقدمة الدورة
                await self._post_header(target, snap, tf, trigger)

                # ③ الاستراتيجيات الخمس بمعاملات كل عضو (المطوّرة ذاتياً)
                snap, signals, consensus, tf = self._pick_timeframe(snap, tf)

                # ④ النقاش (كل محلل يشرح إشارته في المجموعة)
                debate = await self._debate(snap, signals, target)

                # ⑤ تعليق المدير (اختياري — له بديل حتمي)
                comment = await self._comment(debate, consensus)

                # ⑥-٠ المستويات تُثبَّت على السعر اللحظي بعد انتهاء النقاش
                consensus, live_px, shift_note = await self._reanchor(consensus)
                if live_px:
                    self._last_price = live_px
                if shift_note:
                    comment = (f"{comment}\n" if comment else "") + f"⚙️ {shift_note}"

                # ⑥ القرار النهائي
                decision = self._build_decision(snap, tf, consensus, comment)
                await self._post_decision(target, snap, decision, signals, consensus)
                # ⑦ فتح الصفقة في المتتبّع (لتُغلق بنتيجة وتُعلن)
                if decision.trade:
                    # قاعدة: صفقة واحدة حيّة لكل فريم — لا تكديس صفقات متعارضة
                    if self.tracker.has_open(decision.timeframe,
                                             decision.direction):
                        log.info("⏸️ صفقة %s ما زالت مفتوحة — لا صفقة جديدة متعارضة",
                                 decision.timeframe)
                    else:
                        rec = self.tracker.open_trade(decision, snap,
                                                      consensus.agree,
                                                      live_price=live_px)
                        if rec is None:
                            # رُفضت لأن السعر تجاوز هدفها قبل الفتح (حارس أخير)
                            decision.trade = False
                            decision.reason = ("السعر بلغ الهدف قبل تنفيذ "
                                               "الصفقة — أُلغيت ولا تُحتسب")
                # ⑧ تثبيت الصفقة في المجموعة (شارت بمستوياتها + بطاقة القرار)
                await self._publish_and_pin(target, snap, decision, tf)
                await self._persist(decision)

                self.stats["trades" if decision.trade else "no_trades"] += 1
                log.info("🏁 دورة %s: %s · %s · %.1fث", decision.id[:14],
                         "صفقة" if decision.trade else "لا تداول",
                         decision.direction, time.perf_counter() - started)
                return decision

            except Exception as exc:  # noqa: BLE001
                self.stats["failed"] += 1
                self.stats["consecutive_failures"] = self.stats.get(
                    "consecutive_failures", 0) + 1
                log.exception("فشل دورة التحليل: %s", exc)
                await self._safe_send(
                    target,
                    f"{MANAGER_EMOJI} <b>{MANAGER_NAME}</b>\n"
                    f"⚠️ تعذّر إكمال دورة التحليل: <code>{str(exc)[:200]}</code>\n"
                    "سأعيد المحاولة تلقائياً في الساعة القادمة.")
                raise

    # ══════════════════════════════════════════════════════════════
    #  ③ قرار الفريم: المدير يجرّب الفريمات ويختار ما يجمع إجماعاً أقوى
    # ══════════════════════════════════════════════════════════════
    def _pick_timeframe(self, base: MarketSnapshot, preferred: str):
        """
        المدير يفحص الفريمات (1m / 5m / 15m) بنفس القواعد، ويختار:
          • صفقة بإجماع أعلى ثقة إن وُجدت في أي فريم،
          • وإلا الفريم المفضّل مع قرار «لا تداول» وسببه.
        """
        order = [preferred] + [t for t in ("5m", "15m", "1m") if t != preferred]
        params_map = {r: self.evolver.params_for(r) for r in
                      ("structure", "liquidity", "trend", "momentum", "volatility")}
        weights = self.evolver.weights()      # أوزان تعلّمها المدير من الدقّة
        results = []
        for tf in order:
            try:
                snap = base if tf == "5m" else base.with_timeframe(tf)
                sigs = evaluate_all(snap, params_map)
                cons = reach_consensus(sigs, weights=weights)
                results.append((tf, snap, sigs, cons))
            except Exception:  # noqa: BLE001
                continue
        trades = [r for r in results if r[3].trade]
        if trades:
            best = max(trades, key=lambda r: r[3].confidence)
            log.info("اختيار الفريم: %s (ثقة %d%%) — بدائل: %s", best[0],
                     best[3].confidence, [(r[0], r[3].trade) for r in results])
            return best[1], best[2], best[3], best[0]
        sigs = evaluate_all(base, params_map)
        return base, sigs, reach_consensus(sigs, weights=weights), preferred

    # ══════════════════════════════════════════════════════════════
    #  ① مقدمة + شارت
    # ══════════════════════════════════════════════════════════════
    async def _post_header(self, chat_id: str, snap: MarketSnapshot,
                           tf: str, trigger: str) -> None:
        if not (self.tg and chat_id and self.cfg.broadcast_to_group):
            return
        hour = time.strftime("%H:%M", time.gmtime())
        why = ("تقلّب مرتفع نسبياً → فريم 5 دقائق يلتقط الحركة بسرعة"
               if tf == "5m" else "تقلّب منخفض → فريم 15 دقيقة يعطي إشارات أنظف")
        caption = (
            f"{MANAGER_EMOJI} <b>{MANAGER_NAME} — دورة {hour} UTC</b>\n"
            f"➖➖➖➖➖➖➖➖\n"
            f"🥇 <b>XAUUSD</b> · السعر <b>{snap.price:,.2f}</b> · "
            f"سبريد <b>{snap.spread:.2f}$</b>\n"
            f"⏱️ الفريم المختار: <b>{tf}</b> — {why}\n"
            f"📊 المصدر: {snap.source} · ATR {snap.atr_5m:.2f}$ · RSI {snap.rsi_5m:.0f}\n"
            f"🕐 {snap.session}\n"
            f"بنية 5m: {snap.structure()} · اتجاه 1H: {snap.trend_1h}\n"
            f"➖➖➖➖➖➖➖➖\n"
            f"<i>المحللون الخمسة يعملون الآن باستراتيجياتهم…</i>"
        )
        # الشارت لم يعد صورة منفصلة: الشارت الحي المثبّت يتحدّث في مكانه.
        # نُبقي العنوان النصي فقط (بلا صورة جديدة كل ساعة).
        live = getattr(self, "live", None)
        if live is not None:
            live.timeframe = tf if tf in ("1m", "5m", "15m") else live.timeframe
            try:
                await live.tick(force=True)
            except Exception as exc:  # noqa: BLE001
                log.warning("تعذّر تحديث الشارت الحي (%s)", str(exc)[:90])
        await self._safe_send(chat_id, caption)

    # ══════════════════════════════════════════════════════════════
    #  ④ النقاش بين المحللين
    # ══════════════════════════════════════════════════════════════
    async def _debate(self, snap: MarketSnapshot, signals: dict[str, Signal],
                      chat_id: str) -> Debate:
        debate = Debate(
            topic=(f"سكالب الذهب XAUUSD عند {snap.price:,.2f} — "
                   f"{snap.session.split('—')[0].strip()}"),
            chat_id=chat_id, max_rounds=1, status="running",
        )
        await self.store.save_debate(debate)

        ctx = snap.as_prompt_context()
        transcript = "أنت أول من يتحدث."
        ordered = [AGENTS_BY_KEY[k] for k in signals]
        self._spoke = []          # من تكلم فعلاً هذه الدورة
        self._silent = []         # من صمت (فشل/مهلة)

        for agent in ordered:
            sig = signals[agent.key]
            worker_cls = self.workers.get(agent.key)
            if worker_cls is None:
                continue
            try:
                with_timeout = await asyncio.wait_for(
                    worker_cls.contribute(debate, ctx, sig, transcript),
                    timeout=180,
                )
            except asyncio.TimeoutError:
                log.warning("[%s] تجاوز مهلة النقاش — يُسجّل امتناعاً", agent.key)
                self._silent.append(agent.key)
                continue
            except Exception as exc:  # noqa: BLE001
                log.exception("[%s] فشل المشاركة: %s", agent.key, str(exc)[:120])
                self._silent.append(agent.key)
                continue
            if with_timeout:
                self._spoke.append(agent.key)
                o = with_timeout.output
                transcript += (
                    f"\n\n[{agent.name_ar}] {o.headline}"
                    f"\nالإشارة: {o.direction}"
                    + "".join(f"\n- {pt}" for pt in o.points[:2])
                )

        debate.status = "completed"
        debate.finished_at = time.time()
        await self.store.save_debate(debate)
        return debate

    async def _comment(self, debate: Debate, consensus: Consensus) -> str:
        """تعليق المدير — يُجرَّب النموذج، وإلا سبب حتمي من الأرقام."""
        raw = ""
        if not self.cfg.manager_comment_llm:
            return ""
        try:
            raw = await asyncio.wait_for(
                manager_comment(debate.transcript(limit=6), consensus.line(), self.llm),
                timeout=45)
        except Exception:  # noqa: BLE001
            raw = ""
        if raw:
            try:
                import json
                import re
                m = re.search(r"\{.*\}", raw, re.S)
                if m:
                    return str(json.loads(m.group(0)).get("comment", ""))[:500]
            except Exception:  # noqa: BLE001
                pass
        return ""

    # ══════════════════════════════════════════════════════════════
    #  ⑥-٠ إعادة تثبيت المستويات على السعر **اللحظي**
    # ══════════════════════════════════════════════════════════════
    async def _reanchor(self, c: "Consensus") -> tuple["Consensus", float, str]:
        """
        عطل حقيقي وقع: المستويات تُحسب من لقطة قبل بدء النقاش، والنقاش يستغرق
        ~5.5 دقيقة. فإن تحرّك السعر خلالها أصبح «الدخول» سعراً تاريخياً وربما
        صار الهدف **خلف** السعر الحقيقي ⇒ تُعلن الصفقة ربحاً فوراً وهي لم تُنفَّذ.

        الحل: نُبقي اتجاه الإجماع ونسب R كما هي، ونُعيد تثبيت الدخول على السعر
        اللحظي، ونُزيح الوقف والأهداف بنفس مقدار الانزياح (يحفظ R:R ومخاطرة
        الـATR كما خطّطها المحللون). وإن كان السعر اللحظي قد بلغ الهدف أو الوقف
        أصلاً ⇒ تُلغى الصفقة: الفرصة ذهبت ولا نطارد سعراً فات.
        """
        live = 0.0
        try:
            live = await self.live_price()
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر جلب السعر اللحظي لإعادة التثبيت: %s", str(exc)[:90])

        ref = live or self._last_price or c.entry
        if not ref or not c.trade or not c.entry:
            return c, ref, ""

        shift = ref - c.entry
        if abs(shift) < 0.05:
            return c, ref, ""

        # ── الفحص أولاً على المستويات **الأصلية** التي حلّلها الفريق ──
        #    (الإزاحة قبل الفحص كانت تُخفي العطل: الهدف يهرب مع السعر)
        if c.direction == "BUY":
            hit_target, hit_stop = ref >= c.tp1, ref <= c.sl
        else:
            hit_target, hit_stop = ref <= c.tp1, ref >= c.sl
        if hit_target or hit_stop:
            why = ("السعر اللحظي بلغ الهدف قبل التنفيذ — الفرصة ذهبت ولا نطارد"
                   if hit_target else
                   "السعر اللحظي كسر الوقف قبل التنفيذ — الصفقة لم تعد صالحة")
            c.trade = False
            c.direction = "NO_TRADE"
            c.reason = f"{why}. (تغيّر السعر {shift:+.2f}$ خلال النقاش)"
            log.warning("🚫 أُلغيت الصفقة: %s (انزياح %+.2f$)", why, shift)
            return c, ref, f"أُلغيت قبل التنفيذ: {why}"

        # ── لم يبلغ الهدف ولا الوقف: نُزيح البنية كاملةً بنفس الانزياح ──
        sl, tp1, tp2 = c.sl + shift, c.tp1 + shift, c.tp2 + shift
        risk = abs(ref - sl)
        if risk < 0.05:
            return c, ref, ""
        old = (c.entry, c.sl, c.tp1, c.tp2)
        c.entry, c.sl, c.tp1, c.tp2 = ref, sl, tp1, tp2
        c.rr = round(abs(c.tp2 - ref) / risk, 2)
        log.info("🎯 أُعيد تثبيت المستويات على السعر اللحظي: دخول %.2f→%.2f "
                 "(انزياح %+.2f$) · وقف %.2f · هدف %.2f",
                 old[0], ref, shift, sl, tp1)
        return c, ref, f"انزياح {shift:+.2f}$ عبر النقاش"

    # ══════════════════════════════════════════════════════════════
    #  ⑥ القرار
    # ══════════════════════════════════════════════════════════════
    def _build_decision(self, snap: MarketSnapshot, tf: str,
                        c: Consensus, comment: str) -> TradeDecision:
        return TradeDecision(
            id=f"trade-{int(time.time())}",
            ts=time.time(), timeframe=tf, price=snap.price, source=snap.source,
            direction=c.direction, trade=c.trade,
            entry=c.entry, sl=c.sl, tp1=c.tp1, tp2=c.tp2, rr=c.rr,
            confidence=c.confidence, reason=c.reason, votes=c.votes,
            session=snap.session, comment=comment,
            hold_min=self._hold_for(c),   # المدة المطوّرة لكل صفقة (كانت تُحسب لاحقاً)
        )

    async def _persist(self, d: TradeDecision) -> None:
        self.history.append(d)
        try:
            await self.store.set_binding(f"decision:{d.id}", str(d.as_dict()))
            await self.store.set_binding("last_decision", d.id)
        except Exception:  # noqa: BLE001
            pass

    async def _post_decision(self, chat_id: str, snap: MarketSnapshot,
                             d: TradeDecision, signals: dict[str, Signal],
                             c: Consensus) -> None:
        rows = []
        for key, sig in signals.items():
            a = AGENTS_BY_KEY[key]
            mark = {"BUY": "🟢", "SELL": "🔴", "WAIT": "⚪"}[sig.direction]
            stance = {"BUY": "تأييد شراء", "SELL": "تأييد بيع", "WAIT": "امتناع"}
            rows.append(f"{mark} {a.emoji} {a.name_ar}: {stance[sig.direction]}"
                        + (f" ({sig.confidence}%)" if sig.confidence else ""))
        tally = "\n".join(rows)

        if d.trade:
            arrow = "🟢 شراء" if d.direction == "BUY" else "🔴 بيع"
            body = (
                f"🥇 <b>صفقة الساعة — XAUUSD</b>\n"
                f"الاتجاه: <b>{arrow}</b>\n"
                f"➖➖➖➖➖➖➖➖\n"
                f"📥 الدخول: <b>{d.entry:,.2f}</b>\n"
                f"🛑 وقف الخسارة: <b>{d.sl:,.2f}</b> "
                f"(<code>{abs(d.entry - d.sl):.2f}$</code>)\n"
                f"🎯 الهدف الأول: <b>{d.tp1:,.2f}</b> "
                f"(<code>{abs(d.tp1 - d.entry):.2f}$</code>)\n"
                f"🎯 الهدف الثاني: <b>{d.tp2:,.2f}</b>\n"
                f"⚖️ العائد/الخطر: <b>{d.rr:.2f}</b>\n"
                f"⏳ أقصى مدة: <b>{d.hold_min:.0f} دقيقة</b> ثم إغلاق آلي بالسعر\n"
                f"📊 الثقة: <b>{d.confidence}%</b> · الفريم: {d.timeframe}\n"
            )
        else:
            silent = getattr(self, "_silent", [])
            spoke = getattr(self, "_spoke", [])
            if silent and not spoke:
                body = (
                    "⚠️ <b>لم يكتمل النقاش هذه الساعة</b>\n"
                    "كل المحللين تعذّر مشاركتهم (انقطاع النموذج أو مهلة).\n"
                    "➖➖➖➖➖➖➖➖\n"
                    "لا أصدر صفقة على تحليل ناقص — وهذا قرار مقصود.\n"
                    f"السياق الفني: {d.reason[:180]}\n"
                )
            else:
                body = (
                    "🚫 <b>لا تداول هذه الساعة</b>\n"
                    f"السبب: {d.reason}\n"
                "➖➖➖➖➖➖➖➖\n"
                "عدم الدخول في سوق بلا حافة إحصائية هو قرار مربح، "
                "وهو الفرق بين حساب يستمر وحساب يُصفَّر.\n"
            )

        text = (
            f"{MANAGER_EMOJI} <b>{MANAGER_NAME} — القرار النهائي</b>\n"
            f"➖➖➖➖➖➖➖➖\n"
            f"{tally}\n"
            f"➖➖➖➖➖➖➖➖\n"
            f"{body}"
            + (f"\n🗣️ <b>تعليق المدير:</b> {d.comment}\n" if d.comment else "")
            + f"\n🕐 {time.strftime('%H:%M', time.gmtime())} UTC · "
              f"سعر اللحظة {snap.price:,.2f} · {snap.source}\n"
              f"<i>السكالب على الذهب يحمل خطراً عالياً — لا تخاطر بما لا تحتمل خسارته.</i>"
        )
        await self._safe_send(chat_id, text)

    def _hold_for(self, consensus) -> float:
        """أقصى مدة حمل = متوسط ما طوّره المساهمون (بحدود آمنة)."""
        vals = []
        for role in (consensus.agree or []):
            try:
                vals.append(self.evolver.params_for(role).MAX_HOLD_MIN)
            except Exception:  # noqa: BLE001
                pass
        return round(sum(vals) / len(vals), 1) if vals else float(MAX_HOLD_MIN)

    # ══════════════════════════════════════════════════════════════
    #  ⑦ تثبيت الصفقة: شارت بالمستويات + بطاقة مثبّتة أعلى المجموعة
    # ══════════════════════════════════════════════════════════════
    async def _publish_and_pin(self, chat_id: str, snap: MarketSnapshot,
                               d: TradeDecision, tf: str) -> None:
        if not (self.tg and chat_id and self.cfg.broadcast_to_group):
            return
        if not self.cfg.pin_trade:
            return

        # صفقة ⇒ شارت بمستوياتها + بطاقة تُثبَّت
        if d.trade:
            trade = {"entry": d.entry, "sl": d.sl, "tp1": d.tp1, "tp2": d.tp2,
                     "direction": d.direction}
            card = (
                f"📌 <b>الصفقة المثبّتة — XAUUSD</b>\n"
                f"{'🟢 شراء' if d.direction == 'BUY' else '🔴 بيع'} · "
                f"فريم {d.timeframe} · ثقة {d.confidence}%\n"
                f"➖➖➖➖➖➖➖➖\n"
                f"📥 دخول <b>{d.entry:,.2f}</b>\n"
                f"🛑 وقف <b>{d.sl:,.2f}</b> (<code>{abs(d.entry - d.sl):.2f}$</code>)\n"
                f"🎯 هدف1 <b>{d.tp1:,.2f}</b> · هدف2 <b>{d.tp2:,.2f}</b>\n"
                f"⚖️ R:R <b>{d.rr:.2f}</b> · ⏳ أقصى مدة <b>{d.hold_min:.0f} دقيقة</b>\n"
                f"🕐 {time.strftime('%H:%M', time.gmtime(d.ts))} UTC · {snap.quote_source}"
            )
            try:
                png = await asyncio.to_thread(
                    render_chart, snap.series_for(tf), timeframe=tf,
                    source=snap.source,
                    zones={"supply": snap.swing_highs, "demand": snap.swing_lows,
                           "vwap": snap.vwap},
                    title_ar=f"صفقة الساعة {time.strftime('%H:%M', time.gmtime(d.ts))} UTC",
                    price=snap.price, trade=trade,
                )
                msgs = await self.tg.send_photo(chat_id, png, card)
            except Exception as exc:  # noqa: BLE001
                log.warning("تعذّر إرسال شارت الصفقة (%s) — إرسال البطاقة نصاً",
                            str(exc)[:90])
                msgs = await self.tg.send_message(chat_id, card)

            if isinstance(msgs, list):
                msg_id = msgs[0].get("message_id") if msgs else None
            elif isinstance(msgs, dict):
                msg_id = msgs.get("message_id")
            else:
                msg_id = None
            if msg_id:
                await self._pin(chat_id, msg_id)
            return

        # لا اتفاق ⇒ لا نُثبّت شيئاً ولا نمسّ تثبيتاً قائماً.
        # (الصفقة المثبّتة تبقى حتى تُستبدل بصفقة جديدة متفق عليها)
        log.info("لا اتفاق هذه الساعة — لا تثبيت (التثبيت للصفقات فقط)")

    async def _pin(self, chat_id: str, message_id: int) -> None:
        """
        يُثبّت صفقة الساعة فقط. لا شيء غير الصفقة يُثبَّت في هذه المجموعة.
        تُنزع الصفقة السابقة لتبقى صفقة واحدة مثبّتة (الأحدث) في الأعلى.
        """
        prev = await self.store.get_binding(f"pin:{chat_id}")
        if prev and prev != str(message_id):
            try:
                await self.tg.unpin_chat_message(chat_id, int(prev))  # type: ignore[union-attr]
            except TelegramError:
                pass
        try:
            await self.tg.pin_chat_message(chat_id, message_id)  # type: ignore[union-attr]
            await self.store.set_binding(f"pin:{chat_id}", str(message_id))
            log.info("📌 ثُبّتت الصفقة (رسالة %s) في %s", message_id, chat_id)
        except TelegramError as exc:
            log.warning("تعذّر تثبيت الصفقة: %s", str(exc)[:120])
            await self._safe_send(
                chat_id,
                "⚠️ لم أستطع تثبيت الصفقة — ارفع البوت إلى <b>مشرف</b> في المجموعة "
                "مع صلاحية «تثبيت الرسائل» ليُثبَّت شارت الصفقة تلقائياً.")

    # ══════════════════════════════════════════════════════════════
    #  مساعدات الإرسال
    # ══════════════════════════════════════════════════════════════
    async def _safe_send(self, chat_id: str, text: str) -> None:
        if not (self.tg and self.cfg.broadcast_to_group and chat_id):
            log.info("(المجموعة غير مضبوطة) %s", text[:120].replace("\n", " "))
            return
        try:
            await self.tg.send_message(chat_id, text)
        except TelegramError as exc:
            log.warning("فشل إرسال رسالة المدير: %s", exc)

    async def live_price(self) -> float:
        """
        سعر XAUUSD اللحظي من مزوّدَي سبوت مستقلين (Swissquote / TradingView).
        يُستخدم لإغلاق الصفقات بدقة، وليس من سلسلة الشموع التي قد تتأخر.
        """
        from .market import _swissquote_xau, _tradingview_xau
        import httpx
        try:
            async with httpx.AsyncClient(timeout=5, headers={
                    "User-Agent": "Mozilla/5.0 (compatible; GoldDesk/4.0)"}) as c:
                sq = await _swissquote_xau(c)
                if sq:
                    return float((sq[0] + sq[1]) / 2)
                tv = await _tradingview_xau(c)
                if tv and tv.get("close"):
                    return float(tv["close"])
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر جلب السعر اللحظي (%s)", str(exc)[:80])
        return 0.0

    # ══════════════════════════════════════════════════════════════
    #  أوامر
    # ══════════════════════════════════════════════════════════════
    async def last_report(self) -> str:
        if not self.history:
            return "لا توجد دورة تحليل بعد. استخدم <code>/run</code> لتشغيل واحدة الآن."
        d = self.history[-1]
        when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(d.ts))
        if d.trade:
            return (f"📊 <b>آخر قرار</b> — {when} UTC\n"
                    f"{'🟢 شراء' if d.direction == 'BUY' else '🔴 بيع'} XAUUSD\n"
                    f"دخول {d.entry:,.2f} · وقف {d.sl:,.2f} · هدف {d.tp1:,.2f} "
                    f"· R:R {d.rr:.2f} · ثقة {d.confidence}%")
        return (f"📊 <b>آخر قرار</b> — {when} UTC\n"
                f"🚫 لا تداول — {d.reason[:300]}")

    def performance(self) -> str:
        total = self.stats["rounds"]
        if not total:
            return "لا توجد دورات بعد."
        tr = self.stats["trades"]
        return (
            f"📈 <b>أداء المكتب</b>\n"
            f"عدد الدورات: {total}\n"
            f"صفقات صادرة: {tr} ({tr / total * 100:.0f}%)\n"
            f"قرارات «لا تداول»: {self.stats['no_trades']} "
            f"({self.stats['no_trades'] / total * 100:.0f}%)\n"
            f"دورات فاشلة: {self.stats['failed']}\n"
            f"آخر دورة: {time.strftime('%H:%M', time.gmtime(self.stats['last_round']))} UTC"
        )

    async def status_card(self) -> str:
        """
        بطاقة واحدة تُظهر حال المكتب كاملاً: هل يعمل؟ ماذا فعل؟ ماذا تعلّم؟
        (كانت الحالة موزّعة على أربعة أوامر — ومستخدم لا يعرف أين ينظر يفقد الثقة)
        """
        tr = self.tracker.stats()
        st = self.stats
        sched = getattr(self, "_scheduler", None)
        dog = getattr(self, "watchdog", None)
        out = getattr(self, "outcomes", None)

        health = "🟢 يعمل" if (sched and sched.alive()) else "🔴 متوقف"
        rows = [
            "🏛️ <b>حالة مكتب الذهب</b>",
            "➖➖➖➖➖➖➖➖",
            f"⚙️ <b>التشغيل:</b> {health}",
        ]
        if sched:
            sc = sched.status()
            age = self.stats.get("last_round") or 0
            age_txt = f"قبل {(time.time() - age) / 60:.0f} دقيقة" if age else "لا دورة بعد"
            rows.append(f"   آخر دورة {age_txt} · القادمة {sc.get('next_utc', '—')} UTC")
        if dog:
            ds = dog.status()
            rows.append(f"🫀 المراقب: {ds['checks']} فحصاً · "
                        f"تدخّلات {sum(ds['revived'].values())}")
        if out:
            os_ = out.status()
            rows.append(f"🎯 مراقب النتائج: {os_['closed']} صفقة أُعلنت · "
                        f"فحص كل {os_['interval']}ث")

        rows += ["➖➖➖➖➖➖➖➖", "📊 <b>الأداء:</b>"]
        rows.append(f"   دورات {st['rounds']} · صفقات {st['trades']} · "
                    f"امتناع {st['no_trades']} · فشل {st['failed']}")
        if tr["total"] or tr["open"]:
            rows.append(f"🏁 مغلقة {tr['total']} · نجاح {tr['win_rate']}% · "
                        f"مجموع {tr['r_sum']:+.2f}R · توقّع {tr['expectancy']:+.2f}R"
                        + (f" · مفتوحة {tr['open']}" if tr["open"] else ""))
        else:
            rows.append("🏁 لا صفقات مغلقة بعد")

        rows += ["➖➖➖➖➖➖➖➖", "🧠 <b>التعلّم:</b>"]
        members = [(r, m) for r, m in self.evolver.members.items() if m.trades > 0]
        if members:
            for r, m in members:
                rows.append(f"   {r}: {m.trades} صفقة · نجاح {m.win_rate:.0f}% · "
                            f"إصدار v{m.version}")
        else:
            rows.append("   لا دروس بعد (تبدأ بعد ٣ صفقات لكل عضو)")
        rows.append(f"⚖️ الأوزان: {self.evolver.weights_line()}")

        rows += ["➖➖➖➖➖➖➖➖",
                 "💡 <code>/results</code> السجل · <code>/learn</code> الدروس · "
                 "<code>/verify</code> الفحص"]
        return "\n".join(rows)

    async def self_check(self, chat_id: str | None = None) -> str:
        rows = ["🔍 <b>فحص جاهزية مكتب الذهب</b>", "➖➖➖➖➖➖➖➖"]
        missing = self.cfg.missing_tokens
        rows.append(("✅" if not missing else "❌") + " التوكنات: "
                    + ("الستة مضبوطة" if not missing else f"ناقص: {', '.join(missing)}"))
        _llm_msg = f"🧠 النموذج: {self.cfg.llm_provider_label}"
        try:
            _st = self.llm.status()
            _n = len(_st.get("providers", []))
            if _n <= 1:
                _llm_msg += "\n⚠️ مزوّد واحد فقط — عند انقطاعه يعمل الفريق "\
                            "بالإشارة الحتمية (بلا شرح نصي). أضف GROQ_API_KEY "\
                            "أو GEMINI_API_KEY لتحسين الاستمرارية."
        except Exception:  # noqa: BLE001
            pass
        rows.append(_llm_msg)

        # بيانات السوق — الفحص الأهم
        try:
            snap = await self.feed.snapshot(force=True)
            rows.append(f"✅ بيانات الذهب: {snap.source} · {snap.price:,.2f} · "
                        f"سبريد {snap.spread:.2f}$ · ATR {snap.atr_5m:.2f}$")
        except Exception as exc:  # noqa: BLE001
            rows.append(f"❌ تعذّر جلب بيانات الذهب: {str(exc)[:120]}")

        target = chat_id or await self.resolve_chat_id()
        if not target:
            rows.append("⚠️ المجموعة غير مربوطة — أضف المدير للمجموعة")
        elif self.tg:
            try:
                chat = await self.tg.get_chat(target)
                rows.append(f"✅ المجموعة: «{chat.get('title', '—')}» "
                            f"(<code>{target}</code>)")
            except Exception as exc:  # noqa: BLE001
                rows.append(f"❌ تعذّر الوصول للمجموعة: {str(exc)[:100]}")
        running = sum(1 for w in self.workers.values() if getattr(w, "_running", False))
        rows.append(f"{'✅' if running == 5 else '⚠️'} المحللون العاملون: {running}/5")
        rows.append(f"📊 دورات: {self.stats['rounds']} · صفقات: {self.stats['trades']} "
                    f"· امتناع: {self.stats['no_trades']} · فشل: {self.stats['failed']}")
        # آخر دورة: متى؟ (أهم سطر لتشخيص «الفريق متوقف»)
        last = self.stats.get("last_round") or 0
        if last:
            age_min = (time.time() - last) / 60
            rows.append(("✅" if age_min < 75 else "⚠️")
                        + f" آخر دورة قبل {age_min:.0f} دقيقة")
        else:
            rows.append("⚠️ لم تُنفّذ أي دورة بعد")
        sched = getattr(self, "_scheduler", None)
        if sched is not None:
            st = sched.status()
            rows.append(("✅" if st["running"] else "❌")
                        + f" المجدول: {'يعمل' if st['running'] else 'متوقف'}"
                        + f" · القادم {st.get('next_utc', '—')} UTC")
        dog = getattr(self, "watchdog", None)
        if dog is not None:
            st = dog.status()
            rows.append(f"🫀 المراقب الذاتي: {st['checks']} فحصاً · "
                        f"تدخّلات: س {st['revived']['scheduler']} · "
                        f"ن {st['revived']['outcomes']} · "
                        f"ش {st['revived']['live']} · "
                        f"د {st['revived']['cycle']}")
        rows.append(f"⚖️ أوزان المحللين: {self.evolver.weights_line()}")
        lv = getattr(self, "live", None)
        if lv is not None:
            st = lv.status()
            rows.append(f"📈 الشارت الحي: {st['updates']} تحديثاً"
                        f"{' (معلّق — السوق مغلق)' if st['paused'] else ''}")
        return "\n".join(rows)

    def roster(self) -> list[dict[str, Any]]:
        return [
            {"key": a.key, "name": a.name_ar, "title": a.title_ar,
             "emoji": a.emoji, "strategy": a.strategy_ar,
             "avatar": a.avatar}
            for a in DEBATE_ORDER
        ]

    async def cancel(self, debate_id: str) -> bool:  # توافق مع الأوامر القديمة
        return False
