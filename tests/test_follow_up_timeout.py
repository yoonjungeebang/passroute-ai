"""꼬리질문 모델을 기다리는 시간이 백엔드의 제한보다 짧은지 확인한다."""
from tests.test_follow_up_generation import follow_up


def test_gives_up_before_backend_does():
    """백엔드는 120초에 포기한다. 재시도까지 합쳐 그 전에 끝나야 원인 로그가 제때 남는다."""
    client = follow_up._client

    assert isinstance(client.timeout, int | float)
    assert client.timeout * (client.max_retries + 1) < 120
