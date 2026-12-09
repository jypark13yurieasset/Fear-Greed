#!/usr/bin/env python3
"""최적 매수 타이밍(Golden Cross)과 황금눌림목(Golden Dip) 종목을 Finviz 탭으로 자동 오픈합니다."""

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


def get_signal_tickers(json_path):
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    stocks = [s for s in data.get("stocks", []) if s.get("sp500") or s.get("nasdaq100")]

    for s in stocks:
        pe = s.get("trailingPE")
        fpe = s.get("forwardPE")
        s["eps_growth"] = ((pe / fpe - 1) * 100) if (pe and fpe and fpe > 0) else None

    # 1. 최적 매수 타이밍 (Golden Cross)
    golden = [
        s for s in stocks
        if s.get("is_golden_cross_opportunity") and (s.get("eps_growth") or 0) > 0
    ]
    golden.sort(key=lambda s: parse_mcap(s.get("marketCap")), reverse=True)

    # 2. 황금눌림목 (Golden Dip)
    eps_positive = [s for s in stocks if s.get("eps_growth") is not None and s["eps_growth"] > 0]
    eps_positive.sort(key=lambda s: s["eps_growth"], reverse=True)
    eps_top50 = {s["ticker"] for s in eps_positive[:50]}

    dip = [
        s for s in stocks
        if s["ticker"] in eps_top50
        and s.get("dist_sma5") is not None and s["dist_sma5"] < 0
        and s.get("rsi14") is not None and 30 <= s["rsi14"] <= 50
        and s.get("dist_ma200") is not None and s["dist_ma200"] > 0
        and not s.get("is_danger_dead_cross", False)
    ]
    dip.sort(key=lambda s: parse_mcap(s.get("marketCap")), reverse=True)

    return [s["ticker"] for s in golden], [s["ticker"] for s in dip]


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

    golden, dip = get_signal_tickers(json_path)
    combined = []
    seen = set()
    for t in golden + dip:
        if t not in seen:
            seen.add(t)
            combined.append(t)

    print(f"🚀 최적 매수 타이밍 ({len(golden)}개): {', '.join(golden) if golden else '없음'}")
    print(f"🎯 황금눌림목 ({len(dip)}개): {', '.join(dip) if dip else '없음'}")

    if not combined:
        print("📭 오픈할 Finviz 종목이 없습니다.")
        return

    print(f"🌐 Finviz 차트 {len(combined)}개 탭을 순서대로 엽니다...")
    for t in combined:
        finviz_ticker = t.replace(".", "-")
        url = f"https://finviz.com/quote.ashx?t={finviz_ticker}"
        open_url(url)
        time.sleep(0.2)
    print("✅ Finviz 탭 오픈 완료!")


if __name__ == "__main__":
    main()
