"""MongoDB-on-CMA cookbook 的嵌入 + 重排客户端。

`AtlasEmbeddingClient` 将 MongoDB Atlas AI 端点（`/v1/embeddings`、`/v1/rerank`）
适配为与 `voyageai` SDK 相同的 `.embed()` / `.rerank()` 接口，因此 cookbook 的其余部分
与供应商无关。`make_embedding_client()` 会选择 Atlas、Voyage，或两者都不用
（种子数据自带预计算向量，因此完全不依赖任何供应商也能完成检索）。
"""

from __future__ import annotations

from .config import (
    ATLAS_EMBEDDINGS_URL,
    ATLAS_RERANK_URL,
    EMBED_DIM,
    EMBED_MODEL,
    RERANK_MODEL,
    EmbeddingDimensionMismatch,
)


class _EmbedResponse:
    def __init__(self, embeddings):
        self.embeddings = embeddings


class _RerankResult:
    def __init__(self, index, relevance_score):
        self.index = index
        self.relevance_score = relevance_score


class _RerankResponse:
    def __init__(self, results):
        self.results = results


class AtlasEmbeddingClient:
    # 将 MongoDB Atlas AI 端点适配为 voyageai 的 .embed()/.rerank() 接口。
    def __init__(
        self,
        api_key,
        *,
        url=ATLAS_EMBEDDINGS_URL,
        rerank_url=ATLAS_RERANK_URL,
        output_dimension=EMBED_DIM,
        transport=None,
    ):
        self._api_key = api_key
        self._url = url
        self._rerank_url = rerank_url
        self._dim = output_dimension
        self._transport = transport

    def _post(self, url, payload):
        if self._transport is not None:
            return self._transport(url, payload, self._api_key)
        import requests

        resp = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    def embed(self, texts, model=None, input_type=None):
        body = self._post(
            self._url,
            {
                "model": model or EMBED_MODEL,
                "input": list(texts),
                "input_type": input_type,
                "output_dimension": self._dim,
            },
        )
        return _EmbedResponse([item["embedding"] for item in body["data"]])

    def rerank(self, query, documents, model=None, top_k=None):
        body = self._post(
            self._rerank_url,
            {
                "model": model or RERANK_MODEL,
                "query": query,
                "documents": list(documents),
                "top_k": top_k,
            },
        )
        return _RerankResponse(
            [_RerankResult(d["index"], d["relevance_score"]) for d in body["data"]]
        )


def check_embedding_dim(vec, expected):
    if len(vec) != expected:
        raise EmbeddingDimensionMismatch(
            f"嵌入维度为 {len(vec)}，预期为 {expected}"
        )
    return vec


def embed_query(text, *, client, model=EMBED_MODEL, dim=EMBED_DIM) -> list[float]:
    result = client.embed([text], model=model, input_type="query")
    return check_embedding_dim(list(result.embeddings[0]), dim)


def embed_documents(texts, *, client, model=EMBED_MODEL, dim=EMBED_DIM) -> list[list[float]]:
    result = client.embed(list(texts), model=model, input_type="document")
    return [check_embedding_dim(list(v), dim) for v in result.embeddings]


def rerank(query, documents, *, client, model=RERANK_MODEL, top_k):
    return client.rerank(query, documents, model=model, top_k=top_k).results


def make_embedding_client(env=None):
    import os

    source = env if env is not None else os.environ
    if source.get("MDB_ATLAS_API_KEY"):
        return AtlasEmbeddingClient(source["MDB_ATLAS_API_KEY"])
    if source.get("VOYAGE_API_KEY"):
        import voyageai

        return voyageai.Client()
    return None
