# 项目约定

## 输出范围

- 收盘日报与汇金宽基ETF跟踪报告默认只生成公众号可直接复制正文的内嵌 HTML，并保留 Markdown / JSON 归档，不写出独立图片文件。除非用户明确要求出图，否则不要恢复图片输出。

# 项目提交规则

- 仅提交用户指定范围的改动。
- commit 信息为随机生成的 16 位大小写英文字母和数字字符串。

# 财经报告信息图

用户要求根据本项目的财经日报、早报、ETF 跟踪报告或市场分析制作图片时，使用仓库内的 `financial-infographic` Skill（[SKILL.md](.agents/skills/financial-infographic/SKILL.md)）。出图前直接读取该文件，按其流程选择风格和制作图片。
