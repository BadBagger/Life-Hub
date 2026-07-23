import unittest
from pathlib import Path
from unittest import mock

from lifeai import relay


class ParseClaudeJsonTests(unittest.TestCase):
    def test_text_block_is_printed(self) -> None:
        outputs: list[str] = []
        line = '{"type":"assistant","message":{"content":[{"type":"text","text":"hi"}]}}'
        relay._parse_claude_json(line, outputs.append, lambda: None)
        self.assertIn("hi", outputs)

    def test_not_logged_in_result_calls_on_auth_failure_not_print_fn(self) -> None:
        outputs: list[str] = []
        auth_failed = []
        line = '{"type":"result","is_error":true,"result":"Not logged in. Please run /login."}'
        relay._parse_claude_json(line, outputs.append, lambda: auth_failed.append(True))
        self.assertEqual([True], auth_failed)
        self.assertEqual([], outputs)

    def test_other_error_result_goes_to_print_fn_not_on_auth_failure(self) -> None:
        outputs: list[str] = []
        auth_failed = []
        line = '{"type":"result","is_error":true,"result":"boom"}'
        relay._parse_claude_json(line, outputs.append, lambda: auth_failed.append(True))
        self.assertEqual([], auth_failed)
        self.assertTrue(any("boom" in text for text in outputs))


class RunClaudeCodeFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = relay.RelaySession(work_dir=Path("."))

    def test_falls_back_to_ui_automation_when_cli_not_found(self) -> None:
        with mock.patch.object(relay, "CLAUDE_EXE", None), \
             mock.patch("lifeai.relay_ui.send_and_receive") as send_and_receive, \
             mock.patch.object(relay, "_stream_subprocess") as stream_subprocess:
            relay._run_claude_code("hello", self.session, print_fn=lambda _t: None)

        stream_subprocess.assert_not_called()
        send_and_receive.assert_called_once()
        self.assertEqual("hello", send_and_receive.call_args.args[0])

    def test_falls_back_to_ui_automation_when_subprocess_reports_auth_failure(self) -> None:
        def fake_stream(cmd, *, cwd, print_fn, parser, on_auth_failure=None):
            on_auth_failure()

        with mock.patch.object(relay, "CLAUDE_EXE", Path("/fake/claude.exe")), \
             mock.patch.object(relay, "_stream_subprocess", side_effect=fake_stream), \
             mock.patch("lifeai.relay_ui.send_and_receive") as send_and_receive:
            relay._run_claude_code("hello", self.session, print_fn=lambda _t: None)

        send_and_receive.assert_called_once()

    def test_does_not_fall_back_when_subprocess_succeeds(self) -> None:
        with mock.patch.object(relay, "CLAUDE_EXE", Path("/fake/claude.exe")), \
             mock.patch.object(relay, "_stream_subprocess") as stream_subprocess, \
             mock.patch("lifeai.relay_ui.send_and_receive") as send_and_receive:
            relay._run_claude_code("hello", self.session, print_fn=lambda _t: None)

        stream_subprocess.assert_called_once()
        send_and_receive.assert_not_called()


if __name__ == "__main__":
    unittest.main()
