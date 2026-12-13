"""Download and load every model ingestion needs, so the container runs offline afterwards.

Run at image build time: converts a small generated image-only PDF (layout, table and OCR models),
loads the chunker tokenizer and the FastEmbed embedding model.
"""

import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from rag.config import get_settings
from rag.ingest.pdf import _converter, get_chunker
from rag.providers.embeddings import build_embedder


def main() -> None:
    settings = get_settings()
    with tempfile.TemporaryDirectory() as tmp:
        img = Image.new("RGB", (1240, 1754), "white")
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default(size=32)
        draw.text((100, 120), "Warm-up document", fill="black", font=font)
        for row in range(4):
            for col in range(3):
                x, y = 100 + col * 300, 300 + row * 60
                draw.rectangle((x, y, x + 300, y + 60), outline="black")
                draw.text((x + 10, y + 15), f"cell {row}{col}", fill="black", font=font)
        pdf = Path(tmp) / "warmup.pdf"
        img.save(pdf, format="PDF", resolution=150.0)
        result = _converter().convert(pdf)
        print(f"docling warm-up: {result.status}")
    get_chunker(settings.chunk_tokenizer, settings.chunk_max_tokens)
    print("tokenizer loaded")
    if settings.embedding_provider == "fastembed":
        build_embedder(settings).embed_query("warm-up")
        print("embedding model loaded")
    if settings.reranker_enabled:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        reranker = TextCrossEncoder(
            settings.reranker_model,
            cache_dir=str(settings.model_cache_dir) if settings.model_cache_dir else None,
        )
        list(reranker.rerank("warm-up", ["warm-up document"]))
        print("reranker loaded")


if __name__ == "__main__":
    main()
