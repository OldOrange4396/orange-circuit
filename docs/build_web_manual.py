"""Build the public web manual from docs/使用说明.md.

The Markdown source stays portable for the in-app reader, while this script
renders the same content into the static page used by the website. It only
uses the Python standard library so documentation builds do not need an
extra Markdown package.

Usage:
    python docs/build_web_manual.py
"""

from __future__ import annotations

import argparse
import html
import re
from dataclasses import dataclass, field
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "docs" / "使用说明.md"
DEFAULT_OUTPUT = ROOT / "设备库网页" / "manual.html"


@dataclass
class Heading:
    level: int
    text: str
    anchor: str
    children: list["Heading"] = field(default_factory=list)


def _inline(text: str) -> str:
    """Render the inline Markdown used by the manual."""
    escaped = html.escape(text, quote=False)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    return escaped


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)


def _parse_lines(source: str):
    title = "橘子电气 / OrangeCircuit 使用说明书"
    intro: list[str] = []
    facts: list[tuple[str, str]] = []
    sections: list[tuple[Heading, list[str]]] = []
    current: list[str] | None = None
    in_hero = True

    for raw in source.splitlines():
        line = raw.rstrip()
        if not line:
            if current is not None:
                current.append("")
            elif in_hero:
                intro.append("")
            continue

        if line.startswith("# ") and not sections:
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            heading_text = line[3:].strip()
            if heading_text == "目录":
                current = []
                in_hero = False
                continue
            in_hero = False
            current = []
            sections.append((Heading(2, heading_text, ""), current))
            continue
        if line.startswith("### "):
            current = []
            if sections:
                sections.append((Heading(3, line[4:].strip(), ""), current))
            continue
        if line.startswith("#### "):
            current = []
            if sections:
                sections.append((Heading(4, line[5:].strip(), ""), current))
            continue

        if in_hero:
            fact = re.fullmatch(r"\*\*(.+?)：\*\*\s*(.+)", line)
            if fact:
                facts.append((fact.group(1), fact.group(2)))
            else:
                intro.append(line)
        elif current is not None:
            current.append(line)

    return title, intro, facts, sections


def _add_anchors(sections):
    top = 0
    sub = 0
    last_top = ""
    result: list[tuple[Heading, list[str], str | None]] = []
    for heading, body in sections:
        if heading.level == 2:
            top += 1
            sub = 0
            heading.anchor = f"c{top}"
            last_top = heading.anchor
        else:
            sub += 1
            heading.anchor = f"{last_top}-{sub}"
        result.append((heading, body, last_top))
    return result


def _render_blocks(lines: list[str]) -> str:
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            index += 1
            continue

        if (
            line.startswith("|")
            and index + 1 < len(lines)
            and _is_table_separator(lines[index + 1].strip())
        ):
            headers = _table_cells(line)
            index += 2
            rows: list[list[str]] = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                rows.append(_table_cells(lines[index].strip()))
                index += 1
            out.append('<div class="table-wrap"><table>')
            out.append("<thead><tr>" + "".join(
                f"<th>{_inline(cell)}</th>" for cell in headers
            ) + "</tr></thead>")
            out.append("<tbody>")
            for row in rows:
                cells = row + [""] * max(0, len(headers) - len(row))
                out.append("<tr>" + "".join(
                    f"<td>{_inline(cell)}</td>" for cell in cells[:len(headers)]
                ) + "</tr>")
            out.append("</tbody></table></div>")
            continue

        list_match = re.match(r"^([-*]|\d+\.)\s+(.+)$", line)
        if list_match:
            ordered = list_match.group(1)[0].isdigit()
            tag = "ol" if ordered else "ul"
            items: list[str] = []
            while index < len(lines):
                item_line = lines[index].strip()
                match = re.match(r"^([-*]|\d+\.)\s+(.+)$", item_line)
                if not match:
                    break
                if match.group(1)[0].isdigit() != ordered:
                    break
                items.append(f"<li>{_inline(match.group(2))}</li>")
                index += 1
            out.append(f"<{tag}>" + "".join(items) + f"</{tag}>")
            continue

        paragraph: list[str] = [line]
        index += 1
        while index < len(lines):
            candidate = lines[index].strip()
            if (
                not candidate
                or candidate.startswith("|")
                or re.match(r"^([-*]|\d+\.)\s+", candidate)
                or candidate.startswith("#")
            ):
                break
            paragraph.append(candidate)
            index += 1
        out.append("<p>" + "<br>".join(_inline(part) for part in paragraph) + "</p>")
    return "\n".join(out)


STYLE = """
  :root{
    --bg:#fbfaf8;--card:#ffffff;--card-2:#fbfcfd;--line:#e5e7eb;--line-soft:#f0f2f5;
    --ink:#111827;--ink-2:#4b5563;--ink-3:#8b95a3;--brand:#f97316;--brand-soft:#fff3e9;
    --brand-line:#f7c7a4;--radius:14px;--shadow:0 1px 2px rgba(16,24,40,.04),0 10px 30px -16px rgba(16,24,40,.22);
    color-scheme:light;
  }
  @media (prefers-color-scheme: dark){
    :root{
      --bg:#0f1115;--card:#161b23;--card-2:#141922;--line:#262d38;--line-soft:#1e242d;
      --ink:#e8edf4;--ink-2:#a8b2c0;--ink-3:#78838f;--brand:#fb923c;--brand-soft:#2b1a0e;
      --brand-line:#7c4419;--shadow:0 1px 2px rgba(0,0,0,.3),0 14px 34px -18px rgba(0,0,0,.7);
      color-scheme:dark;
    }
  }
  *{box-sizing:border-box}
  html{scroll-behavior:smooth;scroll-padding-top:78px}
  body{margin:0;background:var(--bg);color:var(--ink);
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",system-ui,sans-serif;
    -webkit-font-smoothing:antialiased;line-height:1.75}
  a{color:inherit}
  code{font-family:ui-monospace,SFMono-Regular,Consolas,"Microsoft YaHei",monospace;
    font-size:.92em;background:var(--card-2);border:1px solid var(--line-soft);
    border-radius:6px;padding:1px 5px}
  .nav{position:sticky;top:0;z-index:30;background:var(--bg);border-bottom:1px solid var(--line)}
  .nav-inner{max-width:1220px;margin:0 auto;padding:0 22px;height:62px;display:flex;align-items:center;gap:16px}
  .brand{display:flex;align-items:center;gap:10px;text-decoration:none;flex:none}
  .brand .logo{width:34px;height:34px;border-radius:9px;overflow:hidden;display:grid;place-items:center;
    background:var(--card);border:1px solid var(--line)}
  .brand .logo img{width:100%;height:100%;object-fit:contain}
  .brand b{display:block;font-size:15px;line-height:1.2}
  .brand i{font-style:normal;font-size:10px;letter-spacing:1.2px;color:var(--ink-3);text-transform:uppercase}
  .links{display:flex;align-items:center;gap:16px;font-size:13px;color:var(--ink-2);margin-left:auto;flex-wrap:wrap}
  .links a{text-decoration:none;white-space:nowrap}
  .links a:hover{color:var(--brand)}
  .layout{max-width:1220px;margin:0 auto;padding:22px;display:grid;grid-template-columns:262px minmax(0,1fr);gap:22px}
  aside{position:sticky;top:84px;align-self:start;max-height:calc(100vh - 106px);overflow:auto;
    background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
    box-shadow:var(--shadow);padding:14px 10px}
  aside .side-title{font-size:12px;letter-spacing:.6px;color:var(--ink-3);padding:0 10px 8px}
  .nav-group{display:flex;flex-direction:column;gap:1px}
  .nav-l2{display:block;text-decoration:none;font-size:13.5px;font-weight:700;
    padding:8px 10px;border-radius:8px;color:var(--ink);margin-top:4px}
  .nav-l3{display:block;text-decoration:none;font-size:12.5px;padding:4px 10px 4px 22px;
    border-radius:8px;color:var(--ink-2);border-left:2px solid transparent}
  .nav-l3:hover,.nav-l2:hover{background:var(--brand-soft);color:var(--brand)}
  .nav-l3:hover{border-left-color:var(--brand-line)}
  main{min-width:0}
  .intro{margin:0 0 22px;color:var(--ink-2)}
  .hero{background:linear-gradient(135deg,var(--card) 0%,var(--brand-soft) 150%);
    border:1px solid var(--line);border-radius:var(--radius);box-shadow:var(--shadow);
    padding:30px 32px;margin-bottom:22px}
  .hero h1{margin:0 0 16px;font-size:29px;letter-spacing:-.4px;line-height:1.3}
  .doc-facts{display:flex;gap:10px 20px;flex-wrap:wrap;color:var(--ink-2);font-size:12.5px}
  .doc-facts span{display:inline-flex;gap:7px;align-items:baseline}
  .doc-facts b{color:var(--ink);font-weight:650}
  .chapter{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
    box-shadow:var(--shadow);padding:8px 30px 26px;margin-bottom:22px}
  .chapter h2{font-size:22px;margin:22px 0 4px;padding-bottom:12px;border-bottom:1px solid var(--line-soft);
    letter-spacing:-.2px;scroll-margin-top:84px}
  .chapter h3{font-size:16.5px;margin:26px 0 8px;color:var(--ink);scroll-margin-top:84px}
  .chapter h4{font-size:15px;margin:20px 0 6px;scroll-margin-top:84px}
  .chapter p{margin:10px 0;color:var(--ink-2);font-size:14px}
  .chapter ul,.chapter ol{margin:8px 0 12px;padding-left:22px;color:var(--ink-2);font-size:14px}
  .chapter li{margin:5px 0}
  .chapter li>code,.chapter p>code{white-space:nowrap}
  .table-wrap{overflow-x:auto;margin:14px 0;border:1px solid var(--line);border-radius:10px}
  table{border-collapse:collapse;width:100%;min-width:420px;font-size:13px;background:var(--card-2)}
  th,td{padding:8px 10px;border-bottom:1px solid var(--line-soft);text-align:left;vertical-align:top}
  th{background:var(--card);color:var(--ink);font-weight:700;white-space:nowrap}
  tr:last-child td{border-bottom:none}
  .footer{max-width:1220px;margin:0 auto;padding:6px 22px 34px;color:var(--ink-3);font-size:12.5px}
  .top{position:fixed;right:22px;bottom:22px;z-index:40;width:42px;height:42px;border-radius:50%;
    display:grid;place-items:center;background:var(--brand);color:#fff;text-decoration:none;
    box-shadow:0 8px 24px -10px rgba(249,115,22,.9);font-size:18px}
  @media (max-width:900px){
    html{scroll-padding-top:112px}
    .layout{grid-template-columns:1fr;padding:14px}
    aside{position:static;max-height:42vh;overflow:auto;order:-1}
    .chapter{padding:6px 18px 20px}
    .hero{padding:22px}
    .hero h1{font-size:23px}
    .nav-inner{height:auto;flex-wrap:wrap;gap:8px;padding-top:8px;padding-bottom:8px}
    .links{width:100%;min-width:0;margin-left:0;flex-wrap:wrap;gap:6px 14px}
    .links a{white-space:nowrap}
  }
  @media print{
    .nav,aside,.top{display:none}
    .layout{display:block;max-width:none;padding:0}
    .chapter,.hero{box-shadow:none;border-color:#ddd}
    body{background:#fff}
  }
"""


def build(source_path: Path, output_path: Path) -> None:
    source = source_path.read_text(encoding="utf-8-sig")
    title, intro, facts, raw_sections = _parse_lines(source)
    sections = _add_anchors(raw_sections)

    nav_lines = ['<nav class="nav-group" aria-label="章节">']
    for heading, _body, _top in sections:
        if heading.level == 2:
            nav_lines.append(
                f'<a class="nav-l2" href="#{heading.anchor}">{_inline(heading.text)}</a>'
            )
        elif heading.level == 3:
            nav_lines.append(
                f'<a class="nav-l3" href="#{heading.anchor}">{_inline(heading.text)}</a>'
            )
    nav_lines.append("</nav>")

    body_lines: list[str] = []
    open_chapter = False
    for heading, body, _top in sections:
        if heading.level == 2:
            if open_chapter:
                body_lines.append("</section>")
            body_lines.append('<section class="chapter">')
            body_lines.append(f'<h2 id="{heading.anchor}">{_inline(heading.text)}</h2>')
            open_chapter = True
        elif heading.level == 3:
            body_lines.append(f'<h3 id="{heading.anchor}">{_inline(heading.text)}</h3>')
        else:
            body_lines.append(f'<h4 id="{heading.anchor}">{_inline(heading.text)}</h4>')
        rendered = _render_blocks(body)
        if rendered:
            body_lines.append(rendered)
    if open_chapter:
        body_lines.append("</section>")

    fact_html = "".join(
        f"<span><b>{_inline(label)}</b>{_inline(value)}</span>"
        for label, value in facts
    )
    intro_text = " ".join(part.strip() for part in intro if part.strip())
    page = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{_inline(title)}</title>
<meta name="description" content="OrangeCircuit 使用说明，包括原理图、线束图、开孔图、柜内布局、图纸多语言、项目交付与换机迁移。">
<style>{STYLE.rstrip()}
</style>
</head>
<body>
<header class="nav" id="top">
  <div class="nav-inner">
    <a class="brand" href="/">
      <span class="logo"><img src="/logo.png" alt=""></span>
      <span><b>橘子电气</b><i>OrangeCircuit</i></span>
    </a>
    <nav class="links" aria-label="网站导航">
      <a href="/">返回首页</a>
      <a href="/manual" aria-current="page">使用说明</a>
      <a href="/library">共享设备库</a>
      <a href="/gallery">共享图库</a>
    </nav>
  </div>
</header>
<div class="layout">
  <aside aria-label="说明目录">
    <div class="side-title">目录</div>
    {''.join(nav_lines)}
  </aside>
  <main>
    <header class="hero">
      <h1>{_inline(title)}</h1>
      <div class="doc-facts">{fact_html}</div>
    </header>
    <p class="intro">{_inline(intro_text)}</p>
    {chr(10).join(body_lines)}
  </main>
</div>
<footer class="footer">{_inline(title)}</footer>
<a class="top" href="#top" aria-label="返回顶部">↑</a>
</body>
</html>
"""
    output_path.write_text(page, encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    build(args.source.resolve(), args.output.resolve())
    print(f"Built {args.output}")


if __name__ == "__main__":
    main()
