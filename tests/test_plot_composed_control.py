import unittest

from scripts.plot_composed_control import build_figure
from scripts.run_composed_control import run_composed_control


class PlotComposedControlTests(unittest.TestCase):
    def test_bad_budget_grid_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "14-budget"):
            build_figure({"query_results_by_budget": []}, "unused.pdf")

    def test_renders_vector_figures(self):
        import importlib.util
        if importlib.util.find_spec("matplotlib") is None:
            self.skipTest("optional matplotlib is unavailable")
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            data = run_composed_control()
            for suffix in ("pdf", "svg"):
                path = Path(directory) / f"plot.{suffix}"
                build_figure(data, path)
                self.assertGreater(path.stat().st_size, 1000)
                if suffix == "svg":
                    self.assertIn("Fraction of wrong behaviors detected", path.read_text())

    def test_inclusion_plot_labels_are_derived_from_report(self):
        import importlib.util
        if importlib.util.find_spec("matplotlib") is None:
            self.skipTest("optional matplotlib is unavailable")
        from scripts.plot_reference_inclusion import build_figure as plot
        from pathlib import Path
        from tempfile import TemporaryDirectory
        panel = dict(absent="1/2", present="3/4", uniform="1/4",
                     guarded_absent="3/8", guarded_present="1/2")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "control.svg"
            plot({"binary": panel, "mutation": panel}, path)
            for label in ("50.0", "75.0", "37.5", "25.0"):
                self.assertIn(label, path.read_text())
