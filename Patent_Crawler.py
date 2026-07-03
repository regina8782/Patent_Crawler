# -*- coding: utf-8 -*-
"""
中華民國專利資訊檢索系統 (TIPO) 關鍵字爬蟲

該網站有 WAF (TTS_AntiProxy) 防護且採動態 session 網址，
因此使用 Playwright 驅動真實瀏覽器操作搜尋表單並擷取結果，
而非直接發送 HTTP 請求。

會將每筆搜尋結果的「原件影像」欄位中的「專利公報」PDF
下載到以「公開公告號」命名的資料夾內。

使用方式：
    python Patent_Crawler.py "口罩" -n 5 -o downloads
    python Patent_Crawler.py "口罩" --page-size 100 --show-browser
"""

import argparse
import os
import re
import sys
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

SEARCH_URL = "https://tiponet.tipo.gov.tw/twpat3/twpatc/twpatkm"
PAGE_SIZE_OPTIONS = {10, 20, 30, 40, 50, 100}
GAZETTE_LABEL = "專利公報"
INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|]')


def download_original_images(keyword, output_dir, max_pages=None, page_size=50, headless=True, delay=1.0):
    """在 TIPO 專利檢索系統依關鍵字搜尋，並下載每筆結果的「專利公報」PDF。

    回傳 (downloaded_count, skipped_list)，skipped_list 為查無「專利公報」連結的公開公告號清單。
    """
    if page_size not in PAGE_SIZE_OPTIONS:
        raise ValueError(f"page_size 必須是 {sorted(PAGE_SIZE_OPTIONS)} 其中之一")

    os.makedirs(output_dir, exist_ok=True)
    downloaded = 0
    skipped = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        page = browser.new_page()

        print("連線至 TIPO 專利檢索系統...")
        page.goto(SEARCH_URL, timeout=30000, wait_until="networkidle")
        page.wait_for_timeout(1500)

        page.fill('input[name="_5_5_T"]', keyword)
        search_btn = page.locator('input[name="BUTTON"][value="檢索"]').locator("visible=true").first
        search_btn.click()
        page.wait_for_load_state("networkidle", timeout=30000)
        page.wait_for_timeout(1500)

        if page.locator("table.sumtab").count() == 0:
            print("查無符合的專利資料。")
            browser.close()
            return downloaded, skipped

        if page_size != 10:
            page_size_select = page.locator(
                'xpath=//select[option[normalize-space(text())="100"]]'
            ).first
            if page_size_select.count() > 0:
                page_size_select.select_option(label=str(page_size))
                page.wait_for_load_state("networkidle", timeout=30000)
                page.wait_for_timeout(1500)

        page_num = 1
        while True:
            pg_text = page.locator("span.PG").first.inner_text().strip()
            try:
                current, total = [int(x.strip()) for x in pg_text.split("/")]
            except ValueError:
                current, total = page_num, page_num

            print(f"擷取第 {current}/{total} 頁...")
            rows = page.locator("table.sumtab tr").filter(has=page.locator("td.sumtd2_PN"))
            row_count = rows.count()
            for i in range(row_count):
                row = rows.nth(i)
                pn = _safe_text(row.locator("td.sumtd2_PN"))
                if not pn:
                    continue

                gazette_link = row.locator(
                    f'xpath=.//td[contains(@class,"sumtd2_G2")]//a[normalize-space(text())="{GAZETTE_LABEL}"]'
                )
                if gazette_link.count() == 0:
                    print(f"{pn}: 查無「{GAZETTE_LABEL}」連結，略過。")
                    skipped.append(pn)
                    continue

                if _download_gazette_pdf(page, gazette_link.first, output_dir, pn):
                    downloaded += 1
                time.sleep(delay)

            if max_pages is not None and current >= max_pages:
                break
            if current >= total:
                break

            next_btn = page.locator('td.next_pg input[type="image"]')
            if next_btn.count() == 0:
                break

            next_btn.first.click()
            page.wait_for_load_state("networkidle", timeout=30000)
            page.wait_for_timeout(1500)
            page_num += 1
            time.sleep(delay)

        browser.close()

    return downloaded, skipped


def _download_gazette_pdf(page, link, output_dir, pn):
    """點擊「專利公報」連結，追蹤跳轉後的 PDF 網址並下載到 output_dir/<pn>/ 內。"""
    try:
        with page.expect_popup() as popup_info:
            link.click()
        popup = popup_info.value
        popup.wait_for_load_state("load", timeout=30000)
        popup.wait_for_timeout(800)

        final_url = _extract_redirect_url(popup)
        if final_url is None:
            popup.wait_for_load_state("networkidle", timeout=15000)
            final_url = _extract_redirect_url(popup)
        if final_url is None:
            final_url = popup.url
        popup.close()

        if final_url.startswith("/"):
            final_url = "https://tiponet.tipo.gov.tw" + final_url

        resp = page.context.request.get(final_url)
        if resp.status != 200:
            print(f"{pn}: 下載失敗 (HTTP {resp.status})。")
            return False

        folder = os.path.join(output_dir, _sanitize_filename(pn))
        os.makedirs(folder, exist_ok=True)

        filename = os.path.basename(final_url.split("?")[0]) or f"{GAZETTE_LABEL}.pdf"
        file_path = os.path.join(folder, _sanitize_filename(filename))
        with open(file_path, "wb") as f:
            f.write(resp.body())

        print(f"{pn}: 已下載 -> {file_path}")
        return True
    except Exception as e:
        print(f"{pn}: 下載發生錯誤 - {e}")
        return False


def _extract_redirect_url(popup):
    m = re.search(r"URL='([^']+)'", popup.content())
    return m.group(1) if m else None


def _sanitize_filename(name):
    return INVALID_FILENAME_CHARS.sub("_", name).strip()


def _safe_text(locator):
    try:
        return locator.first.inner_text().strip()
    except Exception:
        return ""


def main():
    parser = argparse.ArgumentParser(description="中華民國專利資訊檢索系統 (TIPO) 關鍵字爬蟲")
    parser.add_argument("keyword", help="檢索關鍵字")
    parser.add_argument("-n", "--max-pages", type=int, default=None, help="最多擷取幾頁結果 (預設抓取全部)")
    parser.add_argument("--page-size", type=int, default=50, choices=sorted(PAGE_SIZE_OPTIONS), help="每頁筆數 (預設 50)")
    parser.add_argument("-o", "--output", default=None, help="下載檔案存放的資料夾 (預設依關鍵字與時間自動命名)")
    parser.add_argument("--show-browser", action="store_true", help="顯示瀏覽器視窗 (預設為背景執行)")
    parser.add_argument("--delay", type=float, default=1.0, help="每筆下載/翻頁間隔秒數，避免對伺服器造成負擔 (預設 1 秒)")
    args = parser.parse_args()

    output_dir = args.output or f"patent_{args.keyword}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

    downloaded, skipped = download_original_images(
        keyword=args.keyword,
        output_dir=output_dir,
        max_pages=args.max_pages,
        page_size=args.page_size,
        headless=not args.show_browser,
        delay=args.delay,
    )

    print(f"共下載 {downloaded} 份「{GAZETTE_LABEL}」PDF，已存至：{output_dir}")
    if skipped:
        print(f"以下 {len(skipped)} 筆查無「{GAZETTE_LABEL}」連結，已略過：{', '.join(skipped)}")


if __name__ == "__main__":
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")
    main()
