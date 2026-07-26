import numpy as np


class Embedder:
    """fastembed ONNX all-MiniLM-L6-v2; ~90MB downloaded once to the local cache."""

    def __init__(self, model_name="sentence-transformers/all-MiniLM-L6-v2"):
        from fastembed import TextEmbedding
        self._model = TextEmbedding(model_name)

    def embed(self, texts):
        out = []
        for v in self._model.embed(texts):
            v = np.asarray(v, dtype=np.float32)
            n = np.linalg.norm(v)
            out.append(v / n if n else v)
        return out
