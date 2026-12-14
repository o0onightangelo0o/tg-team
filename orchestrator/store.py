"""
الذاكرة المشتركة + نظام Queue + ناقل الرسائل (Message Bus).

المبدأ: البوتات لا تتصل ببعضها مباشرة. كلها تكتب وتقرأ من طبقة واحدة:

  ┌────────────┐   enqueue("manager")    ┌───────────────────────────┐
  │ Webhook     │ ──────────────────────► │ Redis                     │
  │ (FastAPI)   │                         │  • queue:<bot>  (List)    │
  └────────────┘                         │  • debate:<id>  (Hash)    │
                                         │  • debates      (Set)     │
  ┌────────────┐   BLMOVE/BRPOP          │  • bus:debate   (Pub/Sub) │
  │ Worker      │ ◄────────────────────── │  • seen:<msg_id> (dedup)  │
  │ (لكل بوت)   │ ──► publish(bus) ─────► │  • votes:<id>   (Hash)    │
  └────────────┘                         └───────────────────────────┘

- إذا لم يتوفر Redis، يعمل النظام تلقائياً بـ InMemoryStore (نفس الواجهة)
  حتى تستطيع تجربة كل المنطق محلياً دون تثبيت Redis.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from .config import Settings, settings as default_settings
from .models import Debate, DebateMessage, VoteRecord

log = logging.getLogger("store")

DEBATES_SET = "debates"
BUS_CHANNEL = "bus:debate"


def _debate_key(debate_id: str) -> str:
    return f"debate:{debate_id}"


def _queue_key(bot_key: str) -> str:
    return f"queue:{bot_key}"


def _votes_key(debate_id: str) -> str:
    return f"votes:{debate_id}"


class Store(ABC):
    """الواجهة الموحدة لطبقة التخزين — Redis أو ذاكرة داخلية."""

    # ── حالة النقاش ────────────────────────────────────────────────
    @abstractmethod
    async def save_debate(self, debate: Debate) -> None: ...

    @abstractmethod
    async def get_debate(self, debate_id: str) -> Debate | None: ...

    @abstractmethod
    async def list_debates(self, limit: int = 20) -> list[Debate]: ...

    @abstractmethod
    async def update_debate_fields(self, debate_id: str, **fields: Any) -> None: ...

    # ── التصويت ───────────────────────────────────────────────────
    @abstractmethod
    async def add_vote(self, debate_id: str, vote: VoteRecord) -> None: ...

    @abstractmethod
    async def get_votes(self, debate_id: str) -> list[VoteRecord]: ...

    # ── Queue ─────────────────────────────────────────────────────
    @abstractmethod
    async def enqueue(self, bot_key: str, message: DebateMessage) -> None: ...

    @abstractmethod
    async def dequeue(self, bot_key: str, timeout: int = 5) -> DebateMessage | None: ...

    @abstractmethod
    async def queue_depth(self) -> dict[str, int]: ...

    # ── Pub/Sub ───────────────────────────────────────────────────
    @abstractmethod
    async def publish(self, message: DebateMessage) -> None: ...

    @abstractmethod
    def subscribe(self, bot_key: str) -> AsyncIterator[DebateMessage]: ...

    # ── إعدادات الربط (kv بسيط) ────────────────────────────────────
    @abstractmethod
    async def set_binding(self, key: str, value: str) -> None: ...

    @abstractmethod
    async def get_binding(self, key: str) -> str | None: ...

    # ── مفاتيح موزّعة (للنسخ المتعددة) ────────────────────────────
    async def acquire_lock(self, key: str, ttl: int = 60) -> bool:
        """قفل موزّع — يضمن نسخة واحدة فقط تستقبل التحديثات."""
        return True

    async def publish_event(self, channel: str, data: dict) -> None:
        """بث حدث بسيط بين النسخ (مثل «نقاش مكتمل»)."""
        return None

    async def set_offset(self, key: str, value: int) -> None:
        return None

    async def get_offset(self, key: str) -> int | None:
        return None

    # ── Dedup (منع معالجة نفس الرسالة مرتين) ──────────────────────
    @abstractmethod
    async def mark_seen(self, msg_id: str, ttl: int = 3600) -> bool:
        """يعيد True إذا كانت الرسالة جديدة، False إذا سُبقت معالجتها."""

    # ── حالة دائمة (تعلّم/صفقات) ─────────────────────────────────
    async def save_state(self, name: str, payload: list | dict) -> None:
        """يحفظ حالة JSON باسم منطقي — تبقى بعد إعادة التشغيل."""
        return None

    async def load_state(self, name: str) -> list | dict | None:
        return None

    def schedule_state(self, name: str, payload: list | dict) -> None:
        """حفظ غير متزامن من كود متزامن (يُستدعى من داخل الحفظ المحلي)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self.save_state(name, payload))

    async def close(self) -> None:  # pragma: no cover
        return None


# ══════════════════════════════════════════════════════════════════
#  تنفيذ Redis
# ══════════════════════════════════════════════════════════════════
class RedisStore(Store):
    def __init__(self, url: str):
        import redis.asyncio as aioredis  # استيراد مؤجل

        self.redis = aioredis.from_url(url, decode_responses=True)
        self._pubsubs: dict[str, Any] = {}

    async def ping(self) -> bool:
        return bool(await self.redis.ping())

    # ── النقاش ─────────────────────────────────────────────────────
    async def save_debate(self, debate: Debate) -> None:
        await self.redis.set(_debate_key(debate.id), debate.model_dump_json())
        await self.redis.sadd(DEBATES_SET, debate.id)

    async def get_debate(self, debate_id: str) -> Debate | None:
        raw = await self.redis.get(_debate_key(debate_id))
        return Debate.model_validate_json(raw) if raw else None

    async def list_debates(self, limit: int = 20) -> list[Debate]:
        ids = await self.redis.smembers(DEBATES_SET)
        debates = [d for d in [await self.get_debate(i) for i in ids] if d]
        debates.sort(key=lambda d: d.created_at, reverse=True)
        return debates[:limit]

    async def update_debate_fields(self, debate_id: str, **fields: Any) -> None:
        debate = await self.get_debate(debate_id)
        if not debate:
            return
        for k, v in fields.items():
            setattr(debate, k, v)
        await self.save_debate(debate)

    # ── التصويت ────────────────────────────────────────────────────
    async def add_vote(self, debate_id: str, vote: VoteRecord) -> None:
        await self.redis.hset(_votes_key(debate_id), vote.voter, vote.model_dump_json())

    async def get_votes(self, debate_id: str) -> list[VoteRecord]:
        raw = await self.redis.hgetall(_votes_key(debate_id))
        return [VoteRecord.model_validate_json(v) for v in raw.values()]

    # ── Queue ─────────────────────────────────────────────────────
    async def enqueue(self, bot_key: str, message: DebateMessage) -> None:
        await self.redis.rpush(_queue_key(bot_key), message.model_dump_json())

    async def dequeue(self, bot_key: str, timeout: int = 5) -> DebateMessage | None:
        item = await self.redis.blpop([_queue_key(bot_key)], timeout=timeout)
        if not item:
            return None
        return DebateMessage.model_validate_json(item[1])

    async def queue_depth(self) -> dict[str, int]:
        keys = await self.redis.keys("queue:*")
        return {k.split(":", 1)[1]: await self.redis.llen(k) for k in keys}

    # ── Pub/Sub ───────────────────────────────────────────────────
    async def publish(self, message: DebateMessage) -> None:
        await self.redis.publish(BUS_CHANNEL, message.model_dump_json())

    async def subscribe(self, bot_key: str) -> AsyncIterator[DebateMessage]:  # type: ignore[override]
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(BUS_CHANNEL)
        self._pubsubs[bot_key] = pubsub
        try:
            async for raw in pubsub.listen():
                if raw.get("type") != "message":
                    continue
                yield DebateMessage.model_validate_json(raw["data"])
        finally:
            await pubsub.unsubscribe(BUS_CHANNEL)
            await pubsub.close()

    # ── مفاتيح موزّعة ─────────────────────────────────────────────
    async def acquire_lock(self, key: str, ttl: int = 60) -> bool:
        return bool(await self.redis.set(f"lock:{key}", "1", nx=True, ex=ttl))

    async def publish_event(self, channel: str, data: dict) -> None:
        await self.redis.publish(channel, json.dumps(data, ensure_ascii=False))

    async def set_offset(self, key: str, value: int) -> None:
        await self.redis.set(f"offset:{key}", value)

    async def get_offset(self, key: str) -> int | None:
        v = await self.redis.get(f"offset:{key}")
        return int(v) if v is not None else None

    # ── الربط ─────────────────────────────────────────────────────
    async def set_binding(self, key: str, value: str) -> None:
        await self.redis.set(f"bind:{key}", value)

    async def get_binding(self, key: str) -> str | None:
        return await self.redis.get(f"bind:{key}")

    # ── Dedup ─────────────────────────────────────────────────────
    async def mark_seen(self, msg_id: str, ttl: int = 3600) -> bool:
        return bool(await self.redis.set(f"seen:{msg_id}", "1", nx=True, ex=ttl))

    # ── حالة دائمة (تعلّم + صفقات) ────────────────────────────────
    async def save_state(self, name: str, payload: list | dict) -> None:
        await self.redis.set(f"gsk:state:{name}", json.dumps(payload, ensure_ascii=False))

    async def load_state(self, name: str) -> list | dict | None:
        raw = await self.redis.get(f"gsk:state:{name}")
        return json.loads(raw) if raw else None

    async def close(self) -> None:
        await self.redis.aclose()


# ══════════════════════════════════════════════════════════════════
#  تنفيذ الذاكرة الداخلية (للتجربة والاختبارات)
# ══════════════════════════════════════════════════════════════════
class InMemoryStore(Store):
    def __init__(self, queue_size: int = 50):
        self._debates: dict[str, Debate] = {}
        self._queues: dict[str, asyncio.Queue[DebateMessage]] = {}
        self._votes: dict[str, dict[str, VoteRecord]] = {}
        self._seen: dict[str, float] = {}
        self._subscribers: dict[str, list[asyncio.Queue[DebateMessage]]] = {}
        self._bindings: dict[str, str] = {}
        self._offsets: dict[str, int] = {}
        self.events: list[tuple[str, dict]] = []
        self._queue_size = queue_size
        self._lock = asyncio.Lock()

    async def ping(self) -> bool:
        return True

    async def save_debate(self, debate: Debate) -> None:
        self._debates[debate.id] = debate.model_copy(deep=True)

    async def get_debate(self, debate_id: str) -> Debate | None:
        d = self._debates.get(debate_id)
        return d.model_copy(deep=True) if d else None

    async def list_debates(self, limit: int = 20) -> list[Debate]:
        items = sorted(self._debates.values(), key=lambda d: d.created_at, reverse=True)
        return [d.model_copy(deep=True) for d in items[:limit]]

    async def update_debate_fields(self, debate_id: str, **fields: Any) -> None:
        d = self._debates.get(debate_id)
        if d:
            for k, v in fields.items():
                setattr(d, k, v)
            self._debates[debate_id] = d

    async def add_vote(self, debate_id: str, vote: VoteRecord) -> None:
        self._votes.setdefault(debate_id, {})[vote.voter] = vote

    async def get_votes(self, debate_id: str) -> list[VoteRecord]:
        return list(self._votes.get(debate_id, {}).values())

    async def enqueue(self, bot_key: str, message: DebateMessage) -> None:
        q = self._queues.setdefault(bot_key, asyncio.Queue(maxsize=self._queue_size))
        try:
            q.put_nowait(message)
        except asyncio.QueueFull:
            log.warning("قائمة %s ممتلئة — تم إسقاط أقدم رسالة", bot_key)
            _ = q.get_nowait()
            q.put_nowait(message)

    async def dequeue(self, bot_key: str, timeout: int = 5) -> DebateMessage | None:
        q = self._queues.setdefault(bot_key, asyncio.Queue(maxsize=self._queue_size))
        try:
            return await asyncio.wait_for(q.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def queue_depth(self) -> dict[str, int]:
        return {k: v.qsize() for k, v in self._queues.items()}

    async def publish(self, message: DebateMessage) -> None:
        for q in self._subscribers.values():
            for sub in q:
                if not sub.full():
                    sub.put_nowait(message)

    async def subscribe(self, bot_key: str) -> AsyncIterator[DebateMessage]:  # type: ignore[override]
        q: asyncio.Queue[DebateMessage] = asyncio.Queue()
        self._subscribers.setdefault(bot_key, []).append(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subscribers[bot_key].remove(q)

    # ── مفاتيح موزّعة ─────────────────────────────────────────────
    async def acquire_lock(self, key: str, ttl: int = 60) -> bool:
        return True   # نسخة واحدة داخل العملية — لا حاجة لقفل

    async def publish_event(self, channel: str, data: dict) -> None:
        self.events.append((channel, data))

    async def set_offset(self, key: str, value: int) -> None:
        self._offsets[key] = value

    async def get_offset(self, key: str) -> int | None:
        return self._offsets.get(key)

    # ── الربط ─────────────────────────────────────────────────────
    async def set_binding(self, key: str, value: str) -> None:
        self._bindings[key] = value

    async def get_binding(self, key: str) -> str | None:
        return self._bindings.get(key)

    async def mark_seen(self, msg_id: str, ttl: int = 3600) -> bool:
        now = time.time()
        expired = [k for k, t in self._seen.items() if now - t > ttl]
        for k in expired:
            self._seen.pop(k, None)
        if msg_id in self._seen:
            return False
        self._seen[msg_id] = now
        return True


# ══════════════════════════════════════════════════════════════════
#  المصنع
# ══════════════════════════════════════════════════════════════════
async def build_store(cfg: Settings | None = None) -> Store:
    cfg = cfg or default_settings
    try:
        store = RedisStore(cfg.redis_url)
        await store.ping()
        log.info("✅ متصل بـ Redis: %s", cfg.redis_url)
        return store
    except Exception as exc:  # noqa: BLE001
        if cfg.redis_required:
            raise RuntimeError(f"Redis مطلوب لكن الاتصال فشل: {exc}") from exc
        log.warning("⚠️ Redis غير متاح (%s) — التحويل إلى InMemoryStore", exc)
        return InMemoryStore(cfg.debate_queue_size)


@asynccontextmanager
async def store_context(cfg: Settings | None = None, store: Store | None = None):
    s = store or await build_store(cfg)
    try:
        yield s
    finally:
        await s.close()


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)
