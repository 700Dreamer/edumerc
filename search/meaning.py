"""
Turns text into numbers that are close together when the meaning is close. The language model
(paraphrase-multilingual-MiniLM-L12-v2, Apache 2.0) runs on this server: nothing a customer
types is sent anywhere. Its files, about 125 MB, are downloaded once and kept in SEARCH_MODEL_DIR.
"""
import hashlib
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

SIZE = 384
NAME = 'minilm-l12-v2-q8'  # change it with the model, so that every entry is read again
FILES = {
    'model.onnx': (
        'https://huggingface.co/Xenova/paraphrase-multilingual-MiniLM-L12-v2/resolve/'
        '2c4055b12046f11709e9df2c122e59ffbdc2f900/onnx/model_quantized.onnx',
        '66fc00f5f29afcaff34092e1bdd20008ca3918265a82fb9695a551e510cc4ebc',
    ),
    'words.model': (
        'https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/'
        'e8f8c211226b894fcb81acc59f3b34ba3efd5f42/sentencepiece.bpe.model',
        'cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865',
    ),
}
LONGEST = 128
RETRY_AFTER = 10 * 60

_lock = threading.Lock()
_model = None
_failed_at = None


def _fetch(name):
    path = Path(settings.SEARCH_MODEL_DIR) / name
    if path.exists():
        return path
    url, expected = FILES[name]
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, partial = tempfile.mkstemp(dir=path.parent)
    digest = hashlib.sha256()
    try:
        with os.fdopen(handle, 'wb') as out, requests.get(url, stream=True, timeout=30) as reply:
            reply.raise_for_status()
            for chunk in reply.iter_content(1 << 20):
                out.write(chunk)
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError(f'{name} is not the expected file')
        os.replace(partial, path)
    finally:
        if os.path.exists(partial):
            os.unlink(partial)
    return path


def _load():
    global _model, _failed_at
    with _lock:
        if _model or (_failed_at and time.monotonic() - _failed_at < RETRY_AFTER):
            return
        try:
            import onnxruntime
            import sentencepiece
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 2
            options.enable_cpu_mem_arena = False
            words = sentencepiece.SentencePieceProcessor(model_file=str(_fetch('words.model')))
            _model = (words, onnxruntime.InferenceSession(
                str(_fetch('model.onnx')), options, providers=['CPUExecutionProvider']))
            _failed_at = None
        except Exception:
            _failed_at = time.monotonic()
            logger.exception('Search by meaning is not ready; searches match words only')


def ready(wait=False):
    """Whether texts can be read now. The first call starts loading, in the background unless wait is set."""
    if not settings.SEARCH_BY_MEANING:
        return False
    if _model is None:
        if wait:
            _load()
        elif not _lock.locked():
            threading.Thread(target=_load, daemon=True).start()
    return _model is not None


def embed(texts):
    """One list of SIZE numbers per text. Call ready() first."""
    import numpy as np
    words, session = _model
    found = []
    for i in range(0, len(texts), 16):
        # This model numbers its pieces one higher than the tokenizer; 0 and 2 mark the ends, 1 fills, 3 is unknown
        rows = [[0, *(piece + 1 if piece else 3 for piece in words.encode(text))][:LONGEST - 1] + [2] for text in texts[i:i + 16]]
        width = max(map(len, rows))
        ids = np.array([row + [1] * (width - len(row)) for row in rows], dtype=np.int64)
        mask = (ids != 1).astype(np.int64)
        layers = session.run(None, {'input_ids': ids, 'attention_mask': mask, 'token_type_ids': np.zeros_like(ids)})[0]
        average = (layers * mask[..., None]).sum(1) / mask.sum(1, keepdims=True)
        found.extend((average / np.linalg.norm(average, axis=1, keepdims=True)).tolist())
    return found
