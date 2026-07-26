import json

import numpy as np

_REFUSAL_MARKERS = ("i'm sorry, but i can't", "i cannot help with that")


def _key_text(messages) -> str:
    # Full role-prefixed conversation: single-turn paraphrases hit; different
    # multi-turn histories cannot false-hit. Documented in README.
    return "\n".join(f"{m.get('role', '')}: {m.get('content', '')}" for m in messages)


def _vec_literal(v) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


class SemanticCache:
    def __init__(self, embedder):
        self._embedder = embedder

    def embed_messages(self, messages) -> np.ndarray:
        return self._embedder.embed([_key_text(messages)])[0]

    async def lookup(self, pool, virtual_key, alias, embedding, threshold):
        if threshold is None:
            return None
        row = await pool.fetchrow(
            """SELECT id, response_json, provider_model,
                      1 - (embedding <=> $3::vector) AS similarity
               FROM cache_entries
               WHERE virtual_key = $1 AND model_alias = $2
               ORDER BY embedding <=> $3::vector
               LIMIT 1""",
            virtual_key, alias, _vec_literal(embedding))
        if row is None or row["similarity"] < threshold:
            return None
        await pool.execute(
            "UPDATE cache_entries SET hit_count = hit_count + 1, last_hit_at = now() WHERE id = $1",
            row["id"])
        return {"response_json": json.loads(row["response_json"]),
                "provider_model": row["provider_model"],
                "similarity": float(row["similarity"])}

    async def store(self, pool, virtual_key, alias, messages, embedding,
                    response_json, provider_model):
        choices = response_json.get("choices") or [{}]
        content = str((choices[0].get("message") or {}).get("content", "")).lower()
        if any(m in content for m in _REFUSAL_MARKERS):
            return  # never serve a refusal from cache
        await pool.execute(
            """INSERT INTO cache_entries (virtual_key, model_alias, prompt_text,
                   embedding, response_json, provider_model)
               VALUES ($1, $2, $3, $4::vector, $5, $6)""",
            virtual_key, alias, _key_text(messages), _vec_literal(embedding),
            json.dumps(response_json), provider_model)
