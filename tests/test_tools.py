"""Offline fixtures for API handling and exact spot sizing."""
from pathlib import Path
import sys
from unittest.mock import Mock
import unittest
from fractions import Fraction

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solana_scanner_cli as scanner
from fee_exact_risk_sizer import size_spot


def key(n):
    return "1" * 31 + "123456789"[n]


def pool(n, tvl=100000, volume=250000, fees=100, base=scanner.SOL):
    return {"address": key(n), "token_x": {"address": base},
            "token_y": {"address": scanner.USDC}, "is_blacklisted": False,
            "tvl": tvl, "fees": {"24h": fees}, "volume": {"24h": volume}}


def pair(cash, quote=False):
    base, other = scanner.SOL, scanner.USDC
    if quote:
        base, other = other, base
    return {"chainId": "solana", "baseToken": {"address": base},
            "quoteToken": {"address": other}, "priceUsd": "10", "priceNative": "0.2",
            "liquidity": {"usd": cash}, "volume": {"h24": 100}}


class ScannerTests(unittest.TestCase):
    def test_anchor_filter_rank_deduplicate(self):
        sample = [pool(0), pool(1, fees=250), pool(1), pool(2, tvl=74999),
                  pool(3, volume=249999), pool(4, fees=900, base=key(4)),
                  dict(pool(5), is_blacklisted=True), pool(6, fees="nan"),
                  pool(7, fees=True), pool(8, base=scanner.USDC)]
        anchor, hot = scanner.ranked_pools({"data": sample})
        self.assertEqual(anchor[:2], (0.25, "SOL-USDC"))
        self.assertEqual([r[4] for r in hot], [key(4), key(0)])

    def test_mint_validation_before_network(self):
        fetch = Mock()
        for token in ["", "0"*32, "1"*44, "A"*200, scanner.SOL+"/extra"]:
            with self.assertRaises(ValueError):
                scanner.scan(token, fetch)
        fetch.assert_not_called()

    def test_pair_order_and_chain(self):
        data = {"pairs": [None, pair(100), pair(900, True),
                          dict(pair(999), chainId="other"), dict(pair(9999), baseToken={})]}
        self.assertEqual(scanner.market_pair(data, scanner.SOL), (900,50,100))
        self.assertIsNone(scanner.market_pair(data, key(3)))

    def test_yields_are_separate_from_trailing_fees(self):
        vault = {"chain":"Solana","project":"neutral-trade","tvlUsd": 200000,"apy": 7.5}
        data = {scanner.POOLS: {"data":[pool(1)]},
                scanner.YIELDS: {"data":[vault, dict(vault,chain="other",apy=900)]},
                scanner.JITO: {"apy":[{"data":.05,"date":"2026-02-01"},
                                      {"data":.08,"date":"2026-01-01"}]}}
        lines, ok = scanner.pools(data.__getitem__)
        self.assertTrue(ok)
        text = "\n".join(lines)
        for s in ["0.100% fees/TVL","7.50% APY","5.00% APY"]:
            self.assertIn(s,text)
        self.assertNotIn("900.00% APY",text)

    def test_partial_data_and_untrusted_labels(self):
        def get(url):
            if url.startswith(scanner.DEX):
                raise TimeoutError
            return {"score_normalised": 42, "risks":[{"name":"holder warning\ninjected"}],
                    "freezeAuthority":None, "lpLockedPct": 54}
        lines, ok = scanner.scan(scanner.SOL, get)
        self.assertTrue(ok)
        text = "\n".join(lines)
        for label in ["42/100", "holder concentration", "Freeze authority | disabled",
                      "Mint authority | unreported", "DexScreener | unavailable"]:
            self.assertIn(label,text)
        self.assertNotIn("injected",text)

    def test_outages_are_not_zero_scores(self):
        for reply in [None, {"pairs": 5,"risks":{}}, {"data":[None],"apy":False}]:
            get = lambda url: reply
            self.assertFalse(scanner.pools(get)[1])
            lines, ok = scanner.scan(scanner.SOL, get)
            self.assertFalse(ok)
            self.assertIn("Flags unavailable", lines)
        self.assertFalse(scanner.pools(Mock(side_effect=OSError))[1])

class RiskSizerTest(unittest.TestCase):
    def test_both_fees_fit_one_percent(self):
        result = size_spot(200, 200, 100, 98, lot=".001")
        self.assertEqual(result.quantity, Fraction(".909"))
        self.assertEqual(result.stop_loss, result.quantity * Fraction("2.198"))
        self.assertLessEqual(result.stop_loss, result.risk_budget)
        self.assertGreater((result.quantity + Fraction(".001")) * Fraction("2.198"), 2)

    def test_cash_cap_includes_entry_fee(self):
        result = size_spot(1000, 10000, 100, "99.99", lot=".001")
        self.assertEqual(result.quantity, Fraction("9.990"))
        self.assertLessEqual(result.entry_cost, 1000)
        self.assertGreater(result.entry_cost + Fraction(".1001"), 1000)

    def test_sell_stop_rounds_down_on_active_tick(self):
        result = size_spot(200, 200, 100, "98.09", tick=".10", fee=0, lot=".01")
        self.assertEqual((result.aligned_stop, result.quantity, result.stop_loss), (98, 1, 2))

    def test_insufficient_balance_or_lot(self):
        for cash, equity, lot in [(0, 200, 1), (200, 0, 1), (200, 200, 10)]:
            self.assertEqual(size_spot(cash, equity, 100, 98, lot=lot).quantity, 0)

    def test_invalid_inputs(self):
        defaults = dict(cash=100, equity=100, entry=100, stop=99)
        for extra in [dict(fee=-1), dict(fee=1), dict(risk=0), dict(risk=2),
                      dict(stop=100), dict(stop=".001"), dict(entry="100.001"),
                      dict(lot=0), dict(tick=0), dict(equity=-1), dict(cash="NaN")]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                size_spot(**(defaults | extra))


if __name__ == "__main__":
    unittest.main()
