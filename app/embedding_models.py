"""Explicit local model settings behind LangChain's Embeddings interface."""

from dataclasses import asdict, dataclass

DEFAULT_E5_REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"


@dataclass(frozen=True)
class ModelSpec:
    name: str
    revision: str
    query_prefix: str = ""
    document_prefix: str = ""
    max_tokens: int = 512

    def identity(self):
        return asdict(self)


MODEL_NAMES = {
    "e5-small": "intfloat/multilingual-e5-small",
    "bge-small": "BAAI/bge-small-zh-v1.5",
    "embeddinggemma": "embeddinggemma:latest",
}


def load_embeddings(key, revision=None):
    """Heavy dependencies and model downloads are invoked only explicitly."""
    if key not in MODEL_NAMES:
        raise ValueError("Unknown embedding model")
    name = MODEL_NAMES[key]
    if key == "embeddinggemma":
        from langchain_ollama import OllamaEmbeddings
        from ollama import Client

        client = Client(host="http://127.0.0.1:11434")
        actual = next(m.digest for m in client.list().models if m.model == name)
        if revision and revision != actual:
            raise ValueError("Ollama model digest changed")
        # Match Node: no explicit retrieval prefixes, Ollama truncates at n_ctx.
        return OllamaEmbeddings(
            model=name,
            base_url="http://127.0.0.1:11434",
            num_ctx=2048,
            num_thread=4,
            keep_alive=300,
        ), ModelSpec(name, actual, max_tokens=2048)
    import torch
    from huggingface_hub import HfApi
    from langchain_huggingface import HuggingFaceEmbeddings

    torch.set_num_threads(4)

    actual = HfApi().model_info(name, revision=revision or "main").sha
    query_prefix = (
        "query: " if key == "e5-small" else "为这个句子生成表示以用于检索相关文章："
    )
    document_prefix = "passage: " if key == "e5-small" else ""
    embeddings = HuggingFaceEmbeddings(
        model_name=name,
        model_kwargs={"revision": actual, "device": "cpu", "trust_remote_code": False},
        encode_kwargs={
            "normalize_embeddings": True,
            "batch_size": 8,
            "prompt": document_prefix,
        },
        query_encode_kwargs={"normalize_embeddings": True, "prompt": query_prefix},
    )
    embeddings._client.max_seq_length = 512
    return embeddings, ModelSpec(name, actual, query_prefix, document_prefix)
