"""검색된 이력서 조각이 잘리지 않고 꼬리질문에 전달되는지 확인한다."""
import pytest

from tests.test_resume_vector_store import db, store  # noqa: F401  (fixture)


@pytest.mark.asyncio
class TestResumeContextLength:
    async def test_end_of_chunk_is_kept(self, store, db):  # noqa: F811
        """조각 뒷부분 때문에 검색됐다면 그 뒷부분도 전달되어야 한다."""
        content = "가" * 480 + " Kafka 알림 3건"
        await store.store_resume("1", 10, content)
        assert await store.query_resume("1", [10], "Kafka") == f"- {content}"

    async def test_every_selected_chunk_is_whole(self, store, db):  # noqa: F811
        """가장 긴 조각(500자) 세 개도 모두 그대로 전달된다."""
        contents = [word * 500 for word in "가나다"]
        for document_id, content in enumerate(contents, 10):
            await store.store_resume("1", document_id, content)
        context = await store.query_resume("1", [10, 11, 12], "Kafka")
        assert sorted(context.split("\n")) == [f"- {c}" for c in contents]
