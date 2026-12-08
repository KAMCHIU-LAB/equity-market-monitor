"""
多数据源获取模块
================
根据股票代码自动选择数据源：
- 美股 (.SS/.SZ/.HK 之外的) → yfinance
- A股 (.SS 上海 / .SZ 深圳) → akshare
- 港股 (.HK) → akshare
"""

import pandas as pd
import time
import random
import sys
from datetime import datetime, timedelta


BAR_FIELDS = ["open", "high", "low", "close", "volume"]


def detect_market(symbol: str) -> str:
    """
    根据代码后缀判断市场。

    返回: "us" | "cn" | "hk"
    """
    upper = symbol.upper()
    if upper.endswith(".SS"):
        return "cn"  # 上海A股
    elif upper.endswith(".SZ"):
        return "cn"  # 深圳A股
    elif upper.endswith(".HK"):
        return "hk"  # 港股
    else:
        return "us"  # 美股（默认）


def _fetch_yfinance(symbol: str, period: str = "6mo") -> pd.DataFrame:
    """yfinance 获取美股数据（延迟导入）"""
    try:
        import yfinance as yf
        from yfinance.exceptions import YFRateLimitError
    except ImportError:
        raise ImportError("yfinance 未安装。美股数据需要 yfinance。\n安装: pip install yfinance")

    ticker = yf.Ticker(symbol)
    for attempt in range(3):
        try:
            df = ticker.history(period=period, interval="1d", keepna=True, auto_adjust=True)
            break
        except YFRateLimitError:
            delay = 15 * (2 ** attempt) + random.uniform(0, 5)
            print(f"  ⚠️ Yahoo限流，{delay:.0f}秒后重试({attempt+1}/3)...")
            time.sleep(delay)
    else:
        raise RuntimeError("yfinance 限流，请等15分钟后再试")

    if df.empty:
        raise ValueError(f"{symbol}: yfinance 返回空数据")

    # The validator needs every provider row and its original session timestamp.
    return df.rename(columns=str.lower).filter(items=BAR_FIELDS)


def _fetch_akshare(symbol: str, market: str, lookback_days: int = 180) -> pd.DataFrame:
    """akshare 获取 A 股/港股 K 线数据 —— 用子进程隔离代理"""
    import subprocess, json, os

    code = symbol.upper().replace(".SS", "").replace(".SZ", "").replace(".HK", "")
    if market == "hk":
        code = code.zfill(5)
    today = datetime.now().date()
    start = (today - timedelta(days=lookback_days)).strftime("%Y%m%d")
    end = today.strftime("%Y%m%d")
    adjust = "qfq"
    market_type = "cn" if market == "cn" else "hk"
    _exch = "sh" if ".SS" in symbol.upper() else ("sz" if ".SZ" in symbol.upper() else "")

    script = f'''
import os, sys, json, warnings
warnings.filterwarnings("ignore")
for k in list(os.environ.keys()):
    if "proxy" in k.lower(): os.environ.pop(k, None)
os.environ["NO_PROXY"]="*"
os.environ["no_proxy"]="*"
import akshare as ak
import pandas as pd

code = sys.argv[1]
start = "{start}"
end = "{end}"
market_type = "{market_type}"

df = None
# Try primary: eastmoney API
_fn = ak.stock_zh_a_hist if market_type=="cn" else ak.stock_hk_hist
for _ in range(2):
    try:
        df = _fn(symbol=code, period="daily", start_date=start, end_date=end, adjust="{adjust}")
        if df is not None and not df.empty: break
    except Exception: pass
# Fallback: sina API for CN
_ex="{_exch}"
if (df is None or df.empty) and market_type=="cn" and _ex:
    try:
        df=ak.stock_zh_a_daily(symbol=_ex+code,adjust="{adjust}")
        if df is not None and not df.empty:
            df["date"]=pd.to_datetime(df["date"])
            df=df[df["date"]>=pd.Timestamp(start)].copy()
    except Exception: pass
# Fallback: sina API for HK
if (df is None or df.empty) and market_type=="hk":
    try:
        df=ak.stock_hk_daily(symbol=code,adjust="{adjust}")
        if df is not None and not df.empty:
            df["date"]=pd.to_datetime(df["date"])
            df=df[df["date"]>=pd.Timestamp(start)].copy()
    except Exception: pass

if df is None or df.empty:
    print(json.dumps({{"error": "empty"}}))
else:
    # 标准化列名
    df.rename(columns={{"日期":"date","开盘":"open","收盘":"close","最高":"high","最低":"low","成交量":"volume"}}, inplace=True)
    if "date" in df:
        df["date"] = df["date"].astype(str)
    print(df.filter(items={["date", *BAR_FIELDS]!r}).to_json(orient="records"))
'''

    try:
        result = subprocess.run(
            [sys.executable, "-c", script, code],
            capture_output=True, text=True, timeout=60,
            env={k:v for k,v in os.environ.items() if "proxy" not in k.lower()}
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{symbol}: akshare 数据获取超时(60s)，请检查网络")
    except FileNotFoundError:
        raise RuntimeError(f"找不到 Python 解释器: {sys.executable}")

    if result.returncode != 0:
        stderr = result.stderr.strip()
        if "ProxyError" in stderr or "proxy" in stderr.lower():
            raise RuntimeError(
                f"{symbol}: 代理拦截了国内数据源。请在代理软件中添加规则:\n"
                f"  DOMAIN-SUFFIX,eastmoney.com,DIRECT\n"
                f"  DOMAIN-SUFFIX,sina.com.cn,DIRECT\n"
                f"  或关闭代理后重试。\n  原始错误: {stderr[:200]}"
            )
        raise RuntimeError(f"{symbol}: akshare 数据获取失败: {stderr[:200]}")

    try:
        data = json.loads(result.stdout.strip())
    except json.JSONDecodeError:
        raise RuntimeError(f"{symbol}: 数据解析失败")

    if isinstance(data, dict) and "error" in data:
        raise RuntimeError(f"{symbol}: {data['error']}")

    df = pd.DataFrame(data)
    if df.empty:
        raise RuntimeError(f"{symbol}: 数据为空")

    if "date" in df:
        df = df.set_index("date")
        try:
            df.index = pd.to_datetime(df.index, format="mixed")
        except (TypeError, ValueError):
            # Keep malformed dates so quality checks can identify the failure.
            pass
    return df.filter(items=BAR_FIELDS)


def fetch_stock_data_multi(symbol: str, period: str = "6mo") -> pd.DataFrame:
    """
    统一入口：根据代码后缀自动选数据源。

    示例:
        fetch_stock_data_multi("MSFT")       → yfinance
        fetch_stock_data_multi("600519.SS")  → akshare (茅台)
        fetch_stock_data_multi("00700.HK")   → akshare (腾讯)
    """
    market = detect_market(symbol)

    lookback_days = {
        "1mo": 30, "3mo": 90, "6mo": 180, "1y": 365, "2y": 730, "5y": 1825,
    }.get(period, 180)

    if market == "us":
        df = _fetch_yfinance(symbol, period)
        source = "yfinance"
    else:
        df = _fetch_akshare(symbol, market, lookback_days)
        source = "akshare"

    if df.empty:
        raise ValueError(f"{symbol}: 无有效数据")

    print(f"  {symbol} [{source}] 收到 {len(df)} 行日线，待校验")

    return df
