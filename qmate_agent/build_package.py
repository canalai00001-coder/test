"""社員の PC に渡す「入稿ツール」（Q-mate＋ヒトマネ）のパッケージを作る。開発PC で実行。最初の1回だけ渡す。

    python build_package.py

以後の更新は、今までどおり GitHub に push すれば各PC が操作画面を開いたときに自動で取り込む（app.auto_update）。

できるもの: <作業クローン>/../入稿ツール_配布/入稿ツール/ と 入稿ツール.zip
  python/          python.org 公式の埋め込み用 Python 3.10（インストール不要）
  pkgs/            必要なライブラリ（pip も入れる。自動更新で部品が増えたときはここへ足す）
  qmate_agent/     Q-mate 入稿ツール本体（GitHub に上げているものと同じ）
  hitomane_agent/  ヒトマネ入稿ツール本体
  入稿ツール.bat / セットアップ（最初に1回）.bat / はじめにお読みください.txt / setup_pc.py

鍵（service_account.json）と、入寮用 GAS の URL・合言葉（settings.local.json）は、このPC の実行フォルダ
（--from で指定。既定は D: の実行フォルダ）から入れる。zip の扱いに注意（社外に出さない）。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent          # 作業クローンの qmate_agent/
REPO = HERE.parent                              # 作業クローン（qmate_agent/ と hitomane_agent/ がある）
RUN_DIR = Path(r"D:\★ダウンロード\AI関係保存\test-claude-relaxed-clarke-nk8kc9")
PY_URL = "https://www.python.org/ftp/python/3.10.11/python-3.10.11-embed-amd64.zip"
OUT = REPO.parent / "入稿ツール_配布"
DIST = OUT / "入稿ツール"
CACHE = OUT / "_cache"
TOOLS = ("qmate_agent", "hitomane_agent")

LAUNCHER = r"""@echo off
rem 入稿ツール（Q-mate とヒトマネ）の画面を開く。開くたびに新しい版を確かめて取り込む
chcp 65001 > nul
cd /d "%~dp0qmate_agent"
title 入稿ツール（この黒い画面を閉じると、ツールと動いている処理が止まります）
"..\python\python.exe" -s -m qmate_agent.portal
echo.
echo ツールが止まりました。この画面を閉じてください。
pause
"""

SETUP = r"""@echo off
rem 最初に1回だけ：名前の登録・ブラウザ部品の取り込み・デスクトップのアイコン作り
chcp 65001 > nul
cd /d "%~dp0"
"python\python.exe" -s setup_pc.py
pause
"""

SETUP_PY = r'''"""入稿ツールの最初の準備（セットアップ（最初に1回）.bat から呼ぶ）。"""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def save_local(tool, change):
    p = HERE / tool / "config" / "settings.local.json"
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    data.update(change)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


print("入稿ツールの準備をします。\n")
name = input("1. あなたの名前を入れてください（ほかの人に「〇〇が実行中」と表示されます）: ").strip()
if name:
    for tool in ("qmate_agent", "hitomane_agent"):
        save_local(tool, {"pc_name": name})
user = input("2. ヒトマネで使うログインID（分からなければ空のまま Enter）: ").strip()
if user:
    save_local("hitomane_agent", {"login_user": user})

print("\n3. 入稿に使うブラウザの部品を取り込みます（数分かかります）…")
r = subprocess.run([sys.executable, "-s", "-m", "playwright", "install", "chromium"])
print("   取り込みました。" if r.returncode == 0 else "   ※ 取り込みに失敗しました。ネットにつながっているか確かめて、もう一度このセットアップを開いてください。")

bat = HERE / "入稿ツール.bat"
ps = ("$s=(New-Object -ComObject WScript.Shell);"
      "$l=$s.CreateShortcut([Environment]::GetFolderPath('Desktop')+'\\入稿ツール.lnk');"
      f"$l.TargetPath='{bat}'; $l.WorkingDirectory='{HERE}'; $l.WindowStyle=7;"
      "$l.IconLocation=$env:SystemRoot+'\\System32\\imageres.dll,109'; $l.Save()")
subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps])
print("\n4. デスクトップに「入稿ツール」のアイコンを作りました。")
print("\n終わりました。デスクトップの「入稿ツール」をダブルクリックして使ってください。")
'''

README = """入稿ツール（Q-mate・ヒトマネ）

■ はじめに（最初の1回だけ）
  1. このフォルダを、消えない場所に置いてください（例：ドキュメントの中）。
     ※ 置いたあとでフォルダを動かしたら、2 をやり直してください。
  2. 「セットアップ（最初に1回）.bat」をダブルクリック
     → 名前を聞かれます（ほかの人の画面に「〇〇が実行中」と出ます）。
     → ブラウザの部品を取り込み、デスクトップに「入稿ツール」のアイコンを作ります。

■ ふだんの使い方
  ・デスクトップの「入稿ツール」をダブルクリック → ブラウザで画面が開きます。上のタブで Q-mate とヒトマネを切り替えます。
  ・黒い画面は閉じないでください。閉じると、ツールと動いている処理（入稿・取り下げ）が止まります。
  ・在宅でも使えます（ネットにつながっていれば、会社と同じように動きます）。

■ ほかの人と同時に使うとき
  ・入稿予定表・取り下げ予定表の行を実行すると、「実行結果」に「実行中（名前・時刻〜）」と書きます。
    ほかの人のツールはその行を飛ばすので、同じ原稿が二重に入ることはありません。
  ・ツールが途中で止まって「実行中」が残ったままのときは、3時間たてば自動で外れます。
    すぐにやり直したいときは、その行の「実行結果」のセルを消してください。

■ 新しい版について
  ・画面を開くたびに新しい版を確かめて、自動で入れ替わります。何もしなくて大丈夫です。

■ このフォルダの中で触らないでください
  qmate_agent\\service_account.json … スプレッドシートを読み書きする鍵です。社外に出さないでください。
  *\\config\\settings.local.json … この PC の設定です。

■ 困ったとき
  ・ブラウザに「接続できません」→ アイコンをダブルクリックしてツールを起動してください。
  ・赤いエラーが出続ける → ツール担当に、画面のエラーの文をそのまま送ってください。
"""


def run(cmd):
    print(">", " ".join(map(str, cmd)))
    subprocess.run(cmd, check=True)


def tool_files(tool: str) -> list[str]:
    """GitHub に上げている（＝自動更新で配る）ものと同じファイル。まだコミットしていない新しいファイルも入れる。"""
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "--cached", "--others", "--exclude-standard", "-z", tool],
                         capture_output=True, check=True).stdout.decode("utf-8")
    return [f for f in out.split("\0") if f and (REPO / f).is_file() and "__pycache__" not in f]


def local_settings(tool: str) -> dict:
    """このPC の settings.local.json から、配ってよいもの（GAS の URL など）と合言葉を取り出す。名前などPC別の値は入れない。"""
    p = RUN_DIR / tool / "config" / "settings.local.json"
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    data = {k: v for k, v in data.items() if k not in ("pc_name", "login_user")}
    if tool == "qmate_agent":
        names = ("QMATE_GAS_TOKEN", "QMATE_GAS_TOKEN_DORM")
        secrets = {n: os.environ.get(n, "") for n in names if os.environ.get(n)}
        if secrets:
            data["secrets"] = dict(data.get("secrets", {}), **secrets)
    return data


def main():
    global RUN_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="run_dir", default=str(RUN_DIR), help="鍵と各PC用の設定を取り出す実行フォルダ")
    ap.add_argument("--no-zip", action="store_true", help="フォルダだけ作る（zip にしない）")
    args = ap.parse_args()
    RUN_DIR = Path(args.run_dir)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    key = RUN_DIR / "qmate_agent" / "service_account.json"
    if not key.exists():
        sys.exit(f"鍵が見つかりません: {key}")
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True)
    CACHE.mkdir(parents=True, exist_ok=True)

    # 1. 埋め込み用 Python。探す場所：標準ライブラリ / 部品（..\pkgs）/ 両ツール
    pyzip = CACHE / Path(PY_URL).name
    if not pyzip.exists():
        print("Python をダウンロード:", PY_URL)
        urllib.request.urlretrieve(PY_URL, pyzip)
    with zipfile.ZipFile(pyzip) as z:
        z.extractall(DIST / "python")
    (DIST / "python" / "python310._pth").write_text(
        "python310.zip\n.\n..\\pkgs\n..\\qmate_agent\n..\\hitomane_agent\nimport site\n", encoding="utf-8")

    # 2. 部品（Windows 64bit / Python 3.10 用）。pip も入れて、自動更新で部品が増えたときに足せるようにする
    reqs = sorted({line.strip() for t in TOOLS for line in (REPO / t / "requirements.txt").read_text(encoding="utf-8").splitlines()
                   if line.strip() and not line.startswith("#")})
    run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--target", str(DIST / "pkgs"),
         "--only-binary=:all:", "--platform", "win_amd64", "--python-version", "3.10", "--implementation", "cp",
         "pip", *reqs])

    # 3. ツール本体（GitHub と同じ）
    for tool in TOOLS:
        for rel in tool_files(tool):
            dest = DIST / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, dest)
        # 今の版の記録（初回の自動更新で、同じ版を取り込み直さないため）
        ver = RUN_DIR / tool / "state" / "version.json"
        if ver.exists():
            (DIST / tool / "state").mkdir(parents=True, exist_ok=True)
            shutil.copy2(ver, DIST / tool / "state" / "version.json")
        local = local_settings(tool)
        if local:
            (DIST / tool / "config" / "settings.local.json").write_text(
                json.dumps(local, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. 鍵（ヒトマネも同じ鍵を使う）
    for tool in TOOLS:
        shutil.copy2(key, DIST / tool / "service_account.json")

    # 5. 起動用ファイル（bat は CRLF）
    (DIST / "入稿ツール.bat").write_bytes(LAUNCHER.replace("\n", "\r\n").encode("utf-8"))
    (DIST / "セットアップ（最初に1回）.bat").write_bytes(SETUP.replace("\n", "\r\n").encode("utf-8"))
    (DIST / "setup_pc.py").write_text(SETUP_PY, encoding="utf-8")
    (DIST / "はじめにお読みください.txt").write_bytes(README.replace("\n", "\r\n").encode("utf-8-sig"))

    if args.no_zip:
        print(f"できました: {DIST}")
        return
    zpath = OUT / "入稿ツール.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in DIST.rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts:
                z.write(p, Path("入稿ツール") / p.relative_to(DIST))
    print(f"できました: {DIST}\n          {zpath}（{zpath.stat().st_size // 1024 // 1024}MB）")


if __name__ == "__main__":
    main()
