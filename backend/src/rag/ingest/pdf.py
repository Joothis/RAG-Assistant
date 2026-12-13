"""PDF parsing with Docling: layout, tables, OCR for pages without a text layer, and
structure-aware chunking with the HybridChunker (headings and table headers kept with chunks)."""

import re
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from rag.ingest.types import ParsedChunk, ParseError, ParseResult, clamp_section_path
from rag.log import get_logger

if TYPE_CHECKING:
    from docling.document_converter import DocumentConverter
    from docling_core.transforms.chunker.hybrid_chunker import HybridChunker

log = get_logger(__name__)
_SAFE_NAME = re.compile(r"[^0-9A-Za-z_.-]")


def _error_sources(errors: Sequence[Any]) -> str:
    """Summarise Docling ErrorItems by component and module only.

    `error_message` is `str(exc)` of arbitrary pipeline exceptions and can quote document text
    or server paths (e.g. the staging file), so it never reaches messages that are stored in
    ingestion_events or returned by the admin API. Component and module are code-defined names;
    they are still reduced to identifier characters and truncated."""
    sources: list[str] = []
    for item in errors:
        component = getattr(item, "component_type", "")
        component = getattr(component, "value", component)
        module = getattr(item, "module_name", "") or "-"
        label = f"{_SAFE_NAME.sub('', str(component))[:32]}/{_SAFE_NAME.sub('', str(module))[:64]}"
        if label not in sources:
            sources.append(label)
    shown = ", ".join(sources[:5])
    return f"{len(errors)} error(s){': ' + shown if shown else ''}"


@lru_cache
def _converter() -> "DocumentConverter":
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    options = PdfPipelineOptions()
    options.do_ocr = True  # OcrAutoOptions: OCR only regions with no text layer (scanned pages)
    options.do_table_structure = True
    options.document_timeout = 300
    return DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)},
    )


@lru_cache
def get_chunker(tokenizer_model: str, max_tokens: int) -> "HybridChunker":
    from docling_core.transforms.chunker.hierarchical_chunker import (
        ChunkingDocSerializer,
        ChunkingSerializerProvider,
    )
    from docling_core.transforms.chunker.hybrid_chunker import HybridChunker
    from docling_core.transforms.chunker.tokenizer.huggingface import HuggingFaceTokenizer
    from docling_core.transforms.serializer.markdown import MarkdownTableSerializer
    from docling_core.types.doc.document import DoclingDocument

    class MarkdownTables(ChunkingSerializerProvider):
        """Tables as Markdown: the first row is always rendered as the header, and the
        HybridChunker repeats it in every chunk of a split table. The default triplet format
        keys cells by column index when Docling does not detect a header row."""

        def get_serializer(self, doc: DoclingDocument) -> ChunkingDocSerializer:
            return ChunkingDocSerializer(doc=doc, table_serializer=MarkdownTableSerializer())

    tokenizer = HuggingFaceTokenizer.from_pretrained(
        model_name=tokenizer_model, max_tokens=max_tokens
    )
    return HybridChunker(
        tokenizer=tokenizer,
        merge_peers=True,
        repeat_table_header=True,
        serializer_provider=MarkdownTables(),
    )


def count_tokens(tokenizer_model: str, max_tokens: int, text: str) -> int:
    return int(get_chunker(tokenizer_model, max_tokens).tokenizer.count_tokens(text))


def parse_pdf(path: Path, tokenizer_model: str, max_tokens: int) -> ParseResult:
    from docling.datamodel.base_models import ConversionStatus
    from docling_core.transforms.chunker.doc_chunk import DocMeta

    try:
        result = _converter().convert(path, raises_on_error=False)
    except Exception as exc:
        # Class name only: exception text may quote document content (ADR 0003).
        raise ParseError(f"Docling failed: {exc.__class__.__name__}") from exc
    if result.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
        status = getattr(result.status, "name", "UNKNOWN")
        log.warning("docling_conversion_failed", status=status, errors=len(result.errors))
        raise ParseError(f"Docling conversion failed: {status} ({_error_sources(result.errors)})")

    doc = result.document
    chunker = get_chunker(tokenizer_model, max_tokens)
    chunks: list[ParsedChunk] = []
    for chunk in chunker.chunk(dl_doc=doc):
        text = chunker.contextualize(chunk=chunk)
        if not text.strip():
            continue
        meta = cast(DocMeta, chunk.meta)  # HybridChunker always yields DocChunk/DocMeta
        pages = sorted({prov.page_no for item in meta.doc_items for prov in item.prov})
        labels = {str(item.label) for item in meta.doc_items}
        headings = meta.headings or []
        chunks.append(
            ParsedChunk(
                text=text,
                chunk_type="table" if "table" in labels else "text",
                token_count=int(chunker.tokenizer.count_tokens(text)),
                page_start=pages[0] if pages else None,
                page_end=pages[-1] if pages else None,
                section_path=clamp_section_path(headings),
            )
        )

    page_count = len(doc.pages)
    warnings: list[str] = []
    if result.status == ConversionStatus.PARTIAL_SUCCESS:
        warnings.append("Docling reported partial success")
    if result.errors:
        warnings.append(f"Docling reported {_error_sources(result.errors)}")
    if not chunks:
        raise ParseError(f"no text extracted from {page_count} page(s)")
    covered = {p for c in chunks for p in range(c.page_start or 0, (c.page_end or -1) + 1)}
    missing = [p for p in range(1, page_count + 1) if p not in covered]
    if missing:
        warnings.append(f"no text extracted from page(s) {missing}")
    return ParseResult(chunks=chunks, page_count=page_count, warnings=warnings)
