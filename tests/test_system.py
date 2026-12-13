"""
اختبارات النظام — تشغيل:  pytest -q
لا تحتاج Redis ولا مفاتيح API (تستخدم InMemoryStore + الوضع التجريبي).
"""
import asyncio
import pytest

from orchestrator.agent_worker import AgentWorker, tally_votes
from orchestrator.config import Settings
from orchestrator.llm import LLMClient, demo_output, parse_agent_output
from orchestrator.manager import Manager
from orchestrator.models import Debate, DebateMessage, MessageType, VoteRecord, VoteResult
from orchestrator.roles import AGENTS_BY_KEY, DEBATE_ORDER
from orchestrator.store import InMemoryStore, build_store


def cfg(**kw) -> Settings:
    base = dict(openai_api_key="", keyless_llm=False,
                redis_url="redis://127.0.0.1:1/0",
                debate_timeout=20, max_rounds=2)
    base.update(kw)
    return Settings(**base)


async def make_system(c: Settings | None = None):
    c = c or cfg()
    store = await build_store(c)
    assert isinstance(store, InMemoryStore)   # لا Redis في الاختبار
    llm = LLMClient(c)
    workers = {
        a.key: AgentWorker(a, store, telegram=None, llm=llm, cfg=c)
        for a in DEBATE_ORDER
    }
    for w in workers.values():
        await w.start()
    mgr = Manager(store, workers, telegram=None, llm=llm, cfg=c)
    return store, llm, workers, mgr


@pytest.mark.asyncio
async def test_agent_order_is_strategic_pipeline():
    assert [a.key for a in DEBATE_ORDER] == [
        "strategist", "content", "tech", "marketer", "finance"
    ]


@pytest.mark.asyncio
async def test_full_debate_completes_with_all_agents():
    store, llm, workers, mgr = await make_system()
    debate = await mgr.start_debate("الربح من التسويق بالعمولة في 2026", background=True)
    done = await mgr.wait(debate.id, timeout=30)
    assert done is not None
    assert done.status == "completed"
    keys = {c.agent_key for c in done.contributions}
    assert keys == set(AGENTS_BY_KEY.keys())
    assert done.vote_result is not None
    assert done.summary and done.verdict
    for w in workers.values():
        await w.stop()
    await llm.close()


@pytest.mark.asyncio
async def test_conflict_triggers_second_round():
    store, llm, workers, mgr = await make_system(cfg(max_rounds=2))
    debate = await mgr.start_debate("موضوع فيه اختلاف", background=True)
    done = await mgr.wait(debate.id, timeout=30)
    assert done.round == 2
    assert any(c.round == 2 for c in done.contributions)
    # الجولة الثانية تبنى على بيانات الجولة الأولى
    r2 = [c for c in done.contributions if c.round == 2]
    assert len(r2) == 5
    for w in workers.values():
        await w.stop()
    await llm.close()


def test_vote_tally_majority_and_tie():
    yes = [VoteRecord(voter=f"a{i}", choice="yes") for i in range(3)]
    no = [VoteRecord(voter=f"b{i}", choice="no") for i in range(2)]
    assert VoteResult.tally(yes + no, 0.5).passed is True
    tie = yes[:2] + no[:2]
    assert VoteResult.tally(tie, 0.5).passed is False      # تعادل لا يُمرّر
    abst = yes[:1] + [VoteRecord(voter="z", choice="abstain")]
    r = VoteResult.tally(abst, 0.5)
    assert r.passed and r.abstain == 1
    assert VoteResult.tally([], 0.5).passed is False


def test_parse_agent_output_handles_messy_json():
    raw = '```json\n{"headline":"عنوان","points":["أ","ب"],"metrics":[{"name":"n","value":"1"}],"stance":"موافق","confidence":"77"}\n```'
    out = parse_agent_output(raw)
    assert out.headline == "عنوان" and out.confidence == 77
    assert out.metrics[0].value == "1"


def test_demo_output_fills_topic():
    for a in DEBATE_ORDER:
        out = demo_output(a, "الربح من اليوتيوب")
        assert out.points and out.headline
        assert "الربح من اليوتيوب" in out.as_text()


@pytest.mark.asyncio
async def test_queue_message_dedup():
    store = InMemoryStore()
    msg = DebateMessage(debate_id="d1", sender="manager", msg_type=MessageType.TASK)
    assert await store.mark_seen(msg.id) is True
    assert await store.mark_seen(msg.id) is False


@pytest.mark.asyncio
async def test_votes_persisted_per_debate():
    store = InMemoryStore()
    await store.add_vote("d1", VoteRecord(voter="strategist", choice="yes"))
    await store.add_vote("d1", VoteRecord(voter="strategist", choice="no"))  # يستبدل
    votes = await store.get_votes("d1")
    assert len(votes) == 1 and votes[0].choice == "no"
    assert (await tally_votes(store, "d1")).yes == 0
