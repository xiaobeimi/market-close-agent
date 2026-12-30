"""Tests for the WeChat-ready valuation article."""

import unittest

from market_close_agent.valuation_article import render_valuation_article


class ValuationArticleTest(unittest.TestCase):
    def test_article_keeps_board_style_and_copy_button_without_qr(self):
        rows = [{
            "code": "HSTECH",
            "name": "恒生科技",
            "section": "全球市场主要宽基",
            "metric": "PE",
            "current_value": "17.26倍",
            "pe_value": "17.26倍",
            "pe_pct_5y": 4.0,
            "pe_pct_10y": 3.6,
            "pb_value": "2.05倍",
            "pb_pct_5y": 6.0,
            "pb_pct_10y": 5.8,
            "temperature_5y": 5.0,
            "temperature_10y": 4.7,
            "source": "同花顺F10",
            "data_date": "2026-12-24",
        }, {
            "code": "EMPTY",
            "name": "未接入指数",
            "section": "其他",
            "metric": "PE",
        }]
        html = render_valuation_article(
            rows,
            {"cn10y": "1.80%", "us10y": "4.20%", "spread": "-2.40个百分点"},
        )
        self.assertIn('id="copy"', html)
        self.assertIn("复制正文", html)
        self.assertIn('<section id="article"', html)
        self.assertNotIn('src="data:image/png;base64,', html)
        self.assertNotIn("微信搜一搜", html)
        self.assertIn("<table style=\"width:100%;", html)
        self.assertIn('<thead><tr><th bgcolor="#10243e"', html)
        self.assertEqual(5, html.count('<th bgcolor="#10243e"'))
        self.assertIn("background-color:#10243e;color:#ffffff;", html)
        self.assertIn("overflow-x:auto", html)
        self.assertIn("-webkit-overflow-scrolling:touch", html)
        self.assertIn("min-width:680px", html)
        self.assertIn("恒生科技", html)
        self.assertNotIn("同花顺F10", html)
        self.assertIn("数据日期 2026-12-24", html)
        self.assertIn("background-color:#10243e", html)
        self.assertIn("color:#ffffff;font-size:16px;font-weight:bold;", html)
        self.assertIn(">指数温度</span>", html)
        self.assertNotIn("近5年", html)
        self.assertNotIn("主指标", html)
        self.assertIn("5年分位 4.0%", html)
        self.assertIn("5年分位 6.0%", html)
        self.assertIn("10年分位 3.6%", html)
        self.assertIn("10年分位 5.8%", html)
        self.assertIn("四档判断与操作参考", html)
        self.assertIn("border-left:4px solid #2f5d50", html)
        self.assertIn("无风险利率参考：", html)
        self.assertIn("中国10年国债 1.80%", html)
        self.assertIn("美国10年国债 4.20%", html)
        self.assertIn("中美利差 -2.40个百分点", html)
        self.assertNotIn("未接入指数", html)
        self.assertNotIn("展示规则", html)
        self.assertNotIn("样本起始", html)


if __name__ == "__main__":
    unittest.main()
