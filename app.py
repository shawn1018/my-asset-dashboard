import streamlit as st
import pandas as pd
from datetime import datetime, date, timedelta, timezone
import gspread
import json
import yfinance as yf
import plotly.graph_objects as go
import plotly.express as px
import time

# ==========================================
# 0. 基本設定與台灣時區
# ==========================================
st.set_page_config(page_title="個人總資產中控台", layout="wide", page_icon="💎")
TW_TZ = timezone(timedelta(hours=8))

def get_tw_now():
    return datetime.now(TW_TZ)

# ==========================================
# 1. Google Sheets 連線與自動建表 / 升級欄位
# ==========================================
@st.cache_resource(ttl=1800)
def init_connection():
    try:
        if "google_key" not in st.secrets:
            st.error("找不到 google_key，請確認 Streamlit Secrets 設定。")
            return None

        raw_key = st.secrets["google_key"]
        key_dict = json.loads(raw_key) if isinstance(raw_key, str) else dict(raw_key)
        client = gspread.service_account_from_dict(key_dict)

        sheet_id = st.secrets.get("sheet_id", "").strip()
        sh = client.open_by_key(sheet_id) if sheet_id else client.open("Asset_Database")

        sheets_spec = {
            "Stocks_Bonds":  (1000, ["ticker", "name", "asset_type", "currency", "shares", "avg_cost", "manual_price", "note", "manual_div", "manual_div_date"]),
            "Real_Estate":   (100,  ["name", "market_value", "mortgage", "purchase_cost", "note"]),
            "Cash":          (200,  ["name", "currency", "amount", "note"]),
            "History":       (2000, ["date", "stocks_bonds_twd", "real_estate_net_twd", "real_estate_gross_twd", "mortgage_twd", "cash_twd", "total_net_worth", "usd_twd"]),
            "Tracked_Items": (500,  ["item_name", "source_type", "source_key", "manual_value", "active"]),
            "Item_History":  (10000, ["date", "item_name", "value_twd"]),
        }

        ws_dict = {}
        for title, (rows, headers) in sheets_spec.items():
            try:
                ws = sh.worksheet(title)
                if title == "Stocks_Bonds":
                    existing_headers = ws.row_values(1)
                    for col_name in ["manual_div", "manual_div_date"]:
                        if col_name not in existing_headers:
                            ws.update_cell(1, len(existing_headers) + 1, col_name)
                            existing_headers.append(col_name)
            except gspread.WorksheetNotFound:
                ws = sh.add_worksheet(title=title, rows=rows, cols=len(headers) + 2)
                ws.append_row(headers)
            ws_dict[title] = ws

        return ws_dict

    except Exception as e:
        err_name = type(e).__name__
        if err_name == "SpreadsheetNotFound":
            st.error("❌ 找不到試算表：請確認 Google 試算表已「共用」給服務帳號 Email，且 Secrets 已設定正確的 sheet_id。")
        else:
            st.error(f"❌ 連線失敗 ({err_name}): {e}")
        return None

ws_map = init_connection()
if not ws_map:
    st.cache_resource.clear()
    st.stop()

ws_sb = ws_map["Stocks_Bonds"]
ws_re = ws_map["Real_Estate"]
ws_cash = ws_map["Cash"]
ws_hist = ws_map["History"]
ws_track = ws_map["Tracked_Items"]
ws_item_hist = ws_map["Item_History"]

# ==========================================
# 2. 自動抓取股價、昨收、配息與匯率 (Yahoo Finance)
# ==========================================
DEFAULT_FX = {"TWD": 1.0, "USD": 32.5, "JPY": 0.21, "EUR": 34.5, "HKD": 4.15, "CNY": 4.45}

@st.cache_data(ttl=1800)
def fetch_fx_rates():
    fx_today = DEFAULT_FX.copy()
    fx_prev = DEFAULT_FX.copy()
    pairs = {"USD": "TWD=X", "JPY": "JPYTWD=X", "EUR": "EURTWD=X", "HKD": "HKDTWD=X", "CNY": "CNYTWD=X"}
    live_ok = False
    for cur, sym in pairs.items():
        try:
            hist = yf.Ticker(sym).history(period="5d")
            if not hist.empty:
                closes = hist["Close"].dropna()
                if not closes.empty:
                    val = float(closes.iloc[-1])
                    prev_val = float(closes.iloc[-2]) if len(closes) >= 2 else val
                    if val > 0:
                        fx_today[cur] = val
                        fx_prev[cur] = prev_val if prev_val > 0 else val
                        if cur == "USD":
                            live_ok = True
        except Exception:
            pass
    return fx_today, fx_prev, live_ok

@st.cache_data(ttl=3600)
def fetch_stock_info(raw_ticker: str):
    t = str(raw_ticker).strip().upper()
    empty_res = {
        "price": 0.0, "prev_close": 0.0, "symbol": t, "annual_div": 0.0,
        "div_freq": "無/未知", "last_div_date": "", "next_div_date": ""
    }
    if not t:
        return empty_res

    candidates = [t]
    if "." not in t and "=" not in t and "-" not in t and t[0].isdigit():
        candidates = [f"{t}.TW", f"{t}.TWO"]

    today_str = get_tw_now().strftime("%Y-%m-%d")
    for sym in candidates:
        try:
            tk = yf.Ticker(sym)
            hist = tk.history(period="1y")
            if hist.empty or hist["Close"].dropna().empty:
                continue

            closes = hist["Close"].dropna()
            price = float(closes.iloc[-1])
            prev_close = float(closes.iloc[-2]) if len(closes) >= 2 else price

            annual_div = 0.0
            div_freq = "無配息"
            last_div_date = ""
            next_div_date = ""

            if "Dividends" in hist.columns:
                divs = hist["Dividends"][hist["Dividends"] > 0]
                if not divs.empty:
                    annual_div = float(divs.sum())
                    last_dt = divs.index[-1]
                    last_div_date = last_dt.strftime("%Y-%m-%d")
                    cnt = len(divs)
                    if cnt >= 10:
                        div_freq, step_days = "月配", 30
                    elif 3 <= cnt <= 5:
                        div_freq, step_days = "季配", 91
                    elif cnt == 2:
                        div_freq, step_days = "半年配", 182
                    else:
                        div_freq, step_days = "年配", 365

                    est_dt = last_dt + timedelta(days=step_days)
                    while est_dt.strftime("%Y-%m-%d") < today_str:
                        est_dt += timedelta(days=step_days)
                    next_div_date = f"{est_dt.strftime('%Y-%m-%d')} (估)"

            try:
                cal = tk.calendar
                if isinstance(cal, dict):
                    ex_v = cal.get("Ex-Dividend Date")
                    pay_v = cal.get("Dividend Date")
                    if ex_v is not None:
                        ex_s = pd.to_datetime(ex_v).strftime("%Y-%m-%d")
                        if ex_s >= today_str:
                            next_div_date = f"{ex_s} (公告除息)"
                    elif pay_v is not None:
                        pay_s = pd.to_datetime(pay_v).strftime("%Y-%m-%d")
                        if pay_s >= today_str:
                            next_div_date = f"{pay_s} (公告發放)"
            except Exception:
                pass

            return {
                "price": price,
                "prev_close": prev_close,
                "symbol": sym,
                "annual_div": annual_div,
                "div_freq": div_freq,
                "last_div_date": last_div_date,
                "next_div_date": next_div_date
            }
        except Exception:
            continue

    return empty_res

# ==========================================
# 3. 讀取 Google Sheets 資料
# ==========================================
@st.cache_data(ttl=60)
def load_all_data(_ws_sb, _ws_re, _ws_cash, _ws_hist, _ws_track, _ws_item_hist):
    def read_sheet(ws, expected_cols):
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
            df = pd.DataFrame(rows, columns=expected_cols)
        else:
            df = pd.DataFrame(columns=expected_cols)
        df["_sheet_row"] = range(2, len(df) + 2)
        return df

    df_sb = read_sheet(_ws_sb, ["ticker", "name", "asset_type", "currency", "shares", "avg_cost", "manual_price", "note", "manual_div", "manual_div_date"])
    df_re = read_sheet(_ws_re, ["name", "market_value", "mortgage", "purchase_cost", "note"])
    df_cash = read_sheet(_ws_cash, ["name", "currency", "amount", "note"])
    df_hist = read_sheet(_ws_hist, ["date", "stocks_bonds_twd", "real_estate_net_twd", "real_estate_gross_twd", "mortgage_twd", "cash_twd", "total_net_worth", "usd_twd"])
    df_track = read_sheet(_ws_track, ["item_name", "source_type", "source_key", "manual_value", "active"])
    df_item_hist = read_sheet(_ws_item_hist, ["date", "item_name", "value_twd"])
    return df_sb, df_re, df_cash, df_hist, df_track, df_item_hist

df_sb, df_re, df_cash, df_hist, df_track, df_item_hist = load_all_data(
    ws_sb, ws_re, ws_cash, ws_hist, ws_track, ws_item_hist
)
fx_rates, fx_prev_rates, fx_live = fetch_fx_rates()

# ==========================================
# 4. 計算三大資產、每日漲跌與預估股息
# ==========================================
sb_total_twd = 0.0
sb_cost_twd = 0.0
sb_market_diff_twd = 0.0
total_est_div_twd = 0.0

if not df_sb.empty:
    for col in ["shares", "avg_cost", "manual_price", "manual_div"]:
        df_sb[col] = pd.to_numeric(df_sb[col], errors="coerce").fillna(0.0)
    df_sb["currency"] = df_sb["currency"].replace("", "TWD")

    prices, prev_closes, matched_syms, auto_divs, freqs, last_dates, next_dates = [], [], [], [], [], [], []
    for _, row in df_sb.iterrows():
        info = fetch_stock_info(row["ticker"])
        if row["manual_price"] > 0:
            p = float(row["manual_price"])
            pc = p
        else:
            p = info["price"]
            pc = info["prev_close"]

        d_per_share = float(row["manual_div"]) if row["manual_div"] > 0 else info["annual_div"]
        n_date = row["manual_div_date"].strip() if str(row["manual_div_date"]).strip() else info["next_div_date"]

        prices.append(p)
        prev_closes.append(pc)
        matched_syms.append(info["symbol"])
        auto_divs.append(d_per_share)
        freqs.append(info["div_freq"])
        last_dates.append(info["last_div_date"])
        next_dates.append(n_date)

    df_sb["現價(原幣)"] = prices
    df_sb["昨日收盤"] = prev_closes
    df_sb["報價代碼"] = matched_syms
    df_sb["匯率"] = df_sb["currency"].map(fx_rates).fillna(1.0)
    df_sb["昨日匯率"] = df_sb["currency"].map(fx_prev_rates).fillna(1.0)
    df_sb["現值(台幣)"] = df_sb["shares"] * df_sb["現價(原幣)"] * df_sb["匯率"]
    df_sb["昨日現值(台幣)"] = df_sb["shares"] * df_sb["昨日收盤"] * df_sb["昨日匯率"]
    df_sb["今日漲跌(台幣)"] = df_sb["現值(台幣)"] - df_sb["昨日現值(台幣)"]
    df_sb["日漲跌幅%"] = df_sb.apply(
        lambda r: (r["今日漲跌(台幣)"] / r["昨日現值(台幣)"] * 100) if r["昨日現值(台幣)"] > 0 else 0.0, axis=1
    )
    df_sb["成本(台幣)"] = df_sb["shares"] * df_sb["avg_cost"] * df_sb["匯率"]
    df_sb["未實現損益"] = df_sb.apply(
        lambda r: (r["現值(台幣)"] - r["成本(台幣)"]) if r["avg_cost"] > 0 else 0.0, axis=1
    )
    df_sb["報酬率%"] = df_sb.apply(
        lambda r: (r["未實現損益"] / r["成本(台幣)"] * 100) if r["成本(台幣)"] > 0 else 0.0, axis=1
    )
    df_sb["每股年股息"] = auto_divs
    df_sb["預估年股息(台幣)"] = df_sb["shares"] * df_sb["每股年股息"] * df_sb["匯率"]
    df_sb["預估殖利率%"] = df_sb.apply(
        lambda r: (r["每股年股息"] / r["現價(原幣)"] * 100) if r["現價(原幣)"] > 0 else 0.0, axis=1
    )
    df_sb["配息頻率"] = freqs
    df_sb["最近除息日"] = last_dates
    df_sb["下次配息日"] = next_dates

    sb_total_twd = float(df_sb["現值(台幣)"].sum())
    sb_cost_twd = float(df_sb.loc[df_sb["avg_cost"] > 0, "成本(台幣)"].sum())
    sb_market_diff_twd = float(df_sb["今日漲跌(台幣)"].sum())
    total_est_div_twd = float(df_sb["預估年股息(台幣)"].sum())

# --- 房產 ---
re_gross_twd = re_mortgage_twd = re_net_twd = 0.0
if not df_re.empty:
    for col in ["market_value", "mortgage", "purchase_cost"]:
        df_re[col] = pd.to_numeric(df_re[col], errors="coerce").fillna(0.0)
    df_re["房產淨值"] = df_re["market_value"] - df_re["mortgage"]
    df_re["增值"] = df_re.apply(
        lambda r: (r["market_value"] - r["purchase_cost"]) if r["purchase_cost"] > 0 else 0.0, axis=1
    )
    re_gross_twd = float(df_re["market_value"].sum())
    re_mortgage_twd = float(df_re["mortgage"].sum())
    re_net_twd = float(df_re["房產淨值"].sum())

# --- 現金 ---
cash_total_twd = 0.0
cash_fx_diff_twd = 0.0
if not df_cash.empty:
    df_cash["amount"] = pd.to_numeric(df_cash["amount"], errors="coerce").fillna(0.0)
    df_cash["currency"] = df_cash["currency"].replace("", "TWD")
    df_cash["匯率"] = df_cash["currency"].map(fx_rates).fillna(1.0)
    df_cash["昨日匯率"] = df_cash["currency"].map(fx_prev_rates).fillna(1.0)
    df_cash["折合台幣"] = df_cash["amount"] * df_cash["匯率"]
    df_cash["昨日折合台幣"] = df_cash["amount"] * df_cash["昨日匯率"]
    df_cash["今日匯率漲跌(台幣)"] = df_cash["折合台幣"] - df_cash["昨日折合台幣"]
    cash_total_twd = float(df_cash["折合台幣"].sum())
    cash_fx_diff_twd = float(df_cash["今日匯率漲跌(台幣)"].sum())

total_net_worth = sb_total_twd + re_net_twd + cash_total_twd
total_gross_assets = sb_total_twd + re_gross_twd + cash_total_twd

# --- 追蹤項目即時現值計算 ---
def compute_tracked_value(row):
    stype = str(row["source_type"]).strip()
    skey = str(row["source_key"]).strip()
    if stype == "股票債券" and not df_sb.empty:
        return float(df_sb.loc[df_sb["ticker"].str.strip().str.upper() == skey.upper(), "現值(台幣)"].sum())
    elif stype == "房產淨值" and not df_re.empty:
        return float(df_re.loc[df_re["name"].str.strip() == skey, "房產淨值"].sum())
    elif stype == "房產市價" and not df_re.empty:
        return float(df_re.loc[df_re["name"].str.strip() == skey, "market_value"].sum())
    elif stype == "現金" and not df_cash.empty:
        return float(df_cash.loc[df_cash["name"].str.strip() == skey, "折合台幣"].sum())
    return float(pd.to_numeric(row["manual_value"], errors="coerce") or 0.0)

if not df_track.empty:
    df_track["manual_value"] = pd.to_numeric(df_track["manual_value"], errors="coerce").fillna(0.0)
    df_track["active"] = df_track["active"].astype(str).str.upper().isin(["TRUE", "1", "YES", "Y", ""])
    df_track["目前現值(台幣)"] = df_track.apply(compute_tracked_value, axis=1)

# ==========================================
# 5. 自動寫入今日總資產與各項目快照
# ==========================================
today_str = get_tw_now().strftime("%Y-%m-%d")

def upsert_today_snapshots(force_update=False):
    global df_hist, df_item_hist
    changed = False

    row_vals = [
        today_str, round(sb_total_twd), round(re_net_twd), round(re_gross_twd),
        round(re_mortgage_twd), round(cash_total_twd), round(total_net_worth), round(fx_rates["USD"], 3),
    ]
    existing_dates = df_hist["date"].tolist() if not df_hist.empty else []
    if today_str in existing_dates:
        if force_update:
            idx = existing_dates.index(today_str)
            r_row = int(df_hist.iloc[idx]["_sheet_row"])
            ws_hist.batch_update([{"range": f"A{r_row}:H{r_row}", "values": [row_vals]}])
            changed = True
    elif total_gross_assets > 0:
        ws_hist.append_row(row_vals)
        new_h = dict(zip(
            ["date", "stocks_bonds_twd", "real_estate_net_twd", "real_estate_gross_twd", "mortgage_twd", "cash_twd", "total_net_worth", "usd_twd"],
            row_vals
        ))
        new_h["_sheet_row"] = len(df_hist) + 2
        df_hist = pd.concat([df_hist, pd.DataFrame([new_h])], ignore_index=True)
        changed = True

    if not df_track.empty:
        active_items = df_track[df_track["active"] & (df_track["item_name"].str.strip() != "")]
        existing_pairs = {}
        if not df_item_hist.empty:
            for _, hr in df_item_hist.iterrows():
                if hr["date"] == today_str:
                    existing_pairs[hr["item_name"]] = int(hr["_sheet_row"])

        to_append = []
        to_update = []
        for _, tr in active_items.iterrows():
            iname = tr["item_name"].strip()
            val = round(float(tr["目前現值(台幣)"]))
            if iname in existing_pairs:
                if force_update:
                    to_update.append({"range": f"C{existing_pairs[iname]}", "values": [[val]]})
            else:
                to_append.append([today_str, iname, val])

        if to_update:
            ws_item_hist.batch_update(to_update)
            changed = True
        if to_append:
            ws_item_hist.append_rows(to_append)
            new_rows = [
                {"date": r[0], "item_name": r[1], "value_twd": r[2], "_sheet_row": len(df_item_hist) + 2 + idx}
                for idx, r in enumerate(to_append)
            ]
            df_item_hist = pd.concat([df_item_hist, pd.DataFrame(new_rows)], ignore_index=True)
            changed = True

    if changed:
        st.cache_data.clear()
    return changed

upsert_today_snapshots(force_update=False)

# ==========================================
# 6. 工具與樣式函式 (漲綠字、跌紅字)
# ==========================================
def fmt_twd(num):
    if num is None or pd.isna(num):
        return "$0"
    abs_n = abs(num)
    prefix = "-" if num < 0 else ""
    if abs_n >= 100_000_000:
        return f"{prefix}${abs_n/100_000_000:.2f}億"
    elif abs_n >= 10_000:
        return f"{prefix}${abs_n/10_000:.1f}萬"
    return f"{prefix}${abs_n:,.0f}"

def fmt_metric_delta(diff, prev_base, suffix=""):
    """回傳給 st.metric 的 (文字, delta_color)：+ 號開頭為綠字↑，- 號開頭為紅字↓"""
    if abs(diff) < 0.5:
        return f"持平 $0 (0.00%) {suffix}".strip(), "off"
    pct = (diff / abs(prev_base) * 100) if prev_base != 0 else 0.0
    if diff > 0:
        return f"+{fmt_twd(diff)} ({pct:+.2f}%) {suffix}".strip(), "normal"
    return f"-{fmt_twd(abs(diff))} ({pct:+.2f}%) {suffix}".strip(), "normal"

def fmt_arrow_amt(val):
    if abs(val) < 0.5:
        return "— $0"
    if val > 0:
        return f"▲ +${val:,.0f}"
    return f"▼ -${abs(val):,.0f}"

def fmt_arrow_pct(pct):
    if abs(pct) < 0.005:
        return "— 0.00%"
    if pct > 0:
        return f"▲ +{pct:.2f}%"
    return f"▼ {pct:.2f}%"

def style_change_text(val):
    s = str(val)
    if s.startswith("▲") or s.startswith("+"):
        return "color: #09AB3B; font-weight: 600;"
    elif s.startswith("▼") or s.startswith("-"):
        return "color: #FF2B2B; font-weight: 600;"
    return "color: #808495;"

def save_and_reload(msg="已同步雲端！"):
    st.cache_data.clear()
    st.success(msg)
    time.sleep(0.8)
    st.rerun()

def apply_editor_changes(ws, df_source, editor_state):
    head = ws.row_values(1)
    col_map = {n: i + 1 for i, n in enumerate(head)}
    if editor_state.get("deleted_rows"):
        del_rows = [int(df_source.iloc[i]["_sheet_row"]) for i in editor_state["deleted_rows"]]
        for r in sorted(del_rows, reverse=True):
            ws.delete_rows(r)
    if editor_state.get("edited_rows"):
        updates = []
        for idx_s, c_dict in editor_state["edited_rows"].items():
            idx = int(idx_s)
            r_row = int(df_source.iloc[idx]["_sheet_row"])
            for cn, v in c_dict.items():
                if cn in col_map:
                    if isinstance(v, bool):
                        clean_v = "TRUE" if v else "FALSE"
                    elif pd.isna(v):
                        clean_v = ""
                    else:
                        clean_v = v
                    col_idx = col_map[cn]
                    col_letter = gspread.utils.rowcol_to_a1(r_row, col_idx)
                    updates.append({"range": col_letter, "values": [[clean_v]]})
        if updates:
            ws.batch_update(updates)

# ==========================================
# 7. 側邊欄與頂部 KPI 看板（含漲跌數字＋箭頭）
# ==========================================
with st.sidebar:
    st.header("⚙️ 即時報價與操作")
    st.caption(f"台灣時間：{get_tw_now().strftime('%Y-%m-%d %H:%M')}")
    fx_diff = fx_rates["USD"] - fx_prev_rates["USD"]
    fx_delta_str = f"{fx_diff:+.3f}" if abs(fx_diff) >= 0.001 else "持平"
    st.metric("美元匯率 (USD/TWD)", f"{fx_rates['USD']:.2f}", delta=fx_delta_str, delta_color="normal" if abs(fx_diff) >= 0.001 else "off", help="即時抓取自 Yahoo Finance" if fx_live else "使用預設匯率")
    if st.button("🔄 強制抓取最新股價與股息", width="stretch"):
        fetch_fx_rates.clear()
        fetch_stock_info.clear()
        st.cache_data.clear()
        st.rerun()
    if st.button("📸 更新今日全部資產快照", width="stretch"):
        upsert_today_snapshots(force_update=True)
        save_and_reload("今日總資產與各項目快照已更新！")

    st.divider()
    view_mode = st.radio("房產計算口徑", ["淨資產 (扣房貸)", "總資產 (未扣房貸)"])

re_display_val = re_net_twd if view_mode == "淨資產 (扣房貸)" else re_gross_twd
main_total_val = sb_total_twd + re_display_val + cash_total_twd

# 計算頂部 KPI 的每日漲跌（優先對比 History 前一日；若為首日則以今日市場/匯率波動顯示）
df_hist_prev = pd.DataFrame()
if not df_hist.empty:
    df_hist_prev = df_hist[df_hist["date"] < today_str].copy()
    if not df_hist_prev.empty:
        df_hist_prev = df_hist_prev.sort_values("date")

if not df_hist_prev.empty:
    prev_row = df_hist_prev.iloc[-1]
    prev_date_lbl = f"較 {prev_row['date']}"
    prev_sb = float(pd.to_numeric(prev_row["stocks_bonds_twd"], errors="coerce") or 0.0)
    re_col = "real_estate_net_twd" if view_mode == "淨資產 (扣房貸)" else "real_estate_gross_twd"
    prev_re = float(pd.to_numeric(prev_row[re_col], errors="coerce") or 0.0)
    prev_cash = float(pd.to_numeric(prev_row["cash_twd"], errors="coerce") or 0.0)
    prev_total = prev_sb + prev_re + prev_cash

    diff_total = main_total_val - prev_total
    diff_sb = sb_total_twd - prev_sb
    diff_re = re_display_val - prev_re
    diff_cash = cash_total_twd - prev_cash
else:
    prev_date_lbl = "今日市場波動"
    diff_sb = sb_market_diff_twd
    diff_re = 0.0
    diff_cash = cash_fx_diff_twd
    diff_total = diff_sb + diff_cash
    prev_sb = sb_total_twd - diff_sb
    prev_re = re_display_val
    prev_cash = cash_total_twd - diff_cash
    prev_total = main_total_val - diff_total

d_tot_txt, d_tot_clr = fmt_metric_delta(diff_total, prev_total, prev_date_lbl)
d_sb_txt, d_sb_clr = fmt_metric_delta(diff_sb, prev_sb, prev_date_lbl)
d_re_txt, d_re_clr = fmt_metric_delta(diff_re, prev_re, prev_date_lbl)
d_cash_txt, d_cash_clr = fmt_metric_delta(diff_cash, prev_cash, prev_date_lbl)

st.title("💎 個人總資產中控台")
c1, c2, c3, c4, c5 = st.columns(5)

with c1:
    st.metric("💎 總淨資產" if view_mode == "淨資產 (扣房貸)" else "🏦 總資產規模", fmt_twd(main_total_val), delta=d_tot_txt, delta_color=d_tot_clr)
    if re_mortgage_twd > 0:
        st.caption(f"房貸負債：{fmt_twd(re_mortgage_twd)}")

with c2:
    st.metric("📈 股票債券", fmt_twd(sb_total_twd), delta=d_sb_txt, delta_color=d_sb_clr)
    if sb_cost_twd > 0:
        sb_roi = (sb_total_twd - sb_cost_twd) / sb_cost_twd * 100
        st.caption(f"帳面總報酬：{sb_roi:+.1f}%")

with c3:
    st.metric("💰 預估年股息", fmt_twd(total_est_div_twd), delta=f"約 {fmt_twd(total_est_div_twd/12)} / 月" if total_est_div_twd > 0 else None, delta_color="off")

with c4:
    st.metric("🏠 房產淨值" if view_mode == "淨資產 (扣房貸)" else "🏠 房產總市價", fmt_twd(re_display_val), delta=d_re_txt, delta_color=d_re_clr)
    if view_mode == "淨資產 (扣房貸)" and re_gross_twd > 0:
        st.caption(f"房產市價：{fmt_twd(re_gross_twd)}")

with c5:
    st.metric("💵 現金水位", fmt_twd(cash_total_twd), delta=d_cash_txt, delta_color=d_cash_clr)

st.divider()

# ==========================================
# 8. 全景視覺化圖表 + 所有項目每日漲跌明細
# ==========================================
g1, g2 = st.columns([1, 1.4])

with g1:
    st.subheader("🍰 三大資產配置比例")
    pie_df = pd.DataFrame({
        "類別": ["📈 股票債券", "🏠 房產" + ("(淨值)" if view_mode == "淨資產 (扣房貸)" else "(市價)"), "💵 現金"],
        "金額": [max(sb_total_twd, 0), max(re_display_val, 0), max(cash_total_twd, 0)]
    })
    pie_df = pie_df[pie_df["金額"] > 0]
    if not pie_df.empty:
        fig_pie = px.pie(
            pie_df, names="類別", values="金額", hole=0.45, color="類別",
            color_discrete_map={"📈 股票債券": "#636EFA", "🏠 房產(淨值)": "#00CC96", "🏠 房產(市價)": "#00CC96", "💵 現金": "#FFA15A"}
        )
        fig_pie.update_traces(textposition="inside", textinfo="percent+label")
        fig_pie.update_layout(height=360, showlegend=False, margin=dict(t=20, b=20, l=10, r=10))
        st.plotly_chart(fig_pie, width="stretch")
    else:
        st.info("💡 請先到下方分頁新增資產資料")

with g2:
    st.subheader("📈 總資產歷史成長走勢")
    if not df_hist.empty:
        df_h = df_hist.copy()
        df_h["date"] = pd.to_datetime(df_h["date"], errors="coerce")
        df_h = df_h.dropna(subset=["date"]).sort_values("date")
        for col in ["stocks_bonds_twd", "real_estate_net_twd", "cash_twd", "total_net_worth"]:
            df_h[col] = pd.to_numeric(df_h[col], errors="coerce").fillna(0)
        if not df_h.empty:
            fig_hist = go.Figure()
            fig_hist.add_trace(go.Scatter(x=df_h["date"], y=df_h["cash_twd"], name="現金", stackgroup="one", line=dict(color="#FFA15A")))
            fig_hist.add_trace(go.Scatter(x=df_h["date"], y=df_h["stocks_bonds_twd"], name="股票債券", stackgroup="one", line=dict(color="#636EFA")))
            fig_hist.add_trace(go.Scatter(x=df_h["date"], y=df_h["real_estate_net_twd"], name="房產淨值", stackgroup="one", line=dict(color="#00CC96")))
            fig_hist.add_trace(go.Scatter(x=df_h["date"], y=df_h["total_net_worth"], name="總淨資產", mode="lines+markers", line=dict(color="#1F2937", width=2.5)))
            fig_hist.update_layout(height=360, hovermode="x unified", legend=dict(orientation="h", y=1.12), margin=dict(t=20, b=20, l=10, r=10), yaxis=dict(tickformat=".2s"))
            st.plotly_chart(fig_hist, width="stretch")
    else:
        st.info("💡 新增資產後，系統每天會自動在此紀錄資產走勢")

# --- 所有項目每日漲跌明細（漲綠字▲、跌紅字▼） ---
prev_item_val_map = {}
if not df_item_hist.empty:
    df_ih_prev = df_item_hist[df_item_hist["date"] < today_str].copy()
    if not df_ih_prev.empty:
        df_ih_prev["value_twd"] = pd.to_numeric(df_ih_prev["value_twd"], errors="coerce").fillna(0.0)
        df_ih_prev = df_ih_prev.sort_values("date")
        for _, r in df_ih_prev.iterrows():
            prev_item_val_map[str(r["item_name"]).strip()] = float(r["value_twd"])

track_key_to_name = {}
if not df_track.empty:
    for _, tr in df_track.iterrows():
        track_key_to_name[(str(tr["source_type"]).strip(), str(tr["source_key"]).strip().upper())] = str(tr["item_name"]).strip()

all_daily_rows = []
if not df_sb.empty:
    for _, r in df_sb.iterrows():
        label = f"{r['name']} ({r['ticker']})" if str(r["name"]).strip() else r["ticker"]
        cur_v = float(r["現值(台幣)"])
        diff_v = float(r["今日漲跌(台幣)"])
        pct_v = float(r["日漲跌幅%"])
        all_daily_rows.append({
            "項目名稱": label,
            "類別": f"股票債券-{r['asset_type']}",
            "今日現值(台幣)": cur_v,
            "前日基準(台幣)": float(r["昨日現值(台幣)"]),
            "每日漲跌(台幣)": fmt_arrow_amt(diff_v),
            "漲跌幅%": fmt_arrow_pct(pct_v),
            "_sort_abs": abs(diff_v)
        })

if not df_re.empty:
    for _, r in df_re.iterrows():
        nm = str(r["name"]).strip()
        cur_v = float(r["房產淨值"] if view_mode == "淨資產 (扣房貸)" else r["market_value"])
        t_name = track_key_to_name.get(("房產淨值" if view_mode == "淨資產 (扣房貸)" else "房產市價", nm.upper()), f"{nm} (淨值)")
        prev_v = prev_item_val_map.get(t_name, prev_item_val_map.get(nm, cur_v))
        diff_v = cur_v - prev_v
        pct_v = (diff_v / abs(prev_v) * 100) if prev_v != 0 else 0.0
        all_daily_rows.append({
            "項目名稱": nm,
            "類別": "房產" + ("(淨值)" if view_mode == "淨資產 (扣房貸)" else "(市價)"),
            "今日現值(台幣)": cur_v,
            "前日基準(台幣)": prev_v,
            "每日漲跌(台幣)": fmt_arrow_amt(diff_v),
            "漲跌幅%": fmt_arrow_pct(pct_v),
            "_sort_abs": abs(diff_v)
        })

if not df_cash.empty:
    for _, r in df_cash.iterrows():
        nm = str(r["name"]).strip()
        cur_v = float(r["折合台幣"])
        t_name = track_key_to_name.get(("現金", nm.upper()), nm)
        if t_name in prev_item_val_map:
            prev_v = prev_item_val_map[t_name]
        else:
            prev_v = float(r["昨日折合台幣"])
        diff_v = cur_v - prev_v
        pct_v = (diff_v / abs(prev_v) * 100) if prev_v != 0 else 0.0
        all_daily_rows.append({
            "項目名稱": f"{nm} ({r['currency']})",
            "類別": "現金存款",
            "今日現值(台幣)": cur_v,
            "前日基準(台幣)": prev_v,
            "每日漲跌(台幣)": fmt_arrow_amt(diff_v),
            "漲跌幅%": fmt_arrow_pct(pct_v),
            "_sort_abs": abs(diff_v)
        })

if not df_track.empty:
    for _, tr in df_track[df_track["active"] & (df_track["source_type"] == "自訂金額")].iterrows():
        nm = str(tr["item_name"]).strip()
        cur_v = float(tr["目前現值(台幣)"])
        prev_v = prev_item_val_map.get(nm, cur_v)
        diff_v = cur_v - prev_v
        pct_v = (diff_v / abs(prev_v) * 100) if prev_v != 0 else 0.0
        all_daily_rows.append({
            "項目名稱": nm,
            "類別": "自訂追蹤項目",
            "今日現值(台幣)": cur_v,
            "前日基準(台幣)": prev_v,
            "每日漲跌(台幣)": fmt_arrow_amt(diff_v),
            "漲跌幅%": fmt_arrow_pct(pct_v),
            "_sort_abs": abs(diff_v)
        })

with st.expander("📊 所有項目每日漲跌明細（漲綠字 ▲ / 跌紅字 ▼）", expanded=True):
    if all_daily_rows:
        df_daily = pd.DataFrame(all_daily_rows).sort_values("_sort_abs", ascending=False).drop(columns=["_sort_abs"])
        styled_daily = df_daily.style.map(style_change_text, subset=["每日漲跌(台幣)", "漲跌幅%"])
        st.dataframe(
            styled_daily, width="stretch", hide_index=True,
            column_config={
                "今日現值(台幣)": st.column_config.NumberColumn("今日現值(台幣)", format="$%d"),
                "前日基準(台幣)": st.column_config.NumberColumn("前日基準(台幣)", format="$%d"),
            }
        )
    else:
        st.info("💡 新增資產後，這裡會自動顯示所有項目的每日漲跌明細")

# ==========================================
# 9. 五大管理分頁
# ==========================================
tab_sb, tab_re, tab_cash, tab_curve, tab_hist = st.tabs([
    "📈 股票債券 & 股息", "🏠 房產管理", "💵 現金管理", "📉 各項目變化曲線", "📜 每日總資產紀錄"
])

# --- Tab 1: 股票債券 & 股息 ---
with tab_sb:
    with st.expander("➕ 新增股票 / 債券 / ETF"):
        st.caption("💡 台股直接打 `2330`、`0050`、`00878`、`00679B`；美股打 `NVDA`、`VTI`、`TLT`。股息與配息日預設自動抓取，若有最新公告也可手動填寫覆蓋。")
        with st.form("add_sb"):
            c1, c2, c3, c4 = st.columns(4)
            s_tick = c1.text_input("代碼 (必填)", placeholder="例如 0056 或 VTI")
            s_name = c2.text_input("名稱", placeholder="例如 元大高股息")
            s_type = c3.selectbox("細分類", ["股票", "債券", "ETF", "基金/其他"])
            s_cur = c4.selectbox("計價幣別", ["TWD", "USD"])
            c5, c6, c7, c8 = st.columns(4)
            s_shares = c5.number_input("持有股數", min_value=0.0, format="%.4f")
            s_cost = c6.number_input("平均成本單價 (原幣, 選填)", min_value=0.0, format="%.2f")
            s_man = c7.number_input("手動市價 (0=自動)", min_value=0.0, format="%.2f")
            s_note = c8.text_input("備註", placeholder="例如 國泰證券")
            c9, c10 = st.columns(2)
            s_div = c9.number_input("手動年股息/股 (原幣, 0=自動抓近一年配息)", min_value=0.0, format="%.3f")
            s_div_date = c10.text_input("手動下次配息/除息日 (選填)", placeholder="例如 2027-01-16，留空則自動推估")
            if st.form_submit_button("寫入雲端"):
                if s_tick.strip():
                    ws_sb.append_row([s_tick.strip().upper(), s_name.strip(), s_type, s_cur, s_shares, s_cost, s_man, s_note, s_div, s_div_date.strip()])
                    save_and_reload("已新增標的！")
                else:
                    st.warning("請輸入代碼")

    if not df_sb.empty:
        avg_yield = (total_est_div_twd / sb_total_twd * 100) if sb_total_twd > 0 else 0
        sb_prev_mkt = sb_total_twd - sb_market_diff_twd
        sb_mkt_txt, sb_mkt_clr = fmt_metric_delta(sb_market_diff_twd, sb_prev_mkt, "今日市場")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("📊 今日股市損益", fmt_twd(sb_market_diff_twd), delta=sb_mkt_txt, delta_color=sb_mkt_clr)
        m2.metric("💰 預估年領總股息", fmt_twd(total_est_div_twd))
        m3.metric("🗓 平均每月被動收入", fmt_twd(total_est_div_twd / 12))
        m4.metric("🎯 股票債券整體殖利率", f"{avg_yield:.2f}%")

        missing_tickers = df_sb[(df_sb["現價(原幣)"] == 0) & (df_sb["manual_price"] == 0)]["ticker"].tolist()
        if missing_tickers:
            st.warning(f"⚠️ 以下代碼暫時抓不到報價（可確認代碼或填寫「手動市價」）：{', '.join(missing_tickers)}")

        st.data_editor(
            df_sb, key="ed_sb", num_rows="dynamic", width="stretch",
            column_config={
                "ticker": "代碼",
                "name": "名稱",
                "asset_type": st.column_config.SelectboxColumn("分類", options=["股票", "債券", "ETF", "基金/其他"]),
                "currency": st.column_config.SelectboxColumn("幣別", options=["TWD", "USD"]),
                "shares": st.column_config.NumberColumn("股數", format="%.4f"),
                "avg_cost": st.column_config.NumberColumn("成本單價", format="%.2f"),
                "manual_price": st.column_config.NumberColumn("手動市價(0=自動)", format="%.2f"),
                "manual_div": st.column_config.NumberColumn("手動年配息/股(0=自動)", format="%.3f"),
                "manual_div_date": "手動配息日(留空=自動)",
                "昨日收盤": st.column_config.NumberColumn("昨日收盤", format="%.2f", disabled=True),
                "現價(原幣)": st.column_config.NumberColumn("最新市價", format="%.2f", disabled=True),
                "現值(台幣)": st.column_config.NumberColumn("台幣現值", format="$%d", disabled=True),
                "今日漲跌(台幣)": st.column_config.NumberColumn("今日漲跌(台幣)", format="$%d", disabled=True),
                "日漲跌幅%": st.column_config.NumberColumn("日漲跌幅%", format="%.2f%%", disabled=True),
                "未實現損益": st.column_config.NumberColumn("總未實現損益", format="$%d", disabled=True),
                "報酬率%": st.column_config.NumberColumn("總報酬率%", format="%.1f%%", disabled=True),
                "預估年股息(台幣)": st.column_config.NumberColumn("預估年股息(台幣)", format="$%d", disabled=True),
                "預估殖利率%": st.column_config.NumberColumn("殖利率%", format="%.2f%%", disabled=True),
                "配息頻率": st.column_config.TextColumn("頻率", disabled=True),
                "最近除息日": st.column_config.TextColumn("最近除息日", disabled=True),
                "下次配息日": st.column_config.TextColumn("推估/公告下次配息日", disabled=True),
                "報價代碼": None, "匯率": None, "昨日匯率": None, "昨日現值(台幣)": None, "成本(台幣)": None, "每股年股息": None, "_sheet_row": None
            },
            hide_index=True
        )
        if st.button("💾 儲存股票債券變更"):
            try:
                apply_editor_changes(ws_sb, df_sb, st.session_state["ed_sb"])
                save_and_reload()
            except Exception as e:
                st.error(f"儲存失敗: {e}")

        div_cal_df = df_sb[df_sb["預估年股息(台幣)"] > 0][["ticker", "name", "配息頻率", "最近除息日", "下次配息日", "預估殖利率%", "預估年股息(台幣)"]].copy()
        if not div_cal_df.empty:
            st.subheader("📅 領息與配息日期一覽表")
            div_cal_df = div_cal_df.sort_values("下次配息日", ascending=True)
            st.dataframe(
                div_cal_df, width="stretch", hide_index=True,
                column_config={
                    "ticker": "代碼", "name": "名稱",
                    "預估殖利率%": st.column_config.NumberColumn("預估殖利率%", format="%.2f%%"),
                    "預估年股息(台幣)": st.column_config.NumberColumn("預估年股息(台幣)", format="$%d"),
                }
            )

# --- Tab 2: 房產管理 ---
with tab_re:
    with st.expander("➕ 新增房產"):
        with st.form("add_re"):
            c1, c2 = st.columns(2)
            r_name = c1.text_input("物件名稱", placeholder="例如 台北自住屋")
            r_val = c2.number_input("目前預估市價 (台幣)", min_value=0, step=100000)
            c3, c4, c5 = st.columns(3)
            r_mort = c3.number_input("剩餘房貸餘額 (台幣)", min_value=0, step=50000)
            r_cost = c4.number_input("當初買入總價 (選填)", min_value=0, step=100000)
            r_note = c5.text_input("備註", placeholder="例如 玉山房貸 2.185%")
            if st.form_submit_button("寫入雲端"):
                if r_name.strip():
                    ws_re.append_row([r_name.strip(), r_val, r_mort, r_cost, r_note])
                    save_and_reload("已新增房產！")
                else:
                    st.warning("請輸入物件名稱")

    if not df_re.empty:
        st.data_editor(
            df_re, key="ed_re", num_rows="dynamic", width="stretch",
            column_config={
                "name": "物件名稱",
                "market_value": st.column_config.NumberColumn("預估市價", format="$%d"),
                "mortgage": st.column_config.NumberColumn("剩餘房貸", format="$%d"),
                "房產淨值": st.column_config.NumberColumn("房產淨值", format="$%d", disabled=True),
                "purchase_cost": st.column_config.NumberColumn("買入成本", format="$%d"),
                "增值": st.column_config.NumberColumn("帳面增值", format="$%d", disabled=True),
                "note": "備註", "_sheet_row": None
            },
            hide_index=True
        )
        if st.button("💾 儲存房產變更"):
            try:
                apply_editor_changes(ws_re, df_re, st.session_state["ed_re"])
                save_and_reload()
            except Exception as e:
                st.error(f"儲存失敗: {e}")

# --- Tab 3: 現金管理 ---
with tab_cash:
    with st.expander("➕ 新增現金 / 存款帳戶"):
        with st.form("add_cash"):
            c1, c2, c3, c4 = st.columns(4)
            ca_name = c1.text_input("帳戶名稱", placeholder="例如 台新Richart")
            ca_cur = c2.selectbox("幣別", list(DEFAULT_FX.keys()))
            ca_amt = c3.number_input("金額 (原幣)", min_value=0.0, format="%.2f")
            ca_note = c4.text_input("備註", placeholder="例如 活存 3.2%")
            if st.form_submit_button("寫入雲端"):
                if ca_name.strip():
                    ws_cash.append_row([ca_name.strip(), ca_cur, ca_amt, ca_note])
                    save_and_reload("已新增現金帳戶！")
                else:
                    st.warning("請輸入帳戶名稱")

    if not df_cash.empty:
        st.data_editor(
            df_cash, key="ed_cash", num_rows="dynamic", width="stretch",
            column_config={
                "name": "帳戶名稱",
                "currency": st.column_config.SelectboxColumn("幣別", options=list(DEFAULT_FX.keys())),
                "amount": st.column_config.NumberColumn("原幣金額", format="%.2f"),
                "匯率": st.column_config.NumberColumn("對台幣匯率", format="%.3f", disabled=True),
                "折合台幣": st.column_config.NumberColumn("折合台幣", format="$%d", disabled=True),
                "今日匯率漲跌(台幣)": st.column_config.NumberColumn("今日匯率漲跌", format="$%d", disabled=True),
                "note": "備註", "昨日匯率": None, "昨日折合台幣": None, "_sheet_row": None
            },
            hide_index=True
        )
        if st.button("💾 儲存現金變更"):
            try:
                apply_editor_changes(ws_cash, df_cash, st.session_state["ed_cash"])
                save_and_reload()
            except Exception as e:
                st.error(f"儲存失敗: {e}")

# --- Tab 4: 各項目變化曲線 (自由增減設定 + 每日漲跌) ---
with tab_curve:
    st.subheader("📉 各項目變化曲線與自由追蹤設定")

    with st.expander("⚙️ 追蹤項目設定（自由增減 / 一鍵匯入）", expanded=df_track.empty):
        col_btn1, _ = st.columns([1, 2])
        if col_btn1.button("🔄 一鍵匯入目前所有資產項目", width="stretch"):
            existing_keys = set()
            if not df_track.empty:
                for _, r in df_track.iterrows():
                    existing_keys.add((str(r["source_type"]).strip(), str(r["source_key"]).strip().upper()))

            to_add = []
            if not df_sb.empty:
                for _, r in df_sb.iterrows():
                    tk = str(r["ticker"]).strip().upper()
                    if tk and ("股票債券", tk) not in existing_keys:
                        label = f"{r['name']} ({tk})" if str(r["name"]).strip() else tk
                        to_add.append([label, "股票債券", tk, 0, "TRUE"])
                        existing_keys.add(("股票債券", tk))
            if not df_re.empty:
                for _, r in df_re.iterrows():
                    nm = str(r["name"]).strip()
                    if nm and ("房產淨值", nm.upper()) not in existing_keys:
                        to_add.append([f"{nm} (淨值)", "房產淨值", nm, 0, "TRUE"])
                        existing_keys.add(("房產淨值", nm.upper()))
            if not df_cash.empty:
                for _, r in df_cash.iterrows():
                    nm = str(r["name"]).strip()
                    if nm and ("現金", nm.upper()) not in existing_keys:
                        to_add.append([nm, "現金", nm, 0, "TRUE"])
                        existing_keys.add(("現金", nm.upper()))

            if to_add:
                ws_track.append_rows(to_add)
                save_and_reload(f"已匯入 {len(to_add)} 個追蹤項目！")
            else:
                st.info("目前所有資產項目都已經在追蹤名單內了！")

        st.markdown("---")
        with st.form("add_custom_track"):
            st.caption("➕ 手動新增追蹤項目（可連結現有資產，或選「自訂金額」追蹤儲蓄險、加密貨幣、負債等）")
            tc1, tc2, tc3, tc4 = st.columns(4)
            t_name = tc1.text_input("曲線顯示名稱", placeholder="例如 比特幣 或 儲蓄險")
            t_stype = tc2.selectbox("資料來源", ["自訂金額", "股票債券", "房產淨值", "房產市價", "現金"])
            t_skey = tc3.text_input("對應代碼/名稱 (自訂金額免填)", placeholder="例如 2330 或 台新Richart")
            t_val = tc4.number_input("自訂金額 (台幣)", value=0.0, step=1000.0, format="%.0f")
            if st.form_submit_button("新增到追蹤清單"):
                if t_name.strip():
                    ws_track.append_row([t_name.strip(), t_stype, t_skey.strip(), t_val, "TRUE"])
                    save_and_reload(f"已新增追蹤項目「{t_name.strip()}」！")
                else:
                    st.warning("請輸入顯示名稱")

        if not df_track.empty:
            st.write("📋 目前追蹤名單（可直接勾選啟用/停用、修改自訂金額或刪除列，改完記得按下方儲存）：")
            st.data_editor(
                df_track, key="ed_track", num_rows="dynamic", width="stretch",
                column_config={
                    "item_name": "曲線顯示名稱",
                    "source_type": st.column_config.SelectboxColumn("資料來源", options=["自訂金額", "股票債券", "房產淨值", "房產市價", "現金"]),
                    "source_key": "對應代碼/名稱",
                    "manual_value": st.column_config.NumberColumn("自訂金額(台幣)", format="$%d"),
                    "目前現值(台幣)": st.column_config.NumberColumn("目前自動計算現值", format="$%d", disabled=True),
                    "active": st.column_config.CheckboxColumn("啟用追蹤", default=True),
                    "_sheet_row": None
                },
                hide_index=True
            )
            c_save1, c_save2 = st.columns([1, 1])
            if c_save1.button("💾 儲存追蹤設定變更"):
                try:
                    apply_editor_changes(ws_track, df_track, st.session_state["ed_track"])
                    save_and_reload("追蹤設定已更新！")
                except Exception as e:
                    st.error(f"儲存失敗: {e}")
            if c_save2.button("📸 儲存設定後立即更新今日項目快照"):
                upsert_today_snapshots(force_update=True)
                save_and_reload("已更新今日所有項目快照！")

    if not df_item_hist.empty:
        df_ih = df_item_hist.copy()
        df_ih["date"] = pd.to_datetime(df_ih["date"], errors="coerce")
        df_ih["value_twd"] = pd.to_numeric(df_ih["value_twd"], errors="coerce").fillna(0.0)
        df_ih = df_ih.dropna(subset=["date"]).sort_values(["item_name", "date"])

        active_names = df_track[df_track["active"]]["item_name"].tolist() if not df_track.empty else []
        all_recorded_names = sorted(df_ih["item_name"].unique().tolist())
        default_sel = [n for n in active_names if n in all_recorded_names] or all_recorded_names

        ctrl1, ctrl2 = st.columns([2, 1])
        sel_items = ctrl1.multiselect("🎯 選擇要顯示在曲線上的項目（可自由增減勾選）", all_recorded_names, default=default_sel)
        chart_mode = ctrl2.radio("顯示模式", ["💰 金額走勢 (台幣)", "📊 相對變化率 (%)"], horizontal=True)

        if sel_items:
            df_plot = df_ih[df_ih["item_name"].isin(sel_items)].copy()
            if chart_mode == "📊 相對變化率 (%)":
                first_vals = df_plot.groupby("item_name")["value_twd"].transform("first")
                df_plot["plot_val"] = df_plot.apply(
                    lambda r: ((r["value_twd"] - first_vals.loc[r.name]) / abs(first_vals.loc[r.name]) * 100)
                    if first_vals.loc[r.name] != 0 else 0.0, axis=1
                )
                y_title = "累計變化率 (%)"
                y_fmt = ".1f"
            else:
                df_plot["plot_val"] = df_plot["value_twd"]
                y_title = "台幣金額 (TWD)"
                y_fmt = ".2s"

            fig_items = px.line(
                df_plot, x="date", y="plot_val", color="item_name", markers=True,
                labels={"date": "日期", "plot_val": y_title, "item_name": "項目"}
            )
            fig_items.update_layout(height=420, hovermode="x unified", yaxis=dict(tickformat=y_fmt), legend=dict(orientation="h", y=-0.2))
            st.plotly_chart(fig_items, width="stretch")

            summary_rows = []
            for iname, grp in df_plot.groupby("item_name"):
                grp = grp.sort_values("date")
                latest_v = float(grp["value_twd"].iloc[-1])
                prev_v = float(grp["value_twd"].iloc[-2]) if len(grp) >= 2 else latest_v
                first_v = float(grp["value_twd"].iloc[0])
                diff_prev = latest_v - prev_v
                pct_prev = (diff_prev / abs(prev_v) * 100) if prev_v != 0 else 0.0
                diff_total = latest_v - first_v
                pct_total = (diff_total / abs(first_v) * 100) if first_v != 0 else 0.0
                summary_rows.append({
                    "項目名稱": iname,
                    "最新金額": latest_v,
                    "每日漲跌": fmt_arrow_amt(diff_prev),
                    "日漲跌幅%": fmt_arrow_pct(pct_prev),
                    "期間總變化": fmt_arrow_amt(diff_total),
                    "期間變化率%": fmt_arrow_pct(pct_total),
                    "紀錄天數": len(grp)
                })
            st.subheader("📋 追蹤項目每日漲跌與期間變化")
            df_sum = pd.DataFrame(summary_rows)
            styled_sum = df_sum.style.map(style_change_text, subset=["每日漲跌", "日漲跌幅%", "期間總變化", "期間變化率%"])
            st.dataframe(
                styled_sum, width="stretch", hide_index=True,
                column_config={"最新金額": st.column_config.NumberColumn("最新金額", format="$%d")}
            )
        else:
            st.info("請至少選擇 1 個項目來繪製曲線。")
    else:
        st.info("💡 請先點擊上方「🔄 一鍵匯入目前所有資產項目」並點「📸 儲存設定後立即更新今日項目快照」，即可開始記錄每日曲線！")

# --- Tab 5: 每日總資產紀錄 ---
with tab_hist:
    st.subheader("📜 每日總資產快照紀錄")
    st.caption("每天首次開啟網頁（或由 GitHub Actions 每天 15:30 背景執行）會自動寫入當日紀錄。")
    if not df_hist.empty:
        df_h_disp = df_hist.sort_values("date", ascending=True).drop(columns=["_sheet_row"], errors="ignore").copy()
        df_h_disp["total_net_worth_num"] = pd.to_numeric(df_h_disp["total_net_worth"], errors="coerce").fillna(0)
        df_h_disp["diff"] = df_h_disp["total_net_worth_num"].diff().fillna(0)
        df_h_disp["prev"] = df_h_disp["total_net_worth_num"].shift(1).fillna(df_h_disp["total_net_worth_num"])
        df_h_disp["每日淨資產漲跌"] = df_h_disp["diff"].apply(fmt_arrow_amt)
        df_h_disp["日漲跌幅%"] = df_h_disp.apply(
            lambda r: fmt_arrow_pct((r["diff"] / abs(r["prev"]) * 100) if r["prev"] != 0 else 0.0), axis=1
        )
        df_h_disp = df_h_disp.drop(columns=["total_net_worth_num", "diff", "prev"]).sort_values("date", ascending=False)
        df_h_disp.columns = ["日期", "股票債券(TWD)", "房產淨值(TWD)", "房產市價(TWD)", "房貸負債(TWD)", "現金(TWD)", "總淨資產(TWD)", "美元匯率", "每日淨資產漲跌", "日漲跌幅%"]
        styled_h = df_h_disp.style.map(style_change_text, subset=["每日淨資產漲跌", "日漲跌幅%"])
        st.dataframe(styled_h, width="stretch", hide_index=True)
    else:
        st.info("目前尚未有歷史紀錄。")
