from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.schemas.resume import DocumentStoreRequest
from app.services.resume_parser import parse_resume
from app.services.resume_vector_store import (
    delete_resume,
    search_candidates,
    store_resume,
)

router = APIRouter(prefix="/resume", tags=["이력서"])


@router.post("/process", summary="이력서 파일 업로드 및 임베딩 저장")
async def process_resume(user_id: str, document_id: int, file: UploadFile = File(...)):
    """파일 업로드 → 텍스트 추출 → 임베딩 저장 (직접 파일 업로드 시 사용)."""
    try:
        file_bytes = await file.read()
        raw_text = await run_in_threadpool(parse_resume, file_bytes, file.filename)
        await store_resume(user_id, document_id, raw_text)

        return {"status": "success", "user_id": user_id}

    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"처리 중 오류: {e!s}")


@router.post("/documents/store", summary="추출된 이력서 텍스트 임베딩 저장")
async def store_document(body: DocumentStoreRequest):
    """추출된 텍스트를 직접 받아 임베딩 저장 (백엔드에서 텍스트 추출 후 호출)."""
    try:
        await store_resume(body.user_id, body.document_id, body.text)
        return {"status": "success", "user_id": body.user_id}

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"문서 저장 중 오류: {e!s}")


@router.delete("/documents/{document_id}", summary="문서의 임베딩 조각 삭제")
async def delete_document(document_id: int, user_id: str):
    """문서 하나의 조각을 지운다. 이미 지워졌어도 성공으로 응답한다."""
    await delete_resume(user_id, document_id)
    return {"status": "success", "document_id": document_id}


@router.get("/search", summary="이력서 유사도 검색")
async def search(query: str, top_k: int = 5):
    """쿼리와 유사한 이력서 청크를 벡터 검색하여 반환한다."""
    results = await search_candidates(query, top_k)
    return {"query": query, "results": results}