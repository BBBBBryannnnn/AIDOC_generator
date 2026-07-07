"""
heading_normalizer.py

标题层级校验与重建模块 —— 确保 RAG 切片时标题层级准确

核心逻辑：
  1. 准确度评估：统计已有标题中编号匹配率
     - H2: N.N 格式（如 1.1、3.2）
     - H3: N.N.N 格式（如 1.1.1、2.3.4）
     - 匹配率 ≥ 85%（可配置）视为准确，不重建
  2. 编号正则重建：准确率不够时，扫描全文识别编号行，重新打标题层级
     - H1：保持不变
     - H2/H3/H4：按编号正则重建
     - H5/H6：降级为正文
  3. H1 字号兜底（content_list.json）：
     从 MinerU 中间产物提取字号，字号 > 正文 1.4x 的行提升为 H1
  4. 输出准确度报告：*_heading_report.json

用法（通常由 pipeline.py 调用，也可独立使用）：
  from heading_normalizer import normalize_headings
  new_md, report = normalize_headings(md_text, content_list_path=Path("xx_content_list.json"))
"""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# ---------- 默认配置 ----------
DEFAULT_ACCURACY_THRESHOLD = 0.95  # 达到此编号匹配率才认为标题层级准确

# ---------- 可调常量（原散落在代码里的魔法数字） ----------
H2_H3_THRESHOLD = 0.85           # 编号匹配率阈值
FONTSIZE_HEADING_RATIO = 1.4     # 字号 > 正文 1.4 倍当 H1
MIN_HEADING_COUNT = 5            # 至少这么多标题才做判定

# 编号正则
H1_NUM_RE = re.compile(
    r"^(?:第\s*([零一二三四五六七八九十百\d]+)\s*章|(\d+(?:\.\d+)*)\s)"  # "第1章" 或 "1 总则"
)
H2_NUM_RE = re.compile(r"^(\d+\.\d+)(?!\.\d)")      # "1.1 设计原则" / "1.1设计原则" / "1.1.设计原则"
H3_NUM_RE = re.compile(r"^(\d+\.\d+\.\d+)(?!\.\d)")  # "1.1.1 一般规定"
H4_NUM_RE = re.compile(r"^(\d+\.\d+\.\d+\.\d+)(?!\.\d)")  # "1.1.1.1 详细说明"


def _normalize_chinese_num(s: str) -> int:
    """中文数字 → 阿拉伯数字（简单版，覆盖 1-99）"""
    mapping = {
        "零": 0, "一": 1, "二": 2, "三": 3, "四": 4,
        "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
        "十": 10, "二十": 20, "三十": 30, "四十": 40,
        "五十": 50, "六十": 60, "七十": 70, "八十": 80, "九十": 90,
    }
    s = s.strip()
    if s.isdigit():
        return int(s)
    if s in mapping:
        return mapping[s]
    # "十一" ~ "十九"
    if s.startswith("十") and len(s) == 2:
        return 10 + mapping.get(s[1], 0)
    # "二十一" ~ "九十九"
    if len(s) == 3 and s[1] == "十":
        return mapping.get(s[0], 0) * 10 + mapping.get(s[2], 0)
    return 0


# ---------- 准确度评估 ----------

def evaluate_heading_accuracy(md: str) -> Dict[str, Any]:
    """
    评估当前 md 中标题层级与编号格式的一致性。
    返回 {
        h2_total, h2_numbered, h2_ratio,
        h3_total, h3_numbered, h3_ratio,
        h4_total, h4_numbered, h4_ratio,
        overall_accurate: bool,  # h2/h3/h4 各自 ratio 都 >= 阈值
    }
    """
    h2_total = h2_numbered = 0
    h3_total = h3_numbered = 0
    h4_total = h4_numbered = 0

    for line in md.split("\n"):
        stripped = line.strip()
        m = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if not m:
            continue
        level = len(m.group(1))
        text = m.group(2)

        if level == 2:
            h2_total += 1
            if H2_NUM_RE.match(text):
                h2_numbered += 1
        elif level == 3:
            h3_total += 1
            if H3_NUM_RE.match(text):
                h3_numbered += 1
        elif level == 4:
            h4_total += 1
            if H4_NUM_RE.match(text):
                h4_numbered += 1

    h2_ratio = h2_numbered / h2_total if h2_total > 0 else 1.0
    h3_ratio = h3_numbered / h3_total if h3_total > 0 else 1.0
    h4_ratio = h4_numbered / h4_total if h4_total > 0 else 1.0

    # 如果该级别根本没有标题，视为"通过"
    h2_accurate = h2_ratio >= H2_H3_THRESHOLD or h2_total == 0
    h3_accurate = h3_ratio >= H2_H3_THRESHOLD or h3_total == 0
    h4_accurate = h4_ratio >= H2_H3_THRESHOLD or h4_total == 0

    return {
        "h2_total": h2_total,
        "h2_numbered": h2_numbered,
        "h2_ratio": round(h2_ratio, 4),
        "h2_accurate": h2_accurate,
        "h3_total": h3_total,
        "h3_numbered": h3_numbered,
        "h3_ratio": round(h3_ratio, 4),
        "h3_accurate": h3_accurate,
        "h4_total": h4_total,
        "h4_numbered": h4_numbered,
        "h4_ratio": round(h4_ratio, 4),
        "h4_accurate": h4_accurate,
        "overall_accurate": h2_accurate and h3_accurate and h4_accurate,
    }


# ---------- 编号正则重建 ----------

def rebuild_headings_by_numbering(md: str) -> Tuple[str, int]:
    """
    根据行首编号格式重建标题层级：
      - H1: 保持不变（不重建，避免破坏章节结构）
      - H2: "1.1 xxx"
      - H3: "1.1.1 xxx"
      - H4: "1.1.1.1 xxx"
      - H5/H6 等更深层级：降级为正文（去掉 # 前缀）

    策略：
      - H1 行（# 开头，level==1）：原样保留
      - 已有 # 标题且层级与编号一致 → 不动
      - 已有 # 标题但层级不对 → 修正
      - 无 # 但有编号特征 → 提升为标题
      - H5/H6（无对应编号特征）→ 降为正文

    返回 (新文本, 修改行数)。
    """
    lines = md.split("\n")
    out = []
    changed = 0
    in_code = False
    in_table = False

    for line in lines:
        stripped = line.strip()

        # 代码块跳过
        if stripped.startswith("```"):
            in_code = not in_code
            out.append(line)
            continue
        if in_code:
            out.append(line)
            continue

        # HTML 表格跳过
        if "<table" in stripped.lower():
            in_table = True
        if in_table:
            out.append(line)
            if "</table>" in stripped.lower():
                in_table = False
            continue

        # 跳过空行、列表、引用、图片、公式
        if not stripped or stripped.startswith(("- ", "* ", "> ", "|", "![", "$$")):
            out.append(line)
            continue

        # 提取已有标题层级
        m = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if m:
            current_level = len(m.group(1))
            text = m.group(2)
        else:
            current_level = 0
            text = stripped

        # H1 保持不变（不重建）
        if current_level == 1:
            out.append(line)
            continue

        # H5/H6 降级为正文（去掉 # 前缀）
        if current_level >= 5:
            out.append(text)
            changed += 1
            continue

        # 表格行特征防误判：原本不是 # 标题，但含 ≥3 个连续空格或 ≥2 个 Tab
        # （pandoc 转 docx 表格时把列用空格/Tab 分隔，行首恰好是"1 xxx"会被误判）
        if current_level == 0:
            if re.search(r" {3,}", stripped) or stripped.count("\t") >= 2:
                out.append(line)
                continue

        # 判断编号特征 → 期望层级（H2/H3/H4）
        expected_level = 0
        content_for_match = stripped.lstrip("#").lstrip()
        if H4_NUM_RE.match(content_for_match):
            expected_level = 4
        elif H3_NUM_RE.match(content_for_match):
            expected_level = 3
        elif H2_NUM_RE.match(content_for_match):
            expected_level = 2

        if expected_level == 0:
            # 无 H2/H3/H4 编号特征
            if current_level == 0:
                # 普通正文行，保持原样
                out.append(line)
            else:
                # 已有 H2/H3/H4 标题但无对应编号 → 保持原样（不强行降级）
                out.append(line)
            continue

        if current_level == expected_level:
            # 已经对了
            out.append(line)
        else:
            # 修正层级
            new_line = "#" * expected_level + " " + text
            out.append(new_line)
            changed += 1

    return "\n".join(out), changed


# ---------- H1 字号兜底（从 content_list.json） ----------

def extract_h1_from_content_list(
    md: str,
    content_list_path: Optional[Path] = None,
) -> Tuple[str, int]:
    """
    从 MinerU 的 *_content_list.json 提取字号信息，把大字号行提升为 H1。

    content_list.json 结构中每项含：
      - type: "text" | "table" | "figure" | ...
      - text: 文本内容
      - 页面 layout 中会带 fontsize / 字号信息

    如果 content_list_path 不存在或解析失败，跳过。
    返回 (新文本, 修改行数)。
    """
    if content_list_path is None or not content_list_path.exists():
        return md, 0

    try:
        content_list = json.loads(content_list_path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[WARNING]  content_list.json 解析失败: {e}，跳过 H1 字号兜底")
        return md, 0

    if not isinstance(content_list, list):
        return md, 0

    # 收集文本行 + 字号
    text_sizes: Dict[str, float] = {}  # normalized_text → max_fontsize
    size_counter: Counter = Counter()

    # MinerU content_list.json 字段名耦合检测：
    # 本函数依赖 item["type"] == "text" / item["text"] / item["fontsize"] 三个字段。
    # MinerU 版本升级若改字段名，这里会静默拿不到字号导致 H1 兜底失效。
    # 检测：若列表非空但没有任何 item 同时含 type/text/fontsize，发警告。
    has_valid_item = False
    for item in content_list:
        if not isinstance(item, dict):
            continue
        if item.get("type") != "text":
            continue
        text = item.get("text", "").strip()
        if not text:
            continue
        fontsize = item.get("fontsize", 0)
        if fontsize <= 0:
            continue

        has_valid_item = True
        key = re.sub(r"[\s#*_`~\-]+", "", text).lower()
        if key:
            text_sizes[key] = max(text_sizes.get(key, 0), fontsize)
            size_counter[fontsize] += len(text)

    if not has_valid_item and content_list:
        print(
            "[WARNING]  content_list.json 中未找到任何含 type/text/fontsize 字段的文本项。"
            "可能是 MinerU 版本升级改了字段名，H1 字号兜底将失效。"
            "请检查 content_list.json 实际结构并更新 extract_h1_from_content_list()。"
        )
    if not size_counter:
        return md, 0

    # 正文 = 出现最多的字号
    body_size, _ = size_counter.most_common(1)[0]
    h1_threshold = body_size * FONTSIZE_HEADING_RATIO

    # 标记大字号行为 H1 候选
    h1_candidates = {k for k, v in text_sizes.items() if v >= h1_threshold}

    if not h1_candidates:
        return md, 0

    # 遍历 md，提升匹配行
    lines = md.split("\n")
    out = []
    changed = 0

    for line in lines:
        stripped = line.strip()
        # 跳过代码块、表格、公式等
        if not stripped or stripped.startswith(("```", "- ", "* ", "> ", "|", "![", "$$")):
            out.append(line)
            continue

        # 提取纯文本
        m = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if m:
            current_level = len(m.group(1))
            text = m.group(2)
        else:
            current_level = 0
            text = stripped

        key = re.sub(r"[\s#*_`~\-]+", "", text).lower()
        if key in h1_candidates and current_level != 1:
            new_line = "# " + text
            out.append(new_line)
            changed += 1
        else:
            out.append(line)

    return "\n".join(out), changed


# ---------- 序列连续性检查 ----------

def check_heading_sequence(md: str) -> List[Dict[str, Any]]:
    """
    检查 H2/H3 编号序列是否连续，返回跳号警告列表。
    例：1.1 → 1.2 → 1.4（跳了 1.3）
    """
    warnings = []
    h2_nums = []
    h3_by_chapter: Dict[str, List[str]] = {}  # "1" → ["1.1", "1.2", ...]

    for line in md.split("\n"):
        stripped = line.strip()
        m = re.match(r"^#{1,6}\s+(.+)$", stripped)
        if not m:
            continue
        text = m.group(1)

        m3 = H3_NUM_RE.match(text)
        if m3:
            num = m3.group(1)
            chapter = num.split(".")[0]
            h3_by_chapter.setdefault(chapter, []).append(num)
            continue

        m2 = H2_NUM_RE.match(text)
        if m2:
            h2_nums.append(m2.group(1))

    # H2 连续性
    for i in range(1, len(h2_nums)):
        prev_parts = h2_nums[i - 1].split(".")
        curr_parts = h2_nums[i].split(".")
        if prev_parts[0] == curr_parts[0]:
            # 同章内
            try:
                prev_sec = int(prev_parts[1])
                curr_sec = int(curr_parts[1])
                if curr_sec > prev_sec + 1:
                    warnings.append({
                        "level": "H2",
                        "type": "skip",
                        "from": h2_nums[i - 1],
                        "to": h2_nums[i],
                        "message": f"H2 编号跳号：{h2_nums[i-1]} → {h2_nums[i]}",
                    })
            except (ValueError, IndexError):
                pass

    # H3 连续性
    for chapter, nums in h3_by_chapter.items():
        for i in range(1, len(nums)):
            prev_parts = nums[i - 1].split(".")
            curr_parts = nums[i].split(".")
            if prev_parts[:2] == curr_parts[:2]:
                try:
                    prev_sec = int(prev_parts[2])
                    curr_sec = int(curr_parts[2])
                    if curr_sec > prev_sec + 1:
                        warnings.append({
                            "level": "H3",
                            "type": "skip",
                            "from": nums[i - 1],
                            "to": nums[i],
                            "message": f"H3 编号跳号：{nums[i-1]} → {nums[i]}",
                        })
                except (ValueError, IndexError):
                    pass

    return warnings


# ---------- 主入口 ----------

def normalize_headings(
    md: str,
    content_list_path: Optional[Path] = None,
    threshold: float = DEFAULT_ACCURACY_THRESHOLD,
) -> Tuple[str, Dict[str, Any]]:
    """
    完整的标题校验 + 重建流程：
      1. 评估准确度
      2. 如不准确，用编号正则重建 H2/H3/H4（H1 保持不变，H5/H6 降为正文）
      3. H1 字号兜底（content_list.json：字号 > 正文 1.4x 的行提升为 H1）
      4. 序列连续性检查
      5. 输出报告

    返回 (新文本, 报告 dict)。
    """
    report: Dict[str, Any] = {}

    # 1. 准确度评估
    accuracy = evaluate_heading_accuracy(md)
    report["accuracy"] = accuracy
    report["threshold"] = threshold

    rebuild_count = 0

    if accuracy["overall_accurate"]:
        report["action"] = "pass"
        report["action_detail"] = "标题层级准确，无需重建"
    else:
        # PDF/MinerU 的层级都被拍成 ##，无条件按编号 rebuild
        # （DOCX 走 pandoc 已识别层级，默认不进本函数；--force-heading-check 时进来也应走 rebuild）
        md, n = rebuild_headings_by_numbering(md)
        rebuild_count += n

        # 重新评估
        accuracy_after = evaluate_heading_accuracy(md)
        report["accuracy_after_rebuild"] = accuracy_after

        if accuracy_after["overall_accurate"]:
            report["action"] = "rebuilt"
            report["action_detail"] = f"编号正则重建了 {n} 行，重建后准确"
        else:
            report["action"] = "rebuilt_partial"
            report["action_detail"] = (
                f"编号正则重建了 {n} 行，但重建后仍不够准确，建议人工复核"
            )
            report["quality_flag"] = "low_quality_source"

    # 3. H1 字号兜底（content_list.json）
    if content_list_path:
        md, h1_n = extract_h1_from_content_list(md, content_list_path)
        report["fontsize_source"] = "content_list"
        report["h1_from_fontsize"] = h1_n
        rebuild_count += h1_n

    # 4. 序列连续性检查
    warnings = check_heading_sequence(md)
    report["sequence_warnings"] = warnings

    report["rebuild_count"] = rebuild_count
    return md, report


def save_heading_report(report: Dict[str, Any], output_path: Path) -> None:
    """保存报告为 JSON"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ---------- CLI ----------

def main():
    import argparse
    ap = argparse.ArgumentParser(description="标题层级校验与重建")
    ap.add_argument("input", help="输入 .md 文件")
    ap.add_argument("-o", "--output", help="输出 .md 文件（默认原地覆盖）")
    ap.add_argument("--content-list", help="MinerU 的 *_content_list.json 路径（H1 字号兜底用）")
    ap.add_argument("--threshold", type=float, default=DEFAULT_ACCURACY_THRESHOLD,
                    help=f"准确度阈值（默认 {DEFAULT_ACCURACY_THRESHOLD}）")
    ap.add_argument("--dry-run", action="store_true", help="只输出报告不修改文件")
    args = ap.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        import sys
        sys.exit(f"[ERROR] 文件不存在：{input_path}")

    md = input_path.read_text(encoding="utf-8")
    content_list = Path(args.content_list) if args.content_list else None

    new_md, report = normalize_headings(md, content_list_path=content_list, threshold=args.threshold)

    # 保存报告
    report_path = input_path.with_name(f"{input_path.stem}_heading_report.json")
    save_heading_report(report, report_path)
    print(f"[REPORT] 报告已保存：{report_path}")
    print(json.dumps(report, ensure_ascii=False, indent=2))

    if not args.dry_run:
        out_path = Path(args.output) if args.output else input_path
        out_path.write_text(new_md, encoding="utf-8")
        print(f"[OK] md 已保存：{out_path}")
    else:
        print("[TIP] --dry-run 模式，未修改文件")


if __name__ == "__main__":
    main()
