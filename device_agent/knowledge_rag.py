"""Local RAG retrieval over care protocols and markdown knowledge documents."""

import json
import math
import re
from collections import Counter
from pathlib import Path


def _tokenize(text):
    lower = (text or "").lower()
    words = re.findall(r"[a-z0-9_]+", lower)
    cjk = re.findall(r"[\u4e00-\u9fff]", lower)
    bigrams = [cjk[i] + cjk[i + 1] for i in range(len(cjk) - 1)]
    return words + cjk + bigrams


class KnowledgeRAG:
    """Chunked BM25-style retrieval over the local knowledge directory."""

    def __init__(self, root=None):
        self.root = Path(root) if root is not None else Path(__file__).resolve().parents[1] / "knowledge"

    def chunks(self):
        items = []
        if not self.root.is_dir():
            return items
        for path in sorted(self.root.iterdir()):
            if not path.is_file():
                continue
            if path.suffix == ".json":
                items.extend(self._load_json_chunks(path))
            elif path.suffix in (".md", ".txt"):
                items.extend(self._load_text_chunks(path))
        return items

    def _load_json_chunks(self, path):
        data = json.loads(path.read_text(encoding="utf-8"))
        chunks = []
        scope = data.get("scope", "")
        for entry in data.get("entries", []):
            text = (
                f"{entry.get('id', '')} {entry.get('topic', '')} {entry.get('title', '')} "
                f"来源:{entry.get('source', '')} {entry.get('source_summary', '')} "
                f"{entry.get('implementation_note', '')} 工作流:{entry.get('workflow', '')}"
            ).strip()
            chunks.append(
                {
                    "id": entry.get("id", path.name),
                    "topic": entry.get("topic", "protocol"),
                    "title": entry.get("title", entry.get("id", path.name)),
                    "source": entry.get("source") or path.name,
                    "content": json.dumps(entry, ensure_ascii=False),
                    "searchText": f"{text} {scope}",
                }
            )
        if data.get("action_policies"):
            chunks.append(
                {
                    "id": "KB-ACTION-POLICIES",
                    "topic": "action_policies",
                    "title": "事件响应动作策略表 (action_policies)",
                    "source": path.name,
                    "content": json.dumps(data["action_policies"], ensure_ascii=False),
                    "searchText": "动作策略 action_policies " + json.dumps(data["action_policies"], ensure_ascii=False),
                }
            )
        if data.get("failure_policies"):
            chunks.append(
                {
                    "id": "KB-FAILURE-POLICIES",
                    "topic": "failure_policies",
                    "title": "设备执行失败降级策略表 (failure_policies)",
                    "source": path.name,
                    "content": json.dumps(data["failure_policies"], ensure_ascii=False),
                    "searchText": "失败降级 failure_policies 兜底 " + json.dumps(data["failure_policies"], ensure_ascii=False),
                }
            )
        return chunks

    def _load_text_chunks(self, path):
        raw = path.read_text(encoding="utf-8")
        sections = [part.strip() for part in re.split(r"\n(?=#+\s)", raw) if part.strip()]
        chunks = []
        for idx, section in enumerate(sections or [raw.strip()]):
            if not section:
                continue
            first_line = section.splitlines()[0].lstrip("# ").strip()
            chunks.append(
                {
                    "id": f"{path.stem}-{idx + 1}",
                    "topic": path.stem,
                    "title": first_line[:80] or path.name,
                    "source": path.name,
                    "content": section,
                    "searchText": section,
                }
            )
        return chunks

    def search(self, query, top_k=3):
        if not isinstance(query, str) or not query.strip():
            return {"query": query or "", "retrievalMode": "lexical", "matches": []}
        limit = max(1, min(int(top_k or 3), 8))
        docs = self.chunks()
        if not docs:
            return {"query": query, "retrievalMode": "lexical", "matches": []}
        q_tokens = _tokenize(query)
        doc_tokens = [_tokenize(d["searchText"]) for d in docs]
        avg_len = sum(len(t) for t in doc_tokens) / max(len(doc_tokens), 1)
        df = Counter()
        for tokens in doc_tokens:
            for tok in set(tokens):
                df[tok] += 1
        n_docs = len(docs)
        scored = []
        for doc, tokens in zip(docs, doc_tokens):
            tf = Counter(tokens)
            score = 0.0
            for tok in q_tokens:
                if tok not in tf:
                    continue
                idf = math.log((n_docs - df[tok] + 0.5) / (df[tok] + 0.5) + 1.0)
                k1, b = 1.5, 0.75
                denom = tf[tok] + k1 * (1.0 - b + b * (len(tokens) / max(avg_len, 1.0)))
                score += idf * (tf[tok] * (k1 + 1.0)) / max(denom, 1e-9)
            if score > 0:
                scored.append((score, doc))
        scored.sort(key=lambda item: item[0], reverse=True)
        matches = [
            {
                "id": doc["id"],
                "topic": doc["topic"],
                "title": doc["title"],
                "source": doc["source"],
                "score": round(score, 4),
                "content": doc["content"],
            }
            for score, doc in scored[:limit]
        ]
        return {"query": query, "retrievalMode": "lexical", "matches": matches}
