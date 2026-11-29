from bson import ObjectId
from fastapi import HTTPException


def parse_object_id(value: str, field_name: str = "id") -> ObjectId:
    if not ObjectId.is_valid(value):
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}.")
    return ObjectId(value)


def public_id(document: dict) -> dict:
    result = dict(document)
    result["id"] = str(result.pop("_id"))
    result.pop("user_id", None)
    result.pop("password_hash", None)
    for field in ("project_id", "conversation_id"):
        if isinstance(result.get(field), ObjectId):
            result[field] = str(result[field])
    return result
