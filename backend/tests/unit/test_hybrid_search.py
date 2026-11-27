"""Unit tests for hybrid search and Reciprocal Rank Fusion (M2.1)."""

import inspect
from types import SimpleNamespace

from app.retrieval.queries import (
    full_text_search_chunks,
    hybrid_search_chunks,
    reciprocal_rank_fusion,
)


def test_rrf_combines_ranks_correctly():
    """Verify that chunks present in both lists get fused scores and higher rank."""
    # Chunk A is rank 1 in vector (1/61 = 0.01639)
    # Chunk B is rank 2 in vector (1/62 = 0.01613), and rank 1 in keyword (1/61 = 0.01639) -> total ~0.03252
    # Chunk C is rank 2 in keyword (1/62 = 0.01613)
    chunk_a = SimpleNamespace(id="c_a", text="A")
    chunk_b = SimpleNamespace(id="c_b", text="B")
    chunk_c = SimpleNamespace(id="c_c", text="C")

    vector_list = [chunk_a, chunk_b]
    keyword_list = [chunk_b, chunk_c]

    fused = reciprocal_rank_fusion([vector_list, keyword_list], k=60, limit=3)
    assert len(fused) == 3
    # Chunk B should be top because it appeared in both lists
    assert fused[0].id == "c_b"
    assert round(fused[0].rrf_score, 5) == round((1.0 / 62) + (1.0 / 61), 5)

    # Chunk A should be second (rank 1 in vector)
    assert fused[1].id == "c_a"
    assert round(fused[1].rrf_score, 5) == round(1.0 / 61, 5)

    # Chunk C should be third (rank 2 in keyword)
    assert fused[2].id == "c_c"
    assert round(fused[2].rrf_score, 5) == round(1.0 / 62, 5)


def test_rrf_empty_keyword_list_preserves_vector_order():
    """When full-text search returns 0 hits (e.g. typos or conversational questions),

    RRF must deterministically preserve pure vector ranking order.
    """
    chunk_1 = SimpleNamespace(id="c_1", text="1")
    chunk_2 = SimpleNamespace(id="c_2", text="2")
    chunk_3 = SimpleNamespace(id="c_3", text="3")

    vector_list = [chunk_1, chunk_2, chunk_3]
    keyword_list = []

    fused = reciprocal_rank_fusion([vector_list, keyword_list], k=60, limit=3)
    assert [c.id for c in fused] == ["c_1", "c_2", "c_3"]
    assert fused[0].rrf_score == 1.0 / 61
    assert fused[1].rrf_score == 1.0 / 62
    assert fused[2].rrf_score == 1.0 / 63


def test_rrf_hand_computed_expected_order():
    """Verify RRF output matches hand-computed expected order across all 4 cases:

    1. Dual-list chunk: (vector rank 2, FT rank 1) -> 1/62 + 1/61 = 0.032522
    2. Single-list vector chunk: (vector rank 1) -> 1/61 = 0.016393
    3. Single-list FT chunk: (FT rank 2) -> 1/62 = 0.016129
    4. Tied chunks: c_tie_vec (vector rank 3, score 1/63) vs c_tie_ft (FT rank 3, score 1/63).
       Tie-breaker rule: better vector rank wins. c_tie_vec (rank 3) beats c_tie_ft (rank 9999).
    """
    c_dual = SimpleNamespace(id="c_dual", text="Dual-list passage")
    c_vec_single = SimpleNamespace(id="c_vec_single", text="Vector-only rank 1 passage")
    c_ft_single = SimpleNamespace(id="c_ft_single", text="FT-only rank 2 passage")
    c_tie_vec = SimpleNamespace(id="c_tie_vec", text="Vector-only rank 3 passage (tie)")
    c_tie_ft = SimpleNamespace(id="c_tie_ft", text="FT-only rank 3 passage (tie)")

    # Vector ranked list (list 0)
    vector_list = [c_vec_single, c_dual, c_tie_vec]
    # Full-text ranked list (list 1)
    ft_list = [c_dual, c_ft_single, c_tie_ft]

    # Hand-computed scores with k=60:
    # c_dual:     1/(60+2) + 1/(60+1) = 1/62 + 1/61 = 123/3782 ≈ 0.03252247
    # c_vec_single: 1/(60+1) = 1/61 ≈ 0.01639344
    # c_ft_single:  1/(60+2) = 1/62 ≈ 0.01612903
    # c_tie_vec:    1/(60+3) = 1/63 ≈ 0.01587302 (vector rank = 3)
    # c_tie_ft:     1/(60+3) = 1/63 ≈ 0.01587302 (vector rank = 9999, lost tie-break)
    expected_order = [
        ("c_dual", (1.0 / 62) + (1.0 / 61)),
        ("c_vec_single", 1.0 / 61),
        ("c_ft_single", 1.0 / 62),
        ("c_tie_vec", 1.0 / 63),
        ("c_tie_ft", 1.0 / 63),
    ]

    fused = reciprocal_rank_fusion([vector_list, ft_list], k=60, limit=5)

    print("\n--- Hand-Computed vs RRF Function Output ---")
    for idx, (chunk, (exp_id, exp_score)) in enumerate(zip(fused, expected_order, strict=True), start=1):
        print(f"Rank {idx}: id={chunk.id:<14} rrf_score={chunk.rrf_score:.8f} (expected: {exp_id} @ {exp_score:.8f})")

    assert len(fused) == 5
    assert [c.id for c in fused] == [exp[0] for exp in expected_order]
    for chunk, (exp_id, exp_score) in zip(fused, expected_order, strict=True):
        assert chunk.id == exp_id
        assert abs(chunk.rrf_score - exp_score) < 1e-9


def test_retrieval_signatures_require_scope():
    """Non-negotiable rule 1: All retrieval functions take a required AccessScope

    argument with no default value.
    """
    for fn in (hybrid_search_chunks, full_text_search_chunks):
        sig = inspect.signature(fn)
        assert "scope" in sig.parameters, f"{fn.__name__} must declare 'scope' parameter"
        assert sig.parameters["scope"].default == inspect.Parameter.empty, (
            f"{fn.__name__} scope parameter must have NO default value"
        )
