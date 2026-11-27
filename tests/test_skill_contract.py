"""The shape of the metrics script inside its reference file.

The audit ships graph_metrics.py inside references/graph-metrics-script.md,
between two marker lines, because skill bundles install references on every
target but no script directory. Steps 1 and 2 cut the script out by those
markers, and the script refuses to run when its own digest does not match
SELF_DIGEST. Upstream checks this in its Dart CLI suite; this is the same
contract for this repository, which has no Dart.
"""

from __future__ import annotations

import hashlib
import re
import unittest
from pathlib import Path

REFERENCES = Path(__file__).resolve().parent.parent / "skills" / "architecture-audit" / "references"
BEGIN = "<!-- graph_metrics.py:begin -->"
END = "<!-- graph_metrics.py:end -->"
DIGEST_LINE = re.compile(r"^SELF_DIGEST = '([0-9a-f]{64})'$", re.MULTILINE)


def marked_body() -> str:
    text = (REFERENCES / "graph-metrics-script.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    return text.split(BEGIN, 1)[1].split(END, 1)[0]


class ScriptReferenceContract(unittest.TestCase):
    def test_exactly_one_pair_of_markers_around_one_python_fence(self) -> None:
        text = (REFERENCES / "graph-metrics-script.md").read_text(encoding="utf-8")
        self.assertEqual((text.count(BEGIN), text.count(END)), (1, 1))
        body = marked_body()
        self.assertEqual(len(re.findall(r"^```python$", body, re.MULTILINE)), 1)
        self.assertTrue(body.rstrip().endswith("```"))

    def test_self_digest_matches_the_extracted_script(self) -> None:
        # Extracts as module-map.md does and hashes as self_digest() does: an
        # edit that keeps the old digest would exit 3 on every audit run.
        body = marked_body()
        fenced = body.split("```python\n", 1)[1]
        code = fenced[: fenced.rindex("\n```")] + "\n"
        declared = DIGEST_LINE.findall(code)
        self.assertEqual(len(declared), 1)
        neutral = DIGEST_LINE.sub(f"SELF_DIGEST = '{'0' * 64}'", code, count=1)
        self.assertEqual(hashlib.sha256(neutral.encode()).hexdigest(), declared[0])

    def test_module_map_step_extracts_by_the_same_markers(self) -> None:
        step = (REFERENCES / "module-map.md").read_text(encoding="utf-8")
        for needle in (BEGIN, END, "graph-metrics-script.md"):
            self.assertIn(needle, step)


if __name__ == "__main__":
    unittest.main()
