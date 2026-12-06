"""豊中自動車教習所・翌日以降の技能予約を継続取得。Windows / Edge 用。"""
from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
LOGIN = "https://dk2.ncors.com/tyn/ncors/login.asp"
JST = timezone(timedelta(hours=9))
INTERVAL = 60

# 読むのは表示中のフォームと予約表だけ。パスワード等は取得しない。
SNAPSHOT = r"""() => {
 const dates = document.querySelector('select[name="R_DATE"]');
 const times = document.querySelector('select[name="PERIOD"]');
 const cancel = document.querySelector('select[name="CANCELFLG"]');
 const options = e => e ? [...e.options].map(o=>({label:o.textContent.trim(),value:o.value})) : [];
 return {
  dates:options(dates),times:options(times),actions:options(cancel),
  skill:[...document.querySelectorAll('td')].some(e=>e.textContent.trim()==='技能予約'),
  legend:!!document.querySelector('.reserveDetail .Free'),
  cells:[...document.querySelectorAll('td[id]')].filter(e=>/^ID\d{4}$/.test(e.id)).map(e=>({
   id:e.id,kind:e.className,text:e.textContent.trim(),
   rowDate:e.parentElement.cells[0].textContent.trim()
  }))
 };
}"""


@dataclass(frozen=True)
class Slot:
    date: str
    clock: str
    date_value: str
    period_value: str
    cell_id: str
    start: datetime


def log(message):
    line = f"[{datetime.now(JST):%m/%d %H:%M:%S}] {message}"
    print(line, flush=True)
    with (ROOT / "watch.log").open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def is_future_day(start, now=None):
    now = (now or datetime.now(JST)).astimezone(JST)
    return start.astimezone(JST).date() > now.date()


def parse_slots(data, now=None, kind="Free"):
    """行の日付と選択肢を照合し、過去の時限や予約済みを除外する。"""
    now = (now or datetime.now(JST)).astimezone(JST)
    if not data.get("skill") or not data.get("legend"):
        raise ValueError("技能予約の画面・空き表示を確認できません。")
    if {o["label"]: o["value"] for o in data["actions"]}.get("予約") != "0":
        raise ValueError("予約／取消の選択肢が変わっています。")
    slots = []
    for cell in data["cells"]:
        if kind not in cell["kind"].split():
            continue
        match = re.fullmatch(r"ID(\d{2})(\d{2})", cell["id"])
        if not match:
            raise ValueError("予約表のセル形式が変わっています。")
        di, ti = map(int, match.groups())
        if di >= len(data["dates"]) or ti >= len(data["times"]):
            raise ValueError("予約表と日時選択肢が一致しません。")
        date, clock = data["dates"][di], data["times"][ti]
        if cell["rowDate"] != date["label"]:
            raise ValueError("予約表の行と日付が一致しません。")
        dm = re.match(r"^(\d{2})/(\d{2})\([月火水木金土日]\)$", date["label"])
        tm = re.fullmatch(r"(\d{2}):(\d{2})", clock["label"])
        if not dm or not tm:
            raise ValueError("日付または時刻の表示形式が変わっています。")
        month, day = map(int, dm.groups())
        hour, minute = map(int, tm.groups())
        year = now.year + (1 if now.month == 12 and month == 1 else 0)
        start = datetime(year, month, day, hour, minute, tzinfo=JST)
        if kind == "Free" and not is_future_day(start, now):
            continue
        slots.append(Slot(date["label"], clock["label"], date["value"],
                          clock["value"], cell["id"], start))
    return sorted(slots, key=lambda s: s.start)


def allowed_dialog(message, slot):
    message = re.sub(r"\s+", "", message)
    expected = f"{slot.date}{slot.clock}の予約を行います。よろしいですか？"
    return message in (
        expected,
        expected + "※当日分の予約は取消出来ませんのでご注意ください。",
    )


def check_site(page):
    parsed = urlparse(page.url)
    if parsed.scheme != "https" or parsed.netloc != "dk2.ncors.com" or not parsed.path.lower().startswith("/tyn/ncors/"):
        raise RuntimeError("教習所の予約サイト以外に移動したため停止しました。")


class SiteView:
    """表示中のタブ・フレームを対象にし、ダイアログだけ親タブで扱う。"""
    def __init__(self, page, frame):
        self.tab, self.frame, self.context = page, frame, page.context

    @property
    def url(self):
        return self.frame.url

    def __getattr__(self, name):
        if name in ("on", "remove_listener", "wait_for_timeout", "set_default_timeout"):
            return getattr(self.tab, name)
        return getattr(self.frame, name)


def find_site_views(context):
    views = []
    for candidate in context.pages:
        if candidate.is_closed():
            continue
        for frame in candidate.frames:
            parsed = urlparse(frame.url)
            if parsed.scheme == "https" and parsed.netloc == "dk2.ncors.com" and parsed.path.lower().startswith("/tyn/ncors/"):
                views.append(SiteView(candidate, frame))
    return views


def wait_for_list(page):
    """全タブの表示を確認。ログイン完了は自動検出し、Enterを要求しない。"""
    context = page.context
    announced = False
    while True:
        views = find_site_views(context)
        lists = [view for view in views
                 if urlparse(view.url).path.lower().endswith("/reservelist.asp")
                 and view.locator('select[name="R_DATE"]').count()]
        if len(lists) > 1:
            raise RuntimeError("予約一覧が複数開いています。1つだけ残して起動し直してください。")
        if lists:
            lists[0].locator('select[name="R_DATE"]').wait_for(timeout=30000)
            return lists[0]
        for view in views:
            if urlparse(view.url).path.lower().endswith("/cartype.asp"):
                button = view.get_by_role("button", name="技能予約", exact=True)
                if button.count():
                    button.click()
                    break
        else:
            if not announced:
                log("開いた専用Edgeでログインしてください。予約一覧を自動検出します。Enterは不要です。")
                announced = True
        live = [tab for tab in context.pages if not tab.is_closed()]
        if not live:
            raise RuntimeError("専用Edgeが閉じられたため停止しました。")
        live[0].wait_for_timeout(1000)


def refresh(page):
    check_site(page)
    page.get_by_role("button", name="最新の内容に更新する >>", exact=True).click()
    page.wait_for_load_state("domcontentloaded")
    page = wait_for_list(page)
    # 混雑時は古い情報を表示する仕様。古い枠で予約しない。
    if "大変混雑しております" in page.locator("body").inner_text():
        raise RuntimeError("サイトが混雑し、更新できていません。時間を置いて起動し直してください。")
    return page


class ReservationLimit(RuntimeError):
    pass


def is_reservation_limit(message):
    return bool(re.search(r"予約.*(?:上限|限度|いっぱい)|これ以上.*予約|予約数.*超|予約可能.*超", message))


def book_once(page, slot):
    check_site(page)
    form = page.locator('select[name="R_DATE"]').locator("xpath=ancestor::form")
    if urlparse(form.get_attribute("action")).path.lower() not in ("./confirm.asp", "confirm.asp"):
        raise RuntimeError("予約フォームの送信先が変わっています。")
    # 最新の空き表示をもう一度読み、既存予約に触れない。
    current = page.evaluate(SNAPSHOT)
    if slot not in parse_slots(current):
        return False
    form.locator('select[name="R_DATE"]').select_option(slot.date_value)
    form.locator('select[name="PERIOD"]').select_option(slot.period_value)
    form.locator('select[name="CANCELFLG"]').select_option("0")
    dialog_state = {"accepted": False, "rejected": False}

    def handle_dialog(dialog):
        if dialog.type == "confirm" and allowed_dialog(dialog.message, slot) and not dialog_state["accepted"] and is_future_day(slot.start):
            dialog_state["accepted"] = True
            dialog.accept()
        else:
            dialog_state["rejected"] = True
            dialog.dismiss()

    log(f"空きを検出：{slot.date} {slot.clock}。技能を1枠予約します。")
    page.on("dialog", handle_dialog)
    try:
        if not is_future_day(slot.start):
            log("日付が変わり対象枠が当日になったため、予約を見送りました。")
            return False
        form.get_by_role("button", name="この内容で予約する", exact=True).click()
        page.wait_for_load_state("domcontentloaded")
    finally:
        page.remove_listener("dialog", handle_dialog)
    # 送信後に通信エラーが出たら上位で停止。予約を再送しない。
    if dialog_state["rejected"] or not dialog_state["accepted"]:
        raise RuntimeError("想定した予約確認を確認できません。画面で予約状況を確認してください。")
    check_site(page)
    if not urlparse(page.url).path.lower().endswith("/confirm.asp"):
        raise RuntimeError("予約結果が不明です。再送せず停止します。画面で確認してください。")
    result = page.locator("body").inner_text()
    errors = re.findall(r"\b\d{4}\s*[:：][^\n]+", result)
    receipt = re.search(r"受付番号[^\r\n]{0,100}", result)
    if errors:
        log("予約できませんでした：" + errors[0])
        limited = is_reservation_limit(errors[0])
        if not limited and not re.search(r"満員|満車|空き.*(?:ない|ありません)|他の.*予約", errors[0]):
            raise RuntimeError("教習所側の予約制限を確認するため停止しました。")
        page.get_by_role("button", name="<< 予約状況一覧に戻る", exact=True).click()
        page.wait_for_load_state("domcontentloaded")
        page = wait_for_list(page)
        if limited:
            raise ReservationLimit("予約上限の表示が出たため、15分間は予約操作を休止します。更新は継続します。")
        return False
    if not receipt:
        raise RuntimeError("受付番号を確認できません。予約結果を手動で確認してください。")
    # 受付番号に加え、一覧で対象日時が予約済みになったことを確認。
    page.get_by_role("button", name="<< 予約状況一覧に戻る", exact=True).click()
    page.wait_for_load_state("domcontentloaded")
    page = wait_for_list(page)
    held = parse_slots(page.evaluate(SNAPSHOT), kind="Have")
    if not any(s.date == slot.date and s.clock == slot.clock for s in held):
        raise RuntimeError("受付番号は表示されましたが、一覧で予約済みを確認できません。追加操作せず停止します。")
    log(f"予約取得を確認：{slot.date} {slot.clock} ／ {receipt.group(0)}")
    log("予約を取得しました。引き続き翌日以降の空きを監視します。")
    try:
        import winsound
        winsound.MessageBeep()
    except ImportError:
        pass
    return True


def monitor(page):
    page.set_default_timeout(30000)
    page = wait_for_list(page)
    log("監視開始。当日予約なし（日本時間で翌日以降のみ）・取得後も継続・60秒ごと更新。停止はCtrl+C。")
    blocked_until = 0
    retry_after = {}
    acquired = 0
    while True:
        check_site(page)
        slots = parse_slots(page.evaluate(SNAPSHOT))
        now_tick = time.monotonic()
        slots = [slot for slot in slots if retry_after.get((slot.date, slot.clock), 0) <= now_tick]
        if slots and now_tick >= blocked_until:
            slot = slots[0]
            try:
                if book_once(page, slot):
                    acquired += 1
                    log(f"今回の起動で取得した技能は計{acquired}枠です。監視を継続します。")
                else:
                    retry_after[(slot.date, slot.clock)] = time.monotonic() + 300
            except ReservationLimit as exc:
                log(str(exc))
                blocked_until = time.monotonic() + 900
        log("次の確認は60秒後です。更新ボタンでログイン維持も試みます。")
        # Playwrightのイベント処理を止めずに待機する。
        page.wait_for_timeout(INTERVAL * 1000)
        page = refresh(page)


def main():
    if sys.platform != "win32":
        raise RuntimeError("この起動版はWindows用です。")
    log("監視ツール修正版4を起動。当日予約なし・取得後も継続。ログイン後のEnter操作は不要です。")
    import msvcrt
    from playwright.sync_api import sync_playwright
    with (ROOT / ".monitor.lock").open("a+b") as lock:
        lock.seek(0)
        if not lock.read(1):
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError("すでに監視プログラムが動いています。二重起動はしません。")
        with sync_playwright() as pw:
            # 専用プロファイル。普段のEdgeやChatGPTのログインとは別。
            context = pw.chromium.launch_persistent_context(
                str(ROOT / "edge_profile"), channel="msedge", headless=False,
                locale="ja-JP", timezone_id="Asia/Tokyo", viewport=None,
                chromium_sandbox=True,
            )
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto(LOGIN, wait_until="domcontentloaded")
                monitor(page)
            except KeyboardInterrupt:
                log("操作を停止しました。送信直後の場合は予約一覧を手動で確認してください。")
            except Exception as exc:
                # エラー本文に認証情報を含めない。
                if isinstance(exc, (RuntimeError, ValueError)):
                    log(str(exc))
                else:
                    log(f"通信・ブラウザ操作が完了しませんでした（{type(exc).__name__}）。予約結果を画面で確認してください。")
            finally:
                try:
                    input("Edgeで状況を確認してください。Enterでプログラムと専用Edgeを閉じます。")
                except (KeyboardInterrupt, EOFError):
                    pass
                context.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"起動できませんでした：{exc}")
        print("Microsoft EdgeとPython 3.10以降が必要です。")
        input("Enterで閉じます。")
