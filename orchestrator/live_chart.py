"""
الشارت الحي — رسالة واحدة في المجموعة تتحدّث في مكانها.

الفكرة: لا نرسل صورة جديدة كل مرة (وهذا كان الخطأ). بل نُنشئ رسالة واحدة
مرة واحدة، نثبّتها أعلى المجموعة، ثم نستبدل صورتها كل `LIVE_CHART_INTERVAL`
ثانية بـ editMessageMedia — فلا رسالة جديدة، ولا إزعاج، والرسالة المثبّتة
تبقى في مكانها وتُظهر آخر سعرٍ فعلي.

المزايا:
  • الشارت يُظهر آخر 110 شموع من الفريم المختار + آخر سعر + التغيّر.
  • أزرار: فتح الشارت الحي على TradingView (XAUUSD) · تغيير الفريم · تحديث.
  • يتوقّف تلقائياً خارج ساعات السوق ويقول ذلك صراحةً بدل عرض بيانات جامدة.
  • يتحمّل فشل الشبكة: يعيد المحاولة في الدورة التالية بلا انهيار.
"""
from __future__ import annotations

import asyncio
import logging
import time

import httpx

from .chart import render_chart
from .config import Settings
from .market import MarketSnapshot, _swissquote_xau, _tradingview_xau
from .telegram_client import TelegramBot, TelegramError

log = logging.getLogger("live")

TV_URL = "https://www.tradingview.com/chart/?symbol=OANDA%3AXAUUSD"
TV_URL_TF = TV_URL + "&interval={}"

# أسواق الذهب: من الأحد 23:00 UTC إلى الجمعة 22:00 UTC تقريباً
def market_open(ts: float | None = None) -> bool:
    t = time.gmtime(ts or time.time())
    wd, hour = t.tm_wday, t.tm_hour          # 0=الاثنين … 6=الأحد
    if wd == 5:                               # السبت
        return False
    if wd == 6 and hour < 22:                 # الأحد قبل الافتتاح (22:00 UTC)
        return False
    if wd == 4 and hour >= 22:                # الجمعة بعد الإغلاق
        return False
    return True


class LiveChart:
    """شارت حي واحد لكل مجموعة، يتحدّث في مكانه."""

    def __init__(self, manager, cfg: Settings):
        self.manager = manager
        self.cfg = cfg
        self.tg: TelegramBot | None = manager.tg
        self.interval = max(30, int(cfg.live_chart_interval))
        self.enabled = cfg.live_chart
        self._task: asyncio.Task | None = None
        self._running = False
        self.message_id: int | None = None
        self.chat_id: str = ""
        self.timeframe: str = "5m"
        self.updates = 0
        self.failures = 0
        self.last_update = 0.0
        self.paused = False

    # ══════════════════════════════════════════════════════════════
    #  دورة الحياة
    # ══════════════════════════════════════════════════════════════
    async def start(self) -> None:
        if self._running or not self.enabled or not self.tg:
            if not self.enabled:
                log.info("⏸️ الشارت الحي معطّل (LIVE_CHART=false)")
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="live-chart")
        log.info("📈 الشارت الحي بدأ — تحديث كل %d ثانية", self.interval)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(40)          # ننتظر استقرار الإقلاع
        while self._running:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.failures += 1
                log.warning("تعذّر تحديث الشارت الحي (%d): %s",
                            self.failures, str(exc)[:140])
            await asyncio.sleep(self.interval)

    # ══════════════════════════════════════════════════════════════
    #  تحديث واحد
    # ══════════════════════════════════════════════════════════════
    async def tick(self, force: bool = False) -> bool:
        chat = self.chat_id or await self.manager.resolve_chat_id()
        if not chat or not self.tg:
            return False
        self.chat_id = chat

        open_now = market_open()
        if not open_now and not force:
            if not self.paused:
                self.paused = True
                await self._post_closed(chat)
            return False
        self.paused = False

        snap = await self.manager.feed.snapshot(force=True)
        png, caption, buttons = await self._render(snap)

        # إن لم توجد رسالة بعد: أنشئها وثبّتها (مرة واحدة فقط)
        if not self.message_id:
            saved = await self.manager.store.get_binding(f"live_chart:{chat}")
            if saved:
                self.message_id = int(saved)
            else:
                r = await self.tg.send_photo(chat, png, caption, buttons=buttons)
                self.message_id = (r or {}).get("message_id")
                await self.manager.store.set_binding(
                    f"live_chart:{chat}", str(self.message_id or ""))
                if self.message_id and self.cfg.pin_trade:
                    try:
                        await self.tg.pin_chat_message(chat, self.message_id,
                                                       notify=False)
                    except TelegramError as exc:
                        log.warning("تعذّر تثبيت الشارت الحي: %s", str(exc)[:90])
                log.info("📈 أُنشئت رسالة الشارت الحي: %s", self.message_id)
                self.updates += 1
                self.last_update = time.time()
                return True

        # تحديث في المكان
        try:
            await self.tg.edit_photo(chat, self.message_id, png, caption,
                                     buttons=buttons)
            self.updates += 1
            self.last_update = time.time()
            return True
        except TelegramError as exc:
            msg = str(exc)
            if "message is not modified" in msg:
                return True
            if "message to edit not found" in msg or "MESSAGE_ID_INVALID" in msg:
                log.warning("رسالة الشارت الحي مفقودة — إنشاء رسالة جديدة")
                self.message_id = None
                await self.manager.store.set_binding(f"live_chart:{chat}", "")
                return await self.tick(force=True)
            raise

    # ══════════════════════════════════════════════════════════════
    #  سعر اللحظة — رد فوري بلا رسم (ثانية واحدة)
    # ══════════════════════════════════════════════════════════════
    async def now_price(self, reply=True) -> str:
        try:
            async with httpx.AsyncClient(timeout=6, headers={
                    "User-Agent": "Mozilla/5.0 (compatible; GoldDesk/3.0)"}) as c:
                sq = await _swissquote_xau(c)
                tv = await _tradingview_xau(c)
            px = (sq[0] + sq[1]) / 2 if sq else (tv or {}).get("close")
            spread = (sq[2] if sq else 0.0)
        except Exception:  # noqa: BLE001
            snap = await self.manager.feed.snapshot()
            px, spread = snap.price, snap.spread
            sq = None
        if not px:
            return "تعذّر جلب السعر اللحظي — سأعيد المحاولة."
        stamp = time.strftime("%H:%M:%S", time.gmtime())
        src = "Swissquote" if sq else "TradingView"
        txt = (f"💹 <b>XAUUSD الآن</b> · <b>{px:,.2f}</b>"
               f"{f' · سبريد {spread:.2f}$' if spread else ''}\n"
               f"🕐 {stamp} UTC · {src}")
        if reply and self.chat_id and self.tg:
            try:
                await self.tg.send_message(self.chat_id, txt)
            except TelegramError:
                pass
        return txt

    # ══════════════════════════════════════════════════════════════
    #  الرسم والنص
    # ══════════════════════════════════════════════════════════════
    async def _render(self, snap: MarketSnapshot) -> tuple[bytes, str, list]:
        tf = self.timeframe if self.timeframe in ("1m", "5m", "15m") else "5m"
        series = snap.series_for(tf)
        png = await asyncio.to_thread(
            render_chart, series, timeframe=tf, source=snap.source,
            zones={"supply": snap.swing_highs, "demand": snap.swing_lows,
                   "vwap": snap.vwap},
            title_ar="شارت حي — تحديث تلقائي", price=snap.price,
        )
        caption = self._caption(snap, tf, series)
        buttons = [
            [{"text": "🔴 الشارت الحي (TradingView)", "url": TV_URL_TF.format(
                {"1m": "1", "5m": "5", "15m": "15"}[tf])}],
            [{"text": ("• 1د" if tf == "1m" else "1د"), "callback_data": "chart:1m"},
             {"text": ("• 5د" if tf == "5m" else "5د"), "callback_data": "chart:5m"},
             {"text": ("• 15د" if tf == "15m" else "15د"), "callback_data": "chart:15m"},
             {"text": "💹 سعر اللحظة", "callback_data": "btn:price"},
             {"text": "🔁 تحديث", "callback_data": "chart:refresh"}],
        ]
        return png, caption, buttons

    def _caption(self, snap: MarketSnapshot, tf: str, series) -> str:
        change = 0.0
        if len(series) >= 2:
            change = series[-1].c - series[0].c
        arrow = "🟢" if change >= 0 else "🔴"
        dec = self.manager.history[-1] if self.manager.history else None
        if dec:
            if dec.trade:
                d_txt = (f"{'🟢 شراء' if dec.direction == 'BUY' else '🔴 بيع'} · "
                         f"دخول {dec.entry:,.2f} · وقف {dec.sl:,.2f} · "
                         f"هدف {dec.tp1:,.2f}")
            else:
                d_txt = "🚫 لا تداول — " + dec.reason[:90]
        else:
            d_txt = "لم تصدر دورة بعد"

        stamp = time.strftime("%H:%M:%S", time.gmtime())
        return (
            f"📈 <b>XAUUSD · شارت حي ({tf})</b> — {arrow} <b>{snap.price:,.2f}</b>\n"
            f"تغيّر الفريم: <b>{change:+.2f}$</b> · سبريد <b>{snap.spread:.2f}$</b> "
            f"· ATR <b>{snap.atr_5m:.2f}$</b> · RSI <b>{snap.rsi_5m:.0f}</b>\n"
            f"بنية: {snap.structure()} · 1H: {snap.trend_1h} · {snap.session}\n"
            f"➖➖➖➖➖➖➖➖\n"
            f"<b>آخر قرار:</b> {d_txt}\n"
            f"🕐 <b>{stamp} UTC</b> · تحديث تلقائي كل {self.interval}ث "
            f"(#{self.updates + 1})\n"
            f"<i>السعر: {snap.quote_source or snap.source} · شموع: {snap.source}</i>"
        )

    async def _post_closed(self, chat: str) -> None:
        if not self.tg:
            return
        text = (
            "🌙 <b>السوق مغلق</b> — لا تداول على الذهب الآن (السبت/الأحد).\n"
            "الشارت الحي سيعود تلقائياً عند افتتاح السوق، والدورات الساعية تُستأنف."
        )
        if self.message_id:
            try:
                await self.tg.edit_caption(chat, self.message_id, text,
                                           buttons=[[{"text": "🔴 الشارت الحي",
                                                      "url": TV_URL}]])
                return
            except TelegramError:
                pass
        await self.tg.send_message(chat, text)

    # ══════════════════════════════════════════════════════════════
    #  التحكم من الأزرار
    # ══════════════════════════════════════════════════════════════
    async def set_timeframe(self, tf: str) -> bool:
        if tf not in ("1m", "5m", "15m"):
            return False
        self.timeframe = tf
        return await self.tick(force=True)

    def status(self) -> dict:
        return {"enabled": self.enabled, "running": self._running,
                "message_id": self.message_id, "interval": self.interval,
                "updates": self.updates, "failures": self.failures,
                "timeframe": self.timeframe, "paused": self.paused,
                "last": (time.strftime("%H:%M:%S", time.gmtime(self.last_update))
                         if self.last_update else "—")}
