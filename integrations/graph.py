"""Materialize the curated domain pack in a local LightRAG graph and vector index."""

import argparse
import asyncio
import hashlib
import os

import numpy as np
from lightrag import LightRAG
from lightrag.utils import EmbeddingFunc, Tokenizer

from twin.knowledge import DEFAULT_PACK, Knowledge, words


async def embed(texts):
    # Deterministic lexical embeddings for offline preload. No hosted embedding traffic.
    vectors = np.zeros((len(texts), 512), dtype=np.float32)
    for i, text in enumerate(texts):
        for token in words(text):
            n = int.from_bytes(
                hashlib.blake2b(token.encode(), digest_size=4).digest(), "little"
            )
            vectors[i, n % 512] += 1 if n & 512 else -1
    return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1)


class LocalTokenizer:
    def encode(self, text):
        return list(text.encode())

    def decode(self, tokens):
        return bytes(tokens).decode(errors="replace")


async def load(pack, directory):
    async def curated_only(*args, **kwargs):
        raise RuntimeError("This index serves pre-reviewed sources only")

    kg = Knowledge(pack)
    rag = LightRAG(
        working_dir=str(directory),
        workspace=kg.pack["id"],
        graph_storage=os.getenv("TWIN_GRAPH_STORAGE", "NetworkXStorage"),
        vector_storage=os.getenv("TWIN_VECTOR_STORAGE", "NanoVectorDBStorage"),
        tokenizer=Tokenizer("utf8", LocalTokenizer()),
        llm_model_func=curated_only,
        embedding_func=EmbeddingFunc(
            embedding_dim=512, func=embed, max_token_size=8192, model_name="lexical-v1"
        ),
    )
    await rag.initialize_storages()
    try:
        await rag.ainsert_custom_kg(kg.kg(), full_doc_id=kg.pack["id"])
        for c in kg.chunks:
            node = await rag.chunk_entity_relation_graph.get_edge(
                c["subject"], c["object"]
            )
            if not node or not node.get("source_id"):
                raise RuntimeError(f"Missing provenance for {c['id']}")
        return len(kg.chunks)
    finally:
        await rag.finalize_storages()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--pack", default=os.getenv("TWIN_DOMAIN", DEFAULT_PACK))
    p.add_argument("--directory", default="var/lightrag")
    args = p.parse_args()
    print(
        f"Preloaded and verified {asyncio.run(load(args.pack, args.directory))} cited relationships."
    )
