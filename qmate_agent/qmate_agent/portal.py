"""Q-mate とヒトマネの操作画面を、1つの画面（タブ切り替え）で開く。

    入稿ツール.bat（= python -m qmate_agent.portal）

- 中身はそれぞれの操作画面（qmate_agent.app / hitomane_agent.app）そのまま。それぞれの画面サーバーを
  この1つのプロセスの中で立て、親画面のタブの中（iframe）に表示する。
- ヒトマネのフォルダ（このフォルダの隣の hitomane_agent）が無ければ Q-mate のタブだけ出す。
- 開くときに両方の新しい版を確かめて取り込み、取り込んだら開き直す（各ツールの update.auto=false で止まる）。
- 親画面も、各画面と同じく起動のたびに作る合言葉を付けたときだけ開ける（このPCの中だけ）。
"""
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import app as qapp
from . import config

HITOMANE_ROOT = config.ROOT.parent / "hitomane_agent"


def _hitomane():
    """ヒトマネの app モジュール（フォルダが無ければ None）。"""
    if not (HITOMANE_ROOT / "hitomane_agent" / "app.py").exists():
        return None
    if str(HITOMANE_ROOT) not in sys.path:
        sys.path.insert(0, str(HITOMANE_ROOT))
    # ヒトマネは Q-mate と同じ鍵を使う（hitomane_agent/app.bat と同じく、無ければ写す）
    key = HITOMANE_ROOT / "service_account.json"
    if not key.exists() and (config.ROOT / "service_account.json").exists():
        shutil.copy(config.ROOT / "service_account.json", key)
    from hitomane_agent import app as happ
    return happ


def auto_update(happ) -> bool:
    """両方の新しい版を取り込む。どちらかを取り込んだら True。"""
    changed = False
    print("[Q-mate]")
    changed |= qapp.auto_update(qapp.App())
    if happ:
        print("[ヒトマネ]")
        changed |= happ.auto_update(happ.App())
    return changed


PAGE = r"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>入稿ツール</title>
<style>
*{box-sizing:border-box}html,body{margin:0;height:100%}
body{display:flex;flex-direction:column;font-family:"Yu Gothic UI","Meiryo",sans-serif;background:#f5f6f8}
.bar{display:flex;align-items:stretch;gap:2px;background:#0d1117;padding:0 12px;flex:none}
.bar b{color:#fff;font-size:14px;align-self:center;margin-right:14px}
.bar button{border:0;background:none;color:#8b949e;font-size:14px;padding:9px 18px;cursor:pointer;border-bottom:3px solid transparent;font-family:inherit}
.bar button.on{color:#fff;border-bottom-color:#2f81f7;font-weight:600}
.bar .hint{margin-left:auto;align-self:center;color:#6e7681;font-size:12px}
iframe{flex:1;border:0;width:100%;display:none;background:#fff}iframe.on{display:block}
</style></head><body>
<div class="bar"><b>入稿ツール</b>__TABS__<span class="hint">タブを切り替えても、動いている処理は止まりません</span></div>
__FRAMES__
<script>
const KEY="portal_tab";
function show(id){document.querySelectorAll(".bar button").forEach(b=>b.classList.toggle("on",b.dataset.id===id));
  document.querySelectorAll("iframe").forEach(f=>f.classList.toggle("on",f.id===id));
  try{localStorage.setItem(KEY,id)}catch(e){}}
document.querySelectorAll(".bar button").forEach(b=>b.onclick=()=>show(b.dataset.id));
let first=document.querySelector(".bar button").dataset.id;
try{const s=localStorage.getItem(KEY);if(s&&document.getElementById(s))first=s}catch(e){}
show(first);
</script></body></html>"""


def page(tabs) -> str:
    """tabs: [(id, 表示名, URL)]"""
    return (PAGE.replace("__TABS__", "".join(f'<button data-id="{i}">{n}</button>' for i, n, _ in tabs))
            .replace("__FRAMES__", "\n".join(f'<iframe id="{i}" src="{u}" title="{n}"></iframe>' for i, n, u in tabs)))


def _url(server) -> str:
    return f"http://127.0.0.1:{server.server_port}/?t={server.app.token}"


def serve(open_browser: bool = True, happ=None):
    """両方の画面サーバーと親画面のサーバーを立てる。（親画面のサーバー, [各画面のサーバー]）を返す。"""
    servers = [("qmate", "Q-mate", qapp.serve(open_browser=False))]
    if happ:
        servers.append(("hitomane", "ヒトマネ", happ.serve(open_browser=False)))
    for _, _, s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    token = secrets.token_urlsafe(16)
    body = page([(i, n, _url(s)) for i, n, s in servers]).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/" and parse_qs(u.query).get("t", [""])[0] == token:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(403)
                self.end_headers()

    portal = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{portal.server_port}/?t={token}"
    print(f"\n入稿ツールの画面を開きました: {url}")
    print("この黒い画面を閉じると、画面も、動いている処理も止まります。")
    if open_browser:
        webbrowser.open(url)
    return portal, [s for _, _, s in servers]


def main() -> None:
    happ = _hitomane()
    if "--no-auto-update" not in sys.argv and auto_update(happ):
        # 取り込んだ新しい版で開き直す（今動いているのは古い版のプログラムのため）
        sys.exit(subprocess.call([sys.executable, "-m", f"{__package__}.portal", "--no-auto-update"]))
    portal, _ = serve(happ=happ)
    try:
        portal.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
