import os
import json
import time
from datetime import datetime, timedelta, timezone
import gspread
import pandas as pd
import yfinance as yf

TW_TZ = timezone(timedelta(hours=8))
today_str = datetime.now(TW_TZ).strftime("%Y-%m-%d")

DEFAULT_FX = {"TWD": 1.0, "USD": 32.5, "JPY": 0.21, "EUR": 34.5, "HKD": 4.15, "CNY": 4.45}

def get_fx_rates():
    fx = DEFAULT_FX.copy()
    pairs = {"USD": "TWD=X", "JPY": "JPYTWD=X", "EUR": "EURTWD=X", "HKD": "HKDTWD=X", "CNY": "CNYTWD=X"}
    for cur, sym in pairs.items():
        try:
            hist = yf.Ticker(sym).history(period="5d")
            if not hist.empty:
                val = float(hist["Close"].dropna().iloc[-1])
                if val > 0:
                    fx[cur] = val
        except Exception as e:
            print(f"⚠️ 匯率 {sym} 抓取略過: {e}")
    return fx

_price_cache = {}
def get_stock_price(raw_ticker: str):
    t = str(raw_ticker).strip().upper()
    if not t:
        return 0.0
    if t in _price_cache:
        return _price_cache[t]

    candidates = [t]
    if "." not in t and "=" not in t and "-" not in t and t[0].isdigit():
        candidates = [f"{t}.TW", f"{t}.TWO"]

    for sym in candidates:
        try:
            hist = yf.Ticker(sym).history(period="5d")
            if not hist.empty:
                closes = hist["Close"].dropna()
                if not closes.empty:
                    p = float(closes.iloc[-1])
                    _price_cache[t] = p
                    time.sleep(0.2)
                    return p
        except Exception:
            continue
    print(f"⚠️ 無法取得報價: {t}")
    _price_cache[t] = 0.0
    return 0.0

def read_sheet_df(ws, cols):
    raw = ws.get_all_values()
    if len(raw) > 1:
        clean = [(r + [""] * len(cols))[:len(cols)] for r in raw[1:]]
        return pd.DataFrame(clean, columns=cols)
    return pd.DataFrame(columns=cols)

def main():
    raw_key = os.environ["GOOGLE_KEY"].strip().strip("'")
    sheet_id = os.environ.get("SHEET_ID", "").strip().strip('"').strip("'")
    key_dict = json.loads(raw_key)

    client = gspread.service_account_from_dict(key_dict)
    sh = client.open_by_key(sheet_id) if sheet_id else client.open("Asset_Database")

    ws_sb = sh.worksheet("Stocks_Bonds")
    ws_re = sh.worksheet("Real_Estate")
    ws_cash = sh.worksheet("Cash")
    ws_hist = sh.worksheet("History")

    fx = get_fx_rates()

    # 1. 股票債券
    df_sb = read_sheet_df(ws_sb, ["ticker", "name", "asset_type", "currency", "shares", "avg_cost", "manual_price", "note"])
    sb_total_twd = 0.0
    if not df_sb.empty:
        for _, r in df_sb.iterrows():
            shares = pd.to_numeric(r["shares"], errors="coerce") or 0.0
            manual_p = pd.to_numeric(r["manual_price"], errors="coerce") or 0.0
            cur = r["currency"].strip() or "TWD"
            price = manual_p if manual_p > 0 else get_stock_price(r["ticker"])
            sb_total_twd += shares * price * fx.get(cur, 1.0)

    # 2. 房產
    df_re = read_sheet_df(ws_re, ["name", "market_value", "mortgage", "purchase_cost", "note"])
    re_gross_twd = 0.0
    re_mortgage_twd = 0.0
    if not df_re.empty:
        re_gross_twd = pd.to_numeric(df_re["market_value"], errors="coerce").fillna(0).sum()
        re_mortgage_twd = pd.to_numeric(df_re["mortgage"], errors="coerce").fillna(0).sum()
    re_net_twd = float(re_gross_twd - re_mortgage_twd)

    # 3. 現金
    df_cash = read_sheet_df(ws_cash, ["name", "currency", "amount", "note"])
    cash_total_twd = 0.0
    if not df_cash.empty:
        for _, r in df_cash.iterrows():
            amt = pd.to_numeric(r["amount"], errors="coerce") or 0.0
            cur = r["currency"].strip() or "TWD"
            cash_total_twd += amt * fx.get(cur, 1.0)

    total_net_worth = sb_total_twd + re_net_twd + cash_total_twd
    total_gross = sb_total_twd + float(re_gross_twd) + cash_total_twd

    if total_gross <= 0:
        print("目前尚無資產資料，略過寫入 History。")
        return

    row_vals = [
        today_str,
        round(sb_total_twd),
        round(re_net_twd),
        round(float(re_gross_twd)),
        round(float(re_mortgage_twd)),
        round(cash_total_twd),
        round(total_net_worth),
        round(fx["USD"], 3),
    ]

    # 寫入或更新今日紀錄
    raw_hist = ws_hist.get_all_values()
    existing_dates = [r[0] if len(r) > 0 else "" for r in raw_hist[1:]]
    if today_str in existing_dates:
        row_idx = existing_dates.index(today_str) + 2
        for col_i, val in enumerate(row_vals, start=1):
            ws_hist.update_cell(row_idx, col_i, val)
        print(f"🔄 已更新 {today_str} 資產紀錄：總淨資產 ${round(total_net_worth):,}")
    else:
        ws_hist.append_row(row_vals)
        print(f"✅ 已新增 {today_str} 資產紀錄：總淨資產 ${round(total_net_worth):,}")

if __name__ == "__main__":
    main()
