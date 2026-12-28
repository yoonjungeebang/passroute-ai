from pydantic import BaseModel


class DocumentStoreRequest(BaseModel):
    user_id: str
    document_id: int
    text: str
    doc_type: str = "resume"
