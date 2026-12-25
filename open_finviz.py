#!/usr/bin/env python3
"""골든크로스 임박(Pre-Golden Cross) 종목을 Finviz 탭으로 자동 오픈합니다."""

import json
import os
import re
import subprocess
import sys
import time


def parse_mcap(mcap_str):
    if not mcap_str or mcap_str == "-":
        return 0.0
    s = str(mcap_str).replace(",", "").strip()
    try:
        if s.endswith("T"):
            return float(s[:-1]) * 1e12
        if s.endswith("B"):
            return float(s[:-1]) * 1e9
        if s.endswith("M"):
            return float(s[:-1]) * 1e6
        if s.endswith("K"):
            return float(s[:-1]) * 1e3
        return float(re.sub(r"[^\d.]", "", s) or 0)
    except Exception:
        return 0.0


def get_pre_golden_tickers(json_path):
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    stocks = [s for s in data.get("stocks", []) if s.get("sp500") or s.get("nasdaq100")]

    for s in stocks:
        pe = s.get("trailingPE")
        fpe = s.get("forwardPE")
        s["eps_growth"] = ((pe / fpe - 1) * 100) if (pe and fpe and fpe > 0) else None

    # 골든크로스 임박 (Pre-Golden Cross)
    pre_golden = [
        s for s in stocks
        if s.get("dist_ma200") is not None and s["dist_ma200"] > 0
        and s.get("eps_growth") is not None and s["eps_growth"] > 0
        and s.get("ema_signal") == 3
        and s.get("macd_state") in (3, 4)
    ]
    pre_golden.sort(key=lambda s: parse_mcap(s.get("marketCap")), reverse=True)

    return [s["ticker"] for s in pre_golden]


def open_url(url):
    if sys.platform == "darwin":
        subprocess.run(["open", url], check=False)
    elif sys.platform.startswith("linux"):
        subprocess.run(["xdg-open", url], check=False)
    elif sys.platform == "win32":
        os.startfile(url)


def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    json_path = os.path.join(base_dir, "data", "index_constituents.json")
    if not os.path.exists(json_path):
        print("⚠️ data/index_constituents.json 파일이 없습니다.")
        return

    pre_golden = get_pre_golden_tickers(json_path)
    print(f"⚡ 골든크로스 임박 ({len(pre_golden)}개): {', '.join(pre_golden) if pre_golden else '없음'}")

    if not pre_golden:
        print("📭 오픈할 Finviz 종목이 없습니다.")
        return

    is_headless_linux = sys.platform.startswith("linux") and (
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        or os.environ.get("DISPLAY") == ":99"
        or os.path.exists("/opt/antigravity")
    )
    if is_headless_linux:
        print(f"🔗 원격/헤드리스 환경이므로 Finviz 링크 {len(pre_golden)}개를 출력합니다:")
        for t in pre_golden:
            finviz_ticker = t.replace(".", "-")
            print(f"  - {t}: https://finviz.com/quote.ashx?t={finviz_ticker}")
        return

    print(f"🌐 Finviz 차트 {len(pre_golden)}개 탭을 순서대로 엽니다...")
    for t in pre_golden:
        finviz_ticker = t.replace(".", "-")
        url = f"https://finviz.com/quote.ashx?t={finviz_ticker}"
        open_url(url)
        time.sleep(0.2)
    print("✅ Finviz 탭 오픈 완료!")


if __name__ == "__main__":
    main()
