"""
docx2md.py
批量把 docx 转 markdown，公式保留为 LaTeX，图片独立提取
用法:
  python docx2md.py input.docx                  # 单文件
  python docx2md.py ./reports                   # 整个目录
  python docx2md.py ./reports -o ./output       # 指定输出目录
  python docx2md.py ./reports -r                # 递归子目录
  python docx2md.py input.docx --keep-grid      # 兜底：保留旧的 grid 表（RAG 不友好，仅排错用）
"""
import argparse
import re
import sys
from pathlib import Path

import pypandoc

# ===== pandoc 转换参数（针对工程报告 + RAG 优化）=====
# 用 pandoc 标准 markdown 方言：公式语法 $...$ / $$...$$
# Typora、Obsidian、VSCode 都能正确渲染
#
# 2026-06-04 表格方言改造：禁用 grid/multiline/simple，强制走 pipe_tables
#   - 简单表 → 自动生成 GFM pipe 表（| --- | 分隔行，所有切片器都认）
#   - 复杂表（合并/多段落）→ pandoc 自动 fallback 到 raw HTML <table>
#   - pipeline.py 的 clean_pipeline() 已接 html_table_to_md，会把 raw HTML 再拍成 pipe 表
#   - 兜底：--keep-grid 还原默认方言（仅排错用）
PANDOC_FORMAT_PIPE = 'markdown-grid_tables-multiline_tables-simple_tables'
PANDOC_FORMAT_DEFAULT = 'markdown'  # 兜底用
BASE_ARGS = [
    '--wrap=none',         # 不强制换行，段落完整（RAG 切片友好）
    '--standalone',        # 输出完整文档
]


def convert_one(docx_path: Path, out_dir: Path, keep_grid: bool = False) -> tuple[bool, str]:
    """转换单个 docx 文件（线程安全：不切换 cwd，用绝对路径 + 后处理改写图片引用）
    
    keep_grid: True 时使用 pandoc 默认 markdown 方言（含 grid_tables），仅排错用。
    """
    if docx_path.suffix.lower() != '.docx':
        return False, f'跳过非 docx 文件: {docx_path.name}'

    # 路径全部转绝对路径，不依赖 cwd（线程安全）
    docx_abs = docx_path.resolve()
    out_abs = out_dir.resolve()
    md_name = f'{docx_path.stem}.md'
    md_abs = out_abs / md_name
    img_abs = out_abs / 'images' / docx_path.stem  # 图片提取到绝对路径
    img_rel = f'images/{docx_path.stem}'            # md 里期望的相对路径前缀

    pandoc_format = PANDOC_FORMAT_DEFAULT if keep_grid else PANDOC_FORMAT_PIPE
    extra_args = BASE_ARGS + [f'--extract-media={img_abs}']

    try:
        pypandoc.convert_file(
            str(docx_abs),
            to=pandoc_format,
            outputfile=str(md_abs),
            extra_args=extra_args,
        )
    except Exception as e:
        return False, f'[ERROR] {docx_path.name} 转换失败: {e}'

    # 把 md 里的绝对图片路径改写为相对路径（pandoc --extract-media 用绝对路径时引用也是绝对的）
    try:
        md_text = md_abs.read_text(encoding='utf-8')
        abs_prefix_fwd = str(img_abs).replace('\\', '/')
        abs_prefix_bwd = str(img_abs)
        changed = False
        if abs_prefix_fwd in md_text:
            md_text = md_text.replace(abs_prefix_fwd, img_rel)
            changed = True
        if abs_prefix_bwd in md_text:
            md_text = md_text.replace(abs_prefix_bwd, img_rel)
            changed = True
        if changed:
            md_abs.write_text(md_text, encoding='utf-8')
    except Exception:
        pass  # 改写失败不致命，pandoc 的输出仍可用

    # 统计图片（只数文件，不数目录）
    img_count = len([f for f in img_abs.rglob('*') if f.is_file()]) if img_abs.exists() else 0
    table_mode = 'grid(兜底)' if keep_grid else 'pipe+HTML'
    return True, f'[OK] {docx_path.name} → {md_name}（图片 {img_count} 个，表格方言 {table_mode}）'


def main():
    parser = argparse.ArgumentParser(description='批量把 docx 转 markdown')
    parser.add_argument('input', help='单个 docx 文件，或包含 docx 的目录')
    parser.add_argument('-o', '--output', default='./output',
                        help='输出目录（默认 ./output）')
    parser.add_argument('-r', '--recursive', action='store_true',
                        help='递归处理子目录')
    parser.add_argument('--keep-grid', action='store_true',
                        help='兜底：使用 pandoc 默认 markdown 方言（含 grid_tables），RAG 不友好，仅排错用')
    args = parser.parse_args()

    in_path = Path(args.input)
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 收集要转换的文件
    if in_path.is_file():
        files = [in_path]
    elif in_path.is_dir():
        pattern = '**/*.docx' if args.recursive else '*.docx'
        files = sorted(in_path.glob(pattern))
        # 排除 Word 临时文件（~$ 开头）
        files = [f for f in files if not f.name.startswith('~$')]
        if not files:
            print(f'[WARNING]  目录中没有 docx 文件: {in_path}')
            sys.exit(1)
    else:
        print(f'[ERROR] 输入路径不存在: {in_path}')
        sys.exit(1)

    print(f'[I/O] 找到 {len(files)} 个 docx，输出到: {out_dir.resolve()}\n')

    # 批量转换
    success, fail = 0, 0
    for i, docx in enumerate(files, 1):
        print(f'[{i}/{len(files)}] {docx.name}')
        ok, msg = convert_one(docx, out_dir, keep_grid=args.keep_grid)
        print(f'  {msg}\n')
        if ok:
            success += 1
        else:
            fail += 1

    print('=' * 50)
    print(f'完成 [DONE] 成功 {success} 个，失败 {fail} 个')
    print(f'输出目录: {out_dir.resolve()}')


if __name__ == '__main__':
    main()
