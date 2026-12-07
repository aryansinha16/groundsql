"""Render docs/demo.svg: an animated terminal replay of real groundsql output.

The transcript below was captured from actual runs against the sample database
(`groundsql sample shop.db`) with `--model groq:openai/gpt-oss-120b`. Re-capture it
if the CLI output changes, then run: python docs/make_demo.py
"""

from __future__ import annotations

import html
import pathlib

# (kind, text): "cmd" lines are typed after a prompt, "out" lines appear at once.
TRANSCRIPT = [
    ("cmd", 'groundsql ask --db shop.db --model groq:openai/gpt-oss-120b \\'),
    ("cmd2", '    "Which 3 categories made the most revenue from delivered orders?"'),
    ("sql", "SELECT"),
    ("sql", "    c.category_name,"),
    ("sql", "    SUM(oi.quantity * oi.unit_price) AS revenue"),
    ("sql", "FROM orders o"),
    ("sql", "JOIN order_items oi ON o.order_id = oi.order_id"),
    ("sql", "JOIN products p ON oi.product_id = p.product_id"),
    ("sql", "JOIN categories c ON p.category_id = c.category_id"),
    ("sql", "WHERE o.status = 'delivered'"),
    ("sql", "GROUP BY c.category_id, c.category_name"),
    ("sql", "ORDER BY revenue DESC"),
    ("sql", "LIMIT 3"),
    ("blank", ""),
    ("out", "category_name  revenue"),
    ("out", "-------------  ---------"),
    ("out", "Footwear       97,438.48"),
    ("out", "Electronics    67,793.77"),
    ("out", "Equipment      56,034.47"),
    ("blank", ""),
    ("cmd", 'groundsql sql --db shop.db "DROP TABLE orders"'),
    ("err", "rejected: only SELECT queries are allowed, got DROP"),
]

COLORS = {"cmd": "#e6edf3", "cmd2": "#e6edf3", "sql": "#79c0ff", "out": "#e6edf3",
          "err": "#ff7b72", "blank": "#e6edf3"}
W, LINE_H, TOP, LEFT = 900, 22, 58, 22
CYCLE = 16.0  # seconds per loop


def build() -> str:
    h = TOP + LINE_H * len(TRANSCRIPT) + 24
    t, rules, lines = 0.6, [], []
    for i, (kind, text) in enumerate(TRANSCRIPT):
        start = t
        t += 1.3 if kind == "cmd" else 0.9 if kind == "cmd2" else 0.12
        if kind == "err":
            t += 0.6
        a, b = start / CYCLE * 100, t / CYCLE * 100
        rules.append(
            f"@keyframes l{i}{{0%,{a:.2f}%{{opacity:0}}{b:.2f}%,96%{{opacity:1}}100%{{opacity:0}}}}"
            f".l{i}{{animation:l{i} {CYCLE}s linear infinite}}"
        )
        y = TOP + LINE_H * i
        prompt = '<tspan fill="#7ee787">$ </tspan>' if kind == "cmd" else ""
        lines.append(f'<text class="l{i}" x="{LEFT}" y="{y}" fill="{COLORS[kind]}">'
                     f"{prompt}{html.escape(text)}</text>")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" viewBox="0 0 {W} {h}">
<style>text{{font:14px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;white-space:pre;opacity:0}}
{''.join(rules)}</style>
<rect width="{W}" height="{h}" rx="10" fill="#0d1117"/>
<rect width="{W}" height="34" rx="10" fill="#161b22"/><rect y="24" width="{W}" height="10" fill="#161b22"/>
<circle cx="20" cy="17" r="6" fill="#ff5f56"/><circle cx="40" cy="17" r="6" fill="#ffbd2e"/><circle cx="60" cy="17" r="6" fill="#27c93f"/>
<text x="{W // 2}" y="22" fill="#8b949e" text-anchor="middle" style="opacity:1;font-size:13px">groundsql</text>
{chr(10).join(lines)}
</svg>
"""


if __name__ == "__main__":
    out = pathlib.Path(__file__).with_name("demo.svg")
    out.write_text(build(), encoding="utf-8")
    print(f"wrote {out}")
