"""The gateway takes away both the owner's hidden tools and the ones the grant
mode does not allow (doci r--: no create/update/delete)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backends import cli_claude  # noqa: E402


class WithheldByGrantTest(unittest.TestCase):
    def test_owner_list_and_grant_list_are_both_withheld(self):
        with tempfile.TemporaryDirectory() as cwd:
            Path(cwd, "withheld-tools.json").write_text(json.dumps(
                {"tools": ["mcp__screenbox"], "by_grant": ["mcp__doci__doci_update"]}))
            self.assertEqual(cli_claude._agent_withheld(cwd),
                             ["mcp__screenbox", "mcp__doci__doci_update"])

    def test_old_file_without_by_grant_still_works(self):
        with tempfile.TemporaryDirectory() as cwd:
            Path(cwd, "withheld-tools.json").write_text(json.dumps({"tools": ["mcp__mesh"]}))
            self.assertEqual(cli_claude._agent_withheld(cwd), ["mcp__mesh"])


if __name__ == "__main__":
    unittest.main()
