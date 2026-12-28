"""이력서 조각 저장·검색·삭제를 실제 PostgreSQL(pgvector)에서 확인한다.

TEST_PGVECTOR_URL(없으면 DATABASE_URL)의 DB에 접속할 수 없으면 건너뛴다. 임시 스키마 안에서만 테이블을 만들고 지운다.
임베딩 모델만 가짜로 바꾼다.
"""
import importlib
import os
import sys
import uuid
from types import ModuleType

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings

STORE = "app.services.resume_vector_store"


class KeywordEmbedder:
    """단어마다 다른 축을 쓰는 가짜 임베더. 같은 단어가 있으면 가까워진다."""

    WORDS = ("Kafka", "Redis", "Docker")

    def embed(self, content: str) -> list[float]:
        vector = [0.0] * 768
        vector[-1] = 0.1
        for axis, word in enumerate(self.WORDS):
            if word in content:
                vector[axis] = 1.0
        return vector


@pytest.fixture
def store(monkeypatch):
    """다른 테스트가 넣은 mock 대신 진짜 모듈을 불러온다."""
    embedder = ModuleType("app.services.embedder")
    embedder.get_embedder = KeywordEmbedder
    monkeypatch.setitem(sys.modules, "app.services.embedder", embedder)
    for name in (STORE, "app.routers.resume"):
        # setitem으로 원래 값을 기억시켜 테스트가 끝나면 되돌린다
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
        del sys.modules[name]
    module = importlib.import_module(STORE)
    assert module.__file__.endswith("resume_vector_store.py")
    return module


@pytest_asyncio.fixture
async def db(store, monkeypatch):
    schema = f"test_{uuid.uuid4().hex}"
    engine = create_async_engine(
        os.environ.get("TEST_PGVECTOR_URL", settings.DATABASE_URL),
        poolclass=NullPool,
        connect_args={"timeout": 3, "server_settings": {"search_path": f"{schema},public"}},
    )
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public"))
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
    except Exception as e:
        await engine.dispose()
        pytest.skip(f"PostgreSQL(pgvector)에 접속할 수 없음: {type(e).__name__}")
    try:
        async with engine.begin() as conn:
            await store.create_resume_tables(conn)
        monkeypatch.setattr(
            store, "AsyncSessionLocal", async_sessionmaker(engine, class_=AsyncSession)
        )
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await engine.dispose()


@pytest_asyncio.fixture
async def client(store, db):
    app = FastAPI()
    app.include_router(importlib.import_module("app.routers.resume").router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def upload(client, document_id, content, user_id="1", doc_type="resume"):
    return await client.post(
        "/resume/documents/store",
        json={
            "user_id": user_id,
            "document_id": document_id,
            "text": content,
            "doc_type": doc_type,
        },
    )


async def contents(engine) -> list[str]:
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT content FROM resume_chunks"))
        return sorted(row.content for row in rows)


@pytest.mark.asyncio
class TestStore:
    async def test_portfolio_upload_keeps_resume(self, client, db):
        assert (await upload(client, 10, "이력서 Kafka")).status_code == 200
        response = await upload(client, 11, "포트폴리오 Redis", doc_type="portfolio")
        assert response.status_code == 200
        assert await contents(db) == ["이력서 Kafka", "포트폴리오 Redis"]

    async def test_second_portfolio_keeps_first(self, client, db):
        await upload(client, 11, "포트폴리오 하나", doc_type="portfolio")
        await upload(client, 12, "포트폴리오 둘", doc_type="portfolio")
        assert await contents(db) == ["포트폴리오 둘", "포트폴리오 하나"]

    async def test_same_document_is_replaced(self, client, db):
        await upload(client, 10, "가나다 " * 400)
        assert len(await contents(db)) > 1
        await upload(client, 10, "새 내용")
        assert await contents(db) == ["새 내용"]

    async def test_failed_upload_keeps_previous_chunks(self, client, db, store, monkeypatch):
        await upload(client, 10, "옛 내용")

        class BrokenEmbedder:
            def embed(self, content):
                raise RuntimeError("임베딩 실패")

        monkeypatch.setattr(store, "_embedder", BrokenEmbedder())
        assert (await upload(client, 10, "새 내용")).status_code == 500
        assert await contents(db) == ["옛 내용"]

    async def test_other_users_document_is_not_overwritten(self, client, db):
        await upload(client, 10, "1번 사용자 내용", user_id="1")
        assert (await upload(client, 10, "2번 사용자 내용", user_id="2")).status_code == 500
        assert await contents(db) == ["1번 사용자 내용"]

    async def test_document_id_is_required(self, client, db):
        response = await client.post(
            "/resume/documents/store", json={"user_id": "1", "text": "내용"}
        )
        assert response.status_code == 422
        assert await contents(db) == []


@pytest.mark.asyncio
class TestDelete:
    async def test_deletes_only_that_document(self, client, db):
        await upload(client, 10, "이력서")
        await upload(client, 11, "포트폴리오")
        response = await client.delete("/resume/documents/10", params={"user_id": "1"})
        assert response.status_code == 200
        assert await contents(db) == ["포트폴리오"]

    async def test_other_user_cannot_delete(self, client, db):
        await upload(client, 10, "이력서")
        await client.delete("/resume/documents/10", params={"user_id": "2"})
        assert await contents(db) == ["이력서"]

    async def test_repeated_delete_succeeds(self, client, db):
        for _ in range(2):
            response = await client.delete("/resume/documents/10", params={"user_id": "1"})
            assert response.status_code == 200


@pytest.mark.asyncio
class TestSearch:
    async def follow_up_context(self, store, monkeypatch, **fields):
        from app.schemas.follow_up import FollowUpRequest, QATurn
        from app.services import follow_up

        monkeypatch.setattr(follow_up, "query_resume", store.query_resume)
        request = FollowUpRequest(
            interview_type="technical",
            difficulty="middle",
            conversation=[QATurn(question="경험은?", answer="Kafka를 썼습니다.")],
            crawled_data={"jd": "공고"},
            **fields,
        )
        resume_context, _ = await follow_up._search_context(request)
        return resume_context

    async def test_follow_up_uses_only_selected_documents(self, client, store, monkeypatch):
        await upload(client, 10, "이력서 Redis")
        await upload(client, 11, "먼저 올린 포트폴리오 Docker")
        await upload(client, 12, "나중 포트폴리오 Kafka")
        context = await self.follow_up_context(
            store, monkeypatch, user_id=1, document_ids=[10, 11]
        )
        assert "이력서 Redis" in context
        assert "먼저 올린 포트폴리오 Docker" in context
        assert "나중 포트폴리오" not in context

    async def test_follow_up_without_documents_uses_no_resume(self, client, store, monkeypatch):
        await upload(client, 10, "이력서 Kafka")
        assert await self.follow_up_context(store, monkeypatch, user_id=1) == ""

    async def test_other_users_document_is_not_searched(self, client, store, monkeypatch):
        await upload(client, 10, "이력서 Kafka")
        context = await self.follow_up_context(
            store, monkeypatch, user_id=2, document_ids=[10]
        )
        assert context == ""

    async def test_closest_chunk_comes_first(self, client, store):
        await upload(client, 10, "Redis 경험")
        await upload(client, 11, "Kafka 경험")
        assert await store.query_resume("1", [10, 11], "Kafka", n_results=1) == "- Kafka 경험"

    async def test_candidate_search(self, client):
        await upload(client, 10, "Redis 경험", user_id="1")
        await upload(client, 20, "Kafka 경험", user_id="2")
        response = await client.get("/resume/search", params={"query": "Kafka"})
        assert response.status_code == 200
        assert [r["user_id"] for r in response.json()["results"]] == ["2", "1"]

    async def test_crawled_data_search(self, db, store):
        async with db.begin() as conn:
            await conn.execute(text(
                "CREATE TABLE job_descriptions "
                "(source TEXT, title TEXT, document TEXT, embedding vector(768))"
            ))
            for source, word in (("a", "Kafka"), ("a", "Redis"), ("b", "Kafka")):
                await conn.execute(
                    text(
                        "INSERT INTO job_descriptions VALUES "
                        "(:source, :title, :title, CAST(:embedding AS vector))"
                    ),
                    {
                        "source": source,
                        "title": f"{source} {word}",
                        "embedding": str(KeywordEmbedder().embed(word)),
                    },
                )
        result = await store.query_crawled_data("Kafka", ["a"], n_results=1)
        assert result == "- [a] a Kafka: a Kafka"
