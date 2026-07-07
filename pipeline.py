"""
pipeline.py

文档处理全流程脚本：原文件 → 转 md → 清洗 → 干净 md（喂 RAG）

流程：
  1. 按后缀选转换器：
     - .pdf  → MinerU (CLI)
     - .docx → pandoc (pypandoc)，调 docx2md.convert_one()
  2. （仅 MinerU 路径，且 keep）保留 *_content_list.json 供 H1 字号兜底
  3. 调用 html_table_to_md 把 HTML 表格转 markdown（合并单元格展开为重复填充）
  4. 调用 latex_unit_to_unicode 把伪 LaTeX 单位/变量降为 ASCII（m³→m3，Cᵢ→Ci）
     默认 mode=flatten_to_ascii，可通过 --unit-mode preserve_unicode 切换
  5. 调用 heading_normalizer 校验标题层级，必要时按编号正则重建 + 输出报告
  6. 把清洗后的 md + images/ 复制到指定输出目录

依赖：
  pip install mineru pymupdf beautifulsoup4 lxml pypandoc-binary
  （MinerU 模型已下载，建议先 mineru-models-download -s modelscope -m all）

用法（PowerShell）：
  python pipeline.py "input.pdf" -o ".\clean_out"
  python pipeline.py "input.docx" -o ".\clean_out"
  python pipeline.py "input.pdf" -o ".\clean_out" --no-formula
  python pipeline.py "input.pdf" -o ".\clean_out" --keep-mineru-raw
  python pipeline.py "input.pdf" -o ".\clean_out" --unit-mode preserve_unicode

  # 已经有 MinerU 输出，只想跑清洗+标题校验
  python pipeline.py --skip-mineru ".\mineru_out\input\auto\input.md" -o ".\clean_out"
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

# ---------- 全局配置 ----------
# 重设 stdout/stderr 编码为 utf-8，避免中文输出问题
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 复用已有清洗脚本的核心函数
sys.path.insert(0, str(Path(__file__).parent))
from html_table_to_md import convert_md_text as clean_html_tables
from latex_unit_to_unicode import (
    process_md_text as clean_latex_units,
    load_units_config,
)
from heading_normalizer import normalize_headings, save_heading_report


# ============================================================
# STEP 1a: 调用 MinerU（PDF 路径）
# ============================================================
def run_mineru(
    input_file: Path,
    out_dir: Path,
    backend: str = "pipeline",
    enable_formula: bool = True,
) -> Path:
    """
    调用 mineru CLI 把文件转 md。
    返回生成的 md 文件路径。

    MinerU 默认输出结构：{out_dir}/{stem}/auto/{stem}.md
    """
    cmd = [
        "mineru",
        "-p", str(input_file),
        "-o", str(out_dir),
        "-b", backend,
    ]
    if not enable_formula:
        cmd += ["--formula", "false"]

    print(f"[RUN] [MinerU] 开始转换：{input_file.name}")
    print(f"   命令：{' '.join(cmd)}")

    try:
        result = subprocess.run(
            cmd,
            check=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        sys.exit("[ERROR] 找不到 mineru 命令，请先 pip install mineru")
    except subprocess.CalledProcessError as e:
        sys.exit(f"[ERROR] MinerU 转换失败 (exit code {e.returncode})")

    # 找输出 md：约定 {out_dir}/{stem}/auto/{stem}.md
    stem = input_file.stem
    candidate = out_dir / stem / "auto" / f"{stem}.md"
    if candidate.exists():
        print(f"[OK] [MinerU] 输出：{candidate}")
        return candidate

    # 兜底：递归找 .md
    md_files = list(out_dir.rglob("*.md"))
    if not md_files:
        sys.exit(f"[ERROR] MinerU 跑完了但找不到 .md 输出，请查看 {out_dir}")
    print(f"[WARNING] 未在默认路径找到 md，使用兜底：{md_files[0]}")
    return md_files[0]


def find_content_list_json(mineru_md: Path) -> Optional[Path]:
    """
    在 MinerU 输出目录中查找 *_content_list.json
    通常路径：{out_dir}/{stem}/auto/{stem}_content_list.json
    """
    candidate = mineru_md.parent / f"{mineru_md.stem}_content_list.json"
    if candidate.exists():
        return candidate
    # 兜底
    matches = list(mineru_md.parent.glob("*_content_list.json"))
    return matches[0] if matches else None


# ============================================================
# STEP 1b: 调用 pandoc（DOCX 路径）
# ============================================================
def run_pandoc(input_file: Path, out_dir: Path) -> Path:
    """
    调用 docx2md.convert_one() 把 docx 转 md。
    返回生成的 md 文件路径（在 out_dir 内）。
    """
    from docx2md import convert_one  # 延迟导入避免无需 pypandoc 时强依赖

    print(f"[RUN] [pandoc] 开始转换：{input_file.name}")
    out_dir.mkdir(parents=True, exist_ok=True)

    ok, msg = convert_one(input_file, out_dir)
    print(f"   {msg}")
    if not ok:
        sys.exit(f"[ERROR] pandoc 转换失败")

    md_path = out_dir / f"{input_file.stem}.md"
    if not md_path.exists():
        sys.exit(f"[ERROR] pandoc 跑完了但找不到 md 输出：{md_path}")
    return md_path


# ---------- STEP 2: 标题重建（已迁移至 heading_normalizer.py） ----------
    #   pipeline 仅通过 normalize_headings(content_list_path=...) 传入 MinerU 中间产物。


# ============================================================
# STEP 3 & 4: 清洗（已有脚本）
# ============================================================
def clean_pipeline(md: str, unit_mode: str = "flatten_to_ascii") -> str:
    """串联两个清洗函数

    unit_mode:
      - flatten_to_ascii  (默认) m³→m3, Cᵢ→Ci，RAG 友好
      - preserve_unicode  保留 Unicode（兼容旧库）
    """
    # HTML 表格 → markdown 表格（含合并单元格展开）
    md, n_tbl = clean_html_tables(md)
    print(f"[HTML 表格] 转换了 {n_tbl} 个")

    # 伪 LaTeX → ASCII / Unicode
    units_cfg = load_units_config()
    md, n_conv, n_kept = clean_latex_units(md, mode=unit_mode, config=units_cfg)
    print(f"[LaTeX 单位] 模式={unit_mode}，转换 {n_conv} 个，保留 {n_kept} 个真公式")

    return md


# ============================================================
# STEP 5: 输出
# ============================================================
def export(
    cleaned_md: str,
    mineru_md_path: Path,
    output_dir: Path,
    out_name: Optional[str] = None,
) -> Path:
    """
    把清洗后的 md 和同级 images/ 复制到 output_dir。

    路径策略（与 docx2md.py 对齐）：按 stem 分子目录，避免批量转换时不同文档相互覆盖。
      - 落盘位置：{output_dir}/images/{stem}/xxx.png
      - md 引用：![](images/{stem}/xxx.png)

    DOCX 路径（mineru_md_path 已在 output_dir 内）：pandoc 已按 stem 子目录提取，跳过复制。
    PDF 路径：MinerU 平铺输出 images/xxx.png，复制到子目录的同时 rewrite md 里的相对引用。
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    out_name = out_name or mineru_md_path.stem

    # PDF 路径：复制 images 并 rewrite md（DOCX 路径源==目标，直接跳过整段）
    src_images = mineru_md_path.parent / "images"
    if src_images.is_dir() and mineru_md_path.parent.resolve() != output_dir.resolve():
        # 隔离每份文档：images/{stem}/
        dst_images = output_dir / "images" / out_name
        if dst_images.exists():
            shutil.rmtree(dst_images)
        dst_images.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_images, dst_images)
        print(f"[images] 复制 {len(list(src_images.iterdir()))} 个文件 → {dst_images}")

        # rewrite md：把 `images/xxx.png` 改成 `images/{stem}/xxx.png`
        # 仅改"裸 images/"开头的相对路径，避免误伤已经带 stem 或绝对路径的引用
        # 匹配 ![alt](images/xxx) 和 ![alt](./images/xxx)
        pattern = re.compile(r'(!\[[^\]]*\]\()(\./)?images/(?!' + re.escape(out_name) + r'/)')
        new_md, n_rewrite = pattern.subn(rf'\1images/{out_name}/', cleaned_md)
        if n_rewrite:
            print(f"[图片引用] rewrite {n_rewrite} 处 images/ → images/{out_name}/")
        cleaned_md = new_md

    out_md = output_dir / f"{out_name}.md"
    out_md.write_text(cleaned_md, encoding="utf-8")

    return out_md


# ============================================================
# 主流程
# ============================================================
def main():
    ap = argparse.ArgumentParser(
        description="文档处理流水线：PDF/MinerU + DOCX/pandoc → 表格清洗 → 单位 ASCII → 标题校验",
    )
    ap.add_argument("input", help="原文件路径（.pdf 或 .docx），或已转好的 .md（配 --skip-mineru）")
    ap.add_argument("-o", "--output-dir", required=True, help="清洗后输出目录")
    ap.add_argument("--unit-mode",
                    choices=["flatten_to_ascii", "preserve_unicode"],
                    default="flatten_to_ascii",
                    help="单位/变量降幂模式，默认 flatten_to_ascii（RAG 友好）")
    ap.add_argument("--heading-threshold", type=float, default=0.85,
                    help="标题准确度阈值（默认 0.85），不达标触发编号正则重建")
    ap.add_argument("--no-heading-check", action="store_true",
                    help="跳过标题校验（不推荐，仅调试用）")
    ap.add_argument("--force-heading-check", action="store_true",
                    help="DOCX 路径强制启用标题校验（默认跳过，因为 pandoc 已映射 Word 样式）")
    ap.add_argument("--no-formula", action="store_true", help="MinerU 禁用公式识别（更快，纯文档场景）")
    ap.add_argument("--backend", default="pipeline", choices=["pipeline", "vlm-transformers", "vlm-vllm"],
                    help="MinerU 后端，默认 pipeline（4G 显存可用）")
    ap.add_argument("--mineru-out", default="./mineru_temp", help="MinerU 中间输出目录，默认 ./mineru_temp")
    ap.add_argument("--keep-mineru-raw", action="store_true", help="保留 MinerU 中间产物，默认清理")
    ap.add_argument("--skip-mineru", action="store_true", help="输入已是 MinerU/pandoc 输出的 md，跳过转换步骤")
    args = ap.parse_args()

    input_path = Path(args.input).resolve()
    output_dir = Path(args.output_dir).resolve()

    if not input_path.exists():
        sys.exit(f"[ERROR] 输入文件不存在：{input_path}")

    print(f"\n{'=' * 60}")
    print(f"[I/O] 输入：{input_path}")
    print(f"[I/O] 输出：{output_dir}")
    print(f"{'=' * 60}\n")

    # ---------- STEP 1: 按后缀分流转换 ----------
    ext = input_path.suffix.lower()
    content_list_path: Optional[Path] = None
    intermediate_md: Path = None  # type: ignore
    cleanup_target: Optional[Path] = None  # 清理目标目录（pdf=mineru_out / docx=None）

    if args.skip_mineru:
        if ext != ".md":
            sys.exit("[ERROR] --skip-mineru 要求输入是 .md 文件")
        intermediate_md = input_path
        print("⏭ 跳过转换，直接使用已有 md")
        # content_list 兜底：同目录找
        content_list_path = find_content_list_json(input_path)

    elif ext == ".pdf":
        mineru_out_root = Path(args.mineru_out).resolve()
        mineru_out_root.mkdir(parents=True, exist_ok=True)
        intermediate_md = run_mineru(
            input_path,
            mineru_out_root,
            backend=args.backend,
            enable_formula=not args.no_formula,
        )
        content_list_path = find_content_list_json(intermediate_md)
        if content_list_path:
            print(f"[content_list] 找到：{content_list_path.name}")
        else:
            print("[WARNING] [content_list] 未找到，H1 字号兜底将跳过")
        cleanup_target = mineru_out_root

    elif ext == ".docx":
        # pandoc 直接输出到最终目录（图片同址）
        intermediate_md = run_pandoc(input_path, output_dir)
        # docx 路径无 content_list

    else:
        sys.exit(f"[ERROR] 不支持的文件类型：{ext}（只支持 .pdf / .docx）")

    # ---------- STEP 2: 读 md ----------
    md_text = intermediate_md.read_text(encoding="utf-8")

    # ---------- STEP 3 & 4: 清洗（HTML 表格 + LaTeX 单位） ----------
    md_text = clean_pipeline(md_text, unit_mode=args.unit_mode)

    # ---------- STEP 5: 标题校验/重建 ----------
    # DOCX 路径：pandoc 已直接映射 Word 标题样式，跳过 normalizer 避免误判
    #           （normalizer 主要为 MinerU 的 PDF 输出设计，对 docx 易把表格误判为标题）
    # PDF 路径：MinerU 标题层级不稳定，必须跑 normalizer
    # 用户可用 --no-heading-check 全局关闭、--force-heading-check 强制对 docx 也跑
    skip_for_docx = (ext == ".docx") and not args.force_heading_check
    heading_report = None
    if args.no_heading_check:
        print("⏭ [标题校验] 已通过 --no-heading-check 关闭")
    elif skip_for_docx:
        print("⏭ [标题校验] DOCX 路径跳过（pandoc 已映射 Word 标题样式，如需启用加 --force-heading-check）")
    else:
        md_text, heading_report = normalize_headings(
            md_text,
            content_list_path=content_list_path,
            threshold=args.heading_threshold,
        )
        print(
            f"[RUN] [标题校验] action={heading_report['action']} "
            f"H2={heading_report['accuracy']['h2_ratio']} "
            f"H3={heading_report['accuracy']['h3_ratio']}"
        )
        if heading_report.get("quality_flag") == "low_quality_source":
            print(f"[WARNING]  {heading_report['action_detail']}")
        if heading_report.get("sequence_warnings"):
            print(f"[WARNING]  发现 {len(heading_report['sequence_warnings'])} 处编号跳号")

    # ---------- STEP 6: 导出 ----------
    final_md = export(md_text, intermediate_md, output_dir, out_name=input_path.stem)

    # 保存标题报告（P1）
    if heading_report:
        report_path = output_dir / f"{input_path.stem}_heading_report.json"
        save_heading_report(heading_report, report_path)
        print(f"[REPORT] [标题报告] {report_path.name}")

    print(f"\n[OK] 完成！干净 md：{final_md}")

    # ---------- 清理 ----------
    if cleanup_target and not args.keep_mineru_raw:
        try:
            shutil.rmtree(cleanup_target)
            print(f"清理 MinerU 中间产物：{cleanup_target}")
        except Exception as e:
            print(f"[WARNING] 清理中间产物失败：{e}")


if __name__ == "__main__":
    main()
