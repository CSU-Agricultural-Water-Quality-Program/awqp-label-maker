from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from utils.r_dictionaries import (
    ROOT, R_DICTIONARY_PATH, build_als_r_dictionaries_text, build_location_dict_entries,
    build_treatment_dict_entries, catalog_json_text, git_blob_sha, repository_dictionaries,
)


class RDictionaryTests(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads((ROOT / "config/config.json").read_text(encoding="utf-8"))

    def test_tracked_export_matches_current_catalog(self):
        self.assertEqual((ROOT / R_DICTIONARY_PATH).read_text(encoding="utf-8"), repository_dictionaries())

    def test_inactive_entries_aliases_parent_tokens_and_grouping_are_preserved(self):
        locations = dict(build_location_dict_entries(self.catalog))
        treatments = dict(build_treatment_dict_entries(self.catalog))
        self.assertIn("AVRC Cowpea", locations)
        self.assertIn("JY", locations["Bear River Ranch"])
        self.assertIn("BCR", locations["Bear River Ranch"])
        self.assertIn("BRR", locations["Bear River Ranch"])
        self.assertIn("CT1", locations["Kerbel"])
        self.assertIn("CT1", treatments["CT"])
        self.assertIn("AVCT1", treatments["CT"])
        self.assertEqual(locations["Method Blank"], ["Method Blank"])
        self.assertEqual(locations["Lab Control Sample"], ["Lab Control Sample"])
        self.assertNotIn("No treatment", treatments)

    def test_bear_river_rename_retains_published_codes_and_former_display_names(self):
        location = self.catalog["locations"]["JY"]
        self.assertEqual(location["id"], "BRR")
        self.assertTrue({"JY", "BCR"}.issubset(location["legacy_aliases"]))
        self.assertIn("Bear Creek Ranch", location["legacy_labels"])
        self.assertIn("Bear Creek Ranch Inflow", self.catalog["treatments"]["JYN"]["legacy_labels"])
        self.assertIn("Bear Creek Seepage Face", self.catalog["treatments"]["SEEP"]["legacy_labels"])
        locations = dict(build_location_dict_entries(self.catalog))
        self.assertNotIn("Bear Creek Ranch", locations)
        self.assertNotIn("Bear Creek Ranch Inflow", dict(build_treatment_dict_entries(self.catalog)))

    def test_stagecoach_exports_full_prefixes_and_standalone_legacy_isco_codes(self):
        stagecoach = dict(build_location_dict_entries(self.catalog))["Stagecoach"]
        treatments = dict(build_treatment_dict_entries(self.catalog))
        for code, label in (
            ("SCI", "Stagecoach In"),
            ("SCA", "Stagecoach Above"),
            ("SCO", "Stagecoach Dam Outflow"),
            ("TR", "The Ranch"),
            ("MOR", "Morrison Creek"),
        ):
            with self.subTest(code=code):
                aliases = {code, f"SC-{code}", f"SB-{code}"}
                self.assertTrue(aliases.issubset(stagecoach))
                self.assertTrue(aliases.issubset(treatments[label]))
        self.assertEqual(set(treatments["Stagecoach ISCO"]), {"SCISC", "SC", "SB"})

    def test_renames_use_current_name_and_keep_legacy_codes(self):
        catalog = deepcopy(self.catalog)
        catalog["locations"]["JY"]["label"] = 'Renamed "Ranch" \\ North'
        entries = dict(build_location_dict_entries(catalog))
        self.assertIn("JY", entries['Renamed "Ranch" \\ North'])
        self.assertNotIn("Bear River Ranch", entries)
        script = build_als_r_dictionaries_text(catalog)
        self.assertIn('"Renamed \\"Ranch\\" \\\\ North"', script)

    def test_dictionary_change_updates_embedded_catalog_revision(self):
        first = build_als_r_dictionaries_text(self.catalog)
        self.assertIn(git_blob_sha(catalog_json_text(self.catalog)), first)
        changed = deepcopy(self.catalog)
        changed["locations"]["NEW"] = {"id": "NEW", "label": "New location"}
        second = build_als_r_dictionaries_text(changed)
        self.assertNotEqual(first, second)
        self.assertIn(git_blob_sha(catalog_json_text(changed)), second)

    @unittest.skipUnless(shutil.which("Rscript"), "Rscript is required for native R parsing")
    def test_native_r_loads_export_and_escaped_strings(self):
        catalog = deepcopy(self.catalog)
        label = 'Renamed "Ranch" \\ North\nSecond line'
        catalog["locations"]["JY"]["label"] = label
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dictionary = root / "dictionary.R"
            dictionary.write_text(build_als_r_dictionaries_text(catalog), encoding="utf-8")
            test = root / "check.R"
            test.write_text('args <- commandArgs(TRUE)\ne <- new.env()\nsource(args[1], local=e, encoding="UTF-8")\n'
                            'stopifnot(is.list(e$location.dict), is.list(e$trt.dict), '
                            'length(e$awqp.catalog.git_blob_sha) == 1L, '
                            'args[2] %in% names(e$location.dict), '
                            '"JY" %in% e$location.dict[[args[2]]], '
                            'all(c("CT1", "AVCT1") %in% e$trt.dict$CT))\n', encoding="utf-8")
            result = subprocess.run([shutil.which("Rscript"), "--vanilla", str(test), str(dictionary), label],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
