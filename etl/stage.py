"""Staging: llegeix els fitxers originals de data/raw i els carrega a
l'esquema stg en forma de taula (PAC2, apartat 7.1).

Només fa la «correspondència de camps»: unifica els noms que han canviat al
llarg de l'històric (PAC2, annex A, taula A.3). No calcula res.

Les taules de stg es buiden i es tornen a omplir a cada execució: com que
els fitxers originals es conserven, el staging sempre es pot reconstruir
(RNF4, RNF5).
"""
import csv
import json
from pathlib import Path

import config

RAW = config.RAW_DIR / "kamino"

RESERVE_COLS = [
    "reserve_address", "ts_utc", "symbol", "mint_address", "decimals", "status",
    "total_supply", "total_borrows", "deposit_tvl", "borrow_tvl", "available_liquidity",
    "supply_apy", "borrow_apy", "price_usd", "oracle_price_usd", "exchange_rate",
    "mint_total_supply", "accumulated_fees", "utilization_ratio_api", "ltv",
    "liquidation_threshold", "min_liquidation_bonus", "max_liquidation_bonus",
    "borrow_factor", "protocol_take_rate", "host_fixed_rate", "deposit_limit",
    "borrow_limit", "borrow_curve", "source_file",
]


def txt(v):
    """Valor de l'API com a text per a COPY (PostgreSQL fa la conversió)."""
    if v is None or v == "":
        return None
    return str(v)


def first(m, *keys):
    """Primer camp present: per als noms que han canviat amb el temps."""
    for k in keys:
        if m.get(k) is not None:
            return m[k]
    return None


def month_files(folder: Path):
    """Un fitxer per mes: el complet si existeix; si no, el parcial."""
    files = {}
    for f in sorted(folder.glob("*.json")):
        month = f.name.split(".")[0]
        if f.name.endswith(".partial.json") and month in files:
            continue
        files[month] = f
    return [files[k] for k in sorted(files)]


def reserve_rows():
    for folder in sorted((RAW / "reserve_history").iterdir()):
        if not folder.is_dir():
            continue
        address = folder.name.split("_", 1)[1]
        for f in month_files(folder):
            data = json.loads(f.read_text(encoding="utf-8"))
            for h in data.get("history", []):
                m = h["metrics"]
                yield [
                    address, h["timestamp"], m.get("symbol"), m.get("mintAddress"),
                    m.get("decimals"), m.get("status"),
                    txt(m.get("totalSupply")), txt(m.get("totalBorrows")),
                    txt(m.get("depositTvl")), txt(m.get("borrowTvl")),
                    txt(m.get("actualAvailableLiquidity")),
                    txt(m.get("supplyInterestAPY")), txt(m.get("borrowInterestAPY")),
                    txt(m.get("assetPriceUSD")), txt(m.get("assetOraclePriceUSD")),
                    txt(m.get("exchangeRate")), txt(m.get("mintTotalSupply")),
                    txt(m.get("accumulatedProtocolFees")),
                    txt(m.get("utilizationRatio")),
                    txt(first(m, "loanToValue", "loanToValuePct")),
                    txt(m.get("liquidationThreshold")),
                    txt(m.get("minLiquidationBonus")), txt(m.get("maxLiquidationBonus")),
                    txt(m.get("borrowFactor")), txt(m.get("protocolTakeRate")),
                    txt(m.get("hostFixedInterestRate") or 0),
                    txt(m.get("reserveDepositLimit")), txt(m.get("reserveBorrowLimit")),
                    json.dumps(m.get("borrowCurve")) if m.get("borrowCurve") is not None else None,
                    f"{folder.name}/{f.name}",
                ]


def market_rows():
    folder = RAW / "market_history" / config.MARKET
    for f in month_files(folder):
        for h in json.loads(f.read_text(encoding="utf-8")):
            m = h["metrics"]
            yield [h["market"], h["timestamp"], txt(m.get("depositTVL")),
                   txt(m.get("borrowTVL")), txt(m.get("obligations")), f.name]


def fred_rows():
    for serie in config.FRED_SERIES:
        files = sorted((config.RAW_DIR / "fred" / serie).glob("*.csv"))
        if not files:
            continue
        latest = files[-1]   # cada descàrrega conté tota la sèrie
        with latest.open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                yield [serie, row["observation_date"], txt(row.get(serie)), latest.name]


def market_list_rows():
    latest = sorted((RAW / "markets").glob("*.json"))[-1]
    for m in json.loads(latest.read_text(encoding="utf-8")):
        yield [m["lendingMarket"], m.get("name"), m.get("description"),
               m.get("isPrimary"), latest.name]


def copy(conn, table, cols, rows):
    """Carrega files amb COPY (molt més ràpid que INSERT fila a fila)."""
    n = 0
    with conn.cursor() as cur:
        cur.execute(f"TRUNCATE {table}")
        with cur.copy(f"COPY {table} ({', '.join(cols)}) FROM STDIN") as cp:
            for r in rows:
                cp.write_row(r)
                n += 1
    return n


def run(conn):
    """Omple totes les taules de stg. Retorna el nombre de files per taula."""
    counts = {}
    # Els registres duplicats (mateixa reserva i hora en dos fitxers) es
    # descarten: s'agafa el darrer. Es fa en una taula temporal.
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE tmp_rm (LIKE stg.reserve_metrics) ON COMMIT DROP")
        with cur.copy(f"COPY tmp_rm ({', '.join(RESERVE_COLS)}) FROM STDIN") as cp:
            for r in reserve_rows():
                cp.write_row(r)
        cur.execute("TRUNCATE stg.reserve_metrics")
        cur.execute("""
            INSERT INTO stg.reserve_metrics
            SELECT DISTINCT ON (reserve_address, ts_utc) *
            FROM tmp_rm ORDER BY reserve_address, ts_utc, source_file DESC""")
        counts["stg.reserve_metrics"] = cur.rowcount

        cur.execute("CREATE TEMP TABLE tmp_mm (LIKE stg.market_metrics) ON COMMIT DROP")
        with cur.copy("COPY tmp_mm (market_address, ts_utc, deposit_tvl, borrow_tvl, "
                      "obligations, source_file) FROM STDIN") as cp:
            for r in market_rows():
                cp.write_row(r)
        cur.execute("TRUNCATE stg.market_metrics")
        cur.execute("""
            INSERT INTO stg.market_metrics
            SELECT DISTINCT ON (market_address, ts_utc) *
            FROM tmp_mm ORDER BY market_address, ts_utc, source_file DESC""")
        counts["stg.market_metrics"] = cur.rowcount

    counts["stg.fred"] = copy(conn, "stg.fred",
                              ["serie", "obs_date", "value", "source_file"], fred_rows())
    counts["stg.markets"] = copy(conn, "stg.markets",
                                 ["market_address", "name", "description", "is_primary",
                                  "source_file"], market_list_rows())
    conn.commit()
    return counts
