"""Pinned, cache-only E5 loading for the site and maintenance index command."""

import os
import re
from pathlib import Path

from app.config import Settings
from app.embedding_models import MODEL_NAMES, ModelSpec


def cached_snapshot(revision=None):
    revision = revision or Settings().qa_embedding_revision
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("QA_EMBEDDING_REVISION must be a full commit SHA")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from huggingface_hub import snapshot_download

    try:
        path = Path(
            snapshot_download(
                MODEL_NAMES["e5-small"], revision=revision, local_files_only=True
            )
        )
        if not (path / "config.json").is_file() or not any(
            (path / name).is_file()
            for name in ("model.safetensors", "pytorch_model.bin")
        ):
            raise FileNotFoundError()
    except (OSError, ValueError):
        raise ValueError(
            "找不到指定版本的本機 e5-small 快取；請先備妥快取，不會自動下載。"
        ) from None
    return path, revision


def load_site_embeddings(revision=None):
    path, revision = cached_snapshot(revision)
    import torch
    from langchain_huggingface import HuggingFaceEmbeddings

    torch.set_num_threads(4)
    embeddings = HuggingFaceEmbeddings(
        model_name=str(path),
        model_kwargs={
            "device": "cpu",
            "trust_remote_code": False,
            "local_files_only": True,
        },
        encode_kwargs={
            "normalize_embeddings": True,
            "batch_size": 8,
            "prompt": "passage: ",
        },
        query_encode_kwargs={"normalize_embeddings": True, "prompt": "query: "},
    )
    embeddings._client.max_seq_length = 512
    return embeddings, ModelSpec(
        MODEL_NAMES["e5-small"], revision, "query: ", "passage: "
    )
