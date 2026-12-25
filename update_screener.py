#!/usr/bin/env python3
"""
Fetch constituents of S&P 500, Nasdaq-100, and Dow Jones Industrial Average
from SlickCharts using curl_cffi, resolve sectors using Wikipedia as a fallback
database (with yfinance fallbacks and cross-checking), and download 1-year price history
from Yahoo Finance to compute momentum statistics.
"""
import pandas as pd
import requests
import json
import os
import sys
import time
import datetime
import statistics
import yfinance as yf
import urllib3
from bs4 import BeautifulSoup
from curl_cffi import requests as crequests
from dateutil.relativedelta import relativedelta
from concurrent.futures import ThreadPoolExecutor

# Disable SSL warnings
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

headers = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
    'Referer': 'https://www.google.com/'
}

# Check command line flags (e.g. python3 update_screener.py --force-check)
force_check = "--force-check" in sys.argv

# Load local sector database cache
sectors_cache_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "screener_sectors.json")
sector_db = {}
if os.path.exists(sectors_cache_path):
    try:
        with open(sectors_cache_path, 'r', encoding='utf-8') as f:
            sector_db = json.load(f)
        print(f"✅ 로컬 섹터 DB 로드 완료 ({len(sector_db)}개 종목)")
    except Exception as e:
        print(f"⚠️ 로컬 섹터 DB 로딩 실패: {e}")

# Load signal history cache
signal_history_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "screener_signals.json")
signal_history = {}
if os.path.exists(signal_history_path):
    try:
        with open(signal_history_path, 'r', encoding='utf-8') as f:
            signal_history = json.load(f)
    except Exception as e:
        print(f"⚠️ 로컬 시그널 DB 로딩 실패: {e}")

# Load dip history cache (황금눌림목 연속 출현 추적)
dip_history_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "dip_signals.json")
dip_history = {}
if os.path.exists(dip_history_path):
    try:
        with open(dip_history_path, 'r', encoding='utf-8') as f:
            dip_history = json.load(f)
    except Exception as e:
        print(f"⚠️ 로컬 눌림목 DB 로딩 실패: {e}")

signal_log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "signal_log.json")
signal_log = []
if os.path.exists(signal_log_path):
    try:
        with open(signal_log_path, 'r', encoding='utf-8') as f:
            signal_log = json.load(f)
    except Exception:
        pass

today_str = datetime.datetime.now().strftime('%Y-%m-%d')

# --- 2. Fetch constituents from SlickCharts using curl_cffi ---
def fetch_slickcharts(url):
    print("\n" + "=" * 60)
    print(f"🔗 SlickCharts 수집 중: {url}")
    try:
        r = crequests.get(url, headers=headers, impersonate="chrome120", timeout=15)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, 'html.parser')
            table = soup.find('table')
            if not table:
                table = soup.find('table', {'class': 'table'})
            if table:
                rows = table.find_all('tr')[1:] # skip header
                constituents = []
                for row in rows:
                    cols = row.find_all('td')
                    if len(cols) >= 3:
                        company = cols[1].text.strip()
                        symbol = cols[2].text.strip()
                        constituents.append({
                            'ticker': symbol,
                            'name': company
                        })
                print(f"   성공: {len(constituents)}개 종목 수집")
                return constituents
            else:
                print("   ❌ 테이블을 찾지 못했습니다.")
        else:
            print(f"   ❌ HTTP 에러: {r.status_code}")
    except Exception as e:
        print(f"   ❌ SlickCharts 수집 에러: {e}")
    return []

sp500_full = fetch_slickcharts("https://www.slickcharts.com/sp500")
sp500_list = sp500_full[:300]  # 비중 상위 300개만 사용
print(f"   → S&P 500 비중 상위 300개 종목만 사용 (전체 {len(sp500_full)}개 중 {len(sp500_list)}개)")
ndx_list = fetch_slickcharts("https://www.slickcharts.com/nasdaq100")
# Fallback to local cache if scraping fails (e.g., due to IP blocks in GitHub Actions)
existing_sp500 = []
existing_ndx = []
existing_dow = []

existing_json_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "index_constituents.json")
if os.path.exists(existing_json_path):
    try:
        with open(existing_json_path, 'r', encoding='utf-8') as f:
            existing_data = json.load(f)
            for stock in existing_data.get('stocks', []):
                ticker = stock.get('ticker')
                name = stock.get('name')
                if stock.get('sp500'):
                    existing_sp500.append({'ticker': ticker, 'name': name})
                if stock.get('nasdaq100'):
                    existing_ndx.append({'ticker': ticker, 'name': name})
        print(f"   [캐시] 기존 저장된 구성종목 로드 완료: S&P 500={len(existing_sp500)}개, NDX={len(existing_ndx)}개")
    except Exception as e:
        print(f"   ⚠️ 기존 구성종목 캐시 로드 에러: {e}")

if not sp500_list and existing_sp500:
    print("   ⚠️ S&P 500 SlickCharts 수집 실패. 기존 캐시 데이터를 복원합니다.")
    sp500_list = existing_sp500
if not ndx_list and existing_ndx:
    print("   ⚠️ Nasdaq-100 SlickCharts 수집 실패. 기존 캐시 데이터를 복원합니다.")
    ndx_list = existing_ndx

# --- 3. Sector Resolution with Cross-Checking ---
print("\n" + "=" * 60)
print("📋 구성종목 데이터 병합 및 섹터 교차 검증...")

YAHOO_SECTOR_MAP = {
    'Technology': 'Information Technology',
    'Healthcare': 'Health Care',
    'Consumer Cyclical': 'Consumer Discretionary',
    'Financial Services': 'Financials',
    'Consumer Defensive': 'Consumer Staples',
    'Basic Materials': 'Materials'
}

def clean_sector(s):
    return YAHOO_SECTOR_MAP.get(s, s)

def fetch_yahoo_sector_info(ticker):
    yf_t = ticker
    if not ticker.endswith('.KS'):
        yf_t = ticker.replace('.', '-')
    try:
        t_obj = yf.Ticker(yf_t)
        info = t_obj.info
        sector = clean_sector(info.get('sector', ''))
        sub_industry = info.get('industry', '')
        name = info.get('longName', info.get('shortName', ''))
        return sector, sub_industry, name
    except Exception as e:
        print(f"   ⚠️ 야후 파이낸스 조회 에러 ({ticker}): {e}")
    return '', '', ''

def get_sector_info(ticker, force=False):
    # If not forcing check and already cached in db, use cache
    if not force and ticker in sector_db:
        cached = sector_db[ticker]
        return cached.get('sector', ''), cached.get('sub_industry', ''), cached.get('name', ticker)
        
    # Fetch from Yahoo Finance API directly
    print(f"   🔍 야후 파이낸스 섹터 조회 중: {ticker}")
    yf_sec, yf_sub, yf_nm = fetch_yahoo_sector_info(ticker)
    
    # Override SpaceX details specifically
    if ticker == 'SPCX':
        yf_sec = 'Industrials' # 11 GICS sector standard
        yf_sub = 'Aerospace & Defense'
        yf_nm = 'SpaceX'
            
    # Save/Update in Local Sector Cache
    sector_db[ticker] = {
        'sector': yf_sec,
        'sub_industry': yf_sub,
        'name': yf_nm or ticker
    }
    
    # Save cache update to disk
    try:
        with open(sectors_cache_path, 'w', encoding='utf-8') as f:
            json.dump(sector_db, f, ensure_ascii=False, indent=2)
    except:
        pass
        
    return sector_db[ticker]['sector'], sector_db[ticker]['sub_industry'], sector_db[ticker]['name']

stock_map = {}

# S&P 500
for s in sp500_list:
    t = s['ticker']
    sector, sub_industry, final_name = get_sector_info(t, force=force_check)
    stock_map[t] = {
        'ticker': t,
        'name': final_name or s['name'],
        'sector': sector,
        'sub_industry': sub_industry,
        'sp500': True,
        'nasdaq100': False,
        'dowjones': False,
        'is_watchlist': False
    }
    if force_check:
        time.sleep(0.15) # Delay if force checking to prevent 429

# Nasdaq-100
for s in ndx_list:
    t = s['ticker']
    if t in stock_map:
        stock_map[t]['nasdaq100'] = True
    else:
        sector, sub_industry, final_name = get_sector_info(t, force=force_check)
        stock_map[t] = {
            'ticker': t,
            'name': final_name or s['name'],
            'sector': sector,
            'sub_industry': sub_industry,
            'sp500': False,
            'nasdaq100': True,
            'dowjones': False,
            'is_watchlist': False
        }
        if force_check:
            time.sleep(0.15)


# Inject Watchlist Stocks
# 5 Watchlist: SpaceX (SPCX), Tesla, Samsung, SK Hynix, Micron
watchlist_tickers = {
    'TSLA': 'Tesla, Inc.',
    'MU': 'Micron Technology, Inc.',
    '005930.KS': 'Samsung Electronics Co., Ltd.',
    '000660.KS': 'SK Hynix Inc.',
    'SPCX': 'SpaceX'
}

for wt, wname in watchlist_tickers.items():
    if wt in stock_map:
        stock_map[wt]['is_watchlist'] = True
        if wt == 'SPCX':
            stock_map[wt]['name'] = wname
    else:
        sector, sub_industry, _ = get_sector_info(wt, force=force_check)
        stock_map[wt] = {
            'ticker': wt,
            'name': wname,
            'sector': sector or ('Industrials' if wt == 'SPCX' else 'Information Technology'),
            'sub_industry': sub_industry or ('Space Exploration' if wt == 'SPCX' else 'Semiconductors'),
            'sp500': False,
            'nasdaq100': False,
            'dowjones': False,
            'is_watchlist': True
        }
        if force_check:
            time.sleep(0.15)

print(f"   총 고유 구성종목 수 (관심종목 포함): {len(stock_map)}개")

# Save Local Sector Database cache one last time
try:
    with open(sectors_cache_path, 'w', encoding='utf-8') as f:
        json.dump(sector_db, f, ensure_ascii=False, indent=2)
    print(f"💾 로컬 섹터 DB 업데이트 저장 완료 ({len(sector_db)}개 종목)")
except Exception as e:
    print(f"⚠️ 로컬 섹터 DB 저장 실패: {e}")

# --- 4. Bulk Download Price History using yfinance ---
print("\n" + "=" * 60)
print("📈 야후 파이낸스(yfinance)로부터 가격 이력 벌크 다운로드 중...")

# Build list of tickers to fetch
tickers_to_fetch = []
ticker_mapping = {} # yfinance_ticker -> original_ticker

for t in stock_map.keys():
    yf_t = t
    if not t.endswith('.KS'):
        yf_t = t.replace('.', '-')
    tickers_to_fetch.append(yf_t)
    ticker_mapping[yf_t] = t

# Fetch in batches of 100
batch_size = 100
all_data = {}
batches = [tickers_to_fetch[i:i + batch_size] for i in range(0, len(tickers_to_fetch), batch_size)]

for idx, batch in enumerate(batches):
    print(f"   다운로드 중 batch {idx+1}/{len(batches)} ({len(batch)}개 종목)...")
    try:
        df = yf.download(batch, period="2y", interval="1d", auto_adjust=False, group_by="ticker", progress=False)
        
        if isinstance(df.columns, pd.MultiIndex):
            for yf_ticker in batch:
                orig_ticker = ticker_mapping[yf_ticker]
                if yf_ticker in df.columns.levels[0]:
                    ticker_df = df[yf_ticker]
                    series = ticker_df[['Close', 'Volume']].dropna()
                    if not series.empty:
                        if series.index.tz is not None:
                            series.index = series.index.tz_localize(None)
                        all_data[orig_ticker] = series
        else:
            yf_ticker = batch[0]
            orig_ticker = ticker_mapping[yf_ticker]
            series = df[['Close', 'Volume']].dropna()
            if not series.empty:
                if series.index.tz is not None:
                    series.index = series.index.tz_localize(None)
                all_data[orig_ticker] = series
    except Exception as e:
        print(f"   ❌ Batch {idx+1} 에러: {e}")

# Check for missing tickers and retry individually
missing_tickers = [yf_t for yf_t in tickers_to_fetch if ticker_mapping[yf_t] not in all_data]
if missing_tickers:
    import time
    print(f"   ⚠️ 누락된 종목 {len(missing_tickers)}개 발견. 개별 재시도 시작...")
    for yf_ticker in missing_tickers:
        orig_ticker = ticker_mapping[yf_ticker]
        success = False
        for attempt in range(3):
            try:
                time.sleep(1) # wait a bit before retry
                df = yf.download(yf_ticker, period="2y", interval="1d", auto_adjust=False, progress=False)
                if not df.empty:
                    if isinstance(df.columns, pd.MultiIndex):
                        if yf_ticker in df.columns.levels[1]:
                            df = df.xs(yf_ticker, axis=1, level=1)
                        elif yf_ticker in df.columns.levels[0]:
                            df = df[yf_ticker]
                        else:
                            df.columns = df.columns.get_level_values(0)
                    series = df[['Close', 'Volume']].dropna()
                    if not series.empty:
                        if series.index.tz is not None:
                            series.index = series.index.tz_localize(None)
                        all_data[orig_ticker] = series
                        success = True
                        print(f"      ✅ {orig_ticker} 재시도 성공 (attempt {attempt+1})")
                        break
            except Exception as e:
                pass
        if not success:
            print(f"      ❌ {orig_ticker} 최종 다운로드 실패")

print(f"   다운로드 완료: {len(all_data)}개 종목 성공")

# --- 4.5 Fetch trailingPE and forwardPE ---
print("\n" + "=" * 60)
print("🔍 야후 파이낸스(PER/FWD PER) 및 Finviz(시가총액/목표가) 정보 조회 중 (병렬 처리)...")
info_data = {}
def fetch_info(item):
    yf_t, orig_t = item
    pe = fpe = mcap = target_price = exchange = None
    info_cache_item = None
    
    # --- Yahoo Finance: PER, Forward PER, exchange (primary source) ---
    try:
        info = yf.Ticker(yf_t).info
        info_cache_item = info
        exchange = info.get("exchange")
        pe = info.get("trailingPE")
        fpe = info.get("forwardPE")
        raw_mcap = info.get("marketCap")
        if raw_mcap:
            if raw_mcap >= 1e9:
                mcap = f"{raw_mcap/1e9:.2f}B"
            elif raw_mcap >= 1e6:
                mcap = f"{raw_mcap/1e6:.2f}M"
            else:
                mcap = str(raw_mcap)
        target_price = info.get("targetMeanPrice")
    except Exception:
        pass
    
    # --- Finviz: Market Cap & Target Price (supplement/override with Finviz formatting) ---
    if not orig_t.endswith('.KS') and not orig_t.endswith('.KQ'):
        try:
            finviz_t = orig_t.replace('-', '.')
            url = f"https://finviz.com/quote.ashx?t={finviz_t}"
            r = crequests.get(url, headers=headers, impersonate="chrome110", timeout=5)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, 'html.parser')
                tds = soup.find_all('td')
                for i, td in enumerate(tds):
                    if td.text == 'Market Cap':
                        mcap_val = tds[i+1].text
                        if mcap_val != '-':
                            mcap = mcap_val
                    if td.text == 'Target Price':
                        tp_val = tds[i+1].text
                        if tp_val != '-':
                            try:
                                target_price = float(tp_val)
                            except Exception:
                                pass
        except Exception:
            pass
            
    # Try Naver Finance for Korean stocks
    elif orig_t.endswith('.KS') or orig_t.endswith('.KQ'):
        try:
            import requests as req
            code = orig_t.split('.')[0]
            url = f"https://finance.naver.com/item/main.naver?code={code}"
            r = req.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=5)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, 'html.parser')
                per_elem = soup.select_one('#_per')
                if per_elem:
                    try: pe = float(per_elem.text.replace(',', ''))
                    except Exception: pass
                fwd_elem = soup.select_one('#_cns_per')
                if fwd_elem:
                    try: fpe = float(fwd_elem.text.replace(',', ''))
                    except Exception: pass
                for th in soup.find_all('th'):
                    if '목표주가' in th.text:
                        td = th.find_next_sibling('td')
                        if td:
                            ems = td.find_all('em')
                            if len(ems) >= 2:
                                try: target_price = float(ems[1].text.replace(',', ''))
                                except Exception: pass
                mcap_elem = soup.select_one('#_market_sum')
                if mcap_elem:
                    mcap_text = mcap_elem.text.strip().replace('\t', '').replace('\n', '')
                    if mcap_text:
                        mcap = mcap_text + "원"
        except Exception:
            pass
            
    # Fallback: if Yahoo didn't return exchange or mcap, try fast_info
    if exchange is None:
        try:
            exchange = yf.Ticker(yf_t).fast_info.get("exchange")
        except Exception:
            pass

    return orig_t, pe, fpe, mcap, target_price, exchange, info_cache_item

info_cache_dict = {}
with ThreadPoolExecutor(max_workers=10) as executor:
    results_info = list(executor.map(fetch_info, ticker_mapping.items()))
for orig_t, pe, fpe, mcap, target_price, exchange, info_data_item in results_info:
    info_data[orig_t] = {"trailingPE": pe, "forwardPE": fpe, "marketCap": mcap, "targetPrice": target_price, "exchange": exchange}
    if info_data_item:
        info_cache_dict[orig_t] = info_data_item

# Save info cache for update_earnings.py to reuse (saves 500 API calls)
DATA_DIR = os.path.join(os.path.dirname(__file__), 'data')
if not os.path.exists(DATA_DIR):
    os.makedirs(DATA_DIR)
with open(os.path.join(DATA_DIR, 'yf_info_cache.json'), 'w', encoding='utf-8') as f:
    json.dump(info_cache_dict, f, ensure_ascii=False)

# --- Helper functions for technical indicators ---

def calc_ema(closes, period):
    """Exponential Moving Average using standard multiplier 2/(period+1)."""
    if len(closes) < period:
        return None
    k = 2.0 / (period + 1)
    ema = sum(closes[:period]) / period  # seed with SMA
    for price in closes[period:]:
        ema = price * k + ema * (1 - k)
    return ema

def get_ema_array(data, period):
    if len(data) < period:
        return [None]*len(data)
    emas = []
    k = 2.0 / (period + 1)
    ema = sum(data[:period]) / period
    emas.append(ema)
    for price in data[period:]:
        ema = price * k + ema * (1 - k)
        emas.append(ema)
    return [None]*(period-1) + emas

def calc_sma(closes, period):
    """Simple Moving Average."""
    if len(closes) < period:
        return None
    return sum(closes[-period:]) / period

def calc_rsi(closes, period=14):
    """Wilder's RSI using smoothed moving averages."""
    if len(closes) < period + 1:
        return None
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(c, 0) for c in changes]
    losses = [abs(min(c, 0)) for c in changes]
    # Initial average gain/loss (SMA seed)
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    # Wilder smoothing for remaining periods
    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))

def calc_macd_state(closes):
    """Returns MACD state: 4=🚀Strong Bull, 3=📈Bull Turn, 2=📉Bear Turn, 1=❄️Strong Bear"""
    if len(closes) < 35:
        return None
        
    ema12 = get_ema_array(closes, 12)
    ema26 = get_ema_array(closes, 26)
    
    macd_line = []
    for e12, e26 in zip(ema12, ema26):
        if e12 is not None and e26 is not None:
            macd_line.append(e12 - e26)
            
    if len(macd_line) < 9:
        return None
        
    signal = calc_ema(macd_line, 9)
    current_macd = macd_line[-1]
    histogram = current_macd - signal
    
    if current_macd > 0 and histogram > 0:
        return 4
    elif current_macd <= 0 and histogram > 0:
        return 3
    elif current_macd > 0 and histogram <= 0:
        return 2
    else:
        return 1

# --- 4.9 시그널 연속 출현(Streak) 관리 + 누락 거래일 보충 ---
def apply_signal_streak(t, name, is_golden, is_dead, trading_date, price):
    """골든/데드 크로스 연속 출현 카운트를 갱신하고 signal_log에 기록합니다."""
    if t not in signal_history or 'type' not in signal_history[t]:
        signal_history[t] = {'type': None, 'count': 0, 'last_seen': ''}
    sh = signal_history[t]

    for sig_type, active in (('golden', is_golden), ('dead', is_dead)):
        if not active:
            continue
        if sh['type'] == sig_type:
            if sh['last_seen'] != trading_date:
                sh['count'] += 1
                sh['last_seen'] = trading_date
                if 2 <= sh['count'] <= 5:
                    signal_log.append({"date": trading_date, "ticker": t, "name": name,
                                       "type": sig_type, "streak": sh['count'], "entry_price": price})
        else:
            sh['type'] = sig_type
            sh['count'] = 1
            sh['last_seen'] = trading_date
            signal_log.append({"date": trading_date, "ticker": t, "name": name,
                               "type": sig_type, "streak": 1, "entry_price": price})
        return sh

    # Neither condition is met
    sh['type'] = None
    sh['count'] = 0
    sh['last_seen'] = trading_date
    return sh

def compute_cross_flags(closes):
    """메인 루프와 동일한 조건으로 (골든크로스 기회, 위험 데드크로스) 여부를 판정합니다."""
    price = closes[-1]
    ma50 = calc_sma(closes, 50)
    ma200 = calc_sma(closes, 200)
    dist_ma50 = (price - ma50) / ma50 * 100 if ma50 and ma50 > 0 else None
    dist_ma200 = (price - ma200) / ma200 * 100 if ma200 and ma200 > 0 else None
    ema8 = calc_ema(closes, 8)
    ema21 = calc_ema(closes, 21)
    macd_state = calc_macd_state(closes)
    if ema8 is None or ema21 is None:
        return False, False

    def crossed(up):
        a8 = get_ema_array(closes, 8)
        a21 = get_ema_array(closes, 21)
        if len(a8) < 4:
            return False
        for i in range(-3, 0):
            if None in (a8[i], a21[i], a8[i-1], a21[i-1]):
                continue
            if up and a8[i] > a21[i] and a8[i-1] <= a21[i-1]:
                return True
            if not up and a8[i] < a21[i] and a8[i-1] >= a21[i-1]:
                return True
        return False

    is_dead = bool(macd_state in [1, 2] and ema8 < ema21 and dist_ma50 is not None and dist_ma50 < 0 and crossed(False))
    is_golden = bool(macd_state in [3, 4] and ema8 > ema21 and dist_ma200 is not None and dist_ma200 > 0 and crossed(True))
    return is_golden, is_dead

def us_date_to_log_key(us_date_str):
    """미국 거래일 그대로 SMA 로그 키로 사용"""
    return us_date_str

# 누락된 거래일 감지: 마지막 처리일(signal_history의 last_seen 최댓값)과 최신 거래일 사이
backfill_log_rows = {}   # {KST 로그 키: [종목별 dist_sma5/dist_sma20/rsi14 ...]}
# 한국 종목(.KS/.KQ)은 한국 거래일 기준이라 미국 거래일 비교에서 제외 (_us_dates와 동일 기준)
_seen_dates = [v.get('last_seen') for t, v in signal_history.items()
               if not t.endswith(('.KS', '.KQ')) and isinstance(v, dict) and v.get('last_seen')]
_last_done = max(_seen_dates) if _seen_dates else None
_us_dates = sorted({str(d.date()) for t, s in all_data.items()
                    if not t.endswith(('.KS', '.KQ')) for d in s.index[-30:]})

data_is_stale = False
if _last_done and _us_dates and _us_dates[-1] <= _last_done:
    data_is_stale = True
    print("\n" + "❗" * 30)
    print(f"⚠️ [경고] 야후 파이낸스 데이터 지연 감지!")
    print(f" - 수집된 최신 거래일: {_us_dates[-1]}")
    print(f" - 마지막 처리 거래일: {_last_done}")
    print("API 업데이트 지연으로 인해 스크리닝 결과가 이전과 동일하게 산출됩니다.")
    print("❗" * 30 + "\n")

missing_trading_dates = []
if _last_done and _us_dates:
    _latest = _us_dates[-1]
    missing_trading_dates = [d for d in _us_dates if _last_done < d < _latest]

if missing_trading_dates:
    print("\n" + "=" * 60)
    print(f"🩹 누락 거래일 발견: {', '.join(missing_trading_dates)} → 시그널/SMA 로그 보충 중...")
    for bd in missing_trading_dates:
        bd_ts = pd.Timestamp(bd)
        rows = []
        golden_n = 0
        for t, s in stock_map.items():
            series = all_data.get(t)
            if series is None or series.empty:
                continue
            sub = series.loc[:bd_ts]
            if sub.empty or sub.index[-1] != bd_ts:
                continue  # 해당 날짜에 거래 기록이 없는 종목 (한국 종목 등)
            closes_bd = sub['Close'].tolist()
            price_bd = closes_bd[-1]
            g, d_ = compute_cross_flags(closes_bd)
            golden_n += int(g)
            apply_signal_streak(t, s.get('name', t), g, d_, bd, price_bd)

            sma5_bd = calc_sma(closes_bd, 5)
            sma20_bd = calc_sma(closes_bd, 20)
            rsi_bd = calc_rsi(closes_bd, 14)
            rows.append({
                'ticker': s['ticker'], 'name': s['name'], 'sector': s.get('sector', '-'),
                'sp500': s.get('sp500'), 'nasdaq100': s.get('nasdaq100'),
                'dist_sma5': round((price_bd - sma5_bd) / sma5_bd * 100, 2) if sma5_bd else None,
                'dist_sma20': round((price_bd - sma20_bd) / sma20_bd * 100, 2) if sma20_bd else None,
                'rsi14': round(rsi_bd, 2) if rsi_bd is not None else None,
            })
        backfill_log_rows[us_date_to_log_key(bd)] = rows
        print(f"   [보충 완료] {bd} (로그 키 {us_date_to_log_key(bd)}): {len(rows)}개 종목, 골든크로스 {golden_n}개")
else:
    print("\n✅ 스크리너 누락 거래일 없음")

def merge_backfill_log(log_dict, metric, reverse):
    """보충된 날짜의 Top/Laggards 10 로그를 추가합니다 (이미 있는 날짜는 덮어쓰지 않음)."""
    for key, rows in backfill_log_rows.items():
        if key in log_dict:
            continue
        cands = [r for r in rows if r.get(metric) is not None and (r.get('sp500') or r.get('nasdaq100'))]
        cands.sort(key=lambda x: x[metric], reverse=reverse)
        log_dict[key] = [
            {'ticker': r['ticker'], 'name': r['name'], 'sector': r['sector'],
             metric: r[metric], 'rsi14': r.get('rsi14') or 0}
            for r in cands[:10]
        ]

# --- 5. Calculate Momentum Metrics ---
print("\n" + "=" * 60)
print("🧮 모멘텀 지표 연산 중...")
stocks_output = []

# Base date matching latest US trading date (falling back to KST execution date)
now_kst = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
if now_kst.weekday() == 5:    # Saturday
    now_kst = now_kst - datetime.timedelta(days=1)
elif now_kst.weekday() == 6:  # Sunday
    now_kst = now_kst - datetime.timedelta(days=2)
latest_us_trading_date = _us_dates[-1] if _us_dates else None
run_date_str = latest_us_trading_date if latest_us_trading_date else now_kst.strftime("%Y-%m-%d")
baseline_date = pd.Timestamp(run_date_str)

for t, s in stock_map.items():
    series = all_data.get(t)
    name = s.get('name', t)
    
    price = None
    pct_1d = None
    pct_1w = None
    pct_1m = None
    pct_3m = None
    pct_1y = None
    dist_high = None
    dist_low = None
    dist_ma50 = None
    dist_ma200 = None
    rel_vol = None
    # New technical indicators
    ema_signal = None    # 1=below both, 2=between, 3=above both
    macd_state = None    # 1=Strong Bear, 2=Bear Turn, 3=Bull Turn, 4=Strong Bull
    dist_sma20 = None    # (price - SMA20) / SMA20 * 100
    dist_sma5 = None     # (price - SMA5) / SMA5 * 100
    rsi14 = None         # Wilder's RSI-14
    
    if series is not None and not series.empty:
        closes = series['Close'].tolist()
        volumes = series['Volume'].tolist()
        price = closes[-1]
        latest_trading_date = series.index[-1]
        today_date = baseline_date
        
        # Helper to get return based on the Nth trading day back
        def calc_pct_by_trading_days(n):
            """Return % change vs the Nth trading day before the latest close."""
            idx = -(n + 1)  # e.g. n=5 → iloc[-6]
            if len(series) >= (n + 1):
                past_price = series['Close'].iloc[idx]
                if past_price and past_price > 0:
                    return (price - past_price) / past_price * 100
            return None

        # Helper to get return at specific calendar date (for month/year periods)
        def calc_pct_change(target_date):
            ts = pd.Timestamp(target_date)
            asof_date = series.index.asof(ts)
            if pd.notna(asof_date):
                if asof_date < latest_trading_date:
                    past_price = series['Close'].loc[asof_date]
                    if past_price and past_price > 0:
                        return (price - past_price) / past_price * 100
            return None

        # 1D Change (1 trading day back)
        pct_1d = calc_pct_by_trading_days(1)
            
        # 5D Change (5 trading days back)
        pct_1w = calc_pct_by_trading_days(5)
            
        # 1M Change (1 calendar month from baseline date)
        pct_1m = calc_pct_change(today_date - relativedelta(months=1))
            
        # 3M Change (3 calendar months from baseline date)
        pct_3m = calc_pct_change(today_date - relativedelta(months=3))
            
        # 6M Change (6 calendar months from baseline date)
        pct_6m = calc_pct_change(today_date - relativedelta(months=6))
            
        # YTD Change (from the last trading day of previous year of baseline date)
        ytd_target_date = datetime.date(today_date.year - 1, 12, 31)
        pct_ytd = calc_pct_change(ytd_target_date)
            
        # 1Y Change (1 calendar year from baseline date)
        pct_1y = calc_pct_change(today_date - relativedelta(years=1))
            
        # 52W High / Low (based on the last 252 trading days to represent 1 year)
        closes_1y = closes[-252:] if len(closes) >= 252 else closes
        high_52w = max(closes_1y)
        low_52w = min(closes_1y)
        if high_52w > 0:
            dist_high = (price - high_52w) / high_52w * 100
        if low_52w > 0:
            dist_low = (price - low_52w) / low_52w * 100
            
        # 50MA and 200MA
        ma50 = calc_sma(closes, 50)
        if ma50 and ma50 > 0:
            dist_ma50 = (price - ma50) / ma50 * 100
        ma200 = calc_sma(closes, 200)
        if ma200 and ma200 > 0:
            dist_ma200 = (price - ma200) / ma200 * 100
        
        # --- New Technical Indicators ---
        
        # EMA8 & EMA21 → 4-tier State (MACD-style)
        ema8 = calc_ema(closes, 8)
        ema21 = calc_ema(closes, 21)
        if ema8 is not None and ema21 is not None:
            trend_bull = ema8 > ema21
            momentum_bull = price > ema8
            
            if trend_bull and momentum_bull:
                ema_signal = 4   # 🚀 강력 상승
            elif not trend_bull and momentum_bull:
                ema_signal = 3   # 📈 상승 반전
            elif trend_bull and not momentum_bull:
                ema_signal = 2   # 📉 하락 반전
            else:
                ema_signal = 1   # ❄️ 강력 하락
        
        # SMA5 이격도
        sma5 = calc_sma(closes, 5)
        if sma5 and sma5 > 0:
            dist_sma5 = (price - sma5) / sma5 * 100
        
        # SMA20 이격도
        sma20 = calc_sma(closes, 20)
        if sma20 and sma20 > 0:
            dist_sma20 = (price - sma20) / sma20 * 100
        
        # RSI-14
        rsi14 = calc_rsi(closes, 14)
        rsi14_w = None
        rsi14_m = None
        if series is not None and len(series) >= 15:
            try:
                closes_w = series['Close'].resample("W").last().dropna().tolist()
                closes_m = series['Close'].resample("ME").last().dropna().tolist()
                rsi14_w = calc_rsi(closes_w, 14)
                rsi14_m = calc_rsi(closes_m, 14)
            except Exception:
                pass
                
        # MACD
        macd_state = calc_macd_state(closes)
        
        # Danger Dead Cross (MACD Histogram < 0 AND EMA 8 crossed below EMA 21 in last 3 days)
        is_danger_dead_cross = False
        if macd_state in [1, 2] and ema8 is not None and ema21 is not None and ema8 < ema21: # Histogram < 0 AND Currently in Dead Cross state
            if dist_ma50 is not None and dist_ma50 < 0: # 🩸 SMA 50 하향 돌파 (핵심 지지선 붕괴)
                ema8_arr = get_ema_array(closes, 8)
                ema21_arr = get_ema_array(closes, 21)
                if len(ema8_arr) >= 4:
                    for i in range(-3, 0):
                        if ema8_arr[i] is not None and ema21_arr[i] is not None and ema8_arr[i-1] is not None and ema21_arr[i-1] is not None:
                            if ema8_arr[i] < ema21_arr[i] and ema8_arr[i-1] >= ema21_arr[i-1]:
                                is_danger_dead_cross = True
                                break
                            
        # Golden Cross Opportunity (MACD Histogram > 0 AND EMA 8 crossed above EMA 21 in last 3 days)
        is_golden_cross_opportunity = False
        if macd_state in [3, 4] and ema8 is not None and ema21 is not None and ema8 > ema21: # Histogram > 0 AND Currently in Golden Cross state
            if dist_ma200 is not None and dist_ma200 > 0: # 🚀 SMA 200 상향 (장기 상승 추세 유지)
                ema8_arr = get_ema_array(closes, 8)
                ema21_arr = get_ema_array(closes, 21)
                if len(ema8_arr) >= 4:
                    for i in range(-3, 0):
                        if ema8_arr[i] is not None and ema21_arr[i] is not None and ema8_arr[i-1] is not None and ema21_arr[i-1] is not None:
                            if ema8_arr[i] > ema21_arr[i] and ema8_arr[i-1] <= ema21_arr[i-1]:
                                is_golden_cross_opportunity = True
                                break

        # Track Consecutive Signals (Streak)
        # Use the actual latest trading date from price data, not calendar date,
        # so that market holidays don't cause duplicate counting.
        actual_trading_date = str(latest_trading_date.date()) if latest_trading_date is not None else today_str
        
        sh = apply_signal_streak(t, name, is_golden_cross_opportunity, is_danger_dead_cross,
                                 actual_trading_date, price)
                
        golden_cross_count = sh['count'] if sh['type'] == 'golden' else 0
        dead_cross_count = sh['count'] if sh['type'] == 'dead' else 0

        # Relative Volume (3-month average, approx 63 trading days)
        if len(volumes) >= 63:
            avg_vol_3m = sum(volumes[-63:]) / 63
        elif len(volumes) > 0:
            avg_vol_3m = sum(volumes) / len(volumes)
        else:
            avg_vol_3m = 0
            
        current_vol = volumes[-1] if len(volumes) > 0 else 0
        if avg_vol_3m > 0:
            rel_vol = current_vol / avg_vol_3m
        else:
            rel_vol = None

    def rnd(val):
        return round(val, 2) if val is not None else None

    stocks_output.append({
        'ticker': s['ticker'],
        'name': s['name'],
        'sector': s['sector'],
        'sub_industry': s['sub_industry'],
        'sp500': s['sp500'],
        'nasdaq100': s['nasdaq100'],
        'dowjones': s['dowjones'],
        'is_watchlist': s['is_watchlist'],
        'is_private': False,
        'price': rnd(price),
        'pct_1d': rnd(pct_1d),
        'pct_1w': rnd(pct_1w),
        'pct_1m': rnd(pct_1m),
        'pct_3m': rnd(pct_3m),
        'pct_6m': rnd(pct_6m),
        'pct_ytd': rnd(pct_ytd),
        'pct_1y': rnd(pct_1y),
        'trailingPE': rnd(info_data.get(t, {}).get("trailingPE")),
        'forwardPE': rnd(info_data.get(t, {}).get("forwardPE")),
        'ema_signal': ema_signal,       # int 1/2/3 or null
        'macd_state': macd_state,       # int 1/2/3/4 or null
        'is_danger_dead_cross': is_danger_dead_cross,
        'is_golden_cross_opportunity': is_golden_cross_opportunity,
        'dead_cross_count': dead_cross_count,
        'golden_cross_count': golden_cross_count,
        'dist_sma5': rnd(dist_sma5),    # SMA5 이격도 (%)
        'dist_sma20': rnd(dist_sma20),  # SMA20 이격도 (%)
        'rsi14': rnd(rsi14),            # RSI-14 수치
        'rsi14_w': rnd(rsi14_w),
        'rsi14_m': rnd(rsi14_m),
        'rel_vol': rnd(rel_vol),
        'dist_high': rnd(dist_high),
        'dist_low': rnd(dist_low),
        'dist_ma50': rnd(dist_ma50),
        'dist_ma200': rnd(dist_ma200),
        'marketCap': info_data.get(t, {}).get("marketCap", "-"),
        'targetPrice': rnd(info_data.get(t, {}).get("targetPrice")),
        'exchange': info_data.get(t, {}).get("exchange")
    })

# --- 황금눌림목 연속 출현 카운트 계산 ---
# EPS Top 50 추출
eps_candidates_for_dip = []
for s in stocks_output:
    pe = s.get('trailingPE')
    fpe = s.get('forwardPE')
    if pe and fpe and fpe > 0:
        eg = (pe / fpe - 1) * 100
        if eg > 0:
            eps_candidates_for_dip.append((s['ticker'], eg))
eps_candidates_for_dip.sort(key=lambda x: x[1], reverse=True)
eps_top50_for_dip = set(t for t, _ in eps_candidates_for_dip[:50])

actual_date_for_dip = run_date_str
for s in stocks_output:
    t = s['ticker']
    is_dip = (
        t in eps_top50_for_dip and
        s.get('dist_sma5') is not None and s['dist_sma5'] < 0 and
        s.get('rsi14') is not None and 30 <= s['rsi14'] <= 50 and
        s.get('dist_ma200') is not None and s['dist_ma200'] > 0 and
        not s.get('is_danger_dead_cross', False)
    )
    
    if t not in dip_history:
        dip_history[t] = {'count': 0, 'last_seen': ''}
    
    dh = dip_history[t]
    if is_dip:
        if dh['last_seen'] != actual_date_for_dip:
            dh['count'] += 1
            dh['last_seen'] = actual_date_for_dip
    else:
        dh['count'] = 0
        dh['last_seen'] = actual_date_for_dip
    
    s['dip_count'] = dh['count'] if is_dip else 0

results = {
    'date': run_date_str,
    'stocks': stocks_output
}

# --- Safety Check: Ensure we don't save a truncated dataset ---
if len(stocks_output) < 200:
    print(f"\n❌ 에러: 생성할 구성종목 개수가 {len(stocks_output)}개로 너무 적습니다 (기준: 200개 이상).")
    print("데이터 정합성 오류로 판단되어 저장 작업을 중단하고 종료합니다.")
    sys.exit(1)

# --- 6. Save Output ---
output_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(output_dir, exist_ok=True)

# --- 7. Save to JSON and JS ---
with open(signal_history_path, 'w', encoding='utf-8') as f:
    json.dump(signal_history, f, ensure_ascii=False, indent=2)

with open(dip_history_path, 'w', encoding='utf-8') as f:
    json.dump(dip_history, f, ensure_ascii=False, indent=2)

json_path = os.path.join(output_dir, "index_constituents.json")
with open(json_path, 'w', encoding='utf-8') as f:
    json.dump(results, f, ensure_ascii=False, indent=2)
print(f"\n✅ JSON 데이터가 {json_path}에 저장되었습니다.")

# Save JS (Global Variable)
js_path = os.path.join(output_dir, "index_constituents.js")
with open(js_path, 'w', encoding='utf-8') as f:
    f.write(f"const INDEX_DATA = {json.dumps(results, ensure_ascii=False, indent=2)};\n")
print(f"✅ JS 데이터가 {js_path}에 저장되었습니다.")

# Save Signal Log
# Keep only the last 30 days of signals approximately (e.g. 500 records max)
if len(signal_log) > 1000:
    signal_log = signal_log[-1000:]
with open(signal_log_path, 'w', encoding='utf-8') as f:
    json.dump(signal_log, f, ensure_ascii=False, indent=2)

signal_log_js_path = os.path.join(output_dir, "signal_log.js")
with open(signal_log_js_path, 'w', encoding='utf-8') as f:
    f.write(f"const SIGNAL_LOG_DATA = {json.dumps(signal_log, ensure_ascii=False, indent=2)};\n")
print(f"✅ JS 시그널 로그 데이터가 {signal_log_js_path}에 저장되었습니다.")

# --- 7.5 SMA5 Distance Top 10 Daily Log ---
sma5_log_path = os.path.join(output_dir, "sma5_top10_log.json")
sma5_log = {}
if os.path.exists(sma5_log_path):
    try:
        with open(sma5_log_path, 'r', encoding='utf-8') as f:
            sma5_log = json.load(f)
    except Exception:
        pass

# 오늘의 SMA5 Dist 상위 10종목 추출 (S&P500 or Nasdaq100 소속만)
sma5_candidates = [
    s for s in stocks_output
    if s.get('dist_sma5') is not None and (s.get('sp500') or s.get('nasdaq100'))
]
sma5_candidates.sort(key=lambda x: x['dist_sma5'], reverse=True)
sma5_top10 = sma5_candidates[:10]

sma5_log[run_date_str] = [
    {
        'ticker': s['ticker'],
        'name': s['name'],
        'sector': s.get('sector', '-'),
        'dist_sma5': s['dist_sma5'],
        'rsi14': s.get('rsi14', 0)
    }
    for s in sma5_top10
]
merge_backfill_log(sma5_log, 'dist_sma5', True)

# 최근 7일분만 유지
sorted_dates = sorted(sma5_log.keys(), reverse=True)
if len(sorted_dates) > 7:
    for old_date in sorted_dates[7:]:
        del sma5_log[old_date]

with open(sma5_log_path, 'w', encoding='utf-8') as f:
    json.dump(sma5_log, f, ensure_ascii=False, indent=2)

sma5_log_js_path = os.path.join(output_dir, "sma5_top10_log.js")
with open(sma5_log_js_path, 'w', encoding='utf-8') as f:
    f.write(f"const SMA5_TOP10_LOG = {json.dumps(sma5_log, ensure_ascii=False, indent=2)};\n")
print(f"✅ SMA5 Top 10 로그 데이터가 {sma5_log_js_path}에 저장되었습니다.")

# --- 7.6 SMA20 Distance Top 10 Daily Log ---
sma20_log_path = os.path.join(output_dir, "sma20_top10_log.json")
sma20_log = {}
if os.path.exists(sma20_log_path):
    try:
        with open(sma20_log_path, 'r', encoding='utf-8') as f:
            sma20_log = json.load(f)
    except Exception:
        pass

# 오늘의 SMA20 Dist 상위 10종목 추출 (S&P500 or Nasdaq100 소속만)
sma20_candidates = [
    s for s in stocks_output
    if s.get('dist_sma20') is not None and (s.get('sp500') or s.get('nasdaq100'))
]
sma20_candidates.sort(key=lambda x: x['dist_sma20'], reverse=True)
sma20_top10 = sma20_candidates[:10]

sma20_log[run_date_str] = [
    {
        'ticker': s['ticker'],
        'name': s['name'],
        'sector': s.get('sector', '-'),
        'dist_sma20': s['dist_sma20'],
        'rsi14': s.get('rsi14', 0)
    }
    for s in sma20_top10
]
merge_backfill_log(sma20_log, 'dist_sma20', True)

# 최근 7일분만 유지
sorted_dates_20 = sorted(sma20_log.keys(), reverse=True)
if len(sorted_dates_20) > 7:
    for old_date in sorted_dates_20[7:]:
        del sma20_log[old_date]

with open(sma20_log_path, 'w', encoding='utf-8') as f:
    json.dump(sma20_log, f, ensure_ascii=False, indent=2)

sma20_log_js_path = os.path.join(output_dir, "sma20_top10_log.js")
with open(sma20_log_js_path, 'w', encoding='utf-8') as f:
    f.write(f"const SMA20_TOP10_LOG = {json.dumps(sma20_log, ensure_ascii=False, indent=2)};\n")
print(f"✅ SMA20 Top 10 로그 데이터가 {sma20_log_js_path}에 저장되었습니다.")

# --- 7.7 SMA5 Distance Top 10 Laggards Daily Log ---
sma5_laggards_log_path = os.path.join(output_dir, "sma5_laggards_log.json")
sma5_laggards_log = {}
if os.path.exists(sma5_laggards_log_path):
    try:
        with open(sma5_laggards_log_path, 'r', encoding='utf-8') as f:
            sma5_laggards_log = json.load(f)
    except Exception:
        pass

# 오늘의 SMA5 Dist 최하위 10종목 추출 (S&P500 or Nasdaq100 소속만)
sma5_laggards_candidates = [
    s for s in stocks_output
    if s.get('dist_sma5') is not None and (s.get('sp500') or s.get('nasdaq100'))
]
sma5_laggards_candidates.sort(key=lambda x: x['dist_sma5'], reverse=False)
sma5_laggards_top10 = sma5_laggards_candidates[:10]

sma5_laggards_log[run_date_str] = [
    {
        'ticker': s['ticker'],
        'name': s['name'],
        'sector': s.get('sector', '-'),
        'dist_sma5': s['dist_sma5'],
        'rsi14': s.get('rsi14', 0)
    }
    for s in sma5_laggards_top10
]
merge_backfill_log(sma5_laggards_log, 'dist_sma5', False)

# 최근 7일분만 유지
sorted_dates_5_lag = sorted(sma5_laggards_log.keys(), reverse=True)
if len(sorted_dates_5_lag) > 7:
    for old_date in sorted_dates_5_lag[7:]:
        del sma5_laggards_log[old_date]

with open(sma5_laggards_log_path, 'w', encoding='utf-8') as f:
    json.dump(sma5_laggards_log, f, ensure_ascii=False, indent=2)

sma5_laggards_log_js_path = os.path.join(output_dir, "sma5_laggards_log.js")
with open(sma5_laggards_log_js_path, 'w', encoding='utf-8') as f:
    f.write(f"const SMA5_LAGGARDS_LOG = {json.dumps(sma5_laggards_log, ensure_ascii=False, indent=2)};\n")
print(f"✅ SMA5 Laggards 로그 데이터가 {sma5_laggards_log_js_path}에 저장되었습니다.")

# --- 7.8 SMA20 Distance Top 10 Laggards Daily Log ---
sma20_laggards_log_path = os.path.join(output_dir, "sma20_laggards_log.json")
sma20_laggards_log = {}
if os.path.exists(sma20_laggards_log_path):
    try:
        with open(sma20_laggards_log_path, 'r', encoding='utf-8') as f:
            sma20_laggards_log = json.load(f)
    except Exception:
        pass

sma20_laggards_candidates = [
    s for s in stocks_output
    if s.get('dist_sma20') is not None and (s.get('sp500') or s.get('nasdaq100'))
]
sma20_laggards_candidates.sort(key=lambda x: x['dist_sma20'], reverse=False)
sma20_laggards_top10 = sma20_laggards_candidates[:10]

sma20_laggards_log[run_date_str] = [
    {
        'ticker': s['ticker'],
        'name': s['name'],
        'sector': s.get('sector', '-'),
        'dist_sma20': s['dist_sma20'],
        'rsi14': s.get('rsi14', 0)
    }
    for s in sma20_laggards_top10
]
merge_backfill_log(sma20_laggards_log, 'dist_sma20', False)

sorted_dates_20_lag = sorted(sma20_laggards_log.keys(), reverse=True)
if len(sorted_dates_20_lag) > 7:
    for old_date in sorted_dates_20_lag[7:]:
        del sma20_laggards_log[old_date]

with open(sma20_laggards_log_path, 'w', encoding='utf-8') as f:
    json.dump(sma20_laggards_log, f, ensure_ascii=False, indent=2)

sma20_laggards_log_js_path = os.path.join(output_dir, "sma20_laggards_log.js")
with open(sma20_laggards_log_js_path, 'w', encoding='utf-8') as f:
    f.write(f"const SMA20_LAGGARDS_LOG = {json.dumps(sma20_laggards_log, ensure_ascii=False, indent=2)};\n")
print(f"✅ SMA20 Laggards 로그 데이터가 {sma20_laggards_log_js_path}에 저장되었습니다.")

# --- 8. Telegram Notification ---
def send_telegram_notification(is_stale):
    """골든크로스 임박 종목 리스트를 텔레그램으로 전송합니다."""
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    # .env 파일에서 토큰과 채팅 ID 로드 (없으면 환경변수에서 로드)
    env_vars = {}
    if os.path.exists(env_path):
        with open(env_path, 'r') as f:
            for line in f:
                line = line.strip()
                if '=' in line and not line.startswith('#'):
                    key, val = line.split('=', 1)
                    env_vars[key.strip()] = val.strip()
    
    bot_token = env_vars.get('TELEGRAM_BOT_TOKEN') or os.environ.get('TELEGRAM_BOT_TOKEN')
    chat_id = env_vars.get('TELEGRAM_CHAT_ID') or os.environ.get('TELEGRAM_CHAT_ID')
    
    if not bot_token or not chat_id:
        print("\n⚠️ TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID가 .env 또는 환경변수에 없어 텔레그램 알림을 건너뜁니다.")
        return
    
    # 골든크로스 임박 (200일 이평선 상회 + EPS 성장률 양수 + EMA 상승 반전 + 상승 모멘텀)
    # 미국 주요 지수(S&P500 or 나스닥100) 소속 종목만 전송 (웹의 '골든크로스 임박' 상자와 동일 기준)
    def is_pre_golden_cross(stock):
        if not (stock.get('sp500') or stock.get('nasdaq100')): return False
        if stock.get('dist_ma200') is None or stock['dist_ma200'] <= 0: return False
        if stock.get('ema_signal') != 3: return False
        if stock.get('macd_state') not in (3, 4): return False
        
        pe = stock.get('trailingPE')
        fpe = stock.get('forwardPE')
        if pe and fpe and fpe > 0:
            return (pe / fpe - 1) > 0
        return False
        
    pre_golden_stocks = [s for s in stocks_output if is_pre_golden_cross(s)]
    
    # SMA 5 & 20 Distance Leaders Top 10 공통 주도주 추출
    sma20_tickers = {s['ticker'] for s in sma20_top10}
    sma_common_stocks = [s for s in sma5_top10 if s['ticker'] in sma20_tickers]
    
    if not pre_golden_stocks and not sma_common_stocks:
        print("\n📭 골든크로스 임박 및 SMA 5·20 공통 주도주 종목이 없어 텔레그램 알림을 건너뜁니다.")
        return
        
    def parse_mcap(mcap_str):
        if not mcap_str or mcap_str == '-': return 0
        try:
            mcap_str = str(mcap_str).replace(',', '').strip()
            if mcap_str.endswith('B'): return float(mcap_str[:-1]) * 1e9
            if mcap_str.endswith('M'): return float(mcap_str[:-1]) * 1e6
            if mcap_str.endswith('T'): return float(mcap_str[:-1]) * 1e12
            
            if '조' in mcap_str or '억' in mcap_str or mcap_str.endswith('원'):
                import re
                jo = 0
                eok = 0
                match_jo = re.search(r'(\d+(?:\.\d+)?)조', mcap_str)
                if match_jo: jo = float(match_jo.group(1)) * 1e12
                match_eok = re.search(r'(\d+(?:\.\d+)?)억', mcap_str)
                if match_eok: eok = float(match_eok.group(1)) * 1e8
                
                if not match_eok and '조' in mcap_str:
                    parts = mcap_str.split('조')
                    if len(parts) > 1 and parts[1].strip():
                        eok_part = re.sub(r'[^\d.]', '', parts[1])
                        if eok_part: eok = float(eok_part) * 1e8
                        
                val = jo + eok
                if val == 0:
                    nums = re.sub(r'[^\d.]', '', mcap_str)
                    if nums: val = float(nums)
                return val * 0.00075 # 원화를 달러로 임의 환산
            return float(mcap_str)
        except:
            return 0
        
    pre_golden_stocks.sort(key=lambda x: parse_mcap(x.get('marketCap', '')), reverse=True)
    sma_common_stocks.sort(key=lambda x: parse_mcap(x.get('marketCap', '')), reverse=True)
    
    # 교집합: 골든크로스 임박 ∩ SMA 5·20 공통 주도주
    sma_common_tickers = {s['ticker'] for s in sma_common_stocks}
    top_pick_stocks = [s for s in pre_golden_stocks if s['ticker'] in sma_common_tickers]
    
    # 메시지 구성 (HTML 파싱 모드)
    msg_lines = [f"📊 <b>Jypark13 스크리너 알림</b>", f"📅 기준일: <code>{run_date_str}</code>", ""]
    
    if is_stale:
        msg_lines.append("⚠️ <b>[야후 파이낸스 데이터 지연 감지]</b>")
        msg_lines.append("현재 API 문제로 전일 종가가 반영되지 않아 어제와 동일한 결과가 송출됩니다.\n")

    # 1. 오늘의 최우선 픽 (교집합) — 0개여도 한 줄 표시
    if top_pick_stocks:
        msg_lines.append(f"👑 <b>오늘의 최우선 픽</b> (교집합 {len(top_pick_stocks)}종목)")
        msg_lines.append("")
        for s in top_pick_stocks:
            ticker = s['ticker']
            rsi14 = s.get('rsi14')
            rsi_str = f"{rsi14:.1f}" if rsi14 is not None else "-"
            msg_lines.append(f"• <code>{ticker}</code> (RSI: {rsi_str})")
    else:
        msg_lines.append("👑 <b>오늘의 최우선 픽</b> (교집합 0종목): 없음")

    # 2. 골든크로스 임박
    msg_lines.append("")
    if pre_golden_stocks:
        msg_lines.append(f"⚡ <b>골든크로스 임박</b> ({len(pre_golden_stocks)}종목)")
        msg_lines.append("")
        for s in pre_golden_stocks:
            ticker = s['ticker']
            rsi14 = s.get('rsi14')
            rsi_str = f"{rsi14:.1f}" if rsi14 is not None else "-"
            msg_lines.append(f"• <code>{ticker}</code> (RSI: {rsi_str})")
    else:
        msg_lines.append("⚡ <b>골든크로스 임박</b> (0종목): 없음")

    # 3. SMA 5·20 공통 주도주
    msg_lines.append("")
    if sma_common_stocks:
        msg_lines.append(f"🔥 <b>SMA 5·20 공통 주도주</b> ({len(sma_common_stocks)}종목)")
        msg_lines.append("")
        for s in sma_common_stocks:
            ticker = s['ticker']
            rsi14 = s.get('rsi14')
            rsi_str = f"{rsi14:.1f}" if rsi14 is not None else "-"
            msg_lines.append(f"• <code>{ticker}</code> (RSI: {rsi_str})")
    else:
        msg_lines.append("🔥 <b>SMA 5·20 공통 주도주</b> (0종목): 없음")
        
    message = "\n".join(msg_lines)
    
    # 텔레그램 API 전송
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    
    try:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code == 200:
            print(f"\n📲 텔레그램 알림 전송 성공! (최우선 픽 {len(top_pick_stocks)}개 / 임박 {len(pre_golden_stocks)}개 / SMA공통 {len(sma_common_stocks)}개)")
        else:
            print(f"\n❌ 텔레그램 전송 실패: {resp.status_code} - {resp.text}")
    except Exception as e:
        print(f"\n❌ 텔레그램 전송 에러: {e}")

send_telegram_notification(data_is_stale)
