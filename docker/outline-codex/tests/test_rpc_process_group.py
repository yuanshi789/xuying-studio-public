"""Non-/proc quiescence requires an exited leader, readers and all group members."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_rpc


class ProcessGroupQuiescenceTests(unittest.TestCase):
    def setUp(self):
        self.rpc = codex_rpc.JsonRpcProcess([], Path('.'), {}, lambda: None,
                                           lambda *_: None, lambda *_: None)
        self.rpc.process = SimpleNamespace(pid=43210, poll=Mock(return_value=0))
        self.rpc._reader_thread = Mock(is_alive=Mock(return_value=False))
        self.rpc._stderr_thread = Mock(is_alive=Mock(return_value=False))
        self.no_proc = patch.object(codex_rpc.Path, 'exists', return_value=False)
        self.no_proc.start()
        self.addCleanup(self.no_proc.stop)

    def probe(self, output, *, returncode=0, stderr=''):
        result = subprocess.CompletedProcess(['ps'], returncode, output, stderr)
        with patch.object(codex_rpc.os, 'killpg') as killpg, \
             patch.object(codex_rpc.subprocess, 'run', return_value=result) as run:
            quiet = self.rpc.is_quiescent()
        killpg.assert_called_once_with(43210, 0)
        run.assert_called_once_with(['ps', '-axo', 'pid=,pgid=,stat='],
                                    capture_output=True, text=True, timeout=1)
        return quiet

    def test_group_with_only_confirmed_zombies_is_quiescent(self):
        self.assertTrue(self.probe('  1 1 Ss\n43211 43210 Z\n43212 43210 Zs+\n'))

    def test_group_absent_in_successful_process_table_is_quiescent(self):
        self.assertTrue(self.probe('1 1 Ss\n54321 54321 R+\n'))

    def test_every_non_zombie_group_member_blocks_even_if_others_are_zombies(self):
        for state in ('I', 'R', 'S', 'T', 'U', 'SE', 'Ss', 'SN+', 'S<'):
            with self.subTest(state=state):
                self.assertFalse(self.probe(f'43211 43210 Z\n43212 43210 {state}\n'))

    def test_empty_truncated_or_unknown_process_table_fails_closed(self):
        for output in ('', '  \n', '43211 43210', '43211 43210 Z extra',
                       'pid pgid stat', '0 43210 Z', '-1 43210 Z',
                       '43211 -1 Z', '４３２１１ 43210 Z', '43211 43210 ?E',
                       '43211 43210 Zgarbage', '43211 43210 Z\nbroken row',
                       '1 1 unknown\n43211 43210 Z'):
            with self.subTest(output=output):
                self.assertFalse(self.probe(output))

    def test_ps_failure_or_warning_cannot_prove_quiescence(self):
        self.assertFalse(self.probe('43211 43210 Z\n', returncode=1))
        self.assertFalse(self.probe('43211 43210 Z\n', stderr='permission denied'))

    def test_ps_timeout_permission_unavailable_or_decode_error_fails_closed(self):
        for error in (subprocess.TimeoutExpired('ps', 1), PermissionError(),
                      FileNotFoundError(), UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid')):
            with self.subTest(error=type(error).__name__), \
                 patch.object(codex_rpc.os, 'killpg'), \
                 patch.object(codex_rpc.subprocess, 'run', side_effect=error):
                self.assertFalse(self.rpc.is_quiescent())

    def test_live_leader_blocks_without_process_group_or_ps_probe(self):
        self.rpc.process.poll.return_value = None
        with patch.object(codex_rpc.os, 'killpg') as killpg, \
             patch.object(codex_rpc.subprocess, 'run') as run:
            self.assertFalse(self.rpc.is_quiescent())
        killpg.assert_not_called()
        run.assert_not_called()

    def test_live_reader_blocks_without_process_group_or_ps_probe(self):
        for name in ('_reader_thread', '_stderr_thread'):
            reader = getattr(self.rpc, name)
            reader.is_alive.return_value = True
            with self.subTest(reader=name), \
                 patch.object(codex_rpc.os, 'killpg') as killpg, \
                 patch.object(codex_rpc.subprocess, 'run') as run:
                self.assertFalse(self.rpc.is_quiescent())
            killpg.assert_not_called()
            run.assert_not_called()
            reader.is_alive.return_value = False

    def test_absent_group_does_not_need_ps_probe(self):
        with patch.object(codex_rpc.os, 'killpg', side_effect=ProcessLookupError()), \
             patch.object(codex_rpc.subprocess, 'run') as run:
            self.assertTrue(self.rpc.is_quiescent())
        run.assert_not_called()

    def test_group_permission_denied_is_not_overridden_by_ps(self):
        with patch.object(codex_rpc.os, 'killpg', side_effect=PermissionError()), \
             patch.object(codex_rpc.subprocess, 'run') as run:
            self.assertFalse(self.rpc.is_quiescent())
        run.assert_not_called()

    def test_linux_member_identity_gate_does_not_use_ps(self):
        self.rpc._members = {(11, 'start'): {'pid': 11, 'startTime': 'start'}}
        with patch.object(codex_rpc.Path, 'exists', return_value=True), \
             patch.object(codex_rpc.os, 'killpg') as killpg, \
             patch.object(codex_rpc.subprocess, 'run') as run:
            for alive in (True, False):
                with self.subTest(alive=alive), patch.object(codex_rpc, 'still_alive', return_value=alive):
                    self.assertEqual(not alive, self.rpc.is_quiescent())
        killpg.assert_not_called()
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
