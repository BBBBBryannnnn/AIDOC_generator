"""
router.py

文件转 markdown 智能路由器：按后缀分流到 pipeline.py，支持多文件并行。

路由表（精简版，决策 1 后只保留 .pdf / .docx）：
  ┌───────────┬─────────────────┐
  │ .pdf      │ pipeline (MinerU)│
  │ .docx     │ pipeline (pandoc)│
  │ 其他后缀  │ skip + 警告      │
  └───────────┴─────────────────┘

依赖：pip install mineru pymupdf pypandoc-binary beautifulsoup4 lxml

用法（PowerShell）：
  python router.py "report.pdf" -o ".\out"             # 单文件
  python router.py ".\原始资料" -o ".\out" -r          # 递归目录
  python router.py ".\原始资料" -o ".\out" -r --workers 4
  python router.py "doc.pdf" -o ".\out" --dry-run      # 只看路由结果不执行
  python router.py "report.pdf" -o ".\out" --unit-mode preserve_unicode
"""

import argparse
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Tuple

# ---------- 路由表 ----------
PDF_EXTS = {".pdf"}
DOCX_EXTS = {".docx"}
SUPPORTED_EXTS = PDF_EXTS | DOCX_EXTS

PIPELINE_SCRIPT = Path(__file__).parent / "pipeline.py"

# ---------- 全局配置 ----------
# 重设 stdout/stderr 编码为 utf-8，避免中文输出问题
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ---------- 路由判定 ----------
def route(file_path: Path) -> str:
    """返回路由结果：'pdf' / 'docx' / 'skip'"""
    ext = file_path.suffix.lower()
    if ext in PDF_EXTS:
        return "pdf"
    if ext in DOCX_EXTS:
        return "docx"
    return "skip"


# ---------- 调用 pipeline.py ----------
def convert_via_pipeline(
    file_path: Path,
    output_dir: Path,
    unit_mode: str = "flatten_to_ascii",
    heading_threshold: float = 0.85,
    no_formula: bool = False,
    keep_mineru_raw: bool = False,
    verbose: bool = False,
) -> Tuple[Path, bool, str]:
    """
    调子进程跑 pipeline.py。
    返回 (文件路径, 是否成功, 输出摘要)。
    """
    cmd = [
        sys.executable,
        str(PIPELINE_SCRIPT),
        str(file_path),
        "-o", str(output_dir),
        "--unit-mode", unit_mode,
        "--heading-threshold", str(heading_threshold),
    ]
    if no_formula and file_path.suffix.lower() == ".pdf":
        cmd.append("--no-formula")
    if keep_mineru_raw and file_path.suffix.lower() == ".pdf":
        cmd.append("--keep-mineru-raw")

    try:
        result = subprocess.run(
            cmd,
            check=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=not verbose,
        )
        # 摘取关键行作为摘要
        summary_lines = [
            ln for ln in result.stdout.splitlines()
            if any(tag in ln for tag in ["[标题校验]", "[HTML 表格]", "[LaTeX 单位]", "[OK] 完成"])
        ]
        return file_path, True, " | ".join(summary_lines[-4:]) if summary_lines else "ok"
    except subprocess.CalledProcessError as e:
        err_tail = (e.stderr or e.stdout or "").splitlines()[-30:]
        return file_path, False, " | ".join(err_tail)


# ---------- 批量收集文件 ----------
def collect_files(input_path: Path, recursive: bool) -> List[Path]:
    if input_path.is_file():
        return [input_path]
    if input_path.is_dir():
        if recursive:
            files = [p for p in input_path.rglob("*") if p.is_file()]
        else:
            files = [p for p in input_path.iterdir() if p.is_file()]
        # 排除 Word 临时文件 ~$
        files = [f for f in files if not f.name.startswith("~$")]
        return sorted(files)
    return []


# ---------- 主流程 ----------
def main():
    ap = argparse.ArgumentParser(
        description="文件转 markdown 智能路由器（PDF→MinerU / DOCX→pandoc，支持并行）",
    )
    ap.add_argument("input", help="单个文件或目录")
    ap.add_argument("-o", "--output-dir", required=True, help="输出目录")
    ap.add_argument("-r", "--recursive", action="store_true", help="递归处理目录")
    ap.add_argument("--workers", type=int, default=4,
                    help="并行 worker 数（仅对 DOCX 生效；PDF 因 MinerU 吃显存强制串行）")
    ap.add_argument("--unit-mode",
                    choices=["flatten_to_ascii", "preserve_unicode"],
                    default="flatten_to_ascii",
                    help="单位降幂模式，默认 flatten_to_ascii（RAG 友好）")
    ap.add_argument("--heading-threshold", type=float, default=0.85,
                    help="标题准确度阈值，默认 0.85")
    ap.add_argument("--no-formula", action="store_true", help="MinerU 禁用公式识别（更快）")
    ap.add_argument("--keep-mineru-raw", action="store_true", help="保留 MinerU 中间产物")
    ap.add_argument("--dry-run", action="store_true", help="只打印路由表，不实际执行")
    ap.add_argument("--verbose", action="store_true", help="透传子进程 stdout/stderr，便于调试")
    args = ap.parse_args()

    input_path = Path(args.input).resolve()
    output_dir = Path(args.output_dir).resolve()

    if not input_path.exists():
        sys.exit(f"[ERROR] 输入不存在：{input_path}")
    if not PIPELINE_SCRIPT.exists():
        sys.exit(f"[ERROR] 找不到 pipeline.py：{PIPELINE_SCRIPT}")

    files = collect_files(input_path, args.recursive)
    if not files:
        sys.exit("[ERROR] 没收集到任何文件")

    # 分组
    groups = {"pdf": [], "docx": [], "skip": []}
    for f in files:
        groups[route(f)].append(f)

    # --workers 对 PDF 静默无效：给个明确警告
    if args.workers > 1 and any(f.suffix.lower() == ".pdf" for f in files):
        print(f"[WARN] PDF 因 MinerU 显存限制强制串行，--workers 仅对 DOCX 生效")

    # 打印路由表
    print(f"\n{'=' * 60}")
    print(f"  路由结果：共 {len(files)} 个文件")
    print(f"{'=' * 60}")
    print(f"  PDF（MinerU 串行）：{len(groups['pdf'])} 个")
    for f in groups["pdf"][:20]:
        print(f"     - {f.name}")
    if len(groups["pdf"]) > 20:
        print(f"     ... 还有 {len(groups['pdf']) - 20} 个")
    print(f"  DOCX（pandoc 并行 workers={args.workers}）：{len(groups['docx'])} 个")
    for f in groups["docx"][:20]:
        print(f"     - {f.name}")
    if len(groups["docx"]) > 20:
        print(f"     ... 还有 {len(groups['docx']) - 20} 个")
    if groups["skip"]:
        print(f"  ⏭ 跳过（{len(groups['skip'])} 个不支持的后缀，只支持 .pdf/.docx）：")
        for f in groups["skip"][:10]:
            print(f"     - {f.name}")

    if args.dry_run:
        print("\n[TIP] --dry-run 模式，未实际执行")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    ok, fail = 0, 0
    failed_files: List[Tuple[Path, str]] = []

    # PDF 强制串行（4G 显存只能跑一个 MinerU 实例）
    if groups["pdf"]:
        print(f"\n{'=' * 60}\n PDF 串行处理（{len(groups['pdf'])} 个）\n{'=' * 60}")
        for i, f in enumerate(groups["pdf"], 1):
            print(f"\n[PDF {i}/{len(groups['pdf'])}] {f.name}")
            _, success, summary = convert_via_pipeline(
                f, output_dir,
                unit_mode=args.unit_mode,
                heading_threshold=args.heading_threshold,
                no_formula=args.no_formula,
                keep_mineru_raw=args.keep_mineru_raw,
                verbose=args.verbose,
            )
            if success:
                ok += 1
                print(f"  [OK] {summary}")
            else:
                fail += 1
                failed_files.append((f, summary))
                print(f"  [ERROR] {summary}")

    # DOCX 并行
    if groups["docx"]:
        print(f"\n{'=' * 60}\n DOCX 并行处理（workers={args.workers}）\n{'=' * 60}")
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {
                pool.submit(
                    convert_via_pipeline,
                    f, output_dir,
                    unit_mode=args.unit_mode,
                    heading_threshold=args.heading_threshold,
                    verbose=args.verbose,
                ): f for f in groups["docx"]
            }
            done = 0
            for fut in as_completed(futures):
                f, success, summary = fut.result()
                done += 1
                if success:
                    ok += 1
                    print(f"  [{done}/{len(groups['docx'])}] [OK] {f.name} / {summary}")
                else:
                    fail += 1
                    failed_files.append((f, summary))
                    print(f"  [{done}/{len(groups['docx'])}] [ERROR] {f.name} / {summary}")

    print(f"\n{'=' * 60}")
    print(f"[DONE] 全部完成：成功 {ok}，失败 {fail}，跳过 {len(groups['skip'])}")
    print(f" 输出目录：{output_dir}")
    if failed_files:
        print(f"\n[ERROR] 失败文件清单：")
        for f, msg in failed_files:
            print(f"   - {f.name}: {msg}")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
