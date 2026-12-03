"""Unstructured project sources: PDFs, text documents and the mailbox.

Hybrid retrieval = BM25 keyword scores + local embedding similarity (fastembed / ONNX,
no PyTorch). Every hit keeps a precise source reference (file + page, or mail id).
If the embedding model can't load (offline, low memory) search falls back to BM25 only.
"""
from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

import numpy as np
from pypdf import PdfReader
from rank_bm25 import BM25Okapi

from .. import db
from ..config import DATA, EMBED_CACHE

log = logging.getLogger("amber.search")
_TOKEN = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def doc_type_of(rel: str) -> str:
    return rel.split("/")[0] if "/" in rel else "other"


_pdf_cache: dict[tuple[str, float], list[str]] = {}


def pdf_pages(path: Path) -> list[str]:
    key = (str(path), path.stat().st_mtime)
    if key not in _pdf_cache:
        _pdf_cache[key] = [(p.extract_text() or "") for p in PdfReader(path).pages]
    return _pdf_cache[key]


def read_document(rel: str) -> list[dict]:
    """Return [{ref, text}] for a document path relative to the project data folder."""
    path = (DATA / rel).resolve()
    if DATA.resolve() not in path.parents or not path.exists():
        raise FileNotFoundError(f"no such project document: {rel}")
    if path.suffix.lower() == ".pdf":
        return [{"ref": f"{rel} p.{i + 1}", "text": t} for i, t in enumerate(pdf_pages(path))]
    if path.suffix.lower() in (".txt", ".md"):
        return [{"ref": rel, "text": path.read_text()}]
    raise ValueError(f"{rel} is not a text document (use read_register for spreadsheets)")


def list_documents() -> list[dict]:
    out = []
    for p in sorted(DATA.rglob("*")):
        if p.is_file() and p.suffix.lower() in (".pdf", ".txt", ".md", ".xlsx"):
            rel = str(p.relative_to(DATA))
            out.append({"path": rel, "type": doc_type_of(rel), "format": p.suffix.lstrip(".")})
    return out


def _chunks() -> list[dict]:
    chunks: list[dict] = []
    for d in list_documents():
        if d["format"] == "xlsx":
            continue
        for page in read_document(d["path"]):
            lines = [ln.strip() for ln in page["text"].splitlines() if ln.strip()]
            buf: list[str] = []
            for ln in lines:
                # start a new chunk at numbered clauses / headings so spec clauses stay intact
                if buf and (re.match(r"^\d+(\.\d+)*\.?[A-Z]?\s", ln) or sum(len(b) for b in buf) > 450):
                    chunks.append({"source": d["path"], "ref": page["ref"], "type": d["type"], "text": " ".join(buf)})
                    buf = []
                buf.append(ln)
            if buf:
                chunks.append({"source": d["path"], "ref": page["ref"], "type": d["type"], "text": " ".join(buf)})
    for m in db.q("SELECT * FROM mail ORDER BY date"):
        chunks.append({"source": f"mail:{m['id']}", "ref": f"mail {m['id']} ({m['folder']}, {m['date']})", "type": "mail",
                       "text": f"From: {m['sender']} To: {m['recipient']} Subject: {m['subject']} -- {m['body']}"})
    return chunks


class HybridIndex:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._dirty = True
        self.chunks: list[dict] = []
        self.bm25: BM25Okapi | None = None
        self.vecs: np.ndarray | None = None
        self._embedder = None
        self._embed_failed = False
        self._vec_cache: dict[str, np.ndarray] = {}

    def mark_dirty(self) -> None:
        self._dirty = True

    def _embed(self, texts: list[str]) -> np.ndarray | None:
        if self._embed_failed:
            return None
        try:
            if self._embedder is None:
                from fastembed import TextEmbedding
                self._embedder = TextEmbedding("BAAI/bge-small-en-v1.5", cache_dir=str(EMBED_CACHE))
                log.info("embedding model loaded")
            missing = [t for t in texts if t not in self._vec_cache]
            if missing:
                for t, v in zip(missing, self._embedder.embed(missing)):
                    self._vec_cache[t] = np.asarray(v, dtype=np.float32)
            m = np.stack([self._vec_cache[t] for t in texts])
            return m / (np.linalg.norm(m, axis=1, keepdims=True) + 1e-9)
        except Exception as e:  # offline / low memory: degrade to keyword search
            log.warning("embeddings unavailable, using BM25 only: %s", e)
            self._embed_failed = True
            return None

    def _build(self) -> None:
        self.chunks = _chunks()
        self.bm25 = BM25Okapi([tokenize(c["text"]) for c in self.chunks] or [[""]])
        self.vecs = self._embed([c["text"] for c in self.chunks]) if self.chunks else None
        self._dirty = False

    def search(self, query: str, k: int = 5, doc_type: str | None = None) -> list[dict]:
        with self._lock:
            if self._dirty:
                self._build()
            if not self.chunks:
                return []
            bm = np.asarray(self.bm25.get_scores(tokenize(query)), dtype=np.float32)
            bm = bm / (bm.max() + 1e-9) if bm.max() > 0 else bm
            score = bm
            if self.vecs is not None:
                qv = self._embed([query])
                if qv is not None:
                    sem = self.vecs @ qv[0]
                    sem = (sem - sem.min()) / (sem.max() - sem.min() + 1e-9)
                    score = 0.5 * bm + 0.5 * sem
            order = np.argsort(-score)
            out = []
            for i in order:
                c = self.chunks[int(i)]
                if doc_type and c["type"] != doc_type:
                    continue
                out.append({"source": c["source"], "ref": c["ref"], "score": round(float(score[i]), 3), "text": c["text"][:500]})
                if len(out) >= k:
                    break
            return out

    @property
    def mode(self) -> str:
        return "bm25" if self._embed_failed or self.vecs is None else "bm25+embeddings"


INDEX = HybridIndex()
