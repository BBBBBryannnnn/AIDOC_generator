"""
html_table_to_md.py

把 markdown 文件里的 HTML 表格 (<table>...</table>) 转换为纯 markdown 表格。
适用场景：MinerU / Marker 等 PDF→md 工具输出的 .md，喂给 RAG 切片器前的预处理。

特性：
  ✅ 自动处理 thead/tbody/tfoot/tr/th/td
  ✅ 支持 rowspan / colspan（展开为重复单元格，markdown 不支持合并所以这样处理）
  ✅ 单元格内 <br> 保留为 <br>（markdown 表格里允许）
  ✅ 单元格内 <img> 转 ![](src) markdown 图片语法
  ✅ 单元格内 | 自动转义为 \|
  ✅ 嵌套标签 <sub>/<sup>/<b>/<i> 等文本保留
  ✅ 支持单文件 / 目录 / 递归
  ✅ 原地覆盖时自动备份 .bak

依赖：
  pip install beautifulsoup4 lxml

用法：
  python html_table_to_md.py input.md                          # 转单个文件（原地覆盖+.bak备份）
  python html_table_to_md.py input.md -o output.md             # 指定输出
  python html_table_to_md.py ./mineru_out -r                   # 递归处理目录所有 .md
  python html_table_to_md.py ./mineru_out -r --no-backup       # 不留备份
  python html_table_to_md.py input.md --dry-run                # 只统计不写文件
"""

import argparse
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

try:
    from bs4 import BeautifulSoup, Tag
except ImportError:
    sys.exit("[ERROR] 缺少依赖，请安装：pip install beautifulsoup4 lxml")

# 优先用 lxml 解析器（更快更稳），不行则降级 html.parser
try:
    import lxml  # noqa: F401
    PARSER = "lxml"
except ImportError:
    PARSER = "html.parser"

# 匹配 <table> 块（连带可能包裹它的 <html>/<body> 残留，MinerU 输出常见）
# 非贪婪、跨行、大小写不敏感
TABLE_PATTERN = re.compile(
    r"(?:<html[^>]*>\s*)?(?:<body[^>]*>\s*)?"
    r"<table[\s\S]*?</table>"
    r"(?:\s*</body>)?(?:\s*</html>)?",
    re.IGNORECASE,
)


def cell_to_text(cell: Tag) -> str:
    """把一个 <td>/<th> 单元格转成 markdown 表格里能用的纯文本"""
    # 1. <img> → ![alt](src)
    for img in cell.find_all("img"):
        src = img.get("src", "")
        alt = img.get("alt", "")
        img.replace_with(f"![{alt}]({src})")

    # 2. <br> → 换行符（稍后统一替换为 <br>）
    for br in cell.find_all("br"):
        br.replace_with("\n")

    # 3. <p>/<div> 也当成换行
    for tag in cell.find_all(["p", "div"]):
        tag.insert_after("\n")
        tag.unwrap()

    # 4. 取纯文本
    text = cell.get_text(separator="", strip=False)

    # 5. 清理空白
    text = re.sub(r"[ \t]+", " ", text)
    text = text.strip()

    # 6. 转义 markdown 表格分隔符
    text = text.replace("|", "\\|")

    # 7. 换行折叠为 <br>
    text = re.sub(r"\n+", "<br>", text)

    return text if text else " "


def html_table_to_markdown(html: str) -> str:
    """把单个 <table>...</table> 字符串转成 markdown 表格"""
    soup = BeautifulSoup(html, PARSER)
    table = soup.find("table")
    if not table:
        return html

    # 提取 <caption>（放在 pipe 表前面作为加粗标题）
    caption_text = ""
    caption_tag = table.find("caption")
    if caption_tag:
        caption_text = caption_tag.get_text(strip=True)

    rows = table.find_all("tr")
    if not rows:
        return html

    # 用占位字典处理 rowspan/colspan
    # occupied[(row_idx, col_idx)] = text
    occupied = {}

    for r_idx, tr in enumerate(rows):
        c_idx = 0
        for cell in tr.find_all(["th", "td"]):
            # 跳过被上方 rowspan 占用的列
            while (r_idx, c_idx) in occupied:
                c_idx += 1

            text = cell_to_text(cell)

            try:
                rowspan = int(cell.get("rowspan", 1))
            except (ValueError, TypeError):
                rowspan = 1
            try:
                colspan = int(cell.get("colspan", 1))
            except (ValueError, TypeError):
                colspan = 1

            # 展开合并单元格：所有跨越格子都填同样的文本
            for dr in range(rowspan):
                for dc in range(colspan):
                    occupied[(r_idx + dr, c_idx + dc)] = text

            c_idx += colspan

    if not occupied:
        return html

    max_row = max(r for r, _ in occupied) + 1
    max_col = max(c for _, c in occupied) + 1

    # 构造二维网格
    grid: List[List[str]] = [
        [occupied.get((r, c), " ") for c in range(max_col)]
        for r in range(max_row)
    ]

    # 表头判定：有 <thead> 或第一行全是 <th> 才当表头，否则补空表头
    has_thead = table.find("thead") is not None
    first_cells = rows[0].find_all(["th", "td"])
    first_all_th = bool(first_cells) and all(c.name == "th" for c in first_cells)

    if has_thead or first_all_th:
        header = grid[0]
        body = grid[1:] if len(grid) > 1 else []
    else:
        # 无表头：补一列空表头，所有行作为 body
        header = [" "] * max_col
        body = grid

    lines = []
    lines.append("| " + " | ".join(header) + " |")
    lines.append("|" + "|".join([" --- "] * len(header)) + "|")
    for row in body:
        # 补齐到表头长度
        if len(row) < len(header):
            row = row + [" "] * (len(header) - len(row))
        lines.append("| " + " | ".join(row[: len(header)]) + " |")

    result = "\n".join(lines)
    if caption_text:
        result = f"**{caption_text}**\n\n{result}"
    return result


def convert_md_text(md: str) -> Tuple[str, int]:
    """把 md 文本里所有 HTML 表格替换为 markdown 表格，返回 (新文本, 转换数)"""
    count = 0

    def replacer(match):
        nonlocal count
        count += 1
        return "\n\n" + html_table_to_markdown(match.group(0)) + "\n\n"

    new_md = TABLE_PATTERN.sub(replacer, md)
    # 清理 3 个以上连续换行
    new_md = re.sub(r"\n{3,}", "\n\n", new_md)
    return new_md, count


def process_file(
    path: Path,
    output: Optional[Path] = None,
    backup: bool = True,
    dry_run: bool = False,
) -> int:
    """处理单个 md 文件，返回转换的表格数"""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = path.read_text(encoding="utf-8-sig")  # 兼容带 BOM

    new_text, count = convert_md_text(text)

    if count == 0:
        print(f"  ⏭  {path.name}（无 HTML 表格）")
        return 0

    if dry_run:
        print(f"  [SCAN] {path.name}: 检测到 {count} 个 HTML 表格（dry-run 未写文件）")
        return count

    target = output or path
    if target == path and backup:
        bak = path.with_suffix(path.suffix + ".bak")
        bak.write_text(text, encoding="utf-8")

    target.write_text(new_text, encoding="utf-8")
    arrow = "→ 原地覆盖" if target == path else f"→ {target.name}"
    print(f"  [OK] {path.name}: 转换 {count} 个表格 {arrow}")
    return count


def main():
    ap = argparse.ArgumentParser(
        description="把 markdown 里的 HTML 表格批量转为纯 markdown 表格",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("input", help="输入的 .md 文件或目录")
    ap.add_argument("-o", "--output", help="输出文件路径（仅单文件模式有效）")
    ap.add_argument(
        "-r", "--recursive", action="store_true", help="递归处理目录下所有 .md"
    )
    ap.add_argument(
        "--no-backup",
        action="store_true",
        help="原地覆盖时不保留 .bak 备份（默认会备份）",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="只检测和统计，不写任何文件",
    )
    args = ap.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        sys.exit(f"[ERROR] 路径不存在：{input_path}")

    backup = not args.no_backup
    total_files = 0
    total_tables = 0

    if input_path.is_file():
        if input_path.suffix.lower() != ".md":
            print(f"[WARNING]  {input_path} 不是 .md 文件，仍尝试处理")
        output = Path(args.output) if args.output else None
        total_tables = process_file(input_path, output, backup, args.dry_run)
        total_files = 1
    else:
        pattern = "**/*.md" if args.recursive else "*.md"
        files = sorted(input_path.glob(pattern))
        if not files:
            sys.exit(f"[ERROR] 目录下没找到 .md 文件：{input_path}（试试加 -r 递归）")
        print(f"[DIR] 找到 {len(files)} 个 .md 文件\n")
        for f in files:
            total_tables += process_file(f, None, backup, args.dry_run)
            total_files += 1

    print(
        f"\n[DONE] 完成：处理 {total_files} 个文件，"
        f"共{'检测到' if args.dry_run else '转换'} {total_tables} 个表格"
    )


if __name__ == "__main__":
    main()
