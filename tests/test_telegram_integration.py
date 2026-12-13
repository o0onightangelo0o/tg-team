"""
اختبار تكامل مع Telegram محلي وهمي (Fake Telegram API).

يحاكي: getMe · getChat · getChatMember · deleteWebhook · getUpdates · sendMessage
ويشغّل LongPoller الحقيقي + handle_update الحقيقي + Manager + الوكلاء.
الهدف: إثبات مسار 24/7 (استقصاء → أمر → نقاش → ردود) بدون شبكة أو توكنات.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx
import pytest

from orchestrator.agent_worker import AgentWorker
from orchestrator.config import Settings
from orchestrator.llm import LLMClient
from orchestrator.manager import Manager
from orchestrator.poller import LongPoller
from orchestrator.roles import AGENTS_BY_KEY, DEBATE_ORDER
from orchestrator.store import InMemoryStore
from orchestrator.telegram_client import TelegramBot

CHAT_ID = "-100999"
MANAGER_ID = 111


class FakeTelegram:
    """خادم تيليجرام وهمي: يستهلك تحديثات جاهزة ويسجّل الرسائل الصادرة."""

    def __init__(self, updates: list[dict]):
        self.updates = updates
        self.sent: list[dict] = []
        self._served = False
        self.user_ids = {"manager": MANAGER_ID}
        self._n = 200
        self.webhook_deleted: list[str] = []

    def _bot_key(self, token: str) -> str:
        for k in ("manager", *AGENTS_BY_KEY.keys()):
            if token == f"TOK-{k}":
                return k
        return "unknown"

    async def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path  # /bot<token>/<method>
        m = re.match(r"^/bot([^/]+)/(\w+)$", path)
        assert m, path
        token, method = m.group(1), m.group(2)
        key = self._bot_key(token)
        payload = json.loads(request.content or b"{}")

        def ok(result: Any) -> httpx.Response:
            return httpx.Response(200, json={"ok": True, "result": result})

        if method == "getMe":
            return ok({"id": self.user_ids.get(key, self._n + hash(key) % 500),
                       "username": f"{key}_bot", "is_bot": True})
        if method == "deleteWebhook":
            self.webhook_deleted.append(key)
            return ok(True)
        if method == "getChat":
            return ok({"id": CHAT_ID, "title": "مجموعة النقاش", "type": "supergroup"})
        if method == "getChatMember":
            return ok({"status": "administrator" if key == "manager" else "member"})
        if method == "sendMessage":
            self.sent.append({"bot": key, "chat_id": payload.get("chat_id"),
                              "text": payload.get("text", "")})
            return ok({"message_id": 1})
        if method == "getUpdates":
            if self._served:
                await asyncio.sleep(0.05)
                return ok([])
            self._served = True
            return ok(self.updates)
        if method == "setMyCommands":
            return ok(True)
        return ok(True)

    def texts_from(self, key: str) -> list[str]:
        return [s["text"] for s in self.sent if s["bot"] == key]


def settings(**kw) -> Settings:
    base = dict(openai_api_key="", keyless_llm=False,
                redis_url="redis://127.0.0.1:1/0",
                manager_token="TOK-manager", strategist_token="TOK-strategist",
                content_token="TOK-content", tech_token="TOK-tech",
                marketer_token="TOK-marketer", finance_token="TOK-finance",
                debate_chat_id=CHAT_ID, update_mode="polling", max_rounds=1,
                broadcast_to_group=True, debate_timeout=20, poll_timeout=1,
                log_file="")
    base.update(kw)
    return Settings(**base)


def update(text: str, chat_type: str = "supergroup", user: int = 555) -> dict:
    return {
        "update_id": 1000 + abs(hash(text)) % 1000,
        "message": {
            "message_id": 5,
            "from": {"id": user, "first_name": "مستخدم"},
            "chat": {"id": int(CHAT_ID), "type": chat_type, "title": "مجموعة"},
            "text": text,
        },
    }


@pytest.fixture
async def fake(monkeypatch):
    ft = FakeTelegram([update("/id")])
    transport = httpx.MockTransport(ft.handler)
    real_init = httpx.AsyncClient.__init__

    def patched(self, *a, **kw):
        kw["transport"] = transport
        real_init(self, *a, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched)
    return ft


async def build(cfg: Settings):
    store = InMemoryStore()
    llm = LLMClient(cfg)
    workers = {a.key: AgentWorker(a, store, telegram=None, llm=llm, cfg=cfg)
               for a in DEBATE_ORDER}
    for w in workers.values():
        await w.start()
    mgr = Manager(store, workers,
                  telegram=TelegramBot("manager", cfg.manager_token), llm=llm, cfg=cfg)
    return store, llm, workers, mgr


async def test_long_poller_answers_id_command(fake):
    cfg = settings()
    store, llm, workers, mgr = await build(cfg)
    poller = LongPoller("manager", TelegramBot("manager", cfg.manager_token), mgr, cfg)
    await poller.start()
    await asyncio.sleep(1.0)
    await poller.stop()

    assert poller.status()["running"] is False
    assert poller.polls >= 1
    # أُلغي الـwebhook قبل الاستقصاء (شرط تيليجرام)
    assert "manager" in fake.webhook_deleted
    assert any(CHAT_ID in t for t in fake.texts_from("manager"))
    for w in workers.values():
        await w.stop()
    await llm.close()


async def test_idea_command_runs_full_debate_and_posts_to_group(fake):
    fake.updates = [update("/idea الربح من التسويق بالعمولة في 2026")]
    cfg = settings()
    store, llm, workers, mgr = await build(cfg)
    poller = LongPoller("manager", TelegramBot("manager", cfg.manager_token), mgr, cfg)
    await poller.start()

    # انتظر ظهور النقاش ثم اكتماله
    debate = None
    for _ in range(100):
        await asyncio.sleep(0.1)
        debates = await store.list_debates(limit=1)
        if debates and debates[0].status == "completed":
            debate = debates[0]
            break
    await poller.stop()
    for w in workers.values():
        await w.stop()
    await llm.close()

    assert debate is not None, "لم يكتمل النقاش عبر مسار الاستقصاء"
    assert len(debate.contributions) == 5
    assert debate.vote_result is not None and debate.summary
    # المدير ردّ في المجموعة ووجّه النقاش
    mgr_texts = "\n".join(fake.texts_from("manager"))
    assert "موضوع النقاش" in mgr_texts and "القرار النهائي" in mgr_texts


async def test_member_bot_ignores_group_messages(fake):
    """بوت عضو لا يرد على رسائل المجموعة (منع تكرار الردود)."""
    from orchestrator.webhook import handle_update
    cfg = settings()
    store, llm, workers, mgr = await build(cfg)
    await handle_update(mgr, "content", update("مرحبا بالجميع"))
    await handle_update(mgr, "strategist", update("/idea موضوع"))
    await asyncio.sleep(0.3)
    assert fake.texts_from("content") == []
    assert fake.texts_from("strategist") == []
    assert await store.list_debates() == []
    for w in workers.values():
        await w.stop()
    await llm.close()


async def test_private_chat_member_bot_introduces_itself(fake):
    from orchestrator.webhook import handle_update
    cfg = settings()
    store, llm, workers, mgr = await build(cfg)
    await handle_update(mgr, "finance", update("/start", chat_type="private"))
    texts = fake.texts_from("manager")  # help_bot = توكن المدير
    assert any("المحاسب المالي" in t for t in texts)
    for w in workers.values():
        await w.stop()
    await llm.close()


async def test_auto_bind_when_manager_added_to_group(fake):
    """إضافة المدير للمجموعة تربطه تلقائياً وترسل رسالة ترحيب — بلا DEBATE_CHAT_ID."""
    from orchestrator.webhook import handle_update

    cfg = settings(debate_chat_id="")          # لا معرّف مضبوط مسبقاً
    store, llm, workers, mgr = await build(cfg)
    added = {
        "update_id": 77,
        "my_chat_member": {
            "chat": {"id": int(CHAT_ID), "type": "supergroup", "title": "مجموعتي"},
            "new_chat_member": {"status": "member",
                                "user": {"id": MANAGER_ID, "is_bot": True}},
        },
    }
    await handle_update(mgr, "manager", added)
    await asyncio.sleep(0.2)

    assert await mgr.resolve_chat_id() == CHAT_ID
    assert any("تم ربط هذه المجموعة" in t for t in fake.texts_from("manager"))

    # نقاش يُطلق دون تمرير chat_id → يذهب للمجموعة المربوطة تلقائياً
    debate = await mgr.start_debate("موضوع بعد الربط التلقائي", background=True)
    await mgr.wait(debate.id, timeout=30)
    assert await store.get_debate(debate.id) is not None

    for w in workers.values():
        await w.stop()
    await llm.close()


async def test_auto_bind_on_first_group_message(fake):
    """حتى لو لم يصل حدث العضوية: أول رسالة في المجموعة تربطها."""
    from orchestrator.webhook import handle_update

    cfg = settings(debate_chat_id="")
    store, llm, workers, mgr = await build(cfg)
    await handle_update(mgr, "manager", update("/help"))
    await asyncio.sleep(0.2)
    assert await mgr.resolve_chat_id() == CHAT_ID
    for w in workers.values():
        await w.stop()
    await llm.close()
