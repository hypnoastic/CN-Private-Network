from pathlib import Path
from subprocess import CompletedProcess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared"))
import backend_firewall
from env_loader import load_env
from walkthrough import Walkthrough, menu


class Phase2Tests(unittest.TestCase):
    def setUp(self):
        self.env = load_env(ROOT / "network.env.example")

    def test_menu_only_displays_actions_for_selected_mac(self):
        for role, visible, hidden in ((1, "8a.", "11a."), (2, "11f.", "9a."),
                                      (3, "7a.", "11e."), (4, "11e.", "8a.")):
            launcher = Mock(prompt=Mock(return_value="0"), PEOPLE={role: f"Mac {role}"})
            with patch("builtins.print") as printed:
                menu(role, self.env, launcher)
            output = "\n".join(call.args[0] for call in printed.call_args_list)
            self.assertIn(visible, output)
            self.assertNotIn(hidden, output)

    def test_pf_apply_failure_rolls_back_only_project_anchor_and_token(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            state = evidence / "reference.txt"
            calls = []

            def pf(args, check=True):
                options = args[2:]
                calls.append(options)
                if options == ["-sr"]:
                    return CompletedProcess(args, 0, 'anchor "com.apple/*" all\n')
                if options == ["-E"]:
                    return CompletedProcess(args, 0, "Token : 123\n")
                if options[:3] == ["-a", backend_firewall.ANCHOR, "-f"]:
                    raise ValueError("Could not load rules")
                return CompletedProcess(args, 0, "")

            with patch.object(backend_firewall, "state_path", return_value=state):
                with self.assertRaisesRegex(ValueError, "Could not load rules"):
                    backend_firewall.enable(4, self.env, "en0", evidence, pf)

            self.assertIn(["-a", backend_firewall.ANCHOR, "-F", "rules"], calls)
            self.assertIn(["-X", "123"], calls)
            self.assertFalse(state.exists())
            rule = (evidence / "backend.pf.conf").read_text()
            self.assertIn(f"from ! {self.env['EDGE_IP']} to {self.env['BACKEND_B_IP']} port 3002", rule)

    def test_cutover_changes_only_app_and_rolls_back_failed_verification(self):
        demo = Walkthrough(3, self.env, Mock())
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "dnsmasq.conf"
            original = (f"host-record={demo.app},{demo.edge}\n"
                        f"host-record={demo.api},{demo.edge}\nlocal-ttl=60\n")
            config.write_text(original)
            demo.runtime = Mock(return_value=config.parent)
            demo.service = Mock()
            demo.export = Mock()
            demo.assert_dns = Mock(side_effect=ValueError("DNS verification failed"))
            with self.assertRaisesRegex(ValueError, "DNS verification failed"):
                demo.switch_dns(demo.standby_ip)
            self.assertEqual(config.read_text(), original)
            demo.assert_dns = Mock()
            demo.switch_dns(demo.standby_ip)
            self.assertIn(f"host-record={demo.app},{demo.standby_ip}\n", config.read_text())
            self.assertIn(f"host-record={demo.api},{demo.edge}\n", config.read_text())
