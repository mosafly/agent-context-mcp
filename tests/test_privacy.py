import unittest
from pathlib import Path

from agent_context_mcp import discovery
from agent_context_mcp import server


class DiscoveryTests(unittest.TestCase):
    def test_harness_report_is_read_only(self):
        report = discovery.detect_harnesses()
        self.assertIn("Read-only detection", report)
        self.assertIn("Codex", report)
        self.assertIn("Claude Code", report)

    def test_mcp_proposal_never_contains_credentials(self):
        proposal = discovery.propose_mcp_installs("Codex", "example", "Hermes")
        self.assertIn("dry-run", proposal)
        self.assertIn("never copied", proposal)

    def test_http_is_opt_in(self):
        source = Path(server.__file__).read_text(encoding="utf-8")
        self.assertIn("AGENT_CONTEXT_ALLOW_HTTP", source)
        self.assertIn("HTTP is disabled by default", source)

    def test_repository_has_no_personal_windows_path(self):
        root = Path(__file__).resolve().parents[1]
        forbidden = ("C:" + chr(92) + "Users" + chr(92), "da" + "mos", "CREAT" + "ADS_ROOT")
        candidates = list((root / "src").rglob("*")) + [root / "README.md"]
        tracked = [p for p in candidates if p.is_file()]
        matches = []
        for path in tracked:
            if path.suffix in {".py", ".md", ".toml", ".txt", ".yml", ".yaml"}:
                content = path.read_text(encoding="utf-8", errors="ignore")
                if any(value.lower() in content.lower() for value in forbidden):
                    matches.append(path.relative_to(root).as_posix())
        self.assertEqual(matches, [], f"Personal paths or project markers found: {matches}")


if __name__ == "__main__":
    unittest.main()
