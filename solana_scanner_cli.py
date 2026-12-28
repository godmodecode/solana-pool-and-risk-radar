"""Compare trailing pool fees or inspect one public Solana mint. Read only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPException
import json
import math
import re
from urllib.request import Request, urlopen

SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
NAMES = {SOL: "SOL", USDC: "USDC",
         "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT"}
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
POOLS = "https://dlmm.datapi.meteora.ag/pools?page=1&page_size=60"
YIELDS = "https://yields.llama.fi/pools"
JITO = "https://kobe.mainnet.jito.network/api/v1/stake_pool_stats"
RUG = "https://api.rugcheck.xyz/v1/tokens/"
DEX = "https://api.dexscreener.com/latest/dex/tokens/"


def valid_key(text):
    if not isinstance(text, str) or not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", text):
        return False
    value = 0
    for char in text:
        value = 58 * value + ALPHABET.index(char)
    return len(text) - len(text.lstrip("1")) + (value.bit_length() + 7) // 8 == 32


def compact(key):
    return key[:4] + "…" + key[-4:]


def number(value):
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def rows(data):
    if isinstance(data, list):
        yield from (v for v in data if isinstance(v, dict))


def field(data, key):
    return data.get(key) if isinstance(data, dict) else None


def fetch(url):
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "AfterdarkRadar/1.0"})
    limit = 24_000_000 if url == YIELDS else 4_000_000
    with urlopen(req, timeout=12) as res:
        raw = res.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Response too large")
    return json.loads(raw)


def sources(urls, get):
    def read(url):
        try:
            data = get(url)
            return data if isinstance(data, dict) else {}
        except (HTTPException, OSError, ValueError, RecursionError):
            return {}

    with ThreadPoolExecutor(max_workers=len(urls)) as workers:
        return list(workers.map(read, urls))


def ranked_pools(data):
    """Rank the eligible sample independently of provider tickers."""
    eligible = {}
    for row in rows(data.get("data")):
        key = row.get("address")
        if row.get("is_blacklisted") is not False or not valid_key(key) or key in eligible:
            continue
        mints = [field(row.get(k), "address") for k in ("token_x", "token_y")]
        if not all(map(valid_key, mints)) or mints[0] == mints[1]:
            continue
        tvl = number(row.get("tvl"))
        vol = number(field(row.get("volume"), "24h"))
        fees = number(field(row.get("fees"), "24h"))
        if (tvl or 0) < 75000 or (vol or 0) < 250000 or (fees or 0) <= 0:
            continue
        sol_usdc = set(mints) == {SOL, USDC}
        label = "SOL-USDC" if sol_usdc else "-".join(NAMES.get(m, compact(m)) for m in mints)
        eligible[key] = (fees / tvl * 100, label, tvl, vol, key)
    ranked = sorted(eligible.values(), key=lambda r: (-r[0], r[4]))
    anchor = next((r for r in ranked if r[1] == "SOL-USDC" and r[2] >= 100000), None)
    return anchor, [r for r in ranked if r != anchor][:3]


def pool_line(row):
    ratio, pair, tvl, volume, key = row
    return (f"{pair} [{compact(key)}]  {ratio:.3f}% fees/TVL"
            f"  TVL ${tvl:,.0f}  volume ${volume:,.0f}")


def pools(get=fetch):
    feed, yields, staking = sources([POOLS, YIELDS, JITO], get)
    anchor, hot = ranked_pools(feed)
    lines = ["Meteora DLMM | trailing 24h fees / current TVL",
             "Anchor  " + (pool_line(anchor) if anchor else "SOL-USDC unavailable"),
             "High velocity | other eligible pools"]
    lines.extend(pool_line(row) for row in hot)
    if not hot:
        lines.append("No matching data")
    vaults = []
    for row in rows(yields.get("data")):
        if row.get("chain") != "Solana" or row.get("project") != "neutral-trade":
            continue
        tvl, apy = number(row.get("tvlUsd")), number(row.get("apy"))
        if (tvl or 0) >= 150000 and apy is not None:
            pool_id = row.get("pool")
            tag = compact(pool_id) if isinstance(pool_id, str) and re.fullmatch(
                r"[a-fA-F0-9]{8}-(?:[a-fA-F0-9]{4}-){3}[a-fA-F0-9]{12}", pool_id
            ) else "vault"
            vaults.append((apy, tvl, tag))
    lines.append("Neutral Trade | historical APY via DefiLlama")
    for apy, tvl, tag in sorted(vaults, reverse=True)[:3]:
        lines.append(f"  [{tag}] {apy:.2f}% APY  TVL ${tvl:,.0f}")
    if not vaults:
        lines.append("Unavailable")
    samples = [(r.get("date"), number(r.get("data"))) for r in rows(staking.get("apy"))]
    latest = max(((d, v) for d, v in samples if v is not None and isinstance(d, str)
                  and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T[\d:.]+Z)?", d)), default=None)
    lines.append("JitoSOL | " + (f"{latest[1]*100:.2f}% APY on {latest[0][: 10]}" if latest else "unavailable"))
    lines.append("Fee ratios describe the whole pool. Historical APYs can change.")
    return lines, bool(anchor or hot or vaults or latest)


def market_pair(data, mint):
    choices = []
    for pair in rows(data.get("pairs")):
        if pair.get("chainId") != "solana":
            continue
        base = field(pair.get("baseToken"), "address")
        quote = field(pair.get("quoteToken"), "address")
        cash = number(field(pair.get("liquidity"), "usd"))
        if mint not in (base, quote) or cash is None or cash <= 0:
            continue
        price = number(pair.get("priceUsd"))
        if base != mint:
            rate = number(pair.get("priceNative"))
            price = price / rate if price and rate and rate > 0 else None
        volume = number(field(pair.get("volume"), "h24"))
        choices.append((cash, price, volume))
    return max(choices, key=lambda v: v[0], default=None)


def scan(mint, get=fetch):
    if not valid_key(mint):
        raise ValueError("Expected a public 32-byte Solana mint in base58")
    rug, dex = sources([RUG + mint + "/report/summary", DEX + mint], get)
    lines = ["Solana mint X-Ray | " + NAMES.get(mint, compact(mint))]
    pair = market_pair(dex, mint)
    if pair:
        depth, price, vol = pair
        lines.append(f"DexScreener | deepest reported pair liquidity ${depth:,.0f}")
        lines.append(f"Price USD {price:.8g}" if price and price > 0 else "Price unavailable")
        lines.append(f"24h volume USD {vol:,.0f}" if vol is not None and vol >= 0 else "Volume unavailable")
    else:
        lines.append("DexScreener | unavailable")
    score = number(rug.get("score_normalised"))
    if score is not None and 0 <= score <= 100:
        lines.append(f"RugCheck | normalized score {score:g}/100")
    else:
        raw = number(rug.get("score"))
        lines.append("RugCheck | " + (f"raw score {raw:g}" if raw is not None else "score unavailable"))
    locked = number(rug.get("lpLockedPct"))
    if locked is not None and 0 <= locked <= 100:
        lines.append(f"Reported LP locked {locked:.2f}%")
    for key, name in [("mintAuthority", "Mint authority"), ("freezeAuthority", "Freeze authority")]:
        state = "unreported"
        if key in rug:
            if rug[key] is None:
                state = "disabled"
            elif valid_key(rug[key]):
                state = "enabled"
        lines.append(f"{name} | {state}")
    risks = rug.get("risks")
    if isinstance(risks, list):
        categories = {"holder": "holder concentration", "freeze": "freeze authority",
                      "mint authority": "mint authority", "liquidity": "liquidity",
                      "insider": "insiders", "mutable": "mutable metadata"}
        flagged = {label for r in rows(risks) for key, label in categories.items()
                   if key in str(r.get("name", "")).lower()}
        lines.append(f"Reported flags {len(risks)}" + (" | " + ", ".join(sorted(flagged)) if flagged else ""))
    else:
        lines.append("Flags unavailable")
    lines.append("Missing data or zero flags cannot establish safety.")
    return lines, bool(pair or isinstance(risks, list) or score is not None or number(rug.get("score")) is not None)


def main():
    parser = argparse.ArgumentParser(prog="solana_scanner_cli.py", description=__doc__)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--pools", action="store_true", help="compare public DLMM pools and yields")
    options.add_argument("--scan", metavar="MINT", help="inspect a public token mint only")
    args = parser.parse_args()
    if args.scan is not None and not valid_key(args.scan):
        parser.error("Expected a public 32-byte Solana mint in base58")
    lines, ok = pools() if args.pools else scan(args.scan)
    print("Stack Afterdark |", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    print(*lines, sep="\n")
    print("Educational only. No custody or advice. Not directed at UK consumers.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
