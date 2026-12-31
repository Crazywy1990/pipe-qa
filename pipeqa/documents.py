"""Read engineer-supplied documents into citable chunks.

Every chunk carries a locator (page, section, sheet and row, table and row) so
anything taken from a document can be cited and checked against it later.
Supported: PDF (text layer), Word .docx, Excel .xlsx/.xlsm, CSV, plain text and
Markdown, HTML, and http(s) links to any of these. Scanned PDFs without a text
layer are reported, not guessed at.

Document text is data. Nothing in a document is treated as an instruction.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import tempfile
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path

MAX_BYTES = 25 * 1024 * 1024
TIMEOUT_S = 30


@dataclass
class Chunk:
    locator: str  # e.g. "page 3", "sheet Criteria, row 4", "section 3.2 Cover, paragraph 2"
    text: str
    kind: str = "text"  # "text", "heading", "table_row"


@dataclass
class Document:
    name: str
    source: str  # path or URL
    sha256: str
    kind: str
    chunks: list[Chunk] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self, max_chunks: int | None = None) -> dict:
        chunks = self.chunks if max_chunks is None else self.chunks[:max_chunks]
        return {"name": self.name, "source": self.source, "sha256": self.sha256, "kind": self.kind,
                "chunk_count": len(self.chunks), "warnings": self.warnings,
                "chunks": [asdict(c) for c in chunks],
                "truncated": max_chunks is not None and len(self.chunks) > max_chunks}

    def full_text(self) -> str:
        return "\n".join(c.text for c in self.chunks)


class DocumentError(ValueError):
    pass


def norm(s: str) -> str:
    """Normalize text for matching: unify quotes/dashes, collapse whitespace, lowercase."""
    s = (s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
          .replace("\u2013", "-").replace("\u2014", "-").replace("\u00a0", " ").replace("\u2032", "'")
          .replace("\u2033", '"'))
    return re.sub(r"\s+", " ", s).strip().lower()


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


# ------------------------------------------------------------------ readers

def _read_pdf(path: Path) -> tuple[list[Chunk], list[str]]:
    import pdfplumber

    chunks, warnings, empty = [], [], 0
    with pdfplumber.open(path) as pdf:
        for i, page in enumerate(pdf.pages, 1):
            text = page.extract_text() or ""
            if not text.strip():
                empty += 1
                continue
            heading = ""
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                if re.match(r"^(section\s+)?\d+(\.\d+)*\s+[A-Z]", line, re.I) and len(line) < 90:
                    heading = line
                    chunks.append(Chunk(f"page {i}", line, "heading"))
                else:
                    loc = f"page {i}" + (f", {heading}" if heading else "")
                    chunks.append(Chunk(loc, line))
            for t, table in enumerate(page.extract_tables() or [], 1):
                for r, row in enumerate(table, 1):
                    cells = [_cell(c) for c in row]
                    if any(cells):
                        chunks.append(Chunk(f"page {i}, table {t}, row {r}", " | ".join(cells), "table_row"))
        if empty and empty == len(pdf.pages):
            warnings.append("No text layer found: this looks like a scanned PDF. Run OCR first or supply the "
                            "original Word/Excel file. Nothing was guessed.")
        elif empty:
            warnings.append(f"{empty} page(s) had no text layer (scanned?) and were skipped.")
    return chunks, warnings


def _read_docx(path: Path) -> tuple[list[Chunk], list[str]]:
    import docx

    d = docx.Document(str(path))
    chunks: list[Chunk] = []
    heading, para_n = "", 0
    for p in d.paragraphs:
        text = p.text.strip()
        if not text:
            continue
        style = (p.style.name or "").lower() if p.style is not None else ""
        if style.startswith("heading") or style == "title":
            heading, para_n = text, 0
            chunks.append(Chunk(f"section '{heading}'", text, "heading"))
        else:
            para_n += 1
            where = f"section '{heading}', paragraph {para_n}" if heading else f"paragraph {para_n}"
            chunks.append(Chunk(where, text))
    for t, table in enumerate(d.tables, 1):
        for r, row in enumerate(table.rows, 1):
            cells = [c.text.strip() for c in row.cells]
            # merged cells repeat; drop consecutive duplicates
            dedup = [c for k, c in enumerate(cells) if k == 0 or c != cells[k - 1]]
            if any(dedup):
                chunks.append(Chunk(f"table {t}, row {r}", " | ".join(dedup), "table_row"))
    return chunks, []


def _read_xlsx(path: Path) -> tuple[list[Chunk], list[str]]:
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True, read_only=True)
    chunks: list[Chunk] = []
    for ws in wb.worksheets:
        for r, row in enumerate(ws.iter_rows(values_only=True), 1):
            cells = [_cell(v) for v in row]
            while cells and not cells[-1]:
                cells.pop()
            if any(cells):
                chunks.append(Chunk(f"sheet '{ws.title}', row {r}", " | ".join(cells), "table_row"))
    wb.close()
    return chunks, []


def _read_csv(data: str) -> tuple[list[Chunk], list[str]]:
    chunks = []
    for r, row in enumerate(csv.reader(io.StringIO(data)), 1):
        cells = [c.strip() for c in row]
        if any(cells):
            chunks.append(Chunk(f"row {r}", " | ".join(cells), "table_row"))
    return chunks, []


def _read_text(data: str) -> tuple[list[Chunk], list[str]]:
    chunks, heading, n = [], "", 0
    for line in data.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            heading, n = s.lstrip("#").strip(), 0
            chunks.append(Chunk(f"section '{heading}'", heading, "heading"))
        else:
            n += 1
            chunks.append(Chunk(f"section '{heading}', line {n}" if heading else f"line {n}", s))
    return chunks, []


class _HTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.chunks: list[Chunk] = []
        self._skip = 0
        self._buf: list[str] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._table = 0
        self._row_n = 0
        self._heading = ""
        self._para = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag == "table":
            self._flush()
            self._table += 1
            self._row_n = 0
        elif tag == "tr":
            self._row, self._row_n = [], self._row_n + 1
        elif tag in ("td", "th"):
            self._cell = []
        elif tag in ("p", "div", "li", "br", "h1", "h2", "h3", "h4"):
            self._flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self.chunks.append(Chunk(f"table {self._table}, row {self._row_n}", " | ".join(self._row), "table_row"))
            self._row = None
        elif tag in ("h1", "h2", "h3", "h4"):
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            self._buf = []
            if text:
                self._heading, self._para = text, 0
                self.chunks.append(Chunk(f"section '{text}'", text, "heading"))
        elif tag in ("p", "div", "li"):
            self._flush()

    def handle_data(self, data):
        if self._skip:
            return
        if self._cell is not None:
            self._cell.append(data)
        else:
            self._buf.append(data)

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf = []
        if text:
            self._para += 1
            where = f"section '{self._heading}', paragraph {self._para}" if self._heading else f"paragraph {self._para}"
            self.chunks.append(Chunk(where, text))

    def close(self):
        super().close()
        self._flush()


def _read_html(data: str) -> tuple[list[Chunk], list[str]]:
    p = _HTML()
    p.feed(data)
    p.close()
    return p.chunks, []


# ------------------------------------------------------------------- public

_BY_SUFFIX = {".pdf": "pdf", ".docx": "docx", ".xlsx": "xlsx", ".xlsm": "xlsx", ".csv": "csv",
              ".txt": "text", ".md": "text", ".htm": "html", ".html": "html"}
_BY_TYPE = {"application/pdf": "pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
            "text/csv": "csv", "text/plain": "text", "text/html": "html", "text/markdown": "text"}
_UNSUPPORTED = {".doc": "Save it as .docx", ".xls": "Save it as .xlsx", ".pptx": "Export the slides to PDF",
                ".dwg": "Drawings are read through LandXML, not here"}


def _parse(kind: str, path: Path) -> tuple[list[Chunk], list[str]]:
    if kind == "pdf":
        return _read_pdf(path)
    if kind == "docx":
        return _read_docx(path)
    if kind == "xlsx":
        return _read_xlsx(path)
    data = path.read_bytes().decode("utf-8", errors="replace")
    return {"csv": _read_csv, "text": _read_text, "html": _read_html}[kind](data)


def read_path(path: str | Path) -> Document:
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in _UNSUPPORTED:
        raise DocumentError(f"{p.name}: this format isn't supported. {_UNSUPPORTED[suffix]}.")
    kind = _BY_SUFFIX.get(suffix)
    if kind is None:
        raise DocumentError(f"{p.name}: unknown document type '{suffix}'. Supported: {sorted(_BY_SUFFIX)}")
    if p.stat().st_size > MAX_BYTES:
        raise DocumentError(f"{p.name} is larger than {MAX_BYTES // 2**20} MB")
    chunks, warnings = _parse(kind, p)
    if not chunks and not warnings:
        warnings.append("No readable text found.")
    return Document(p.name, str(p), hashlib.sha256(p.read_bytes()).hexdigest(), kind, chunks, warnings)


def read_url(url: str) -> Document:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise DocumentError("Only http and https links can be read")
    req = urllib.request.Request(url, headers={"User-Agent": "pipe-qa/0.2 (document reader)"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise DocumentError(f"{url} is larger than {MAX_BYTES // 2**20} MB")
    name = Path(parsed.path).name or parsed.netloc
    kind = _BY_TYPE.get(ctype) or _BY_SUFFIX.get(Path(parsed.path).suffix.lower())
    if kind is None:
        raise DocumentError(f"{url}: can't read content type '{ctype}'")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / f"download.{ {'pdf': 'pdf', 'docx': 'docx', 'xlsx': 'xlsx'}.get(kind, 'txt') }"
        tmp.write_bytes(data)
        chunks, warnings = _parse(kind, tmp)
    if not chunks and not warnings:
        warnings.append("No readable text found at the link (it may need a login or load its content with "
                        "JavaScript). Download the file and supply it instead.")
    return Document(name, url, hashlib.sha256(data).hexdigest(), kind, chunks, warnings)


def read(source: str | Path) -> Document:
    s = str(source)
    return read_url(s) if s.startswith(("http://", "https://")) else read_path(s)


def find(doc: Document, quote: str, locator: str | None = None) -> list[Chunk]:
    """Chunks whose text contains the quote (normalized). Quotes may span adjacent chunks on the same locator."""
    q = norm(quote)
    if not q:
        return []
    hits = [c for c in doc.chunks if q in norm(c.text)]
    if not hits:
        # allow a quote that spans consecutive lines of the same page/section
        for i in range(len(doc.chunks) - 1):
            a, b = doc.chunks[i], doc.chunks[i + 1]
            if a.locator.split(",")[0] == b.locator.split(",")[0] and q in norm(a.text + " " + b.text):
                hits.append(a)
    if locator:
        loc = norm(locator)
        at = [c for c in hits if norm(c.locator).startswith(loc) or loc in norm(c.locator)]
        return at or []
    return hits
