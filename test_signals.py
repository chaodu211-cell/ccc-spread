"""计算核心的自检（只用标准库）：python3 test_signals.py"""
import json
import re
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import fetch
import make_page
import signals as G


class TestRolling(unittest.TestCase):
    def test_mean_and_pct(self):
        x = [1.0, 2.0, 3.0, None, 5.0, 6.0]
        self.assertEqual(G.rolling_mean(x, 3), [None, None, 2.0, None, None, None])
        self.assertEqual(G.rolling_pct([3.0, 1.0, 2.0, 3.0], 3)[2:], [200 / 3, 100.0])

    def test_max_minp(self):
        self.assertEqual(G.rolling_max([1, 5, 2, None, 3], 3, 2), [None, 5, 5, 5, 3])

    def test_cooled(self):
        f = [False, True, True, False, False, True, False, False, False, False, True]
        self.assertEqual(G.cooled(f, 3), [1, 10])   # 5 距 2 只有 3 日，算同一次；10 距 5 有 5 日
        self.assertEqual(G.cooled(f, 2), [1, 5, 10])


class TestAlign(unittest.TestCase):
    def test_ffill_and_stale(self):
        ccc = {"2026-01-02": 9.0, "2026-01-05": 9.5}
        nas = {"2026-01-02": 100.0, "2026-01-05": 101.0, "2026-01-06": 102.0, "2026-01-20": 103.0}
        d, S, N = G.align(ccc, nas)
        self.assertEqual(S, [9.0, 9.5, 9.5, None])    # 01-20 离最近利差 15 天，算缺失


class TestSignals(unittest.TestCase):
    def test_top_cross_near_high(self):
        # 纳指一路新高；利差前 250 天在 8，之后跳到 10 → 上穿 200 日线那天报一次见顶预警
        n = 300
        dates = ["d%04d" % i for i in range(n)]
        N = [100 + i for i in range(n)]
        S = [8.0] * 250 + [10.0] * 50
        r = G.compute(dates, S, N)
        self.assertEqual(r["top_events"], [250])
        self.assertEqual(r["bot_events"], [])

    def test_bottom_after_panic(self):
        # 纳指先跌 30%；利差冲到一年最高后回落 → 跌破 10 日线、10 日线下行时报见底预警
        n = 320
        dates = ["d%04d" % i for i in range(n)]
        N = [100.0] * 260 + [100 - 0.5 * k for k in range(1, 61)]
        S = [8.0] * 280 + [8.0 + 0.5 * k for k in range(1, 21)] + [18.0 - 0.6 * k for k in range(1, 21)]
        r = G.compute(dates, S, N)
        self.assertTrue(r["bot_events"])
        e = r["bot_events"][0]
        self.assertGreaterEqual(e, 300)
        c = r["bot_cond"][e]
        self.assertTrue(all(c.values()))


class TestBBConditions(unittest.TestCase):
    def test_confirmation(self):
        self.assertEqual(G.bb_confirmation(10, 10, 3, 2), "CCC 在线下，不适用")
        self.assertEqual(G.bb_confirmation(11, 10, 2, 2), "CCC 在线上、BB 未确认 → 不减仓")
        self.assertEqual(G.bb_confirmation(11, 10, 2.0001, 2), "CCC 在线上、BB 已确认 → 按“利差高于200日线”减仓")

    def test_stress_cap(self):
        self.assertEqual(G.bb_stress_cap(94.99, 1, 2, 3), "不在压力区，不适用")
        self.assertEqual(G.bb_stress_cap(95, 1, 2, 3), "压力中、BB 已回落 → 解除封顶")
        for bb, ma10, prev in [(2, 2, 3), (3, 2, 3), (1, 2, 2), (1, 2, 1.9)]:
            with self.subTest(bb=bb, ma10=ma10, prev=prev):
                self.assertEqual(G.bb_stress_cap(96, bb, ma10, prev), "压力中、BB 未回落 → 封顶有效")

    def test_missing_inputs(self):
        for condition, inputs in [(G.bb_confirmation, [9, 10, 3, 2]), (G.bb_stress_cap, [94, 1, 2, 3])]:
            for i in range(len(inputs)):
                with self.subTest(condition=condition.__name__, missing=i):
                    args = inputs.copy()
                    args[i] = None
                    self.assertEqual(condition(*args), "数据不足")


class TestPageData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        calendar = [date(2020, 1, 6) + timedelta(days=i) for i in range(440)]
        cls.days = [d.isoformat() for d in calendar if d.weekday() < 5][:308]
        cls.nas = {d: 100 + i for i, d in enumerate(cls.days)}
        cls.ccc = {d: 8 + (i % 11) / 25 for i, d in enumerate(cls.days[:-1])}
        cls.bb = {d: (400 - i) / 100 for i, d in enumerate(cls.days)}
        cls.data, _ = make_page.build(cls.ccc, cls.nas, bb=cls.bb)

    def test_strategy_embedded_json_contract(self):
        # 和 worker/sources.js 一样，从最终 HTML 的 ALL 声明读取 JSON。
        with TemporaryDirectory() as tmp:
            page = Path(make_page.render(self.data, str(Path(tmp) / "dashboard.html"))).read_text(encoding="utf-8")
        start = re.search(r"\bconst\s+ALL\s*=\s*", page).end()
        data, _ = json.JSONDecoder().raw_decode(page[start:])
        self.assertNotIn("ccc_bb", page)
        self.assertEqual(set(data["series"]), {"ccc"})
        self.assertEqual(data["d"], self.days)
        self.assertEqual(data["params"], {
            "top_ma": [180, 190, 200, 210, 220], "bb_ma": 200, "top_near": .05, "top_cool": 63, "bot_pct": 95, "bot_look": 20,
            "bot_ma": 10, "bot_slope": 3, "bot_dd": .1, "bot_cool": 20, "fwd": 63, "fwd_long": 126,
            "top_lead": 126, "top_pre": 5, "design_from": "2016-10-24", "bot_pre": 21, "bot_post": 42,
        })
        c = data["series"]["ccc"]
        values = [self.ccc[d] for d in self.days[:-1]]
        self.assertEqual(c["s"], values + [None])
        # 见顶用的均线是 180/190/200/210/220 日五条简单均线的平均，最长的 220 日就绪后才有读数。
        means = [None] * 219 + [sum(sum(values[i-n+1:i+1]) / n for n in (180, 190, 200, 210, 220)) / 5
                                for i in range(219, len(values))]
        ranks = [None] * 251 + [100 * sum(v <= values[i] for v in values[i-251:i+1]) / 252
                                for i in range(251, len(values))]
        self.assertEqual(c["ma200"], [round(v, 3) if v is not None else None for v in means] + [None])
        self.assertEqual(c["pct"], [round(v, 1) if v is not None else None for v in ranks] + [None])
        self.assertEqual(c["latest"], {"date": self.days[-2], "v": values[-1]})
        cur = c["cur"]
        self.assertEqual((cur["date"], cur["s"], cur["n"]), (self.days[-2], values[-1], self.nas[self.days[-2]]))
        self.assertAlmostEqual(cur["ma200"], means[-1])
        self.assertAlmostEqual(cur["pct"], ranks[-1])

    def test_band_mean(self):
        x = [float(i) for i in range(10)]
        self.assertEqual(G.band_mean(x, (2, 4)), [None] * 3 + [(sum(x[i-1:i+1]) / 2 + sum(x[i-3:i+1]) / 4) / 2 for i in range(3, 10)])
        self.assertEqual(G.band_mean([1.0, None, 2.0, 3.0, 4.0], (2, 3)), [None, None, None, None, 3.25])

    def test_bb_means_and_common_date(self):
        block, c = self.data["bb"], self.data["bb"]["cur"]
        values = [self.bb[d] for d in self.days]
        self.assertEqual(block["s"], values)
        for field, window in [("ma200", 200), ("ma10", 10)]:
            expected = [None] * (window - 1) + [round(sum(values[i-window+1:i+1]) / window, 3)
                                                for i in range(window - 1, len(values))]
            self.assertEqual(block[field], expected)
        self.assertEqual(block["latest"], {"date": self.days[-1], "v": values[-1]})
        self.assertEqual(c["date"], self.days[-2])  # BB 比 CCC 多一行
        self.assertEqual(c["s"], values[-2])
        self.assertEqual(c["ccc"], self.ccc[c["date"]])
        self.assertAlmostEqual(c["ma200"], sum(values[-201:-1]) / 200)
        self.assertAlmostEqual(c["ma10"], sum(values[-11:-1]) / 10)
        self.assertEqual(c["prev_date"], self.days[-5])  # 跨周末往前数三行
        self.assertAlmostEqual(c["prev_ma10"], sum(values[-14:-4]) / 10)

    def test_bb_uses_last_published_value_and_full_windows(self):
        # 中间缺报时可以沿用 7 个自然日。最后发布之后立即留空。
        bb = self.bb.copy()
        for day in self.days[1:11] + self.days[-2:]:
            del bb[day]
        block = make_page.build(self.ccc, self.nas, bb=bb)[0]["bb"]
        self.assertEqual(block["s"][:11], [bb[self.days[0]]] * 6 + [None] * 5)
        self.assertEqual(block["cur"]["date"], self.days[-3])
        for field in ("s", "ma200", "ma10"):
            self.assertEqual(block[field][-2:], [None, None])
        for field, window in [("ma200", 200), ("ma10", 10)]:
            self.assertIsNone(block[field][10 + window - 1])
            self.assertIsNotNone(block[field][10 + window])

    def test_latest_common_row_without_ready_means(self):
        # 中途断档后恢复一天，有共同读数，但不沿用断档前有效的结论。
        bb = {d: v for d, v in self.bb.items() if d <= self.days[-20] or d == self.days[-2]}
        cur = make_page.build(self.ccc, self.nas, bb=bb)[0]["bb"]["cur"]
        self.assertEqual(cur["date"], self.days[-2])
        self.assertIsNone(cur["ma200"])
        self.assertIsNone(cur["ma10"])
        self.assertEqual((cur["confirmation"], cur["stress_cap"]), ("数据不足", "数据不足"))

    def test_each_condition_uses_its_own_windows(self):
        bb = {d: self.bb[d] for d in self.days[-15:]}
        # 短期均线已就绪但 BB 的 200 日线尚未就绪。CCC 处在压力区。
        ccc = {**self.ccc, self.days[-2]: 12}
        cur = make_page.build(ccc, self.nas, bb=bb)[0]["bb"]["cur"]
        self.assertEqual(cur["confirmation"], "数据不足")
        self.assertEqual(cur["stress_cap"], "压力中、BB 已回落 → 解除封顶")

    def test_no_bb_and_no_common_date(self):
        data, _ = make_page.build(self.ccc, self.nas)
        self.assertIsNone(data["bb"])
        self.assertEqual(data["series"], self.data["series"])
        block = make_page.build(self.ccc, self.nas, bb={self.days[-1]: 2})[0]["bb"]
        self.assertIsNone(block["cur"])
        self.assertEqual(block["s"][-1], 2)


class TestFetch(unittest.TestCase):
    def test_nasdaq_checks_fallback_when_fred_is_behind(self):
        old = {"2026-11-19": 23879.20}
        fri, mon = "2026-11-20", "2026-11-23"
        api = Mock(return_value={**old, fri: 22617.73})
        csv = Mock(side_effect=RuntimeError("下载失败"))
        yahoo = Mock(return_value={**old, fri: 22600.00, mon: 24089.56})
        sources = {"nasdaq": [("FRED API", api), ("FRED 网页", csv), ("Yahoo", yahoo)]}
        with TemporaryDirectory() as work:
            G.write_series(str(Path(work) / "data/nasdaq.csv"), old, fetch.HEADER["nasdaq"])
            with patch.object(fetch, "HERE", work), patch.object(fetch, "SOURCES", sources), \
                 patch.object(fetch, "nasdaq_target", return_value=mon):
                st = fetch.update(ci=True, log=lambda _: None)["nasdaq"]
                csv.assert_called_once()
                yahoo.assert_called_once()
                self.assertEqual(st["source"], "FRED API + Yahoo")
                self.assertEqual(st["src_last"], mon)
                self.assertEqual(fetch.load_local("nasdaq"), {**old, fri: 22617.73, mon: 24089.56})
                api.return_value = {**old, fri: 22617.73, mon: 24089.56}
                yahoo.reset_mock()
                fetch.update(ci=True, log=lambda _: None)
                yahoo.assert_not_called()

    def test_nasdaq_target_before_and_after_close(self):
        self.assertEqual(fetch.nasdaq_target(datetime(2026, 11, 23, 9)), "2026-11-20")
        self.assertEqual(fetch.nasdaq_target(datetime(2026, 11, 23, 18)), "2026-11-23")

    def test_parse_fred(self):
        txt = "observation_date,BAMLH0A3HYC\n2026-10-19,13.10\n2026-10-20,.\n2026-10-21,\n2026-10-22,13.30\n"
        self.assertEqual(fetch.parse_fred(txt), {"2026-10-19": 13.1, "2026-10-22": 13.3})
        with self.assertRaises(RuntimeError):
            fetch.parse_fred("<html>error</html>")

    def test_parse_fred_api(self):
        txt = '{"observations":[{"date":"2026-10-20","value":"13.27"},{"date":"2026-10-21","value":"."}]}'
        self.assertEqual(fetch.parse_fred_api(txt), {"2026-10-20": 13.27})
        with self.assertRaises(RuntimeError):
            fetch.parse_fred_api('{"error_code":400,"error_message":"Bad Request"}')

    def test_parse_yahoo_drops_live_bar(self):
        # 两根日 K：10-20 已收盘，10-21 盘中（now 落在当日交易时段内）→ 只留 10-20
        off = -14400
        t20, t21 = 1760967000, 1761053400            # 2025-10-20 / 21 美东 09:30（UTC 13:30）
        txt = ('{"chart":{"result":[{"meta":{"gmtoffset":%d,"currentTradingPeriod":{"regular":{"start":%d,"end":%d}}},'
               '"timestamp":[%d,%d],"indicators":{"quote":[{"close":[26424.82,26300.0]}]}}]}}') % (off, t21, t21 + 23400, t20, t21)
        self.assertEqual(fetch.parse_yahoo(txt, now=t21 + 3600), {"2025-10-20": 26424.82})
        self.assertEqual(fetch.parse_yahoo(txt, now=t21 + 86400),             # 收盘以后两根都留
                         {"2025-10-20": 26424.82, "2025-10-21": 26300.0})

    def test_merge(self):
        out, added, changed = fetch.merge({"a": 10.0, "b": 11.0}, {"b": 11.1, "c": 12.0})
        self.assertEqual((out, added, changed), ({"a": 10.0, "b": 11.1, "c": 12.0}, 1, 1))
        with self.assertRaises(RuntimeError):
            fetch.merge({"a": 10.0}, {"a": 5000.0})      # 下成了别的序列


if __name__ == "__main__":
    unittest.main(verbosity=1)
