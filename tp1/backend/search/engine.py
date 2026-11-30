"""Search engine supporting Cosine, Inner Product (P.I), and Boolean Logic
over inverted_index, doc_term_matrix, or term_doc_matrix."""
import math
import time

from indexing.inverted_index import build_inverted_index
from indexing.matrices import build_doc_term_matrix, build_term_doc_matrix
from indexing.vocabulary import build_positions, build_vocabulary
from indexing.weighting import (
    bow_weights,
    compute_idf,
    compute_weights,
    count_terms,
    f_weights,
    tf_weights,
)
from nlp.pipeline import preprocess


# ---------------------------------------------------------------------------
# Index preparation & lightweight in-memory cache
# ---------------------------------------------------------------------------

_INDEX_CACHE: dict[tuple, dict] = {}
_MAX_CACHE_ENTRIES = 4


def build_search_bundle(documents, pipeline, model, structure):
    """Preprocess documents and build only the requested model + structure for search."""
    doc_ids = [doc["id"] for doc in documents]
    docs_tokens = [preprocess(doc["text"], pipeline) for doc in documents]
    vocabulary = build_vocabulary(docs_tokens)
    positions = build_positions(vocabulary)
    docs_counts = [count_terms(tokens) for tokens in docs_tokens]
    idf = compute_idf(docs_counts) if model == "tfidf" else {}
    doc_weights = compute_weights(model, docs_counts, idf)

    if structure == "inverted_index":
        data = build_inverted_index(doc_weights, doc_ids)
    elif structure == "doc_term_matrix":
        data = build_doc_term_matrix(doc_weights, positions)
    elif structure == "term_doc_matrix":
        data = build_term_doc_matrix(build_doc_term_matrix(doc_weights, positions))
    else:
        raise ValueError(f"Unknown structure: {structure}")

    # Precompute L2 norms per document index (0..N-1) for cosine similarity
    doc_norms = [math.sqrt(sum(w * w for w in weights.values())) for weights in doc_weights]

    return {
        "documents": documents,
        "doc_ids": doc_ids,
        "id_to_idx": {doc_id: idx for idx, doc_id in enumerate(doc_ids)},
        "positions": positions,
        "idf": idf,
        "data": data,
        "doc_norms": doc_norms,
        "model": model,
        "structure": structure,
    }


def get_cached_bundle(dataset, n_documents, pipeline, model, structure, loader_fn):
    """Return a cached search bundle or build and cache it."""
    key = (dataset, n_documents, tuple(pipeline), model, structure)
    if key in _INDEX_CACHE:
        return _INDEX_CACHE[key]
    documents = loader_fn(dataset, n_documents)
    bundle = build_search_bundle(documents, pipeline, model, structure)
    if len(_INDEX_CACHE) >= _MAX_CACHE_ENTRIES:
        _INDEX_CACHE.pop(next(iter(_INDEX_CACHE)))
    _INDEX_CACHE[key] = bundle
    return bundle


# ---------------------------------------------------------------------------
# Query weighting
# ---------------------------------------------------------------------------

def compute_query_weights(query_tokens, model, idf):
    """Compute {term: weight} for the query using the same weighting model as the index."""
    counts = count_terms(query_tokens)
    if not counts:
        return {}
    if model == "bow":
        return bow_weights(counts)
    if model == "f":
        return f_weights(counts)
    if model == "tf":
        return tf_weights(counts)
    if model == "tfidf":
        tf = tf_weights(counts)
        return {term: tf[term] * idf[term] for term in tf if term in idf}
    raise ValueError(f"Unknown model: {model}")


# ---------------------------------------------------------------------------
# Vector-space scoring (Cosine & Inner Product)
# ---------------------------------------------------------------------------

def _dot_products_from_structure(bundle, q_weights):
    """Compute dot(doc, query) for all matching documents using the selected structure."""
    structure = bundle["structure"]
    data = bundle["data"]
    positions = bundle["positions"]
    id_to_idx = bundle["id_to_idx"]
    dots = {}

    if structure == "inverted_index":
        for term, w_q in q_weights.items():
            if w_q == 0:
                continue
            for doc_id, w_d in data.get(term, ()):
                idx = id_to_idx[doc_id]
                dots[idx] = dots.get(idx, 0.0) + w_d * w_q
    elif structure == "doc_term_matrix":
        active_cols = [(positions[t], w_q) for t, w_q in q_weights.items() if t in positions and w_q != 0]
        if not active_cols:
            return dots
        for idx, row in enumerate(data):
            total = 0.0
            for col, w_q in active_cols:
                w_d = row[col]
                if w_d:
                    total += w_d * w_q
            if total > 0.0:
                dots[idx] = total
    elif structure == "term_doc_matrix":
        for term, w_q in q_weights.items():
            if w_q == 0 or term not in positions:
                continue
            row = data[positions[term]]
            for idx, w_d in enumerate(row):
                if w_d:
                    dots[idx] = dots.get(idx, 0.0) + w_d * w_q
    return dots


def _score_vector_space(bundle, query, pipeline, similarity):
    query_tokens = preprocess(query, pipeline)
    q_weights = compute_query_weights(query_tokens, bundle["model"], bundle["idf"])
    if not q_weights:
        return [], query_tokens

    dots = _dot_products_from_structure(bundle, q_weights)
    if similarity == "inner_product":
        scored = [(idx, score) for idx, score in dots.items() if score > 0]
        return scored, query_tokens

    # Cosine similarity
    q_norm = math.sqrt(sum(w * w for w in q_weights.values()))
    if q_norm == 0.0:
        return [], query_tokens
    doc_norms = bundle["doc_norms"]
    scored = []
    for idx, dot in dots.items():
        d_norm = doc_norms[idx]
        if d_norm > 0.0 and dot > 0.0:
            scored.append((idx, dot / (d_norm * q_norm)))
    return scored, query_tokens


# ---------------------------------------------------------------------------
# Boolean logic parsing & evaluation
# ---------------------------------------------------------------------------

def _tokenize_boolean(query):
    """Split a boolean query into operators ('AND', 'OR', 'NOT', '(', ')') and raw terms."""
    tokens = []
    current = []
    for ch in query:
        if ch in ("(", ")"):
            if current:
                tokens.append("".join(current))
                current = []
            tokens.append(ch)
        elif ch.isspace():
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(ch)
    if current:
        tokens.append("".join(current))

    normalized = []
    for tok in tokens:
        upper = tok.upper()
        if upper in ("AND", "OR", "NOT") or tok in ("(", ")"):
            normalized.append(upper)
        else:
            normalized.append(tok)
    return normalized


def _docs_for_term(bundle, term):
    """Return the set of document indices (0..N-1) containing `term` using the selected structure."""
    structure = bundle["structure"]
    data = bundle["data"]
    positions = bundle["positions"]
    id_to_idx = bundle["id_to_idx"]

    if structure == "inverted_index":
        return {id_to_idx[doc_id] for doc_id, w in data.get(term, ()) if w > 0}
    if term not in positions:
        return set()
    col_or_row = positions[term]
    if structure == "doc_term_matrix":
        return {idx for idx, row in enumerate(data) if row[col_or_row] > 0}
    if structure == "term_doc_matrix":
        return {idx for idx, w in enumerate(data[col_or_row]) if w > 0}
    return set()


def _score_boolean(bundle, query, pipeline):
    raw_tokens = _tokenize_boolean(query)
    if not raw_tokens:
        return [], []

    all_docs = set(range(len(bundle["doc_ids"])))
    collected_terms = []
    pos = {"i": 0}

    def peek():
        return raw_tokens[pos["i"]] if pos["i"] < len(raw_tokens) else None

    def consume():
        tok = raw_tokens[pos["i"]]
        pos["i"] += 1
        return tok

    def parse_or():
        left = parse_and()
        while peek() == "OR":
            consume()
            right = parse_and()
            left = left | right
        return left

    def parse_and():
        left = parse_not()
        while peek() is not None and peek() not in ("OR", ")"):
            if peek() == "AND":
                consume()
                if peek() is None or peek() in ("OR", ")"):
                    break
            right = parse_not()
            left = left & right
        return left

    def parse_not():
        if peek() == "NOT":
            consume()
            if peek() is None or peek() in ("AND", "OR", ")"):
                return set()
            return all_docs - parse_not()
        return parse_primary()

    def parse_primary():
        tok = peek()
        if tok is None:
            return set()
        if tok == "(":
            consume()
            res = parse_or()
            if peek() == ")":
                consume()
            return res
        if tok in ("AND", "OR", ")"):
            consume()
            return set()
        consume()
        terms = preprocess(tok, pipeline)
        if not terms:
            return set()
        collected_terms.extend(terms)
        matched = _docs_for_term(bundle, terms[0])
        for extra in terms[1:]:
            matched = matched & _docs_for_term(bundle, extra)
        return matched

    matched_indices = parse_or()
    scored = [(idx, 1.0) for idx in matched_indices]
    return scored, collected_terms


# ---------------------------------------------------------------------------
# Public search entry point
# ---------------------------------------------------------------------------

def search_documents(bundle, query, pipeline, similarity, top_k):
    """Run a query against `bundle` with the chosen similarity measure and return top-K results + stats."""
    t0 = time.perf_counter()

    if similarity in ("cosine", "inner_product"):
        scored, query_tokens = _score_vector_space(bundle, query, pipeline, similarity)
    elif similarity == "boolean":
        scored, query_tokens = _score_boolean(bundle, query, pipeline)
    else:
        raise ValueError(f"Unknown similarity measure: {similarity}")

    scored.sort(key=lambda pair: (-pair[1], bundle["doc_ids"][pair[0]]))
    total_matches = len(scored)
    top_scored = scored[:top_k]

    documents = bundle["documents"]
    results = []
    for rank, (idx, score) in enumerate(top_scored, start=1):
        doc = documents[idx]
        text = doc.get("text", "")
        preview = text[:220].strip() + ("..." if len(text) > 220 else "")
        results.append({
            "rank": rank,
            "doc_id": doc["id"],
            "title": doc.get("title", ""),
            "preview": preview,
            "score": round(float(score), 6),
        })

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
    return {
        "results": results,
        "total_matches": total_matches,
        "returned_count": len(results),
        "execution_time_ms": elapsed_ms,
        "query_tokens": query_tokens,
    }
