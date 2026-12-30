from pathlib import Path
import unittest

from ucode.contract_protocol import load_contract_protocol, validate_contract_protocol


class ContractProtocolTests(unittest.TestCase):
    def test_bundled_protocol_is_prospective_and_has_four_questions(self):
        path = Path(__file__).parents[1] / "configs/contract_protocol.json"
        payload = load_contract_protocol(path)
        self.assertEqual(
            [row["id"] for row in payload["research_questions"]], ["RQ1", "RQ2", "RQ3", "RQ4"]
        )
        self.assertEqual(payload["admission"]["qualified_tasks"], 0)
        self.assertFalse(payload["admission"]["results_measured"])

    def test_fifth_research_question_is_rejected(self):
        path = Path(__file__).parents[1] / "configs/contract_protocol.json"
        payload = load_contract_protocol(path)
        payload["research_questions"].append(dict(payload["research_questions"][0], id="RQ5"))
        with self.assertRaisesRegex(ValueError, "exactly RQ1"):
            validate_contract_protocol(payload)

    def test_unverified_diagnostics_have_no_lineage_risk_claim(self):
        path = Path(__file__).parents[1] / "configs/contract_protocol.json"
        payload = load_contract_protocol(path)
        scope = payload["calibration_and_thresholding"]["risk_guarantee_scope"]
        self.assertEqual(scope["familywise_slots"], 7)
        self.assertFalse(scope["diagnostic_risk_claim"])
        self.assertEqual(scope["unthresholded_comparator"], "verify_all")
        payload["calibration_and_thresholding"]["risk_guarantee_scope"][
            "diagnostic_risk_claim"
        ] = True
        with self.assertRaisesRegex(ValueError, "diagnostic arms cannot"):
            validate_contract_protocol(payload)


if __name__ == "__main__":
    unittest.main()
