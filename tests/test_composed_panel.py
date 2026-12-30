import json
import tempfile
import unittest
from pathlib import Path

from scripts.composed_panel import plan, prompts, summarize
from ucode.provider_registry import ProviderResponseRecord, prompt_digest


class PanelTests(unittest.TestCase):
    def test_paired_identifiers_and_prompt_collisions(self):
        rows = plan(["openai", "google"])
        self.assertEqual(len(rows), 96)
        self.assertEqual(len(set(r[0] for r in rows)), 96)
        self.assertEqual(len(set(r[2] for r in rows if "prose-" in r[0])), 24)
        for task, condition, prompt in prompts():
            if condition == "examples":
                self.assertNotIn(task["intent"], prompt)
                self.assertNotIn(task["group_id"], prompt)
        with self.assertRaises(ValueError):
            plan(["google", "google"])

    def test_incomplete_and_mismatched(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rid, provider, prompt = plan(["google"])[0]
            receipt = root / (rid + ".jsonl")
            receipt.touch()
            with self.assertRaises(ValueError):
                summarize(root, ["google"])
            row = ProviderResponseRecord(rid, provider, "m", prompt_digest(prompt + "?"), "0", "stop")
            receipt.write_text(json.dumps(row.to_json()))
            with self.assertRaisesRegex(ValueError, "mismatch"):
                summarize(root, ["google"], partial=True)
