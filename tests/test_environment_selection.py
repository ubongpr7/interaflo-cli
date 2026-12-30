import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from interaflo_cli import auth
from interaflo_cli.cli import build_parser


class EnvironmentSelectionTests(unittest.TestCase):
    def test_selected_environment_is_persisted_for_future_bridge_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            credential_path = Path(directory) / "credentials.json"
            with patch.object(auth, "_credential_file", return_value=credential_path):
                auth.set_active_environment("localhost")
                self.assertEqual(auth.load_active_environment(), "localhost")
                auth.set_active_environment("dev")
                self.assertEqual(auth.load_active_environment(), "dev")

    def test_environment_flags_remain_explicit_overrides(self):
        self.assertIsNone(build_parser().parse_args(["mcp", "serve"]).environment)
        self.assertEqual(build_parser().parse_args(["mcp", "serve", "--localhost"]).environment, "localhost")
        self.assertEqual(build_parser().parse_args(["mcp", "serve", "--dev"]).environment, "dev")


if __name__ == "__main__":
    unittest.main()
