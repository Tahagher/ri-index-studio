import unittest

from search.engine import build_search_bundle, search_documents


SAMPLE_DOCS = [
    {"id": 1, "title": "Coffee Market", "text": "Coffee prices rose sharply in Brazil today."},
    {"id": 2, "title": "Oil & Gas", "text": "Crude oil prices fell as OPEC increased output."},
    {"id": 3, "title": "Brazil Trade", "text": "Brazil exports coffee and sugar to Europe."},
    {"id": 4, "title": "Tech Stocks", "text": "Semiconductor stocks rallied on strong earnings."},
]
PIPELINE = ["normalize", "stopwords", "stem"]
STRUCTURES = ["inverted_index", "doc_term_matrix", "term_doc_matrix"]


class TestSearchEngine(unittest.TestCase):
    def test_cosine_matches_across_structures(self):
        results_by_struct = []
        for structure in STRUCTURES:
            bundle = build_search_bundle(SAMPLE_DOCS, PIPELINE, "tfidf", structure)
            out = search_documents(bundle, "Brazil coffee", PIPELINE, "cosine", top_k=5)
            results_by_struct.append([(r["doc_id"], r["score"]) for r in out["results"]])
            self.assertGreaterEqual(out["execution_time_ms"], 0.0)
            self.assertEqual(out["total_matches"], 2)
            self.assertEqual(set(r["doc_id"] for r in out["results"]), {1, 3})

        self.assertEqual(results_by_struct[0], results_by_struct[1])
        self.assertEqual(results_by_struct[1], results_by_struct[2])

    def test_inner_product_matches_across_structures(self):
        results_by_struct = []
        for structure in STRUCTURES:
            bundle = build_search_bundle(SAMPLE_DOCS, PIPELINE, "f", structure)
            out = search_documents(bundle, "coffee prices", PIPELINE, "inner_product", top_k=10)
            results_by_struct.append([(r["doc_id"], r["score"]) for r in out["results"]])
            # Doc 1 has both coffee and prices -> score 2.0, Docs 2 & 3 have 1 each -> 1.0
            self.assertEqual(out["results"][0]["doc_id"], 1)
            self.assertEqual(out["results"][0]["score"], 2.0)

        self.assertEqual(results_by_struct[0], results_by_struct[1])
        self.assertEqual(results_by_struct[1], results_by_struct[2])

    def test_boolean_logic_across_structures(self):
        for structure in STRUCTURES:
            bundle = build_search_bundle(SAMPLE_DOCS, PIPELINE, "bow", structure)

            # AND
            out_and = search_documents(bundle, "coffee AND sugar", PIPELINE, "boolean", top_k=10)
            self.assertEqual([r["doc_id"] for r in out_and["results"]], [3])

            # OR
            out_or = search_documents(bundle, "sugar OR oil", PIPELINE, "boolean", top_k=10)
            self.assertEqual({r["doc_id"] for r in out_or["results"]}, {2, 3})

            # NOT
            out_not = search_documents(bundle, "coffee AND NOT sugar", PIPELINE, "boolean", top_k=10)
            self.assertEqual([r["doc_id"] for r in out_not["results"]], [1])

    def test_top_k_limits_returned_results(self):
        bundle = build_search_bundle(SAMPLE_DOCS, PIPELINE, "tfidf", "inverted_index")
        out = search_documents(bundle, "coffee OR oil OR stocks", PIPELINE, "boolean", top_k=2)
        self.assertEqual(out["total_matches"], 4)
        self.assertEqual(out["returned_count"], 2)
        self.assertEqual(len(out["results"]), 2)


if __name__ == "__main__":
    unittest.main()
