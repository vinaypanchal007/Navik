from app.core.config import get_settings
from app.llm.base import LLMProvider
from app.llm.groq_provider import GroqProvider


def get_provider() -> LLMProvider:
    if get_settings().llm_provider != "groq":
        raise ValueError("The configured LLM provider is not supported.")
    return GroqProvider()
