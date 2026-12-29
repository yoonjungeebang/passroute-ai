"""꼬리질문 생성을 실제 HTTP 요청으로 검증한다.

Anthropic API만 Haiku 5.5의 요청 규칙을 흉내 낸 로컬 서버로 바꾼다.
"""
import json
import logging
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, MagicMock

import pytest
from anthropic import AsyncAnthropic

# 임베딩 런타임(onnxruntime) 임포트 방지. 검색 결과는 테스트마다 직접 정한다.
if "app.services.resume_vector_store" not in sys.modules:
    sys.modules["app.services.resume_vector_store"] = MagicMock()

from app.schemas.follow_up import FollowUpRequest
from app.services import follow_up

pytestmark = pytest.mark.asyncio

QUESTION = "Redis를 선택한 이유는 무엇인가요?"
ANSWER = json.dumps(
    {"has_follow_up": True, "follow_up_question": QUESTION, "reason": "선택 근거가 없음"},
    ensure_ascii=False,
)
NO_FOLLOW_UP = json.dumps(
    {"has_follow_up": False, "follow_up_question": None, "reason": "충분히 답함"},
    ensure_ascii=False,
)


class FakeHaiku:
    """테스트마다 응답을 정하는 가짜 서버. 규칙에 어긋난 요청은 실제 API처럼 거절한다."""

    def __init__(self) -> None:
        self.text = ANSWER
        self.thinking = False
        self.output_tokens = 100
        self.refuses = False
        self.delay = 0.0

    def reply(self, body: dict) -> tuple[int, dict]:
        if body.get("model") != "claude-haiku-5-5":
            return self._error(404, "not_found_error", f"model: {body.get('model')}")
        if any(name in body for name in ("temperature", "top_p", "top_k")):
            return self._error(400, "invalid_request_error", "sampling parameters")

        output_format = body.get("output_config", {}).get("format")
        text = f"```json\n{self.text}\n```"
        if output_format:
            problem = self._schema_problem(output_format)
            if problem:
                return self._error(400, "invalid_request_error", problem)
            text = self.text
        stop_reason = "end_turn"
        if self.refuses:
            stop_reason, text = "refusal", ""
        elif self.output_tokens > body["max_tokens"]:
            stop_reason, text = "max_tokens", text[: len(text) // 2]

        content = [{"type": "text", "text": text}] if text else []
        if self.thinking:
            content.insert(0, {"type": "thinking", "thinking": "", "signature": "s"})
        return 200, {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": min(self.output_tokens, body["max_tokens"])},
        }

    def _schema_problem(self, output_format: dict) -> str | None:
        """형식 지정이 올바르고, 정해 둔 응답을 표현할 수 있는지 확인한다."""
        schema = output_format.get("schema", {})
        if output_format.get("type") != "json_schema":
            return "output_config.format.type"
        if schema.get("additionalProperties") is not False:
            return "additionalProperties must be false"
        if set(schema.get("required", [])) != {"has_follow_up", "follow_up_question", "reason"}:
            return "required"
        question = schema["properties"]["follow_up_question"]
        if {option["type"] for option in question.get("anyOf", [question])} != {"string", "null"}:
            return "follow_up_question must allow null"
        return None

    @staticmethod
    def _error(status: int, kind: str, message: str) -> tuple[int, dict]:
        return status, {"type": "error", "error": {"type": kind, "message": message}}


@pytest.fixture
def haiku(monkeypatch):
    fake = FakeHaiku()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            time.sleep(fake.delay)
            status, reply = fake.reply(body)
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = AsyncAnthropic(
        api_key="test-key", base_url=f"http://127.0.0.1:{server.server_port}", max_retries=0
    )
    monkeypatch.setattr(follow_up, "_client", client)
    monkeypatch.setattr(follow_up, "synthesize_and_upload", AsyncMock(return_value=None))
    monkeypatch.setattr(follow_up, "query_resume", AsyncMock(return_value=""))
    monkeypatch.setattr(follow_up, "query_crawled_data", AsyncMock(return_value=""))
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def request_body() -> FollowUpRequest:
    return FollowUpRequest(
        interview_type="technical",
        difficulty="middle",
        conversation=[{"question": "캐시 경험을 말해주세요.", "answer": "Redis를 썼습니다."}],
        user_id=1,
        document_ids=[1],
    )


def error_logs(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


async def test_request_is_accepted_by_haiku(haiku, request_body, caplog):
    result = await follow_up.generate_follow_up(request_body)

    assert result.has_follow_up is True
    assert result.follow_up_question == QUESTION
    assert error_logs(caplog) == []


async def test_reads_answer_after_thinking_block(haiku, request_body):
    haiku.thinking = True

    result = await follow_up.generate_follow_up(request_body)

    assert result.follow_up_question == QUESTION


async def test_no_follow_up_is_not_logged_as_error(haiku, request_body, caplog):
    haiku.text = NO_FOLLOW_UP

    result = await follow_up.generate_follow_up(request_body)

    assert result.has_follow_up is False
    assert result.reason == "충분히 답함"
    assert error_logs(caplog) == []


@pytest.mark.parametrize("output_tokens", [513, 1326, 4096])
async def test_long_answer_is_not_cut(haiku, request_body, output_tokens):
    haiku.output_tokens = output_tokens

    result = await follow_up.generate_follow_up(request_body)

    assert result.follow_up_question == QUESTION


async def test_truncated_answer_is_logged(haiku, request_body, caplog):
    haiku.output_tokens = 4097

    result = await follow_up.generate_follow_up(request_body)

    assert result.has_follow_up is False
    assert len(error_logs(caplog)) == 1
    assert "잘림" in error_logs(caplog)[0]


async def test_refusal_is_logged(haiku, request_body, caplog):
    haiku.refuses = True

    result = await follow_up.generate_follow_up(request_body)

    assert result.has_follow_up is False
    assert len(error_logs(caplog)) == 1
    assert "거절" in error_logs(caplog)[0]


async def test_api_error_is_logged(haiku, request_body, caplog, monkeypatch):
    monkeypatch.setattr(follow_up.settings, "ANTHROPIC_MODEL", "claude-sonnet-4-20250514")

    result = await follow_up.generate_follow_up(request_body)

    assert result.has_follow_up is False
    assert len(error_logs(caplog)) == 1
    assert "API 오류" in error_logs(caplog)[0]
    assert "404" in error_logs(caplog)[0]


@pytest.mark.parametrize("failing", ["query_resume", "query_crawled_data"])
async def test_search_failure_is_logged_as_error(haiku, request_body, caplog, monkeypatch, failing):
    monkeypatch.setattr(follow_up, failing, AsyncMock(side_effect=RuntimeError("DB 연결 실패")))

    result = await follow_up.generate_follow_up(request_body)

    assert result.follow_up_question == QUESTION
    assert len(error_logs(caplog)) == 1
    assert "검색 실패" in error_logs(caplog)[0]


async def test_search_failure_with_given_crawled_data(haiku, request_body, caplog, monkeypatch):
    """크롤링 자료를 요청에 담아 보낸 경우에도 면접이 끊기지 않는다."""
    monkeypatch.setattr(follow_up, "query_resume", AsyncMock(side_effect=RuntimeError("DB 연결 실패")))
    body = request_body.model_copy(update={"crawled_data": {"jd": "Redis 경험 우대"}})

    result = await follow_up.generate_follow_up(body)

    assert result.follow_up_question == QUESTION
    assert len(error_logs(caplog)) == 1
    assert "이력서 검색 실패" in error_logs(caplog)[0]


async def test_unreadable_answer_is_logged(haiku, request_body, caplog):
    haiku.text = "JSON이 아닌 답변"

    result = await follow_up.generate_follow_up(request_body)

    assert result.has_follow_up is False
    assert len(error_logs(caplog)) == 1
    assert "파싱 실패" in error_logs(caplog)[0]


async def test_timeout_is_logged(haiku, request_body, caplog, monkeypatch):
    haiku.delay = 0.5
    monkeypatch.setattr(follow_up, "_client", follow_up._client.with_options(timeout=0.1))

    result = await follow_up.generate_follow_up(request_body)

    assert result.has_follow_up is False
    assert len(error_logs(caplog)) == 1
    assert "타임아웃" in error_logs(caplog)[0]


async def test_db_error_hides_user_data():
    """검색 오류 로그에 사용자 ID가 남지 않도록 SQL 값을 숨긴다."""
    from app.core.database import engine

    assert engine.sync_engine.hide_parameters is True
