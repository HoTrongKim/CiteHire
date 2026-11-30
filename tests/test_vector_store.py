"""Integration check using a disposable Qdrant collection and local model fixtures."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import httpx
import rag

@unittest.skipUnless(os.getenv("TEST_VECTOR_URL"), "Set TEST_VECTOR_URL for Qdrant integration")
class VectorIntegrationTest(unittest.TestCase):
    def test_index_search_citation_and_purge(self):
        url = os.environ["TEST_VECTOR_URL"] + "/collections/test_" + uuid4().hex
        vector = [1.0] + [0.0] * 767
        with patch.object(rag, "vectors", url), patch.object(rag, "embed", return_value=vector):
            try:
                rag.index(1, rag.Index(parts=["Python developer"], unit="paragraph"))
                rag.index(2, rag.Index(parts=["Other tenant"], unit="page"))
                points = rag.request("POST",url+"/points/search",json={"vector":vector,"filter":rag.scope(1),"limit":4,"with_payload":True})["result"]
                self.assertEqual(len(points),1)
                source = points[0]["id"]
                import json
                findings = [{"criterion":"Python","quote":"Python developer","status":"match","source":source}]
                result = {"candidates":[{"content":{"parts":[{"text":json.dumps({"findings":findings})}]}}]}
                with patch.object(rag,"gemini",return_value=result):
                    report = rag.analyze(rag.Query(cv=1,jd="Python\nJava"))
                    self.assertEqual(report["findings"][0]["location"],"paragraph 1")
                    self.assertEqual(report["findings"][1]["status"],"insufficient evidence")
                rag.purge(1)
                remaining = rag.request("POST",url+"/points/count",json={"exact":True})["result"]["count"]
                self.assertEqual(remaining,1)
            finally:
                httpx.delete(url).raise_for_status()

