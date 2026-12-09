"""Policy search: splits markdown docs into sections and ranks them with BM25.

BM25 is a strong, dependency-free baseline for small knowledge bases, and its
scores are easy to explain. Swap in embeddings later behind the same interface.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

_STOPWORDS = set(
    "a an and are as at be by can do for from has have how i if in is it its my of on or so "
    "that the their them they this to was we what when where which will with you your".split()
)


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    # Very light stemming so "refunds"/"refund", "shipped"/"ship" match.
    out = []
    for w in words:
        if w in _STOPWORDS:
            continue
        for suffix in ("ing", "ed", "es", "s"):
            if len(w) > 4 and w.endswith(suffix):
                w = w[: -len(suffix)]
                break
        out.append(w)
    return out


@dataclass
class Chunk:
    source: str
    title: str
    text: str


class PolicyIndex:
    def __init__(self, kb_dir: Path, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.chunks: list[Chunk] = []
        for path in sorted(kb_dir.glob("*.md")):
            self.chunks.extend(self._split(path))
        self.docs = [tokenize(c.title + " " + c.text) for c in self.chunks]
        self.avgdl = sum(map(len, self.docs)) / max(len(self.docs), 1)
        df = Counter(term for doc in self.docs for term in set(doc))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tfs = [Counter(doc) for doc in self.docs]

    @staticmethod
    def _split(path: Path) -> list[Chunk]:
        doc_title, chunks, title, lines = path.stem, [], None, []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                doc_title = line[2:].strip()
            elif line.startswith("## "):
                if title and lines:
                    chunks.append(Chunk(path.name, f"{doc_title} > {title}", "\n".join(lines).strip()))
                title, lines = line[3:].strip(), []
            elif title:
                lines.append(line)
        if title and lines:
            chunks.append(Chunk(path.name, f"{doc_title} > {title}", "\n".join(lines).strip()))
        return chunks

    def search(self, query: str, top_k: int = 3) -> list[tuple[Chunk, float]]:
        terms = tokenize(query)
        scored = []
        for i, tf in enumerate(self.tfs):
            dl = len(self.docs[i])
            score = 0.0
            for t in terms:
                if t not in tf:
                    continue
                f = tf[t]
                score += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            if score > 0:
                scored.append((self.chunks[i], score))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]
