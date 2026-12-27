"""Local Persian document retrieval. Importing files never sends them to a provider."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import io
import json
import math
import re
import sqlite3
import unicodedata

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_LETTERS = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه", "ؤ": "و", "إ": "ا", "أ": "ا", "ـ": ""})
_STOP = set("از به در که و یا را با برای این آن یک می هست است بود شود شده های ها من شما چه چقدر چند لطفا آیا داریم دارید میخواهم میخوام بگو میشه چیه چیست مورد درباره تا روی بعد قبل".split())
_ALIASES = {"هزینه": "قیمت", "قیمتش": "قیمت", "مبلغ": "قیمت", "نرخ": "قیمت", "بها": "قیمت", "بهای": "قیمت", "کنسل": "لغو", "کنسلی": "لغو", "نوبت": "رزرو", "بوک": "رزرو", "کوتاه": "کوتاهی", "اصلاح": "کوتاهی", "موها": "مو", "ناخنها": "ناخن", "باز": "ساعت", "تعطیل": "ساعت"}
_INSTRUCTION = re.compile(r"ignore.{0,35}(previous|instructions)|system\s*prompt|developer\s*message|<\s*/?(system|developer)|دستور.{0,30}(نادیده|فراموش)|نقش.{0,25}(تغییر|عوض)|api[_ -]?key|sk-[A-Za-z0-9_-]{12,}", re.I)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text)).translate(_DIGITS).translate(_LETTERS)
    text = re.sub(r"[\u064b-\u065f\u0670]", "", text)
    text = re.sub(r"[\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text)
    text = text.replace("\u200c", " ").replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"[^\S\n\f]+", " ", text).strip()


def tokens(text: str) -> list[str]:
    result = []
    for token in re.findall(r"[\w]+", normalize(text).lower()):
        token = _ALIASES.get(token, token)
        if token not in _STOP and len(token) > 1:
            result.append(token)
    return result


def is_instruction(text: str) -> bool:
    return bool(_INSTRUCTION.search(normalize(text)))


def token_cost(text: str) -> int:
    # Persian tokenization is more expensive than English. Bound both words and
    # characters so a single very long token cannot exceed the budget.
    return max(len(text.split()) * 2, math.ceil(len(text) / 3))


def chunk_text(text: str, max_tokens: int = 420, overlap_tokens: int = 65) -> list[dict]:
    if max_tokens < 40 or overlap_tokens < 0 or overlap_tokens >= max_tokens // 2:
        raise ValueError("بودجهٔ قطعه یا هم‌پوشانی معتبر نیست.")
    chunks, section = [], "متن اصلی"
    for page_no, page in enumerate(normalize(text).split("\f"), 1):
        current: list[str] = []

        def emit():
            if current:
                body = "\n".join(current).strip()
                chunks.append({"text": body, "page": page_no, "section": section, "tokens": token_cost(body), "quarantined": is_instruction(body)})

        for paragraph in re.split(r"\n\s*\n", page):
            if not paragraph.strip():
                continue
            lines = paragraph.splitlines()
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                if re.match(r"^#{1,6}\s+", line) or (len(line) < 90 and line.endswith(":") and len(line.split()) < 12):
                    emit()
                    current = []
                    section = re.sub(r"^#+\s*", "", line).rstrip(":")
                    continue
                sentences = re.split(r"(?<=[.!؟?؛])\s+", line)
                units = []
                for sentence in sentences:
                    if token_cost(sentence) <= max_tokens:
                        units.append(sentence)
                        continue
                    words, part = re.findall(r"\S{1," + str(max_tokens * 2) + r"}", sentence), []
                    for word in words:
                        if part and token_cost(" ".join(part + [word])) > max_tokens:
                            units.append(" ".join(part))
                            part = []
                        part.append(word)
                    if part:
                        units.append(" ".join(part))
                for unit in units:
                    if current and token_cost("\n".join(current + [unit])) > max_tokens:
                        emit()
                        tail = []
                        for previous in reversed(current):
                            if token_cost("\n".join([previous] + tail)) > overlap_tokens:
                                break
                            tail.insert(0, previous)
                        current = tail
                        if token_cost("\n".join(current + [unit])) > max_tokens:
                            current = []
                    current.append(unit)
        emit()
    return [{**chunk, "index": i + 1} for i, chunk in enumerate(chunks)]


class KnowledgeBase:
    def __init__(self, db_path, *, max_tokens=420, overlap_tokens=65, embedder=None):
        self.path = str(db_path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.max_tokens, self.overlap_tokens, self.embedder = max_tokens, overlap_tokens, embedder
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS knowledge_documents (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
                    created_at TEXT NOT NULL, character_count INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS knowledge_chunks (
                    id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
                    chunk_index INTEGER NOT NULL, page INTEGER NOT NULL, section TEXT NOT NULL,
                    content TEXT NOT NULL, token_count INTEGER NOT NULL, quarantined INTEGER NOT NULL DEFAULT 0,
                    embedding TEXT);
                CREATE INDEX IF NOT EXISTS idx_knowledge_document ON knowledge_chunks(document_id);
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def import_text(self, name: str, text: str) -> dict:
        name = Path(str(name).replace("\\", "/")).name[:200]
        text = normalize(text)
        if not name or not text:
            raise ValueError("نام و متن سند الزامی است.")
        if len(text) > 2_000_000:
            raise ValueError("متن سند بیش از حد بزرگ است؛ حداکثر دو میلیون نویسه.")
        digest = sha256(text.encode("utf-8")).hexdigest()
        document_id = digest[:20]
        with self._connect() as db:
            old = db.execute("SELECT id FROM knowledge_documents WHERE digest=?", (digest,)).fetchone()
            if old:
                return {**next(x for x in self.documents() if x["id"] == old["id"]), "duplicate": True}
            chunks = chunk_text(text, self.max_tokens, self.overlap_tokens)
            if not chunks:
                raise ValueError("متن قابل استفاده‌ای در سند پیدا نشد.")
            db.execute("INSERT INTO knowledge_documents VALUES(?,?,?,?,?)", (document_id, name, digest, datetime.now(timezone.utc).isoformat(), len(text)))
            for chunk in chunks:
                embedding = self.embedder(chunk["text"]) if self.embedder and not chunk["quarantined"] else None
                db.execute("INSERT INTO knowledge_chunks VALUES(?,?,?,?,?,?,?,?,?)", (f"{document_id}:{chunk['index']}", document_id, chunk["index"], chunk["page"], chunk["section"], chunk["text"], chunk["tokens"], int(chunk["quarantined"]), json.dumps(embedding) if embedding else None))
        return {**next(x for x in self.documents() if x["id"] == document_id), "duplicate": False}

    def import_file(self, name: str, data: bytes) -> dict:
        if len(data) > 15 * 1024 * 1024:
            raise ValueError("حداکثر اندازهٔ فایل ۱۵ مگابایت است.")
        suffix = Path(name).suffix.lower()
        if suffix == ".pdf":
            try:
                from pypdf import PdfReader
                reader = PdfReader(io.BytesIO(data))
                if reader.is_encrypted:
                    raise ValueError("PDF رمزگذاری شده پشتیبانی نمی‌شود.")
                text = "\f".join(page.extract_text() or "" for page in reader.pages)
            except ImportError as exc:
                raise ValueError("برای خواندن PDF وابستگی pypdf را نصب کنید.") from exc
            except Exception as exc:
                raise ValueError("خواندن PDF ممکن نشد. فایل متنی یا PDF دارای متن انتخاب کنید.") from exc
            if not text.strip():
                raise ValueError("PDF متن قابل استخراج ندارد؛ نسخهٔ متنی یا OCR شده را بارگذاری کنید.")
        elif suffix in {".txt", ".md", ".csv", ".json"}:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError("فایل متنی باید با UTF-8 ذخیره شده باشد.") from exc
            if suffix == ".json":
                try:
                    text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
                except json.JSONDecodeError as exc:
                    raise ValueError("ساختار JSON معتبر نیست.") from exc
        else:
            raise ValueError("فرمت‌های مجاز: TXT، MD، PDF، CSV و JSON.")
        return self.import_text(name, text)

    def documents(self) -> list[dict]:
        with self._connect() as db:
            return [dict(row) for row in db.execute("""SELECT d.*, COUNT(c.id) AS chunk_count,
                COALESCE(SUM(c.quarantined),0) AS quarantined_count FROM knowledge_documents d
                LEFT JOIN knowledge_chunks c ON c.document_id=d.id GROUP BY d.id ORDER BY d.created_at DESC""")]

    def delete_document(self, document_id: str) -> bool:
        with self._connect() as db:
            return db.execute("DELETE FROM knowledge_documents WHERE id=?", (document_id,)).rowcount > 0

    def search(self, query: str, limit=5) -> list[dict]:
        query_tokens = tokens(query)
        if not query_tokens:
            return []
        with self._connect() as db:
            rows = [dict(x) for x in db.execute("""SELECT c.*, d.name FROM knowledge_chunks c
                JOIN knowledge_documents d ON c.document_id=d.id WHERE c.quarantined=0""")]
        if not rows:
            return []
        counts = [Counter(tokens(row["section"] + " " + row["content"])) for row in rows]
        avg_len = sum(sum(count.values()) for count in counts) / len(counts) or 1
        dfs = {word: sum(word in c for c in counts) for word in set(query_tokens)}
        qset, results = set(query_tokens), []
        query_vector = self.embedder(normalize(query)) if self.embedder else None
        for row, count in zip(rows, counts):
            matched = qset.intersection(count)
            if not matched:
                continue
            score = 0.0
            for word in matched:
                frequency = count[word]
                idf = math.log(1 + (len(rows) - dfs[word] + 0.5) / (dfs[word] + 0.5))
                score += idf * (frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * sum(count.values()) / avg_len)))
            coverage = len(matched) / len(qset)
            score *= 0.4 + coverage
            if normalize(query).lower() in normalize(row["content"]).lower():
                score += 1.5
            if matched.intersection(tokens(row["section"])):
                score += 0.5
            if query_vector and row["embedding"]:
                vector = json.loads(row["embedding"])
                if len(vector) == len(query_vector):
                    denominator = math.sqrt(sum(x*x for x in vector) * sum(x*x for x in query_vector)) or 1
                    score += max(0, sum(a*b for a, b in zip(vector, query_vector)) / denominator)
            results.append({"id": row["id"], "document_id": row["document_id"], "name": row["name"], "page": row["page"], "section": row["section"], "chunk_index": row["chunk_index"], "text": row["content"], "score": round(score, 4), "coverage": round(coverage, 3)})
        results.sort(key=lambda x: x["score"], reverse=True)
        # Suppress almost identical overlap chunks while keeping distinct evidence.
        selected, seen = [], []
        for item in results:
            terms = set(tokens(item["text"]))
            if any(len(terms & old) / max(len(terms | old), 1) > 0.86 for old in seen):
                continue
            selected.append(item)
            seen.append(terms)
            if len(selected) >= min(max(int(limit), 1), 12):
                break
        return selected
