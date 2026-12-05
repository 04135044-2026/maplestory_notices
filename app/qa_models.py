"""Explicit opt-in generation providers; credentials are loaded only from .env."""

import json
import re
import subprocess

from dotenv import dotenv_values
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda

from app.config import ROOT


class ModelError(RuntimeError):
    def __init__(self, status, code=None):
        super().__init__("Model request failed")
        self.status_code = status
        self.service_code = code


class CodexChatModel(BaseChatModel):
    """Development-only adapter for the same CLI transport used by Node."""

    @property
    def _llm_type(self):
        return "maple-codex-cli"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        payload = {
            "instruction": messages[0].content,
            "input": "\n".join(str(m.content) for m in messages[1:]),
            "schema": kwargs["schema"],
        }
        process = subprocess.run(
            ["node", str(ROOT / "eval/codex_chat.mjs")],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=240,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            output = json.loads(process.stdout)
        except ValueError:
            raise ModelError(502) from None
        if process.returncode or "error" in output:
            failure = output.get("error", {})
            raise ModelError(failure.get("status", 502), failure.get("code"))
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content=json.dumps(output["result"], ensure_ascii=False),
                        response_metadata={
                            "model_name": output["model"],
                            "usage": output["usage"],
                        },
                    )
                )
            ]
        )

    def with_structured_output(self, schema, *, include_raw=False, **kwargs):
        def invoke(messages):
            raw = self.invoke(messages, schema=schema.model_json_schema())
            try:
                parsed, error = schema.model_validate_json(raw.content), None
            except ValueError as exc:
                parsed, error = None, exc
            if include_raw:
                return {"raw": raw, "parsed": parsed, "parsing_error": error}
            if error:
                raise error
            return parsed

        return RunnableLambda(invoke)


def configured_models(provider, key_source=None):
    config = dotenv_values(ROOT / ".env")
    interval = float(config.get("QA_REQUEST_INTERVAL") or 15)
    if interval < 0:
        raise ValueError("QA_REQUEST_INTERVAL must be nonnegative")
    if provider == "codex":
        return [("codex", "gpt-6.1-sol", CodexChatModel())], interval
    if provider != "gemini":
        raise ValueError("Unsupported QA provider")
    from langchain_google_genai import ChatGoogleGenerativeAI

    key = (
        key_source.secret() if key_source is not None else config.get("GEMINI_API_KEY")
    )
    primary = config.get("GEMINI_MODEL")
    if not key or not primary:
        raise ValueError("Configure GEMINI_API_KEY and GEMINI_MODEL in .env")
    names = [primary] + [
        v.strip()
        for v in (config.get("GEMINI_FALLBACK_MODELS") or "").split(",")
        if v.strip()
    ]
    if any(
        not re.fullmatch(r"(?:models/)?gemini-[A-Za-z0-9._-]+", name) for name in names
    ):
        raise ValueError("GEMINI_MODEL and fallback entries must be Gemini model IDs")
    return [
        (
            "gemini",
            name,
            ChatGoogleGenerativeAI(
                model=name,
                api_key=key,
                temperature=0,
                max_retries=0,
                timeout=120,
            ),
        )
        for name in dict.fromkeys(names)
    ], interval
