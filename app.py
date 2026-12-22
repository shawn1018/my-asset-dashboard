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
# 1. Google Sheets 連線與自動建表
# ==========================================
@st.cache_resource(ttl=1800)
def init_connection():
    try:
        if "google_key" not in st.secrets:
            st.error("找不到 google_key，請確認 Streamlit Secrets 設定。")
            return None, None, None, None

        raw_key = st.secrets["google_key"]
        key_dict = json.loads(raw_key) if isinstance(raw_key, str) else dict(raw_key)
        client = gspread.service_account_from_dict(key_dict)

        sheet_id = st.secrets.get("sheet_id", "").strip()
        sh = client.open_by_key(sheet_id) if sheet_id else client.open("Asset_Database")

        sheets_spec = {
            "Stocks_Bonds": (1000, ["ticker", "name", "asset_type", "currency", "shares", "avg_cost", "manual_price", "note"]),
            "Real_Estate":  (100,  ["name", "market_value", "mortgage", "purchase_cost", "note"]),
            "Cash":         (200,  ["name", "currency", "amount", "note"]),
            "History":      (2000, ["date", "stocks_bonds_twd", "real_estate_net_twd", "real_estate_gross_twd", "mortgage_twd", "cash_twd", "total_net_worth", "usd_twd"]),
        }

        ws_dict = {}
        for title, (rows, headers) in sheets_spec.items():
            try:
                ws = sh.worksheet(title)
            except gspread.WorksheetNotFound:
                ws = sh.add_worksheet(title=title, rows=rows, cols=len(headers) + 2)
                ws.append_row(headers)
            ws_dict[title] = ws

        return ws_dict["Stocks_Bonds"], ws_dict["Real_Estate"], ws_dict["Cash"], ws_dict["History"]

    except Exception as e:
        err_name = type(e).__name__
        if err_name == "SpreadsheetNotFound":
            st.error("❌ 找不到試算表：請確認 Google 試算表已「共用」給服務帳號 Email，且 Secrets 已設定正確的 sheet_id。")
        else:
            st.error(f"❌ 連線失敗 ({err_name}): {e}")
        return None, None, None, None

ws_sb, ws_re, ws_cash, ws_hist = init_connection()
if not ws_sb:
    st.cache_resource.clear()
    st.stop()

# ==========================================
# 2. 自動抓取股價與匯率 (Yahoo Finance)
# ==========================================
DEFAULT_FX = {"TWD": 1.0, "USD": 32.5, "JPY": 0.21, "EUR": 34.5, "HKD": 4.15, "CNY": 4.45}

@st.cache_data(ttl=1800)  # 每 30 分鐘快取一次報價
def fetch_fx_rates():
    fx = DEFAULT_FX.copy()
    pairs = {"USD": "TWD=X", "JPY": "JPYTWD=X", "EUR": "EURTWD=X", "HKD": "HKDTWD=X", "CNY": "CNYTWD=X"}
    live_ok = False
    for cur, sym in pairs.items():
        try:
            hist = yf.Ticker(sym).history(period="5d")
            if not hist.empty:
                val = float(hist["Close"].dropna().iloc[-1])
                if val > 0:
                    fx[cur] = val
                    if cur == "USD":
                        live_ok = True
        except Exception:
            pass
    return fx, live_ok

@st.cache_data(ttl=1800)
def fetch_stock_price(raw_ticker: str):
    t = str(raw_ticker).strip().upper()
    if not t:
        return 0.0, t

    # 若輸入純台股代碼（例如 2330 或 00679B），自動嘗試 .TW 與 .TWO
    candidates = [t]
    if "." not in t and "=" not in t and "-" not in t and t[0].isdigit():
        candidates = [f"{t}.TW", f"{t}.TWO"]

    for sym in candidates:
        try:
            hist = yf.Ticker(sym).history(period="5d")
            if not hist.empty:
                closes = hist["Close"].dropna()
                if not closes.empty:
                    return float(closes.iloc[-1]), sym
        except Exception:
            continue
    return 0.0, t

# ==========================================
# 3. 讀取 Google Sheets 資料
# ==========================================
@st.cache_data(ttl=60)
def load_all_data(_ws_sb, _ws_re, _ws_cash, _ws_hist):
    def read_sheet(ws, cols):
        raw = ws.get_all_values()
        if len(raw) > 1:
            clean = [(r + [""] * len(cols))[:len(cols)] for r in raw[1:]]
            df = pd.DataFrame(clean, columns=cols)
        else:
            df = pd.DataFrame(columns=cols)
        df["_sheet_row"] = range(2, len(df) + 2)
        return df

    df_sb = read_sheet(_ws_sb, ["ticker", "name", "asset_type", "currency", "shares", "avg_cost", "manual_price", "note"])
    df_re = read_sheet(_ws_re, ["name", "market_value", "mortgage", "purchase_cost", "note"])
    df_cash = read_sheet(_ws_cash, ["name", "currency", "amount", "note"])
    df_hist = read_sheet(_ws_hist, ["date", "stocks_bonds_twd", "real_estate_net_twd", "real_estate_gross_twd", "mortgage_twd", "cash_twd", "total_net_worth", "usd_twd"])
    return df_sb, df_re, df_cash, df_hist

df_sb, df_re, df_cash, df_hist = load_all_data(ws_sb, ws_re, ws_cash, ws_hist)
fx_rates, fx_live = fetch_fx_rates()

# 數值欄位清洗與計算
# --- A. 股票債券 ---
sb_total_twd = 0.0
sb_cost_twd = 0.0
if not df_sb.empty:
    for col in ["shares", "avg_cost", "manual_price"]:
        df_sb[col] = pd.to_numeric(df_sb[col], errors="coerce").fillna(0.0)
    df_sb["currency"] = df_sb["currency"].replace("", "TWD")

    prices = []
    matched_syms = []
    for _, row in df_sb.iterrows():
        if row["manual_price"] > 0:
            prices.append(float(row["manual_price"]))
            matched_syms.append(row["ticker"])
        else:
            p, sym = fetch_stock_price(row["ticker"])
            prices.append(p)
            matched_syms.append(sym)

    df_sb["現價(原幣)"] = prices
    df_sb["報價代碼"] = matched_syms
    df_sb["匯率"] = df_sb["currency"].map(fx_rates).fillna(1.0)
    df_sb["現值(台幣)"] = df_sb["shares"] * df_sb["現價(原幣)"] * df_sb["匯率"]
    df_sb["成本(台幣)"] = df_sb["shares"] * df_sb["avg_cost"] * df_sb["匯率"]
    df_sb["未實現損益"] = df_sb.apply(
        lambda r: (r["現值(台幣)"] - r["成本(台幣)"]) if r["avg_cost"] > 0 else 0.0, axis=1
    )
    df_sb["報酬率%"] = df_sb.apply(
        lambda r: (r["未實現損益"] / r["成本(台幣)"] * 100) if r["成本(台幣)"] > 0 else 0.0, axis=1
    )
    sb_total_twd = float(df_sb["現值(台幣)"].sum())
    sb_cost_twd = float(df_sb.loc[df_sb["avg_cost"] > 0, "成本(台幣)"].sum())

# --- B. 房產 ---
re_gross_twd = 0.0
re_mortgage_twd = 0.0
re_net_twd = 0.0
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

# --- C. 現金 ---
cash_total_twd = 0.0
if not df_cash.empty:
    df_cash["amount"] = pd.to_numeric(df_cash["amount"], errors="coerce").fillna(0.0)
    df_cash["currency"] = df_cash["currency"].replace("", "TWD")
    df_cash["匯率"] = df_cash["currency"].map(fx_rates).fillna(1.0)
    df_cash["折合台幣"] = df_cash["amount"] * df_cash["匯率"]
    cash_total_twd = float(df_cash["折合台幣"].sum())

# --- 總淨資產與總資產 ---
total_net_worth = sb_total_twd + re_net_twd + cash_total_twd
total_gross_assets = sb_total_twd + re_gross_twd + cash_total_twd

# ==========================================
# 4. 自動寫入今日資產快照 (每天記錄一次)
# ==========================================
today_str = get_tw_now().strftime("%Y-%m-%d")

def upsert_today_snapshot(force_update=False):
    global df_hist
    row_vals = [
        today_str,
        round(sb_total_twd),
        round(re_net_twd),
        round(re_gross_twd),
        round(re_mortgage_twd),
        round(cash_total_twd),
        round(total_net_worth),
        round(fx_rates["USD"], 3),
    ]
    existing_dates = df_hist["date"].tolist() if not df_hist.empty else []
    if today_str in existing_dates:
        if force_update:
            idx = existing_dates.index(today_str)
            r_row = int(df_hist.iloc[idx]["_sheet_row"])
            for col_i, val in enumerate(row_vals, start=1):
                ws_hist.update_cell(r_row, col_i, val)
            st.cache_data.clear()
            return True
        return False
    else:
        if total_gross_assets > 0:
            ws_hist.append_row(row_vals)
            new_row_dict = dict(zip(
                ["date", "stocks_bonds_twd", "real_estate_net_twd", "real_estate_gross_twd", "mortgage_twd", "cash_twd", "total_net_worth", "usd_twd"],
                row_vals
            ))
            new_row_dict["_sheet_row"] = len(df_hist) + 2
            df_hist = pd.concat([df_hist, pd.DataFrame([new_row_dict])], ignore_index=True)
            st.cache_data.clear()
            return True
    return False

upsert_today_snapshot(force_update=False)

# ==========================================
# 5. 工具函式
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
        for idx_s, c_dict in editor_state["edited_rows"].items():
            idx = int(idx_s)
            r_row = int(df_source.iloc[idx]["_sheet_row"])
            for cn, v in c_dict.items():
                if cn in col_map:
                    clean_v = "" if pd.isna(v) else v
                    ws.update_cell(r_row, col_map[cn], clean_v)

# ==========================================
# 6. 側邊欄與頂部 KPI 看板
# ==========================================
with st.sidebar:
    st.header("⚙️ 即時報價與操作")
    st.caption(f"台灣時間：{get_tw_now().strftime('%Y-%m-%d %H:%M')}")
    st.metric("美元匯率 (USD/TWD)", f"{fx_rates['USD']:.2f}", help="即時抓取自 Yahoo Finance" if fx_live else "使用預設匯率")
    if st.button("🔄 強制抓取最新股價與匯率", width="stretch"):
        fetch_fx_rates.clear()
        fetch_stock_price.clear()
        st.cache_data.clear()
        st.rerun()
    if st.button("📸 更新今日資產快照", width="stretch"):
        upsert_today_snapshot(force_update=True)
        save_and_reload("今日快照已更新！")

    st.divider()
    view_mode = st.radio("房產計算口徑", ["淨資產 (扣房貸)", "總資產 (未扣房貸)"])

re_display_val = re_net_twd if view_mode == "淨資產 (扣房貸)" else re_gross_twd
main_total_val = sb_total_twd + re_display_val + cash_total_twd

st.title("💎 個人總資產中控台")
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("💎 總淨資產" if view_mode == "淨資產 (扣房貸)" else "🏦 總資產規模", fmt_twd(main_total_val), f"負債 {fmt_twd(re_mortgage_twd)}" if re_mortgage_twd > 0 else None, delta_color="inverse")
sb_roi = ((sb_total_twd - sb_cost_twd) / sb_cost_twd * 100) if sb_cost_twd > 0 else 0
c2.metric("📈 股票債券", fmt_twd(sb_total_twd), f"{sb_roi:+.1f}% (有填成本者)" if sb_cost_twd > 0 else None)
c3.metric("🏠 房產淨值" if view_mode == "淨資產 (扣房貸)" else "🏠 房產總市價", fmt_twd(re_display_val), f"市價 {fmt_twd(re_gross_twd)}" if view_mode == "淨資產 (扣房貸)" and re_gross_twd > 0 else None)
c4.metric("💵 現金水位", fmt_twd(cash_total_twd))
pct_liquid = ((sb_total_twd + cash_total_twd) / total_gross_assets * 100) if total_gross_assets > 0 else 0
c5.metric("💧 流動資產佔比", f"{pct_liquid:.1f}%", "股票債券+現金")

st.divider()

# ==========================================
# 7. 全景視覺化圖表 (資產配置 + 成長曲線)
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
            pie_df, names="類別", values="金額", hole=0.45,
            color="類別",
            color_discrete_map={
                "📈 股票債券": "#636EFA",
                "🏠 房產(淨值)": "#00CC96",
                "🏠 房產(市價)": "#00CC96",
                "💵 現金": "#FFA15A"
            }
        )
        fig_pie.update_traces(textposition="inside", textinfo="percent+label")
        fig_pie.update_layout(height=360, showlegend=False, margin=dict(t=20, b=20, l=10, r=10))
        st.plotly_chart(fig_pie, width="stretch")
    else:
        st.info("💡 請先到下方分頁新增資產資料")

with g2:
    st.subheader("📈 資產歷史成長走勢")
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
            st.info("尚無有效的歷史快照資料")
    else:
        st.info("💡 新增資產後，系統每天會自動在此紀錄資產走勢")

# ==========================================
# 8. 四大管理分頁
# ==========================================
tab_sb, tab_re, tab_cash, tab_hist = st.tabs(["📈 股票債券", "🏠 房產管理", "💵 現金管理", "📜 每日資產紀錄"])

# --- Tab 1: 股票債券 ---
with tab_sb:
    with st.expander("➕ 新增股票 / 債券 / ETF"):
        st.caption("💡 代碼輸入提示：台股可直接打 `2330`、`0050`、`00679B`（會自動抓上市/上櫃）；美股與美債 ETF 直接打 `NVDA`、`VTI`、`TLT`、`SGOV`。")
        with st.form("add_sb"):
            c1, c2, c3, c4 = st.columns(4)
            s_tick = c1.text_input("代碼 (必填)", placeholder="例如 2330 或 VTI")
            s_name = c2.text_input("名稱", placeholder="例如 台積電")
            s_type = c3.selectbox("細分類", ["股票", "債券", "ETF", "基金/其他"])
            s_cur = c4.selectbox("計價幣別", ["TWD", "USD"])
            c5, c6, c7, c8 = st.columns(4)
            s_shares = c5.number_input("持有股數", min_value=0.0, format="%.4f")
            s_cost = c6.number_input("平均成本單價 (原幣, 選填)", min_value=0.0, format="%.2f")
            s_man = c7.number_input("手動單價 (抓不到報價才填, 0=自動)", min_value=0.0, format="%.2f")
            s_note = c8.text_input("備註", placeholder="例如 國泰證券")
            if st.form_submit_button("寫入雲端"):
                if s_tick.strip():
                    ws_sb.append_row([s_tick.strip().upper(), s_name.strip(), s_type, s_cur, s_shares, s_cost, s_man, s_note])
                    save_and_reload("已新增標的！")
                else:
                    st.warning("請輸入代碼")

    if not df_sb.empty:
        # 股票 vs 債券 內部佔比
        sub_grp = df_sb.groupby("asset_type")["現值(台幣)"].sum().reset_index()
        cols_sub = st.columns(len(sub_grp))
        for idx, r in sub_grp.iterrows():
            cols_sub[idx].metric(f"🔹 {r['asset_type']} 總值", fmt_twd(r["現值(台幣)"]))

        missing_tickers = df_sb[(df_sb["現價(原幣)"] == 0) & (df_sb["manual_price"] == 0)]["ticker"].tolist()
        if missing_tickers:
            st.warning(f"⚠️ 以下代碼暫時抓不到 Yahoo 報價（可確認代碼或填寫「手動單價」）：{', '.join(missing_tickers)}")

        st.data_editor(
            df_sb, key="ed_sb", num_rows="dynamic", width="stretch",
            column_config={
                "ticker": "代碼",
                "name": "名稱",
                "asset_type": st.column_config.SelectboxColumn("分類", options=["股票", "債券", "ETF", "基金/其他"]),
                "currency": st.column_config.SelectboxColumn("幣別", options=["TWD", "USD"]),
                "shares": st.column_config.NumberColumn("股數", format="%.4f"),
                "avg_cost": st.column_config.NumberColumn("成本單價", format="%.2f"),
                "manual_price": st.column_config.NumberColumn("手動價(0=自動)", format="%.2f"),
                "現價(原幣)": st.column_config.NumberColumn("最新市價", format="%.2f", disabled=True),
                "現值(台幣)": st.column_config.NumberColumn("台幣現值", format="$%d", disabled=True),
                "未實現損益": st.column_config.NumberColumn("未實現損益", format="$%d", disabled=True),
                "報酬率%": st.column_config.NumberColumn("報酬率%", format="%.1f%%", disabled=True),
                "報價代碼": None, "匯率": None, "成本(台幣)": None, "_sheet_row": None
            },
            hide_index=True
        )
        if st.button("💾 儲存股票債券變更"):
            try:
                apply_editor_changes(ws_sb, df_sb, st.session_state["ed_sb"])
                save_and_reload()
            except Exception as e:
                st.error(f"儲存失敗: {e}")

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
                "note": "備註",
                "_sheet_row": None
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
                "note": "備註",
                "_sheet_row": None
            },
            hide_index=True
        )
        if st.button("💾 儲存現金變更"):
            try:
                apply_editor_changes(ws_cash, df_cash, st.session_state["ed_cash"])
                save_and_reload()
            except Exception as e:
                st.error(f"儲存失敗: {e}")

# --- Tab 4: 每日資產紀錄 ---
with tab_hist:
    st.subheader("📜 每日資產快照紀錄")
    st.caption("每天首次開啟網頁時會自動新增當日紀錄；若當天有調整持股或房貸，可點左側欄「📸 更新今日資產快照」覆蓋今天最新數字。")
    if not df_hist.empty:
        df_h_disp = df_hist.sort_values("date", ascending=False).drop(columns=["_sheet_row"], errors="ignore")
        df_h_disp.columns = ["日期", "股票債券(TWD)", "房產淨值(TWD)", "房產市價(TWD)", "房貸負債(TWD)", "現金(TWD)", "總淨資產(TWD)", "美元匯率"]
        st.dataframe(df_h_disp, width="stretch", hide_index=True)
    else:
        st.info("目前尚未有歷史紀錄。")
