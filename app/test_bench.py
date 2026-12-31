"""Mock-only 4312 startup and shutdown. No sockets or processes are created."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench

IDLE = dict(source='idle', fresh=False, fps=0, count=0, rec=None,
            encoding=False, message='', version=0)


class OfflineMirror(unittest.TestCase):
    def setUp(self):
        self.m = bench.Mirror()
        self.status = self.mock(bench.desktop_link, 'vision_status', return_value=None)
        self.sock = self.mock(bench.socket, 'socket')
        self.mock(bench, '_node', return_value='offline-test-node.exe')
        self.mock(bench.Path, 'is_file', return_value=True)
        self.child = Mock()
        self.child.poll.return_value = None
        self.launch = self.mock(bench.subprocess, 'Popen', return_value=self.child)
        self.mock(self.m._closed, 'wait', return_value=False)
        self.addCleanup(self.m.close)

    def mock(self, obj, name, **kwargs):
        handle = patch.object(obj, name, **kwargs)
        self.addCleanup(handle.stop)
        return handle.start()

    def test_existing_idle_not_owned(self):
        self.status.return_value = dict(IDLE, version=22, message='采集完成')
        self.assertTrue(self.m.prepare())
        self.assertFalse(self.m.owned)
        self.m.close()
        self.launch.assert_not_called()
        self.child.terminate.assert_not_called()
        self.sock.assert_not_called()

    def test_existing_ineligible(self):
        for s in ({}, 0, [], {'source':'idle'}, dict(IDLE, source='cam'),
                  dict(IDLE, fresh=True), dict(IDLE, source='mock'), dict(IDLE, encoding=True),
                  dict(IDLE, count=1), dict(IDLE, count=False), dict(IDLE, fps=True),
                  dict(IDLE, version=-1), dict(IDLE, rec={}), dict(IDLE, other='unexpected')):
            with self.subTest(s=s):
                self.status.return_value = s
                self.assertFalse(self.m.prepare())
                self.assertFalse(self.m.owned)
        self.launch.assert_not_called()
        self.sock.assert_not_called()

    def test_occupied_unknown(self):
        self.sock.return_value.__enter__.return_value.bind.side_effect = OSError('occupied')
        self.assertFalse(self.m.prepare())
        self.launch.assert_not_called()

    def test_temporary(self):
        self.status.side_effect = [None, None, IDLE]
        self.assertTrue(self.m.prepare())
        self.assertTrue(self.m.owned)
        args, kwargs = self.launch.call_args
        self.assertEqual(args[0], ['offline-test-node.exe', str(bench.SCRIPT), '--offline'])
        self.assertEqual(kwargs['cwd'], str(bench.ROOT))
        self.assertEqual(kwargs['creationflags'], getattr(bench.subprocess, 'CREATE_NO_WINDOW', 0))
        self.m.close()
        self.m.close()
        self.assertFalse(self.m.owned)
        self.child.terminate.assert_called_once()
        self.child.wait.assert_called_once()
        self.assertFalse(self.m.prepare())

    def test_race(self):
        self.status.side_effect = [None, IDLE]
        self.child.poll.side_effect = [None, 1, 1]
        self.assertFalse(self.m.prepare())
        self.child.terminate.assert_not_called()
        self.assertFalse(self.m.owned)

    def test_malformed_start(self):
        self.status.side_effect = [None, {'source':'idle'}]
        self.assertFalse(self.m.prepare())
        self.child.terminate.assert_called_once()
        self.assertFalse(self.m.owned)

    def test_unavailable(self):
        self.launch.side_effect = FileNotFoundError()
        self.assertFalse(self.m.prepare())
        self.assertFalse(self.m.owned)
        self.child.terminate.assert_not_called()

    def test_timeout(self):
        self.mock(bench.time, 'monotonic', side_effect=[0, 6])
        self.assertFalse(self.m.prepare())
        self.child.terminate.assert_called_once()
        self.assertFalse(self.m.owned)

    def test_closed(self):
        self.m.close()
        self.assertFalse(self.m.prepare())
        self.status.assert_not_called()
        self.launch.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)

