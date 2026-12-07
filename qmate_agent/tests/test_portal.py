"""Q-mate とヒトマネを1つの画面にまとめる親画面（portal）。Q-mate・ヒトマネ・Google には接続しない。"""
import io
import re
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

from qmate_agent import portal


class FakeServer:
    def __init__(self, port):
        self.server_port, self.app = port, SimpleNamespace(token=f"tok{port}")

    def serve_forever(self):
        pass


class TestPortal(unittest.TestCase):
    def start(self, happ):
        buf = io.StringIO()
        with mock.patch.object(portal.qapp, "serve", return_value=FakeServer(1111)), redirect_stdout(buf):
            p, subs = portal.serve(open_browser=False, happ=happ)
        threading.Thread(target=p.serve_forever, daemon=True).start()
        self.addCleanup(p.shutdown)
        return re.search(r"画面を開きました: (\S+)", buf.getvalue()).group(1), subs

    def test_both_tabs(self):
        happ = SimpleNamespace(serve=lambda open_browser: FakeServer(2222))
        url, subs = self.start(happ)
        html = urllib.request.urlopen(url).read().decode("utf-8")
        self.assertEqual(re.findall(r'<iframe id="(\w+)" src="([^"]+)"', html),
                         [("qmate", "http://127.0.0.1:1111/?t=tok1111"), ("hitomane", "http://127.0.0.1:2222/?t=tok2222")])
        self.assertEqual(len(subs), 2)

    def test_qmate_only_without_hitomane_folder(self):
        url, subs = self.start(None)
        html = urllib.request.urlopen(url).read().decode("utf-8")
        self.assertEqual(re.findall(r'<iframe id="(\w+)"', html), ["qmate"])

    def test_needs_token(self):
        url, _ = self.start(None)
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(url.split("?")[0])
        self.assertEqual(e.exception.code, 403)

    def test_auto_update_both(self):
        happ = SimpleNamespace(App=lambda: None, auto_update=mock.Mock(return_value=True))
        with mock.patch.object(portal.qapp, "auto_update", return_value=False), \
                mock.patch.object(portal.qapp, "App"), redirect_stdout(io.StringIO()):
            self.assertTrue(portal.auto_update(happ))
        happ.auto_update.assert_called_once()


if __name__ == "__main__":
    unittest.main()
