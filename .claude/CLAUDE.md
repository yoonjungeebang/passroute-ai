# passroute-ai

Python 3.12, FastAPI AI 서버.

## 명령
- 준비: `pip install -r requirements.txt ruff pytest pytest-asyncio`
- 린트: `ruff check app/`
- 테스트: `TESTING=true DATABASE_URL="postgresql+asyncpg://test:test@localhost:5432/test" pytest tests/ -q`
- 실행: `uvicorn app.main:app --reload`

## 규칙
- 요청 처리는 `app/routers`, 로직은 `app/services`, 요청·응답 모델은 `app/schemas`에 둔다.
- 환경변수는 `app/core/config.py`의 `Settings`에 추가해서 읽고, `.env.example`에도 이름을 적는다.
- `ruff.toml`의 예외 목록에는 이유가 적혀 있다. 예외를 늘리기 전에 코드를 먼저 고친다.

## 완료 기준
- 테스트와 ruff가 통과해야 완료다.
- 기존 테스트를 삭제하거나 완화해서 통과시키지 않는다. 테스트 추가는 괜찮다.
- 버그는 재현하는 실패 테스트를 먼저 작성하고, 실패를 확인한 뒤 최소한으로 고친다.

## 테스트 작성
- 호출 여부보다 결과를 검증한다. 구현을 일부러 망가뜨렸을 때 실패해야 쓸모 있는 테스트다.
- 정상 경로 하나만 쓰지 않고 경계값, 잘못된 입력, 권한 없음, 중복 요청을 먼저 따져 본다.
- Mock은 외부 API처럼 직접 띄울 수 없는 것에만 쓴다.

## CI/CD
- CI(`ci.yml`)는 `main`·`develop` 푸시와 PR에서 자동으로 실행된다. 최상위 문서와 `docs/`, `Dockerfile.base`만 바꾼 푸시에서는 실행되지 않는다.
- CD(`cd.yml`)는 수동으로 실행한다. 사용자가 요청하지 않으면 실행하지 않는다. 브랜치의 최신 CI가 성공이 아니면 중단된다.
- `Dockerfile.base`나 `requirements.txt`가 바뀐 커밋이 `main`·`develop`에 들어가면 `build-base.yml`이 베이스 이미지를 자동으로 빌드한다.

## 커밋
- 형식: `타입: 요약` (feat, fix, refactor, docs, test, chore, build, ci). 요약은 한국어로 쓴다.
- 본문 없이 제목 한 줄, 50자 이내. `Co-Authored-By` 줄과 em dash(—)는 넣지 않는다.

## 이슈와 PR
- 이슈를 먼저 만들고, 브랜치 이름은 `타입/#이슈번호`로 짓는다. (예: `fix/#8`)
- `.github/`의 템플릿을 따른다. 안내 문구는 지우고, 쓸 것이 없는 "(선택)" 항목은 뺀다.
- 라벨은 `bug`, `feature`, `refactor`, `docs`, `test`, `infra` 중에서 고른다.
- 이슈에는 무엇을 왜 하는지 배경 위주로 간단히 쓴다.
- PR에는 무엇을 바꿨고 왜 그렇게 설계했는지 쓴다. base는 `develop`이고 관련 이슈는 `Closes #번호`로 연결한다.

## 보안
- 비밀값, 계정 ID, 서버 주소, 개인 경로를 코드·문서·커밋에 넣지 않는다. 이 레포는 공개되어 있다.
- 개인 설정은 git에서 제외된 `CLAUDE.local.md`와 `.claude/settings.local.json`에 둔다.
