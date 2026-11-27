"""Unit test for chunk text capping."""

from app.ingestion.chunker import MAX_CHUNK_CHARS, TARGET_CHUNK_CHARS, chunk_text_content


def test_chunk_text_capping_with_sentences() -> None:
    """Normal text with sentence boundaries is grouped up to target_chars."""
    sentence = "This is a sentence describing Apple products and financial results."
    long_text = ". ".join([sentence] * 50) + "."
    slices = chunk_text_content(long_text, target_chars=TARGET_CHUNK_CHARS, max_chars=MAX_CHUNK_CHARS)
    assert len(slices) > 1
    for s in slices:
        assert len(s) <= MAX_CHUNK_CHARS + 50


def test_chunk_text_capping_unbroken_text() -> None:
    """Unbroken text without period delimiters is capped near target and max chars."""
    unbroken_giant = "word " * 3000  # 15,000 characters with no periods
    slices = chunk_text_content(unbroken_giant, target_chars=TARGET_CHUNK_CHARS, max_chars=MAX_CHUNK_CHARS)
    assert len(slices) == 7
    for s in slices:
        assert len(s) <= MAX_CHUNK_CHARS
