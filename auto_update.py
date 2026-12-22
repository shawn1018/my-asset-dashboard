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

def read_sheet_by_header(ws, expected_cols):
    raw = ws.get_all_values()
    if len(raw) > 1:
        headers = raw[0]
        rows = []
        for r in raw[1:]:
            row_dict = {}
            for idx, h in enumerate(headers):
                if h in expected_cols:
                    row_dict[h] = r[idx] if idx < len(r) else ""
            for ec in expected_cols:
                row_dict.setdefault(ec, "")
            rows.append(row_dict)
        return pd.DataFrame(rows, columns=expected_cols)
    return pd.DataFrame(columns=expected_cols)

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
    df_sb = read_sheet_by_header(ws_sb, ["ticker", "name", "asset_type", "currency", "shares", "avg_cost", "manual_price", "note"])
    sb_total_twd = 0.0
    sb_val_by_ticker = {}
    if not df_sb.empty:
        for _, r in df_sb.iterrows():
            tk = str(r["ticker"]).strip().upper()
            shares = pd.to_numeric(r["shares"], errors="coerce") or 0.0
            manual_p = pd.to_numeric(r["manual_price"], errors="coerce") or 0.0
            cur = str(r["currency"]).strip() or "TWD"
            price = manual_p if manual_p > 0 else get_stock_price(tk)
            val_twd = shares * price * fx.get(cur, 1.0)
            sb_total_twd += val_twd
            sb_val_by_ticker[tk] = sb_val_by_ticker.get(tk, 0.0) + val_twd

    # 2. 房產
    df_re = read_sheet_by_header(ws_re, ["name", "market_value", "mortgage", "purchase_cost", "note"])
    re_gross_twd = 0.0
    re_mortgage_twd = 0.0
    re_net_by_name = {}
    re_gross_by_name = {}
    if not df_re.empty:
        for _, r in df_re.iterrows():
            nm = str(r["name"]).strip()
            mv = float(pd.to_numeric(r["market_value"], errors="coerce") or 0.0)
            mg = float(pd.to_numeric(r["mortgage"], errors="coerce") or 0.0)
            re_gross_twd += mv
            re_mortgage_twd += mg
            re_net_by_name[nm] = re_net_by_name.get(nm, 0.0) + (mv - mg)
            re_gross_by_name[nm] = re_gross_by_name.get(nm, 0.0) + mv
    re_net_twd = float(re_gross_twd - re_mortgage_twd)

    # 3. 現金
    df_cash = read_sheet_by_header(ws_cash, ["name", "currency", "amount", "note"])
    cash_total_twd = 0.0
    cash_by_name = {}
    if not df_cash.empty:
        for _, r in df_cash.iterrows():
            nm = str(r["name"]).strip()
            amt = float(pd.to_numeric(r["amount"], errors="coerce") or 0.0)
            cur = str(r["currency"]).strip() or "TWD"
            val_twd = amt * fx.get(cur, 1.0)
            cash_total_twd += val_twd
            cash_by_name[nm] = cash_by_name.get(nm, 0.0) + val_twd

    total_net_worth = sb_total_twd + re_net_twd + cash_total_twd
    total_gross = sb_total_twd + re_gross_twd + cash_total_twd

    if total_gross > 0:
        row_vals = [
            today_str, round(sb_total_twd), round(re_net_twd), round(re_gross_twd),
            round(re_mortgage_twd), round(cash_total_twd), round(total_net_worth), round(fx["USD"], 3),
        ]
        raw_hist = ws_hist.get_all_values()
        existing_dates = [r[0] if len(r) > 0 else "" for r in raw_hist[1:]]
        if today_str in existing_dates:
            row_idx = existing_dates.index(today_str) + 2
            ws_hist.batch_update([{"range": f"A{row_idx}:H{row_idx}", "values": [row_vals]}])
            print(f"🔄 已更新 {today_str} 總資產：${round(total_net_worth):,}")
        else:
            ws_hist.append_row(row_vals)
            print(f"✅ 已新增 {today_str} 總資產：${round(total_net_worth):,}")

    # 4. 同步更新各項目追蹤曲線 (Tracked_Items -> Item_History)
    try:
        ws_track = sh.worksheet("Tracked_Items")
        ws_item_hist = sh.worksheet("Item_History")
        df_track = read_sheet_by_header(ws_track, ["item_name", "source_type", "source_key", "manual_value", "active"])
        if not df_track.empty:
            raw_ih = ws_item_hist.get_all_values()
            existing_today = {}
            for idx, r in enumerate(raw_ih[1:], start=2):
                if len(r) >= 2 and r[0] == today_str:
                    existing_today[r[1]] = idx

            to_append = []
            to_update = []
            for _, tr in df_track.iterrows():
                is_active = str(tr["active"]).strip().upper() in ["TRUE", "1", "YES", "Y", ""]
                iname = str(tr["item_name"]).strip()
                if not is_active or not iname:
                    continue

                stype = str(tr["source_type"]).strip()
                skey = str(tr["source_key"]).strip()
                if stype == "股票債券":
                    val = sb_val_by_ticker.get(skey.upper(), 0.0)
                elif stype == "房產淨值":
                    val = re_net_by_name.get(skey, 0.0)
                elif stype == "房產市價":
                    val = re_gross_by_name.get(skey, 0.0)
                elif stype == "現金":
                    val = cash_by_name.get(skey, 0.0)
                else:
                    val = float(pd.to_numeric(tr["manual_value"], errors="coerce") or 0.0)

                val_r = round(val)
                if iname in existing_today:
                    to_update.append({"range": f"C{existing_today[iname]}", "values": [[val_r]]})
                else:
                    to_append.append([today_str, iname, val_r])

            if to_update:
                ws_item_hist.batch_update(to_update)
            if to_append:
                ws_item_hist.append_rows(to_append)
            print(f"📉 各項目曲線同步完成：新增 {len(to_append)} 筆，更新 {len(to_update)} 筆")
    except gspread.WorksheetNotFound:
        print("ℹ️ 尚未建立 Tracked_Items / Item_History，先開啟一次 Streamlit 網頁即可自動建立。")

if __name__ == "__main__":
    main()
