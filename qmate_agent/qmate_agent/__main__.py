"""使い方:
    python -m qmate_agent list                         # 出力シートの一覧と検品シートの判定
    python -m qmate_agent check --sheet 出力_G1_...      # チェック → output/ にレポートと CSV
    python -m qmate_agent upload --sheet 出力_G1_... --dry-run   # 入稿前の最終確認だけ
    python -m qmate_agent upload --sheet 出力_G1_...      # Q-mate に CSV を入稿
    python -m qmate_agent schedule                     # 入稿予定表の今日の行を生成 → チェック → 取り下げ → 入稿
    python -m qmate_agent takedown --company AspiRove株式会社   # 今の「公開」の原稿を Q-mate から取り下げる
"""
import argparse
import json
import os
import sys
import threading
from datetime import date, datetime
from types import SimpleNamespace

from . import config
from .checks import Issue, check_sheet, status_of
from .csv_export import to_csv_bytes
from .report import render


def _state(name: str) -> dict:
    path = config.STATE_DIR / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _save_state(name: str, data: dict) -> None:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    (config.STATE_DIR / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


_BOOKS: dict = {}


def _spreadsheet(settings):
    """スプレッドシート（同じ ID は1回の実行のあいだ使い回す。開くたびに読み取り回数を使うため）。"""
    from .sheet import Spreadsheet
    key = (settings.get("spreadsheet_id"), settings.get("plan_sheet"))
    if key not in _BOOKS:
        _BOOKS[key] = Spreadsheet(settings)
    return _BOOKS[key]


def _write_result(book, row: int, text: str, sheet=None) -> None:
    """入稿予定表・ステータス変更の実行結果を書く。書けなくても、ほかの行の実行は続ける。"""
    try:
        book.write_plan_result(row, text, sheet=sheet) if sheet else book.write_plan_result(row, text)
    except Exception as e:
        print(f"※ {row}行目の実行結果を予定表に書けませんでした（{e}）。結果：{text}")


def _settings(args) -> dict:
    """settings.json。入寮用など別のスプレッドシートの出力シートを扱うときは、その ID に差し替える。"""
    settings = config.load("settings.json")
    if getattr(args, "spreadsheet_id", None):
        settings = dict(settings, spreadsheet_id=args.spreadsheet_id)
    return settings


def inspection_issue(name: str, verdicts: dict, settings: dict) -> list[Issue]:
    v = verdicts.get(name)
    if v is None:
        return [Issue("warning", "検品シート", "検品シートにこのシートの判定がありません。GAS の検品を実行してください")]
    if v != settings["inspection_ok_value"]:
        return [Issue("error", "検品シート", f"検品シートの判定が「{v}」です")]
    return []


def cmd_list(args) -> int:
    settings = config.load("settings.json")
    book = _spreadsheet(settings)
    verdicts = book.inspection_verdicts()
    reviews = _state("reviews.json")
    names = book.output_sheet_names()
    if not names:
        print("出力シートがありません。GAS で原稿を生成してください")
    for n in names:
        rv = reviews.get(n, {})
        print(f"{n}  検品:{verdicts.get(n, '未実施')}  AIチェック:{rv.get('status', '未実施')}")
    return 0


def cmd_check(args) -> int:
    settings, rules = _settings(args), config.load("rules.json")
    local = getattr(args, "manuscript", None)  # ツールで生成した原稿（シートを経由しない）
    if args.csv:
        from .sheet import manuscript_from_csv
        ms, verdicts, book = manuscript_from_csv(args.csv), {}, None
    elif local is not None:
        book = _spreadsheet(settings)
        ms, verdicts = local, {}
    else:
        book = _spreadsheet(settings)
        ms, verdicts = book.manuscript(args.sheet), book.inspection_verdicts()
    for col in ms.fill_blanks(rules.get("blank_defaults", {})):
        print(f"{col} が空欄の原稿に「{rules['blank_defaults'][col]}」を入れました")

    # GAS の検品は、GAS で作った出力シートだけが対象（ツールで生成した原稿は、このチェックで同じ項目を見る）
    sheet_issues = [] if args.csv or local is not None else inspection_issue(ms.name, verdicts, settings)
    # 入稿先の会社が分かっているときは、応募時メール送信先1とメモの会社名がその会社のものかを確かめる
    company_info = None
    if getattr(args, "company", None):
        try:
            company_info = _company_info(settings, args)
            print(f"応募先メールの確認: {company_info['name']} → {company_info['email'] or '（会社情報に無し）'}")
        except Exception as e:
            sheet_issues.append(Issue("error", "応募時メール送信先1", f"会社情報を読めず、応募先メールを確かめられません: {e}"))
    salary_rule = getattr(local, "salary_rule", None) if local is not None else None
    results = check_sheet(ms, rules, one_segment=getattr(args, "one_segment", False), company=company_info,
                          salary_rule=salary_rule)
    summaries = [""] * len(ms.rows)
    if not args.no_ai:
        from .ai_review import AIReviewer
        reviewer = AIReviewer()
        for i, row in enumerate(ms.rows):
            try:
                ai_issues, summaries[i] = reviewer.review(row, results[i])
                results[i] += ai_issues
            except Exception as e:
                results[i].append(Issue("error", "全体", f"AIチェックに失敗しました: {e}", "ai"))
            print(f"  AIチェック {i + 1}/{len(ms.rows)}", end="\r")

    overall = status_of(sheet_issues + [x for r in results for x in r])
    out_dir = config.OUTPUT_DIR / ms.name
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.html").write_text(render(ms.name, ms.rows, sheet_issues, results, summaries), encoding="utf-8")
    (out_dir / f"{ms.name}.csv").write_bytes(to_csv_bytes(ms, **settings["csv"]))

    reviews = _state("reviews.json")
    reviews[ms.name] = {"hash": ms.data_hash(), "status": overall, "ai": not args.no_ai,
                        "rows": len(ms.rows), "checked_at": datetime.now().isoformat(timespec="seconds")}
    _save_state("reviews.json", reviews)

    if book is not None:
        table = [["シート", "行", "判定", "種類", "列", "内容", "修正案", "判定元", "チェック日時"]]
        now = f"{datetime.now():%Y/%m/%d %H:%M}"
        for i in sheet_issues:
            table.append([ms.name, "", "", i.severity, i.column, i.message, i.suggestion, i.source, now])
        for n, issues in enumerate(results, start=2):
            for i in issues:
                table.append([ms.name, str(n), status_of(issues), i.severity, i.column, i.message,
                              i.suggestion, "AI" if i.source == "ai" else "ルール", now])
        book.write_results(table)

    if len(results) <= 30:
        for n, issues in enumerate(results, start=2):
            print(f"{n}行目: {status_of(issues)}（{len(issues)}件）")
    else:
        counts = {}
        for issues in results:
            counts[status_of(issues)] = counts.get(status_of(issues), 0) + 1
        print("、".join(f"{k} {v}件" for k, v in counts.items()))
    print(f"\n判定: {overall}")
    print(f"レポート: {out_dir / 'report.html'}")
    print(f"CSV: {out_dir / (ms.name + '.csv')}")
    return 0 if overall != "NG" else 2


def _company_info(settings: dict, args) -> dict:
    """土台の「会社情報」シートを読み直して、入稿先の会社の応募時メール送信先1と求人メモ用会社名を返す。"""
    from . import generator

    base_id = getattr(args, "base_spreadsheet_id", None) \
        or settings["schedule_targets"][getattr(args, "commute", None) or "通勤"].get("base_spreadsheet_id")
    if not base_id:
        raise RuntimeError("土台のスプレッドシートが settings.json にありません")
    sources = _spreadsheet(dict(settings, spreadsheet_id=base_id)).sources()
    get = next((g for n, g in sources if n.strip() == "会社情報"), None) \
        or next((g for n, g in sources if "会社情報" in n), None)
    if get is None:
        raise RuntimeError("土台に「会社情報」シートがありません")
    bank = generator.Bank()
    generator._read_role(bank, "companies", get(), set())
    c = bank.companies.get(args.company)
    if not c:
        raise RuntimeError(f"会社情報シートに「{args.company}」がありません")
    return {"name": args.company, "email": c.get("応募時メール送信先1", ""),
            "memo_name": c.get("求人メモ用会社名") or args.company,
            "others": {n: v.get("応募時メール送信先1", "") for n, v in bank.companies.items() if n != args.company}}


def cmd_upload(args) -> int:
    settings, rules = _settings(args), config.load("rules.json")
    book = _spreadsheet(settings)
    local = getattr(args, "manuscript", None)
    ms = local if local is not None else book.manuscript(args.sheet)
    ms.fill_blanks(rules.get("blank_defaults", {}))
    rv = _state("reviews.json").get(ms.name)
    uploaded = _state("uploaded.json")

    stop = None
    if not rv:
        stop = "check をしていません"
    elif rv["hash"] != ms.data_hash():
        stop = "check のあとにシートの内容が変わっています。check をやり直してください"
    elif settings.get("require_ai_check", True) and not rv.get("ai"):
        stop = "AIチェックなしの結果です。--no-ai を付けずに check してください"
    elif rv["status"] == "NG":
        stop = "チェック結果が NG です。シートを直して check をやり直してください"
    elif uploaded.get(ms.name, {}).get("hash") == rv["hash"]:
        stop = f"同じ内容を {uploaded[ms.name]['uploaded_at']} に入稿済みです"
    else:
        insp = [] if local is not None else inspection_issue(ms.name, book.inspection_verdicts(), settings)
        if any(i.severity == "error" for i in insp):
            stop = insp[0].message
    if stop:
        print(f"入稿しません: {stop}")
        return 1

    csv_path = config.OUTPUT_DIR / ms.name / f"{ms.name}.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.write_bytes(to_csv_bytes(ms, **settings["csv"]))
    print(f"シート: {ms.name}\n原稿数: {len(ms.rows)}\nチェック結果: {rv['status']}（{rv['checked_at']}）\nCSV: {csv_path}")
    if rv["status"] == "要確認":
        print("※ 注意の指摘があります。レポートを確認済みであることを確かめてください")
    if args.dry_run:
        print("--dry-run のため、ここで止めます")
        return 0
    if not args.yes and input("Q-mate に入稿しますか？ [y/N] > ").strip().lower() != "y":
        print("中止しました")
        return 1

    from .accounts import qmate_config
    from .uploader import QmateUploader
    company = getattr(args, "company", None) or settings["qmate"].get("company")
    print(f"入稿先: {company}")
    result = QmateUploader(qmate_config(settings, company), headless=not args.headed,
                           out_dir=config.OUTPUT_DIR / ms.name).upload(csv_path, ms.name)
    print(("成功: " if result.ok else "失敗: ") + result.message)
    print(f"結果画面: {result.screenshot}")
    if result.ok:
        uploaded[ms.name] = {"hash": rv["hash"], "rows": len(ms.rows),
                             "uploaded_at": datetime.now().isoformat(timespec="seconds")}
        _save_state("uploaded.json", uploaded)
        from . import drive_backup
        drive_backup.backup([csv_path], settings)  # 失敗しても入稿の結果は変えない
    return 0 if result.ok else 2


def cmd_drive_backup(args) -> int:
    """原稿のバックアップ先（共有ドライブ）を確かめる・送れなかった原稿を送り直す・指定した CSV を送る。"""
    from . import drive_backup

    settings = config.load("settings.json")
    bad = False
    for label, sub in (("入稿した原稿", ""), ("取り下げた原稿", drive_backup.TAKEDOWN_FOLDER)):
        try:
            name = drive_backup.check_folder(settings, sub)
            inner = drive_backup._target(settings, sub)[1]
            print(f"{label}の保存先: {name}{' / ' + inner if inner else ''}（共有ドライブ）")
        except Exception as e:
            print(f"{label}の保存先に届きません: {e}")
            bad = True
    if bad:
        return 1
    if args.files:
        return 0 if len(drive_backup.backup(args.files, settings)) == len(args.files) else 2
    if args.retry:
        ok, total = drive_backup.retry(settings)
        print("送り直す原稿はありません" if not total else f"送り直し: {ok}/{total}ファイル")
        return 0 if ok == total else 2
    return 0


def cmd_schedule(args) -> int:
    from . import schedule as sc

    settings, rules = config.load("settings.json"), config.load("rules.json")
    today = date.fromisoformat(args.date) if args.date else date.today()
    book = _spreadsheet(settings)
    plans = sc.read_plan(book.plan_table(), today)
    if args.row:
        targets = [p for p in plans if p.row == args.row]
    else:
        targets = [p for p in plans if p.run_date == today]
    if getattr(args, "takedown_only", False) or getattr(args, "status_only", False):
        targets = []
    done = _state("schedule.json")
    if not args.force:
        skipped = [p for p in targets if p.key in done]
        for p in skipped:
            print(f"入稿予定表 {p.row}行目は {done[p.key]['finished_at']} に実行済みです（やり直すときは --force）")
        targets = [p for p in targets if p.key not in done]
    # ステータス変更（入稿はせず、取り下げかステータスの変更だけをする行。前の取り下げ予定表）。--row で入稿予定表の行を指定したときは動かさない
    td_sheet = settings.get("takedown_sheet", "Q-mate_ステータス変更")
    td_rows = sc.read_takedown_plan(book.plan_table(td_sheet), today)
    if args.takedown_row:
        td_targets = [r for r in td_rows if r.row == args.takedown_row]
    elif args.row:
        td_targets = []
    else:
        td_targets = [r for r in td_rows if r.run_date == today]
    if getattr(args, "takedown_company", None):
        names = set(args.takedown_company)
        td_targets = [r for r in td_targets if r.company in names]
    if getattr(args, "status_only", False):
        td_targets = []
    if not args.force:
        for r in [r for r in td_targets if r.key in done]:
            print(f"ステータス変更 {r.row}行目は {done[r.key]['finished_at']} に実行済みです（やり直すときは --force）")
        td_targets = [r for r in td_targets if r.key not in done]
    # ステータス変更（求人メモで指定した原稿のステータスを変える行）
    # （前のステータス変更シート。今はステータス変更と1枚にまとめて status_sheet は空欄。空欄なら読まない）
    st_sheet = settings.get("status_sheet", "")
    st_rows = sc.read_status_plan(book.plan_table(st_sheet), today) if st_sheet else []
    if getattr(args, "status_row", None):
        st_targets = [r for r in st_rows if r.row == args.status_row]
    elif args.row or args.takedown_row or getattr(args, "takedown_only", False):
        st_targets = []
    else:
        st_targets = [r for r in st_rows if r.run_date == today]
    if getattr(args, "status_row", None) and not args.takedown_row:
        td_targets = []
    if getattr(args, "takedown_company", None):
        st_targets = [r for r in st_targets if r.company in set(args.takedown_company)]
    if not args.force:
        for r in [r for r in st_targets if r.key in done]:
            print(f"ステータス変更 {r.row}行目は {done[r.key]['finished_at']} に実行済みです（やり直すときは --force）")
        st_targets = [r for r in st_targets if r.key not in done]
    if not targets and not td_targets and not st_targets:
        print(f"入稿予定表・ステータス変更に、{today:%Y/%m/%d} に実行する行がありません")
        return 0

    from . import accounts
    gas_targets = settings["schedule_targets"]
    commutes = {}
    from .takedown import describe, keep_memos as takedown_keeps
    for r in td_targets:
        default_st = (settings['takedown']['export_status'] if r.is_delete else
                      settings.get('status_change', {}).get('export_status', '全てのステータス'))
        print(f"ステータス変更 {r.row}行目: {r.company} / {describe(r.date_from, r.date_to)}"
              f"{_memo_label(r.memo)}"
              f"{' / 残すメモ「' + '、'.join(takedown_keeps(r.keep_memo)) + '」' if r.keep_memo else ''} / 対象ステータス "
              f"{r.status or default_st} → "
              + (f"削除（取り下げ・{settings['takedown']['update_type']}）" if r.is_delete else (r.to_status or "（空欄）")))
        problem = r.problem() or accounts.login_problem(settings, r.company)
        if problem:
            print(problem)
            return 1
    from .status_change import merge_memos
    for r in st_targets:
        print(f"ステータス変更 {r.row}行目: {r.company} / 求人メモ {len(merge_memos([r.memos]))}件 / "
              f"{r.status or settings.get('status_change', {}).get('export_status', '全てのステータス')} → {r.to_status or '（空欄）'}")
        problem = accounts.login_problem(settings, r.company)
        if problem:
            print(problem)
            return 1
    if targets:
        print(f"入稿予定表から {len(targets)}件 を実行します")
    for p in targets:
        try:
            commutes[p.row] = sc.commute_of(p, settings.get("schedule_default_commute", "通勤"))
        except ValueError as e:
            print(f"  {p.row}行目: {e}")
            return 1
        t = gas_targets[commutes[p.row]]
        defaults = t.get("defaults", {})
        print(f"  {p.row}行目: {p.company} / {p.category} / {p.night_label} / "
              f"{commutes[p.row]}（{'ツール' if t.get('engine') == 'python' else commutes[p.row] + '用の GAS'}で生成） / {p.employment or defaults.get('雇用形態')} / "
              f"{args.count or p.count}件 / ステータス {args.status or p.status or defaults.get('ステータス')}")
        problem = "" if args.dry_run else accounts.login_problem(settings, p.company)
        if problem:
            print(problem)
            return 1

    runners = {}
    for c in sorted(set(commutes.values())):
        t = gas_targets[c]
        if t.get("engine") == "python":
            continue  # ツールで生成するので GAS は使わない
        url, token = t.get("gas_webapp_url", "").strip(), config.secret(t["token_env"])
        missing = []
        if not url.startswith("https://"):
            missing.append(f"・{c}用の GAS のウェブアプリの URL が settings.json に入っていません"
                           f"（schedule_targets の「{c}」の gas_webapp_url。今の値: {url or '空欄'}）")
        if not token:
            missing.append(f"・{c}用の合言葉が登録されていません（setx {t['token_env']} 合言葉 で登録し、"
                           "コマンドプロンプトを開き直してください）")
        if missing:
            print("\n".join(missing))
            return 1
        runners[c] = sc.GasRunner(url, token)
    # 前回分の取り下げは、会社ごとに1回だけ、その会社の最初の入稿の前に行う。
    # 下書きだけの行（試運転）しかない会社では行わない（本番の公開原稿を消さないため）
    td = settings.get("takedown", {})
    takedown_companies = set()
    if td.get("enabled") and not args.no_takedown:
        for p in targets:
            st = args.status or p.status or gas_targets[commutes[p.row]].get("defaults", {}).get("ステータス")
            if st == "公開":
                takedown_companies.add(p.company)
    # ステータス変更に今日の行がある会社は、その行の指定（期間など）で取り下げるので、入稿前の取り下げはしない
    takedown_companies -= {r.company for r in td_targets if r.is_delete}
    if takedown_companies:
        print(f"※ {'、'.join(sorted(takedown_companies))} は、入稿の前に Q-mate にある"
              f"「{td['export_status']}」の原稿をすべて取り下げます（{td['update_type']}）")
    question = ("原稿を生成して Q-mate に入稿します" if targets else
                "Q-mate の原稿を削除します（元には戻せません）" if any(r.is_delete for r in td_targets) else
                "Q-mate の原稿のステータスを変えます")
    if not args.yes and input(f"{question}。よろしいですか？ [y/N] > ").strip().lower() != "y":
        print("中止しました")
        return 1

    run_id = datetime.now().strftime("%H%M")
    failed = 0
    _SKIPPED.clear()
    takedown_done = {}
    failed += _run_takedown_rows(td_targets, settings, args, book, td_sheet, done)
    if st_targets:
        failed += _run_status_rows(st_targets, settings, args, book, st_sheet)
    for p in targets:
        c = commutes[p.row]
        t = gas_targets[c]
        gen_book = _spreadsheet(dict(settings, spreadsheet_id=t["spreadsheet_id"]))
        print(f"\n=== 入稿予定表 {p.row}行目（{c}） ===")
        if not _claim(book, [p.row], settings, args):
            continue
        try:
            if t.get("engine") == "python":
                # 入稿しないとき（テスト）は使用履歴を書かない（書くと、試した職種名が30日使えなくなる）
                manuscripts = [_generate_locally(p, c, t, settings, rules, today, run_id, args,
                                                 record_usage=not args.dry_run)]
                sheets = [m.name for m in manuscripts]
                _check_and_upload(manuscripts, p, t, settings, args, takedown_companies, takedown_done)
                result = f"{'テスト：CSV作成まで' if args.dry_run else '入稿済み'}（{datetime.now():%m/%d %H:%M}）{', '.join(sheets)}"
                if not args.dry_run:
                    _mark_done(done, [p.key], {"sheets": sheets})
                _write_result(book, p.row, result)
                continue
            values = sc.config_row(p, c, t, rules, today, run_id, args.status, args.count)
            _fill_standby(dict(zip(sc.CONFIG_FIELDS[c], values)), settings, values, sc.CONFIG_FIELDS[c])
            # GAS は実行状況が空欄の行をすべて生成するので、ほかの未実行の予約行があると一緒に作られてしまう
            others = gen_book.pending_config_rows(sc.status_column(c))
            if others:
                raise RuntimeError(f"{c}用スプレッドシートの実行設定に、未実行の予約行（{sc.row_ranges(others)}行目）があります。"
                                   "このまま生成すると一緒に作られてしまうため止めました。その行を実行するか消してから、もう一度実行してください")
            config_row = gen_book.append_config_row(values)
            print(f"{c}用スプレッドシートの実行設定 {config_row}行目に予約しました。GAS で生成します")
            runners[c].run()
            text = sc.wait_generated(gen_book, config_row, sc.status_column(c),
                                     settings.get("generate_timeout_min", 30) * 60, 15, print)
            sheets = sc.output_sheets(text)
            if text.startswith("❌") or not sheets:
                raise RuntimeError(f"生成に失敗しました: {text}")
            print(f"生成しました: {', '.join(sheets)}")
            for name in sheets:
                print(f"\n--- チェック: {name} ---")
                if cmd_check(SimpleNamespace(sheet=name, csv=None, no_ai=not settings.get("require_ai_check"),
                                             one_segment=True, spreadsheet_id=t["spreadsheet_id"], company=p.company,
                                             base_spreadsheet_id=t.get("base_spreadsheet_id"))) == 2:
                    raise RuntimeError(f"{name} のチェック結果が NG のため入稿しません。レポートを確認してください")
                if p.company in takedown_companies and p.company not in takedown_done:
                    takedown_done[p.company] = _takedown(p.company, settings, args.headed, args.dry_run)
                if isinstance(takedown_done.get(p.company), Exception):
                    raise RuntimeError(f"前回分の取り下げに失敗したため、入稿しません: {takedown_done[p.company]}")
                print(f"\n--- 入稿: {name} ---")
                if cmd_upload(SimpleNamespace(sheet=name, dry_run=args.dry_run, headed=args.headed, yes=True, company=p.company,
                                              spreadsheet_id=t["spreadsheet_id"])) != 0:
                    raise RuntimeError(f"{name} の入稿に失敗しました")
            result = f"{'CSV作成まで' if args.dry_run else '入稿済み'}（{datetime.now():%m/%d %H:%M}）{', '.join(sheets)}"
            if not args.dry_run:
                _mark_done(done, [p.key], {"sheets": sheets})
        except Exception as e:
            failed += 1
            result = f"失敗（{datetime.now():%m/%d %H:%M}）{e}"
            print(result)
        _write_result(book, p.row, result)
    skipped = len(_SKIPPED)
    print(f"\n完了: {len(targets) + len(td_targets) + len(st_targets) - failed - skipped}件 成功 / {failed}件 失敗"
          + (f" / {skipped}件 ほかのPCで実行中・実行済みのため飛ばしました" if skipped else ""))
    return 0 if not failed else 2


def _fill_standby(v: dict, settings: dict, values: list | None = None, fields: list | None = None) -> None:
    """入稿予定表のスタンバイキーワードが空欄なら、スタンバイキーワードのブックから1つ選んで入れる（standby_book.py）。
    values・fields を渡すと、GAS の実行設定に書く行（values）にも入れる。選べなければ空欄のまま（土台の候補から選ぶ）。"""
    from . import standby_book
    if v.get("スタンバイキーワード"):
        return
    kw = standby_book.pick(settings)
    if not kw:
        return
    v["スタンバイキーワード"] = kw
    if values is not None and fields is not None:
        values[fields.index("スタンバイキーワード")] = kw
    print(f"スタンバイキーワード（空欄のため、スタンバイキーワードのブックから選びました）: {kw}")


def _memo_label(memo: str) -> str:
    """「メモに含む文字」の表示。求人メモの一覧を貼ったときは件数だけにする。"""
    from .takedown import memo_list
    ms = memo_list(memo)
    if len(ms) > 1:
        return f" / 求人メモ{len(ms)}件のどれかを含む（{ms[0]} ほか）"
    return f" / メモに「{memo}」を含む" if memo else ""


def _generate_locally(p, c, t, settings, rules, today, run_id, args, record_usage=True, ignore_cooldown=False):
    """GAS を使わず、ツールで予約1行分の原稿を作る。実行設定シートは使わない（入稿予定表の値から直接作る）。"""
    from . import generator, schedule as sc
    from .checks import Manuscript
    from .qmate_headers import QMATE_HEADERS

    v = dict(zip(sc.CONFIG_FIELDS[c], sc.config_row(p, c, t, rules, today, run_id, args.status, args.count)))
    _fill_standby(v, settings)
    req = generator.Request(
        category=v["職種番号"], company=v["会社名"], count=int(v["原稿数"]) if v["原稿数"] else None, commute=c,
        employment=v["雇用形態"], update_type=v["更新種別"], status=v["ステータス"], image_category=v["画像カテゴリー"],
        salary_pattern=v["給与パターン"], night=v["夜勤の有無"], standby_keyword=v["スタンバイキーワード"],
        title_measure=v.get("タイトル(施策)", ""), box_word=v["求人ボックスワード"], title_choice=v["職種名選択"],
        title_pattern=getattr(p, "title_pattern", ""), created=today)
    req.salary_rule = _salary_rule(settings, rules, c, p, req)
    print(f"ツールで原稿を生成します（{c}用の土台を使用）")
    result = generator.run(settings, t, req, record_usage=record_usage, ignore_cooldown=ignore_cooldown,
                           dorm=c == "入寮")
    for w in result.warnings:
        print(w)
    name = f"出力_G予定{p.row}_{run_id}_{p.company}_{p.category}_{today:%Y%m%d}"
    table = [QMATE_HEADERS] + [[r[h] for h in QMATE_HEADERS] for r in result.rows]
    print(f"生成しました: {name}（{len(result.rows)}件）")
    if t.get("write_output_sheet") and record_usage:
        _spreadsheet(dict(settings, spreadsheet_id=t["spreadsheet_id"])).write_output_sheet(name, table)
    ms = Manuscript(name, table)
    ms.title_counts = result.title_counts  # 使用履歴に書く職種名と件数（テストから入稿するときに使う）
    ms.salary_rule = req.salary_rule  # 給与を決めた給与設定シートの行（チェックでこの金額帯を見る）
    ms.category = req.category
    return ms


def _salary_rules(settings: dict, rules: dict, create: bool = True) -> list[dict]:
    """給与設定シート（入稿予定表と同じスプレッドシート）を読む。無ければ今の決め方で作る。"""
    from . import salary

    book = _spreadsheet(settings)
    table = book.table_or_none(settings.get("salary_sheet", salary.SHEET))
    if table is None and create:
        table = [salary.HEADERS] + salary.default_rows(rules)
        book.create_table_sheet(settings.get("salary_sheet", salary.SHEET), table, salary.NOTE)
        print(f"「{salary.SHEET}」シートを作りました（今の給与下限の表を書き込んであります）")
    return salary.parse(table or [])


def _salary_rule(settings: dict, rules: dict, c: str, p, req):
    """予約の行に当てはまる給与設定の行。無ければ None（これまでの給与パターンで作る）。"""
    from . import salary

    try:
        found = salary.match(_salary_rules(settings, rules), c, p.category, p.night, p.company)
    except ValueError:
        raise
    except Exception as e:
        print(f"給与設定シートを読めませんでした（{e}）。これまでどおりの決め方で作ります")
        return None
    if found:
        print(f"給与: {salary.describe(found)}")
    else:
        print(f"給与: 給与設定シートに当てはまる行がないため、これまでどおり（{req.salary_pattern or '時給シート'}）で作ります")
    return found


def _plan_row(settings: dict, row: int):
    from . import schedule as sc

    plans = sc.read_plan(_spreadsheet(settings).plan_table(), date.today())
    return next((p for p in plans if p.row == row), None)


def _plan_results(settings: dict) -> dict:
    """入稿予定表の {行番号: 実行結果}。"""
    table = _spreadsheet(settings).plan_table()
    if not table:
        return {}
    head = [str(h).strip() for h in table[0]]
    if "実行結果" not in head:
        return {}
    c = head.index("実行結果")
    return {i: str(r[c]).strip() for i, r in enumerate(table[1:], start=2) if c < len(r) and str(r[c]).strip()}


def is_done(key: str, result: str, done: dict) -> bool:
    """入稿済みの予約か（ツールの実行記録にあるか、実行結果が「入稿済み」で始まる）。"""
    return key in done or (result or "").startswith(("入稿済み", "取り下げ済み"))


def cmd_preview(args) -> int:
    """入稿予定表の行を、入稿も使用履歴の記録もしないで作ってチェックし、テスト結果として残す。

    --row なら1行、--today なら今日の行のうち入稿済みでないものをすべて。
    """
    from . import schedule as sc

    settings, rules = config.load("settings.json"), config.load("rules.json")
    if not getattr(args, "today", False):
        p = _plan_row(settings, args.row)
        if p is None:
            print(f"入稿予定表に {args.row}行目の予約がありません")
            return 1
        return _preview_one(settings, rules, p)
    today = date.today()
    done, results = _state("schedule.json"), _plan_results(settings)
    plans = [p for p in sc.read_plan(_spreadsheet(settings).plan_table(), today) if p.run_date == today]
    skipped = [p for p in plans if is_done(p.key, results.get(p.row, ""), done)]
    targets = [p for p in plans if p not in skipped]
    if skipped:
        print(f"入稿済みの行はテストしません: {'、'.join(f'{p.row}行目' for p in skipped)}")
    if not targets:
        print(f"今日（{today:%Y/%m/%d}）の行で、テストする行がありません")
        return 0
    print(f"今日の行 {len(targets)}件 をテストします（入稿・使用履歴の記録・実行結果の書き込みはしません）")
    codes = {}
    for p in targets:
        print(f"\n=== 入稿予定表 {p.row}行目 ===")
        try:
            codes[p.row] = _preview_one(settings, rules, p)
        except Exception as e:
            print(f"テストできませんでした: {e}")
            codes[p.row] = 2
    print("\n--- まとめ ---")
    for row, code in codes.items():
        print(f"  {row}行目: {'OK・要確認（入稿できます）' if code == 0 else 'NG か作れませんでした（テスト結果タブ・上の記録を確かめてください）'}")
    return 0 if all(c == 0 for c in codes.values()) else 2


def _preview_one(settings: dict, rules: dict, p) -> int:
    from . import preview, schedule as sc

    try:
        c = sc.commute_of(p, settings.get("schedule_default_commute", "通勤"))
    except ValueError as e:
        print(e)
        return 1
    t = settings["schedule_targets"][c]
    if t.get("engine") != "python":
        print(f"{c}は GAS で原稿を作る設定のため、テストはできません（入稿タブで「ツールで作る」に切り替えてください）")
        return 1
    print(f"入稿予定表 {p.row}行目をテストします（入稿・使用履歴の記録・実行結果の書き込みはしません）")
    print(f"  {p.company} / {p.category} / {p.night_label} / {c} / {p.count}件 / "
          f"ステータス {p.status or t.get('defaults', {}).get('ステータス')}"
          + (f" / タイトルパターン {p.title_pattern}" if getattr(p, "title_pattern", "") else ""))
    today, run_id = date.today(), datetime.now().strftime("%H%M")
    opts = SimpleNamespace(status=None, count=None, dry_run=True)
    try:
        ms = _generate_locally(p, c, t, settings, rules, today, run_id, opts, record_usage=False)
    except Exception as e:
        print(f"作れませんでした: {e}")
        return 2
    info, problem = None, ""
    try:
        info = _company_info(settings, SimpleNamespace(company=p.company, base_spreadsheet_id=t.get("base_spreadsheet_id")))
        print(f"応募先メールの確認: {info['name']} → {info['email'] or '（会社情報に無し）'}")
    except Exception as e:
        problem = f"会社情報を読めず、応募先メールを確かめられません: {e}"
        print(problem)
    meta = {"row": p.row, "plan_key": p.key, "company": p.company, "category": p.category, "commute": c,
            "night": p.night_label, "count": len(ms.rows), "company_info": info,
            "title_counts": getattr(ms, "title_counts", {}), "usage_category": getattr(ms, "category", p.category),
            "salary_rule": getattr(ms, "salary_rule", None)}
    name = preview.save(meta, ms)
    m = preview.meta(name)
    n = m["counts"]
    print(f"\nテスト結果: {m['status']}（NG {n['NG']}件・要確認 {n['要確認']}件・OK {n['OK']}件 / 全{len(ms.rows)}件）")
    if problem:
        print("※ 応募先メールを確かめられていないため、このままでは入稿できません")
    print(f"操作画面の「テスト結果」タブで中身を見て、直してから入稿できます（{name}）")
    return 0 if m["status"] != "NG" else 2


def cmd_upload_preview(args) -> int:
    """テスト結果（書き直したもの）を、そのまま入稿する。使用履歴と入稿予定表の実行結果もここで書く。"""
    from . import generator, preview

    settings, rules = config.load("settings.json"), config.load("rules.json")
    m = preview.meta(args.name)
    if m.get("uploaded_at"):
        print(f"このテスト結果は {m['uploaded_at']} に入稿済みです")
        return 1
    p = _plan_row(settings, m["row"])
    if p is None or p.key != m["plan_key"]:
        print(f"テストのあとで入稿予定表の {m['row']}行目が変わっています。もう一度テストしてから入稿してください")
        return 1
    done = _state("schedule.json")
    if p.key in done:
        print(f"入稿予定表 {p.row}行目は {done[p.key]['finished_at']} に入稿済みです")
        return 1
    book = _spreadsheet(settings)
    if not _claim(book, [p.row], settings, SimpleNamespace(force=False)):
        return 1
    try:
        code = _upload_preview(args, settings, m, p, done)
    except Exception as e:
        print(f"失敗しました: {e}")
        code = 2
    if code != 0:
        _write_result(book, p.row, f"失敗（{datetime.now():%m/%d %H:%M}・テストから）{args.name}")
    return code


def _upload_preview(args, settings, m, p, done) -> int:
    from . import generator, preview, usage_log

    t = settings["schedule_targets"][m["commute"]]
    ms = preview.manuscript(args.name)
    print(f"テスト結果 {args.name} を入稿します（{m['company']} / {m['category']} / {len(ms.rows)}件）")
    print(f"\n--- チェック: {ms.name} ---")
    if cmd_check(SimpleNamespace(sheet=ms.name, csv=None, no_ai=not settings.get("require_ai_check"), one_segment=True,
                                 spreadsheet_id=t["spreadsheet_id"], manuscript=ms, company=m["company"],
                                 base_spreadsheet_id=t.get("base_spreadsheet_id"))) == 2:
        print("チェック結果が NG のため入稿しません。テスト結果タブで直してください")
        return 2
    print(f"\n--- 入稿: {ms.name} ---")
    if cmd_upload(SimpleNamespace(sheet=ms.name, dry_run=False, headed=getattr(args, "headed", False), yes=True,
                                  company=m["company"], spreadsheet_id=t["spreadsheet_id"], manuscript=ms)) != 0:
        print("入稿に失敗しました")
        return 2
    if m.get("title_counts"):
        base = None if usage_log.enabled(settings) else _spreadsheet(dict(settings, spreadsheet_id=t["base_spreadsheet_id"]))
        generator.record_title_usage(settings, t, m["commute"], m["company"], m["usage_category"], m["title_counts"],
                                     datetime.now(), base=base)
        print("使用履歴に書きました: " + "、".join(m["title_counts"]))
    text = f"入稿済み（{datetime.now():%m/%d %H:%M}・テストから）{ms.name}"
    _spreadsheet(settings).write_plan_result(p.row, text)
    done[p.key] = {"sheets": [ms.name], "finished_at": datetime.now().isoformat(timespec="seconds")}
    _save_state("schedule.json", done)
    preview.mark_uploaded(args.name, text)
    print(text)
    return 0


def cmd_salary_sheet(args) -> int:
    """給与設定シートを作る（無ければ）・中身を確かめる。"""
    from . import salary

    settings, rules = config.load("settings.json"), config.load("rules.json")
    try:
        found = _salary_rules(settings, rules)
    except ValueError as e:
        print(f"給与設定シートに読めない値があります: {e}")
        return 2
    print(f"給与設定シート: {len(found)}行")
    for r in found:
        cond = " / ".join(x for x in (r["commute"], r["category"], r["night"], r["company"]) if x) or "すべて"
        print(f"  {cond} → {salary.describe(r)}")
    return 0


def _check_and_upload(manuscripts, p, t, settings, args, takedown_companies, takedown_done) -> None:
    for ms in manuscripts:
        print(f"\n--- チェック: {ms.name} ---")
        if cmd_check(SimpleNamespace(sheet=ms.name, csv=None, no_ai=not settings.get("require_ai_check"),
                                     one_segment=True, spreadsheet_id=t["spreadsheet_id"], manuscript=ms,
                                     company=p.company, base_spreadsheet_id=t.get("base_spreadsheet_id"))) == 2:
            raise RuntimeError(f"{ms.name} のチェック結果が NG のため入稿しません。レポートを確認してください")
        if p.company in takedown_companies and p.company not in takedown_done:
            takedown_done[p.company] = _takedown(p.company, settings, args.headed, args.dry_run)
        if isinstance(takedown_done.get(p.company), Exception):
            raise RuntimeError(f"前回分の取り下げに失敗したため、入稿しません: {takedown_done[p.company]}")
        print(f"\n--- 入稿: {ms.name} ---")
        if cmd_upload(SimpleNamespace(sheet=ms.name, dry_run=args.dry_run, headed=args.headed, yes=True, company=p.company,
                                      spreadsheet_id=t["spreadsheet_id"], manuscript=ms)) != 0:
            raise RuntimeError(f"{ms.name} の入稿に失敗しました")


def _run_takedown_rows(td_targets, settings, args, book, td_sheet, done) -> int:
    """ステータス変更の行を実行する。失敗した行の数を返す。

    Q-mate は取り込みを受け付けると、その会社では約11分つぎの取り込みができない。この待ちは会社（アカウント）
    ごとなので、会社が違う行は同時に動かす（takedown.parallel 社まで）。同じ会社の行は上から順に1行ずつ。

    同じ会社で、作成日の期間・メモに含む文字・対象ステータスが同じ行は、1回の取り下げにまとめて残すメモを合わせる。
    （残すメモを1行に1つずつ書いたとき、行ごとに別々に取り下げると、ほかの行で残したい原稿が先の行で消えるため）
    """
    from . import schedule as sc
    from .takedown import keep_memos as takedown_keeps

    groups: dict[str, list] = {}
    for r in td_targets:
        jobs = groups.setdefault(r.company, [])
        same = next((j for j in jobs if (j[0].date_from, j[0].date_to, j[0].memo, j[0].status, j[0].to_status)
                     == (r.date_from, r.date_to, r.memo, r.status, r.to_status)), None)
        if same:
            same.append(r)
        else:
            jobs.append([r])
    parallel = getattr(args, "parallel", None) or settings.get("takedown", {}).get("parallel", 4)
    workers = max(1, min(int(parallel), len(groups)))
    if workers > 1:
        print(f"\n{len(groups)}社の取り下げを、{workers}社ずつ同時に行います"
              "（表示は先頭の [会社名] で見分けてください）", flush=True)

    def one_company(company: str, jobs: list) -> int:
        log = (lambda m: _locked_print(f"[{company}] {m}")) if workers > 1 else _locked_print
        failed = 0
        for rows in jobs:
            r = rows[0]
            keeps = list(dict.fromkeys(k for x in rows for k in takedown_keeps(x.keep_memo)))
            label = f"{r.row}行目" if len(rows) == 1 else f"{sc.row_ranges([x.row for x in rows])}行目（同じ条件なので1回にまとめます）"
            log(f"=== ステータス変更 {label}（{'削除' if r.is_delete else '→ ' + r.to_status}） ===")
            if not _claim(book, [x.row for x in rows], settings, args, sheet=td_sheet, log=log):
                continue
            if len(rows) > 1 and keeps:
                log(f"残すメモ {len(keeps)}件 を合わせて取り下げます")
            res = _takedown(r.company, settings, args.headed, args.dry_run, log=log, date_from=r.date_from,
                            date_to=r.date_to, memo=r.memo, export_status=r.status or None,
                            keep_memo="\n".join(keeps), to_status=r.to_status)
            if isinstance(res, Exception):
                failed += len(rows)
                text = f"失敗（{datetime.now():%m/%d %H:%M}）{res}"
            else:
                kept = f" / 残すメモ{len(keeps)}件に当たる {res.get('kept', 0)}件 を残した" if keeps else ""
                done_word = "取り下げ済み" if r.is_delete else f"変更済み（→{r.to_status}）"
                text = (f"{'取り出しと分割まで' if args.dry_run else done_word}（{datetime.now():%m/%d %H:%M}）"
                        f"{res['count']}件 / {res['span']}{kept}")
                if len(rows) > 1:
                    text += f"（{sc.row_ranges([x.row for x in rows])}行目をまとめて実行）"
            with _STATE_LOCK:
                if not isinstance(res, Exception) and not args.dry_run:
                    _mark_done(done, [x.key for x in rows], {"count": res["count"]})
                log(f"{label}: {text}")
                for x in rows:
                    _write_result(book, x.row, text, sheet=td_sheet)
        return failed

    if workers == 1:
        return sum(one_company(c, rows) for c, rows in groups.items())
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return sum(ex.map(lambda item: one_company(*item), groups.items()))


def _mark_done(done: dict, keys: list[str], info: dict) -> None:
    """予定表の行を実行済みにする。ファイルを読み直してから足す（同時に動いている別の実行が書いた分を消さないため）。"""
    now = datetime.now().isoformat(timespec="seconds")
    for k in keys:
        done[k] = dict(info, finished_at=now)
    latest = _state("schedule.json")
    latest.update({k: done[k] for k in keys})
    _save_state("schedule.json", latest)


def _run_status_rows(st_targets, settings, args, book, st_sheet) -> int:
    """ステータス変更シートの行を実行する。失敗した行の数を返す。

    取り下げと同じく、会社が違う行は同時に動かし、同じ会社で対象ステータス・変更後ステータスが同じ行は
    1回にまとめる（求人メモを合わせて1回取り出し、1回取り込む）。
    """
    from . import schedule as sc
    from . import status_change

    groups: dict[str, list] = {}
    for r in st_targets:
        jobs = groups.setdefault(r.company, [])
        same = next((j for j in jobs if (j[0].status, j[0].to_status) == (r.status, r.to_status)), None)
        if same:
            same.append(r)
        else:
            jobs.append([r])
    parallel = getattr(args, "parallel", None) or settings.get("takedown", {}).get("parallel", 4)
    workers = max(1, min(int(parallel), len(groups)))
    if workers > 1:
        print(f"\n{len(groups)}社のステータス変更を、{workers}社ずつ同時に行います"
              "（表示は先頭の [会社名] で見分けてください）", flush=True)
    done = _state("schedule.json")

    def one_company(company: str, jobs: list) -> int:
        log = (lambda m: _locked_print(f"[{company}] {m}")) if workers > 1 else _locked_print
        failed = 0
        for rows in jobs:
            r = rows[0]
            memos = status_change.merge_memos(x.memos for x in rows)
            ranges = sc.row_ranges([x.row for x in rows])
            log(f"=== ステータス変更 {ranges}行目 ===")
            if not _claim(book, [x.row for x in rows], settings, args, sheet=st_sheet, log=log):
                continue
            try:
                res = status_change.run(company, memos, r.to_status, settings, config.OUTPUT_DIR,
                                        export_status=r.status, headed=args.headed, dry_run=args.dry_run, log=log)
                miss = f" / 見つからない求人メモ {len(res['missing'])}件" if res["missing"] else ""
                text = (f"{'取り出しと分割まで' if args.dry_run else '変更済み'}（{datetime.now():%m/%d %H:%M}）"
                        f"{res['count']}件を「{r.to_status}」に / 求人メモ {res['memos']}件{miss}")
                if len(rows) > 1:
                    text += f"（{ranges}行目をまとめて実行）"
                ok = True
            except Exception as e:
                failed += len(rows)
                text, ok = f"失敗（{datetime.now():%m/%d %H:%M}）{e}", False
            with _STATE_LOCK:
                if ok and not args.dry_run:
                    _mark_done(done, [x.key for x in rows], {"count": res["count"]})
                log(f"{ranges}行目: {text}")
                for x in rows:
                    _write_result(book, x.row, text, sheet=st_sheet)
        return failed

    if workers == 1:
        return sum(one_company(c, rows) for c, rows in groups.items())
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return sum(ex.map(lambda item: one_company(*item), groups.items()))


# 会社ごとに同時に取り下げるとき、画面の表示と state のファイル・予定表への書き込みは1つずつ行う
_STATE_LOCK = threading.RLock()
_SKIPPED: list = []  # ほかのPCで実行中・実行済みのため飛ばした行


def _claim(book, rows: list[int], settings: dict, args, sheet: str | None = None, log=None) -> bool:
    """ほかのPCと同じ行を同時に実行しないよう、予定表の実行結果に「実行中」の印を書く（run_lock）。
    ほかのPCで実行中・実行済みなら理由を出して False。テスト（dry_run）では印を書かない。"""
    if getattr(args, "dry_run", False):
        return True
    from . import run_lock
    from .schedule import row_ranges

    with _STATE_LOCK:
        why = run_lock.claim(book, rows, settings, sheet=sheet, force=getattr(args, "force", False))
        if why:
            _SKIPPED.extend(rows)
    if why:
        (log or _locked_print)(f"{row_ranges(rows)}行目は飛ばします：{why}")
    return not why


def _locked_print(msg: str) -> None:
    with _STATE_LOCK:
        print(msg, flush=True)


def _takedown(company: str, settings: dict, headed: bool, dry_run: bool, log=print, **filters):
    """1社分の取り下げ。結果の dict か、失敗したときは例外を返す（同じ会社の次の行でも使う）。

    filters は takedown.run の date_from・date_to・memo・export_status（ステータス変更の行の指定）。
    """
    from . import takedown

    log(f"--- 取り下げ: {company} ---")
    try:
        result = takedown.run(company, settings, config.OUTPUT_DIR, headed=headed, dry_run=dry_run, log=log, **filters)
    except Exception as e:
        log(f"取り下げに失敗しました: {e}")
        return e
    if not dry_run:
        _record_takedown(result)
    return result


def _record_takedown(result: dict) -> None:
    with _STATE_LOCK:
        history = _state("takedown.json")
        history.setdefault(result["company"], []).append(result)
        _save_state("takedown.json", history)


def cmd_takedown(args) -> int:
    from . import takedown

    settings = config.load("settings.json")
    td = settings["takedown"]
    date_from = date.fromisoformat(args.date or args.date_from) if (args.date or args.date_from) else None
    date_to = date.fromisoformat(args.date or args.date_to) if (args.date or args.date_to) else None
    status = args.status or td["export_status"]
    if not args.yes and not args.dry_run and input(
            f"{args.company} の Q-mate にある「{status}」の原稿のうち、{takedown.describe(date_from, date_to)}"
            f"{f'・メモに「{args.memo}」を含む' if args.memo else ''}ものを「{td['update_type']}」します"
            f"{f'（メモに「{args.keep_memo}」を含むものは残す）' if args.keep_memo else ''}。"
            "元には戻せません。よろしいですか？ [y/N] > ").strip().lower() != "y":
        print("中止しました")
        return 1
    try:
        result = takedown.run(args.company, settings, config.OUTPUT_DIR, headed=args.headed, dry_run=args.dry_run,
                              date_from=date_from, date_to=date_to, memo=args.memo or "", export_status=status,
                              keep_memo=args.keep_memo or "")
    except Exception as e:
        print(f"失敗: {e}")
        return 2
    if args.dry_run:
        print("--dry-run のため、取り込みはしていません")
        if result.get("prepared"):
            print(f"この取り出し結果は、今日のうちなら取り出し直さずに取り下げられます（{result['prepared']}）")
    else:
        _record_takedown(result)
        print(f"取り下げました: {result['count']}件")
    return 0


def cmd_takedown_use(args) -> int:
    """「取り出しと件数の確認だけ」で取り出したファイルを、取り出し直さずにそのまま取り込んで取り下げる。"""
    from . import takedown

    settings = config.load("settings.json")
    if not args.name:
        found = takedown.prepared_list()
        if not found:
            print("今日取り出して、まだ取り下げていない結果はありません")
            return 0
        for r in found:
            print(f"{r['name']}: {r['company']} / {r['span']} / {r['count']}件（{r['at'][11:16]} 取り出し）")
        return 0
    try:
        result = takedown.use_prepared(args.name, settings, headed=args.headed)
    except Exception as e:
        print(f"失敗: {e}")
        return 2
    _record_takedown(result)
    print(f"取り下げました: {result['count']}件")
    return 0


def _find_commute(settings: dict, sheet: str) -> str | None:
    """出力シートがある方（通勤用・入寮用）を探す。"""
    for c, t in settings["schedule_targets"].items():
        if t.get("base_spreadsheet_id") and sheet in _spreadsheet(dict(settings, spreadsheet_id=t["spreadsheet_id"])).output_sheet_names():
            return c
    return None


def cmd_compare(args) -> int:
    """GAS で作った出力シートと、同じ予約内容でツールが作った原稿（入稿・使用履歴の記録はしない）を見比べる。

    予約内容は、実行設定シートで「実行状況」にその出力シート名が書かれている行から読む。
    """
    from . import generator, schedule as sc
    from .checks import Manuscript
    from .compare import compare
    from .qmate_headers import QMATE_HEADERS

    settings = config.load("settings.json")
    c = args.commute or _find_commute(settings, args.gas_sheet)
    if not c:
        print(f"「{args.gas_sheet}」が、通勤用・入寮用どちらのスプレッドシートにも見つかりません")
        return 1
    t = settings["schedule_targets"][c]
    if not t.get("base_spreadsheet_id"):
        print(f"{c}用は、まだツールでの生成に対応していません（settings.json の base_spreadsheet_id がありません）")
        return 1
    main_book = _spreadsheet(dict(settings, spreadsheet_id=t["spreadsheet_id"]))
    table = main_book.config_table()
    status_col = sc.status_column(c) - 1
    found = next((r for r in table[sc.CONFIG_DATA_START_ROW - 1:]
                  if len(r) > status_col and args.gas_sheet in str(r[status_col])), None)
    if found is None:
        print(f"実行設定に、実行状況が「→ {args.gas_sheet}」の行が見つかりません（この出力シートを作った予約が分かりません）")
        return 1
    v = dict(zip(sc.CONFIG_FIELDS[c], [found[i] if i < len(found) else "" for i in range(len(sc.CONFIG_FIELDS[c]))]))
    v = {k: generator.text(x).strip() for k, x in v.items()} | {"作成日": found[1]}
    gas = main_book.manuscript(args.gas_sheet)
    created = sc.parse_date(v["作成日"], date.today()) or date.today()
    req = generator.Request(
        category=v["職種番号"], company=v["会社名"], count=len(gas.rows), commute=v["通勤か入寮か"] or c,
        employment=v["雇用形態"], update_type=v["更新種別"], status=v["ステータス"], image_category=v["画像カテゴリー"],
        salary_pattern=v["給与パターン"], night=v["夜勤の有無"], standby_keyword=v["スタンバイキーワード"],
        title_measure=v.get("タイトル(施策)", ""), box_word=v["求人ボックスワード"], title_choice=v["職種名選択"],
        created=created)
    print(f"予約内容: {v['会社名']} / {v['職種番号']} / {v['夜勤の有無']} / 給与 {v['給与パターン'] or '指定なし'} / "
          f"{v.get('タイトル(施策)', '')} / 求人ボックスワード {v['求人ボックスワード'] or '空欄'} / {len(gas.rows)}件")
    print("ツールで同じ内容の原稿を作ります（入稿・使用履歴の記録はしません）")
    result = generator.run(settings, t, req, record_usage=False, ignore_cooldown=True, dorm=c == "入寮")
    tool = Manuscript(f"比較_{args.gas_sheet}", [QMATE_HEADERS] + [[r[h] for h in QMATE_HEADERS] for r in result.rows])
    lines, diff = compare(gas, tool)
    out = config.OUTPUT_DIR / f"比較_{args.gas_sheet}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "比較結果.txt").write_text("\n".join(lines), encoding="utf-8")
    (out / "ツールで作った原稿.csv").write_bytes(to_csv_bytes(tool, **settings["csv"]))
    (out / "GASで作った原稿.csv").write_bytes(to_csv_bytes(gas, **settings["csv"]))
    print("\n".join(lines))
    print(f"\nGAS {len(gas.rows)}件 ／ ツール {len(tool.rows)}件。作りが違う列: {diff}列")
    print(f"結果: {out / '比較結果.txt'}")
    return 0 if diff == 0 else 2


def cmd_login_test(args) -> int:
    """会社のログイン情報で Q-mate にログインして、CSV取込画面を開けるか確かめる（原稿は変えない）。

    ログイン情報シートの会社で URL 欄が空欄なら、開けた CSV取込画面の URL を書き込む。
    """
    from . import accounts
    from .uploader import QmateUploader

    settings = config.load("settings.json")
    names = accounts.companies(settings) if args.all else [args.company]
    if not names:
        print("ログイン情報が登録されている会社がありません")
        return 1
    failed = []
    for name in names:
        print(f"\n--- {name} ---")
        try:
            cfg = accounts.qmate_config(settings, name)
            print(f"ログインします（{cfg['upload_url']}）")
            up = QmateUploader(cfg, headless=not args.headed, out_dir=config.OUTPUT_DIR / f"ログイン確認_{name}")
            title = up.check_login()
        except Exception as e:
            print(f"失敗: {e}")
            failed.append(name)
            continue
        print(f"成功: CSV取込画面を開けました: {title}")
        try:
            if name in accounts.sheet_status(settings)["rows"] and accounts.fill_url(settings, name, up.opened_url):
                print(f"ログイン情報シートの URL 欄に書き込みました: {up.opened_url}")
        except Exception as e:
            print(f"（ログイン情報シートへの書き込みはできませんでした: {e}）")
    if len(names) > 1:
        print(f"\n{len(names)}社中 {len(names) - len(failed)}社 成功" + (f"。失敗: {'、'.join(failed)}" if failed else ""))
    return 2 if failed else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qmate_agent")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="出力シートの一覧").set_defaults(func=cmd_list)

    c = sub.add_parser("check", help="出力シートをチェックしてレポートと CSV を作る")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--sheet", help="出力シート名")
    g.add_argument("--csv", help="出力シートを書き出した CSV（テスト用）")
    c.add_argument("--no-ai", action="store_true", help="ルールチェックだけにする")
    c.add_argument("--company", help="入稿先の会社（応募時メールとメモの会社名がこの会社のものか確かめる）")
    c.add_argument("--commute", help="通勤 か 入寮（会社情報を読む土台。省略時は通勤）")
    c.set_defaults(func=cmd_check)

    u = sub.add_parser("upload", help="チェック済みの出力シートを Q-mate に入稿する")
    u.add_argument("--sheet", required=True, help="出力シート名")
    u.add_argument("--dry-run", action="store_true", help="入稿前の確認と CSV 作成まで")
    u.add_argument("--headed", action="store_true", help="ブラウザを表示して動かす")
    u.add_argument("--yes", action="store_true", help="実行前の確認を省く")
    u.add_argument("--company", help="入稿先の会社（省略時は settings.json の qmate.company）")
    u.set_defaults(func=cmd_upload)

    s = sub.add_parser("schedule", help="入稿予定表の行を生成からチェック、入稿まで行う")
    s.add_argument("--date", help="この日付の行を実行する（YYYY-MM-DD。省略時は今日）")
    s.add_argument("--row", type=int, help="入稿予定表のこの行だけを、実行日に関係なく実行する")
    s.add_argument("--status", help="ステータスを上書きする（試すときは 下書き）")
    s.add_argument("--count", type=int, help="原稿数を上書きする（試すときに少なくする）")
    s.add_argument("--dry-run", action="store_true", help="生成とチェック、CSV 作成までで止める")
    s.add_argument("--headed", action="store_true", help="入稿のブラウザを表示する")
    s.add_argument("--force", action="store_true", help="実行済みの行ももう一度実行する")
    s.add_argument("--yes", action="store_true", help="実行前の確認を省く（毎日の自動実行用）")
    s.add_argument("--no-takedown", action="store_true", help="入稿前の前回分の取り下げをしない")
    s.add_argument("--takedown-row", type=int, help="ステータス変更のこの行だけを、実行日に関係なく実行する")
    s.add_argument("--takedown-only", action="store_true", help="ステータス変更の行だけを実行する（入稿予定表の行は動かさない）")
    s.add_argument("--takedown-company", action="append",
                   help="ステータス変更・ステータス変更のうち、この会社の行だけを実行する（何度でも指定できる）")
    s.add_argument("--status-only", action="store_true", help="ステータス変更の行だけを実行する（入稿・取り下げはしない）")
    s.add_argument("--status-row", type=int, help="ステータス変更のこの行だけを、実行日に関係なく実行する")
    s.add_argument("--parallel", type=int, help="同時に取り下げる会社の数（省略時は settings.json の takedown.parallel）")
    s.set_defaults(func=cmd_schedule)

    cp = sub.add_parser("compare", help="GAS で作った出力シートと、ツールで作った原稿を見比べる")
    cp.add_argument("--gas-sheet", required=True, help="GAS が作った出力シートの名前")
    cp.add_argument("--commute", help="通勤 か 入寮（どちらのスプレッドシートの出力か。省略時は自動で探す）")
    cp.set_defaults(func=cmd_compare)

    pv = sub.add_parser("preview", help="入稿予定表の1行を、入稿しないで作ってチェックする（テスト）")
    g = pv.add_mutually_exclusive_group(required=True)
    g.add_argument("--row", type=int, help="入稿予定表の行番号")
    g.add_argument("--today", action="store_true", help="今日の行のうち、入稿済みでないものをすべて")
    pv.set_defaults(func=cmd_preview)

    up = sub.add_parser("upload-preview", help="テスト結果（書き直したもの）をそのまま入稿する")
    up.add_argument("--name", required=True, help="テスト結果の名前（例：3行目_20261111_101500）")
    up.add_argument("--headed", action="store_true", help="ブラウザを表示して動かす")
    up.set_defaults(func=cmd_upload_preview)

    ss = sub.add_parser("salary-sheet", help="給与設定シートを作る（無ければ）・中身を確かめる")
    ss.set_defaults(func=cmd_salary_sheet)

    tu = sub.add_parser("takedown-use", help="確認で取り出した結果を、取り出し直さずにそのまま使って取り下げる")
    tu.add_argument("--name", help="取り出し結果の名前（省略すると今日の一覧を出す）")
    tu.add_argument("--headed", action="store_true", help="ブラウザを表示して動かす")
    tu.set_defaults(func=cmd_takedown_use)

    lt = sub.add_parser("login-test", help="会社のログイン情報で Q-mate にログインできるか確かめる")
    g = lt.add_mutually_exclusive_group(required=True)
    g.add_argument("--company", help="会社名")
    g.add_argument("--all", action="store_true", help="ログイン情報がある会社をすべて確かめる")
    lt.add_argument("--headed", action="store_true", help="ブラウザを表示して動かす")
    lt.set_defaults(func=cmd_login_test)

    t = sub.add_parser("takedown", help="今 Q-mate に載っている原稿を取り下げる（削除する）")
    t.add_argument("--company", required=True, help="会社名")
    t.add_argument("--date", help="求人メモの作成日がこの日の原稿だけ（YYYY-MM-DD）")
    t.add_argument("--from", dest="date_from", help="求人メモの作成日がこの日から（YYYY-MM-DD）")
    t.add_argument("--to", dest="date_to", help="求人メモの作成日がこの日まで（YYYY-MM-DD）")
    t.add_argument("--memo", help="メモにこの文字を含む原稿だけ")
    t.add_argument("--keep-memo", help="メモにこの文字を含む原稿は残す（「、」区切りで複数）")
    t.add_argument("--status", help="取り出すステータス（省略時は settings.json の takedown.export_status）")
    t.add_argument("--dry-run", action="store_true", help="取り出しとファイル分けまでで止める（Q-mate は変えない）")
    t.add_argument("--headed", action="store_true", help="ブラウザを表示して動かす")
    t.add_argument("--yes", action="store_true", help="実行前の確認を省く")
    t.set_defaults(func=cmd_takedown)

    db = sub.add_parser("drive-backup", help="原稿のバックアップ先（共有ドライブ）を確かめる・送り直す")
    db.add_argument("files", nargs="*", help="送る CSV（省略すると保存先を確かめるだけ）")
    db.add_argument("--retry", action="store_true", help="送れなかった原稿を送り直す")
    db.set_defaults(func=cmd_drive_backup)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
