from langchain.text_splitter import RecursiveCharacterTextSplitter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.database import AsyncSessionLocal
from app.core.sources import SOURCE_LABELS
from app.services.embedder import get_embedder

_embedder = None


def _get_embedder():
    global _embedder
    if _embedder is None:
        _embedder = get_embedder()
    return _embedder


async def create_resume_tables(conn: AsyncConnection) -> None:
    """이력서 조각 테이블과 인덱스를 만든다."""
    await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS resume_chunks (
            id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id     TEXT NOT NULL,
            document_id BIGINT NOT NULL,
            chunk_index INTEGER NOT NULL,
            content     TEXT NOT NULL,
            embedding   vector(768) NOT NULL,
            UNIQUE (document_id, chunk_index)
        )
    """))
    await conn.execute(text("""
        CREATE INDEX IF NOT EXISTS idx_resume_chunks_user
        ON resume_chunks (user_id)
    """))
    await conn.execute(text("""
        CREATE INDEX IF NOT EXISTS idx_resume_chunks_vec
        ON resume_chunks USING hnsw (embedding vector_cosine_ops)
    """))


async def store_resume(user_id: str, document_id: int, raw_text: str) -> None:
    """문서를 청킹 + 임베딩하여 저장한다. 같은 문서의 기존 조각만 교체한다."""
    embedder = _get_embedder()

    async with AsyncSessionLocal() as session:
        # 같은 문서의 기존 조각 삭제
        await session.execute(
            text(
                "DELETE FROM resume_chunks "
                "WHERE user_id = :uid AND document_id = :document_id"
            ),
            {"uid": user_id, "document_id": document_id},
        )

        # 텍스트 청킹
        splitter = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=50)
        chunks = splitter.split_text(raw_text)

        # 임베딩 생성 및 삽입
        for i, chunk in enumerate(chunks):
            embedding = embedder.embed(chunk)
            await session.execute(
                text(
                    "INSERT INTO resume_chunks "
                    "(user_id, document_id, chunk_index, content, embedding) "
                    "VALUES (:uid, :document_id, :chunk_index, :content, "
                    "CAST(:embedding AS vector))"
                ),
                {
                    "uid": user_id,
                    "document_id": document_id,
                    "chunk_index": i,
                    "content": chunk,
                    "embedding": str(embedding),
                },
            )

        await session.commit()


async def delete_resume(user_id: str, document_id: int) -> None:
    """문서 하나의 조각을 모두 지운다. 이미 없으면 아무 일도 하지 않는다."""
    async with AsyncSessionLocal() as session:
        await session.execute(
            text(
                "DELETE FROM resume_chunks "
                "WHERE user_id = :uid AND document_id = :document_id"
            ),
            {"uid": user_id, "document_id": document_id},
        )
        await session.commit()


async def query_resume(
    user_id: str, document_ids: list[int], search_query: str, n_results: int = 3
) -> str:
    """사용자가 고른 문서의 조각 안에서만 유사도 검색한다."""
    if not document_ids:
        return ""

    embedder = _get_embedder()
    query_embedding = embedder.embed(search_query)

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text(
                "SELECT content, 1 - (embedding <=> CAST(:embedding AS vector)) AS similarity "
                "FROM resume_chunks "
                "WHERE user_id = :uid "
                "AND document_id = ANY(CAST(:document_ids AS BIGINT[])) "
                "ORDER BY embedding <=> CAST(:embedding AS vector) "
                "LIMIT :limit"
            ),
            {
                "embedding": str(query_embedding),
                "uid": user_id,
                "document_ids": document_ids,
                "limit": n_results,
            },
        )
        rows = result.fetchall()

    if not rows:
        return ""

    return "\n".join(f"- {row.content[:300]}" for row in rows)


async def query_crawled_data(search_query: str, sources: list[str], n_results: int = 3) -> str:
    """PostgreSQL job_descriptions 테이블에서 크롤링 데이터를 유사도 검색한다."""
    if not search_query or not search_query.strip():
        return ""

    embedder = _get_embedder()
    query_embedding = embedder.embed(search_query)

    # source IN 절 동적 생성
    source_params = {f"s{i}": s for i, s in enumerate(sources)}
    source_placeholders = ", ".join(f":s{i}" for i in range(len(sources)))

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text(
                f"SELECT document, source, title "
                f"FROM job_descriptions "
                f"WHERE source IN ({source_placeholders}) "
                f"AND embedding IS NOT NULL "
                f"ORDER BY embedding <=> CAST(:embedding AS vector) "
                f"LIMIT :limit"
            ),
            {
                **source_params,
                "embedding": str(query_embedding),
                "limit": n_results,
            },
        )
        rows = result.fetchall()

    if not rows:
        return ""

    source_labels = SOURCE_LABELS
    parts = []
    for row in rows:
        label = source_labels.get(row.source, row.source)
        title = row.title or ""
        parts.append(f"- [{label}] {title}: {row.document[:300]}")

    return "\n".join(parts)


async def search_candidates(query: str, top_k: int = 5) -> list[dict]:
    """PostgreSQL에서 이력서 유사도 검색으로 후보자를 찾는다."""
    embedder = _get_embedder()
    query_embedding = embedder.embed(query)

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text(
                "SELECT user_id, content, "
                "1 - (embedding <=> CAST(:embedding AS vector)) AS similarity "
                "FROM resume_chunks "
                "ORDER BY embedding <=> CAST(:embedding AS vector) "
                "LIMIT :limit"
            ),
            {
                "embedding": str(query_embedding),
                "limit": top_k * 3,  # 중복 user_id 제거를 위해 여유분 조회
            },
        )
        rows = result.fetchall()

    seen = set()
    candidates = []
    for row in rows:
        if row.user_id not in seen:
            seen.add(row.user_id)
            candidates.append({
                "user_id": row.user_id,
                "score": round(float(row.similarity), 4),
                "matched_text": row.content[:200],
            })
            if len(candidates) >= top_k:
                break

    return candidates
