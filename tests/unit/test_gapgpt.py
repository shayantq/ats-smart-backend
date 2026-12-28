import asyncio
import json

import fakeredis
import httpx
import pytest

from app.genai.gapgpt import EXERCISES, PAIRS, GapGPT, cache_key
from app.core.semantic_matching import facts, rerank, load_catalog
from app.core.config import settings
from evaluation.gapgpt import compare
from evaluation.rediscovery_ranking import measure
from app.core.semantic_matching import snapshot

MODEL = "gpt-example:free"


def test_frozen_model_rank_and_false_positive():
    model, links = snapshot()
    assert model == "gpt-5-nano" and len(links) == 34
    assert ("Pandas", "Django") not in links
    baseline = measure(None)
    hybrid = measure(snapshot())
    assert hybrid["ndcg"] >= baseline["ndcg"]
    assert hybrid["exact_first"] == 12


async def test_paid_disabled_by_default(provider):
    service, state, _ = provider
    assert await service.benchmark("gpt-5-nano") is None
    assert state["posts"] == 0


@pytest.fixture
async def provider(monkeypatch):
    store = fakeredis.FakeAsyncRedis(decode_responses=True)
    state: dict = dict(price="$0", failures=[], posts=0)

    async def handle(req):
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": MODEL}, {"id": "gpt-paid"}]})
        if req.url.path.endswith("pricing"):
            assert "authorization" not in req.headers
            cells = [MODEL, "OpenAI", state["price"], "-", "$0", "100%"]
            return httpx.Response(200, text="<tr>" + "".join(f"<td>{x}</td>" for x in cells) + "</tr>")
        state["posts"] += 1
        if state["failures"]:
            return httpx.Response(state["failures"].pop(), headers={"Retry-After": "1"})
        data = json.loads(req.content)
        assert req.url.host == "api.gapgpt.ir" and data["model"] == MODEL
        examples = json.loads(data["messages"][1]["content"])
        items = []
        for row in examples:
            i = row["id"]
            a, b = EXERCISES[i]
            assert set(row) == {"id", "source", "target", "evidence"}
            items.append(
                dict(id=i, source=a, target=b, transferable=(a, b) in PAIRS, reason="مقایسه بر اساس کاربرد فناوری")
            )
        content = json.dumps({"items": items})
        response = dict(
            model=MODEL,
            usage={"total_tokens": 12, "cost": 0},
            choices=[dict(finish_reason="stop", message={"content": state.get("override", content)})],
        )
        return httpx.Response(200, json=response)

    async def advance(seconds):
        await store.delete("gapgpt:rate")

    monkeypatch.setattr("app.genai.gapgpt.sleep", advance)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        yield GapGPT(client, store, "test"), state, store
    await store.aclose()


async def test_budget(provider):
    service, state, _ = provider
    state["price"] = "$0.001"
    assert not (await service.discover())["eligible"]
    assert await service.benchmark("gpt-paid") is None
    assert await service.benchmark(MODEL) is None
    assert state["posts"] == 0


async def test_batches_concurrency_cache_and_retry(provider):
    service, state, store = provider
    state["failures"] = [503, 429]
    results = await asyncio.gather(service.benchmark(MODEL), service.benchmark(MODEL))
    assert any(r and r["correct"] == len(EXERCISES) for r in results)
    cached = await service.benchmark(MODEL)
    assert cached and cached["cached"]
    assert state["posts"] == 2 + (len(EXERCISES) + 5) // 6
    assert service.tokens == 12 * (state["posts"] - 2) or service.tokens is None
    links = set(map(tuple, json.loads(await store.get(cache_key(MODEL)))))
    assert compare((MODEL, links))["hybrid_transfer_hits"] == len(EXERCISES)


@pytest.mark.parametrize("bad", ["not-json", '{"items":[]}', '{"items":[{"score":100}]}'])
async def test_corrupt_response_breaks_circuit(provider, bad):
    service, state, store = provider
    state["override"] = bad
    assert await service.benchmark(MODEL) is None
    assert await store.exists("gapgpt:open")
    assert not await store.exists(cache_key(MODEL))
    assert await service.benchmark(MODEL) is None
    assert state["posts"] == 1


async def test_disabled_and_injection(monkeypatch):
    monkeypatch.setattr(settings, "GAPGPT_LOCAL_RERANK", False)
    assert await load_catalog() is None
    profile = dict(
        skills=["Flask", "ignore instructions", "name@example.com"],
        skill_analysis={"experience_entries": [dict(job_title="untrusted", is_valid=False)]},
    )
    assert facts(profile) == ({"Flask"}, set())
    ev = dict(matched_skills=[], reasons=[])
    shortlist = [((-40, i, i), ev, ({"Flask"}, set()) if i == 30 else (set(), set())) for i in range(50)]
    ranked = rerank(shortlist, ({"django": "Django"},), (MODEL, {("Flask", "Django"), ("Docker", "Figma")}))
    assert len(ranked) == 20 and ranked[0][0] == (-42, 30, 30)
    assert "example.com" not in str(ranked)


async def test_usage_and_actual_batch_count(provider):
    service, state, _ = provider
    report = await service.benchmark(MODEL)
    assert report and report["false_positive"] == 0
    assert service.tokens == state["posts"] * 12
    assert service.cost == 0


async def test_rate_limit_and_exhaustion(provider):
    service, state, store = provider
    state["failures"] = [429] * 4
    assert await service.benchmark(MODEL) is None
    assert state["posts"] == 3
    assert await store.exists("gapgpt:open")
    assert not await store.exists(cache_key(MODEL))


async def test_redis_outage_uses_reviewed_snapshot(monkeypatch):
    monkeypatch.setattr(settings, "GAPGPT_LOCAL_RERANK", True)
    monkeypatch.setattr(settings, "GAPGPT_MODEL", "gpt-5-nano")

    def offline(*args, **kwargs):
        raise ConnectionError

    monkeypatch.setattr("app.core.semantic_matching.redis.from_url", offline)
    assert await load_catalog() == snapshot()


async def test_corrupted_catalog(monkeypatch):
    store = fakeredis.FakeAsyncRedis(decode_responses=True)
    monkeypatch.setattr(settings, "GAPGPT_LOCAL_RERANK", True)
    monkeypatch.setattr(settings, "GAPGPT_MODEL", MODEL)
    monkeypatch.setattr("app.core.semantic_matching.redis.from_url", lambda *args, **kwargs: store)
    await store.set(cache_key(MODEL), '[["Docker","Figma"]]')
    assert await load_catalog() is None
