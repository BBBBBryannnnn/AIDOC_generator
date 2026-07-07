"""
latex_unit_to_unicode.py

把 MinerU 输出的 markdown 里"伪 LaTeX 公式"（实际是单位、化学式）还原为纯文本。
真数学公式（含积分、求和、分式、三角函数、矩阵等）原样保留。

两种模式（--mode）:
  flatten_to_ascii  （默认，RAG 召回优化）
    m³/(m²·d)  → m3/(m2·d)
    Cᵢ / C₀ᵢ  → Ci / C0i
    运算符 ≤ ± × 等保留 Unicode；希腊字母 α β γ 保留
    适合喂向量库做语义检索（Unicode 上下标会被 tokenizer 拆字节，召回崩）

  preserve_unicode  （兼容旧库，最初行为）
    m³/(m²·d)  → m³/(m²·d)
    Cᵢ / C₀ᵢ  → Cᵢ / C₀ᵢ
    与本脚本 2026-05 之前版本输出一致；如果向量库已用这种格式入库，升级时选此模式

典型场景：
  MinerU 把 "m³/(m²·d)" 识别为 "$\\mathbf{m}^{3}/(\\mathbf{m}^{2}{\\cdot}\\mathbf{d})$"
  本脚本先 Unicode 化为 "m³/(m²·d)"，flatten 模式再降为 "m3/(m2·d)"

判定规则：
  - 公式内含 \\int \\sum \\frac \\sqrt \\sin \\begin{...} 等"真数学命令" → 保留
  - 其他（仅含 \\mathbf \\mathrm \\cdot ^{} _{} 等简单符号） → 转换

依赖：仅标准库
用法：
  python latex_unit_to_unicode.py input.md                       # flatten_to_ascii (默认)
  python latex_unit_to_unicode.py input.md --mode preserve_unicode
  python latex_unit_to_unicode.py ./out -r
  python latex_unit_to_unicode.py input.md --dry-run
"""

import argparse
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Tuple, Optional, Dict, Set


# ---------- 配置加载（单位词根 / ASCII 映射 / 保留符号） ----------
DEFAULT_CONFIG_PATH = Path(__file__).parent / "config" / "units.json"


def load_units_config(path: Optional[Path] = None) -> dict:
    """加载 config/units.json；缺失时直接报错（不再降级兜底）"""
    cfg_path = path or DEFAULT_CONFIG_PATH
    if not cfg_path.exists():
        raise FileNotFoundError(f"找不到配置文件：{cfg_path}")
    try:
        return json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as e:
        raise RuntimeError(f"配置文件解析失败 {cfg_path}: {e}") from e


# 模块加载时读取一次配置，初始化全局映射表
_CFG = load_units_config()

# Unicode 上下标映射（ASCII → Unicode，用于伪公式转 Unicode）
SUPERSCRIPT: Dict[str, str] = _CFG.get("ascii_to_super", {})
SUBSCRIPT: Dict[str, str] = _CFG.get("ascii_to_sub", {})

# LaTeX 符号 → Unicode（用于伪公式清洗第 4 步）
SYMBOL_MAP: Dict[str, str] = _CFG.get("latex_symbol_map", {})

# 判定"真数学公式"的标志命令（命中任一就保留 LaTeX 不转换）
COMPLEX_LATEX_MARKERS: list = _CFG.get("complex_latex_markers", [])


# ---------- 核心转换 ----------

def is_complex_formula(latex: str) -> bool:
    """有任一复杂命令则视为真数学公式"""
    return any(marker in latex for marker in COMPLEX_LATEX_MARKERS)


# 行内强转分支：清洗后若仍含这些"强信号"则判定为真公式（保留 LaTeX）
# 比 COMPLEX_LATEX_MARKERS 严格：去掉了 \sum/\prod/\sin 等"装饰性"命令
# 思路：工程文档里 $\sum_{}^{}M_v$ 这种几乎都是变量名，不是真求和
INLINE_STRONG_SIGNALS = (
    r"\frac", r"\dfrac", r"\tfrac", r"\binom",
    r"\int", r"\iint", r"\iiint", r"\oint",
    r"\sqrt", r"\nthroot",
    r"\begin{", r"\end{",
    r"\lim", r"\limits",
    r"\partial", r"\nabla",
    r"\overline", r"\underline", r"\overrightarrow",
    r"\overset", r"\underset", r"\stackrel",
    r"\left", r"\right",
    r"\substack", r"\boxed", r"\cancel",
)


def _has_equation_with_variables(latex: str) -> bool:
    """辅助信号：= 两侧都有"变量符号"才认为是公式。

    变量符号 = 含字母的 token（LaTeX 命令如 \\mathbf{x} 也算）。
    纯数字 = 纯数字（如 100 = 100）不算公式，应转 Unicode。
    """
    if "=" not in latex:
        return False
    parts = re.split(r"==|=", latex)
    if len(parts) < 2:
        return False
    for side in parts[:2]:
        side = side.strip()
        if not side:
            return False
        cleaned = re.sub(r"\\[a-zA-Z]+", "X", side)
        cleaned = re.sub(r"[{}^_]", "", cleaned)
        if not re.search(r"[A-Za-z]", cleaned):
            return False
    return True


def clean_block_formula_noise(latex: str) -> str:
    """对真公式 LaTeX 做"语义不变"的轻噪声清洗。

    用于：保留 LaTeX 但清掉 pandoc/MinerU 引入的格式垃圾，减少 token 占用、
    让 RAG 周边上下文不被噪声字符干扰。

    清三类噪声：
      ① 多余 \\begin{array}{r}...\\end{array} 包装单行公式（MinerU 默认包）
      ② 空槽 _{} ^{} （pandoc Word 公式遗留：\\sum_{}^{}M_v）
      ③ LaTeX 命令/分组里的多余空格（MinerU OCR 特征：{ S _ { 0 } }）
    """
    text = latex

    # ① 剥多余 array 包装（单行 r/l/c 对齐，允许 { r } 内空格、外层 {…} 可选、尾部 \tag{...} 可选）
    array_pat = re.compile(
        r"^\s*\\begin\{array\}\s*\{\s*[lrc|]+\s*\}\s*"
        r"(?P<inner>.+?)"
        r"\s*\\end\{array\}"
        r"(?P<tail>\s*\\tag\{[^}]*\})?\s*$",
        flags=re.DOTALL,
    )
    m = array_pat.match(text)
    if m:
        inner = m.group("inner").strip()
        tail = (m.group("tail") or "").strip()
        # 再剥外层 { ... }（MinerU 默认 \begin{array}{r}{ ... }\end{array}）
        inner_m = re.match(r"^\{\s*(.+?)\s*\}$", inner, flags=re.DOTALL)
        if inner_m:
            inner = inner_m.group(1)
        text = (inner + " " + tail).strip() if tail else inner

    # ② 清空槽 _{} ^{}（含 \xxx_{}^{}M 这种"清完会紧贴字母"的复合情况）
    #    pandoc Word 公式典型：\sum_{}^{}M_v → 必须给 \sum 后补空格防 LaTeX 渲染失败
    #
    # ②.1 优先处理"命令 + 一组或多组空槽 + 紧跟字母/数字/反斜杠"：补空格
    text = re.sub(
        r"(\\[a-zA-Z]+)(?:_\s*\{\s*\}|\^\s*\{\s*\})+(?=[A-Za-z0-9\\])",
        r"\1 ",
        text,
    )
    # ②.2 兜底清剩余孤立空槽（不在命令后/后面是 } 或空格，无紧贴风险）
    for _ in range(3):
        new = re.sub(r"_\s*\{\s*\}", "", text)
        new = re.sub(r"\^\s*\{\s*\}", "", new)
        if new == text:
            break
        text = new

    # ③ 压缩 LaTeX 命令/分组里的多余空格
    #    { S _ { 0 } } → {S_{0}}     \frac {Q} {N} → \frac{Q}{N}
    #    安全策略：只在 LaTeX 结构字符附近压缩，不动正常空格
    text = re.sub(r"\{\s+", "{", text)
    text = re.sub(r"\s+\}", "}", text)
    text = re.sub(r"\s*_\s*", "_", text)
    text = re.sub(r"\s*\^\s*", "^", text)
    # LaTeX 命令后紧跟 { 的多余空格（\frac {Q} → \frac{Q}）
    text = re.sub(r"(\\[a-zA-Z]+)\s+(?=\{)", r"\1", text)
    # } 和 { 之间的多余空格（\frac{a} {b} → \frac{a}{b}）
    text = re.sub(r"\}\s+\{", "}{", text)
    # 连续空格压成单个
    text = re.sub(r"  +", " ", text)

    return text.strip()


def preclean_inline_latex(latex: str) -> str:
    """行内 $...$ 预清洗：清前导 `\\ \\ ` 空格命令 + 空槽。

    pandoc Word 公式特征：$\\ \\ \\sum_{}^{}M_{v}$ 这种行内变量
    清洗后：\\sum M_{v} → 走强信号判定决定 Unicode 化还是保留
    """
    text = latex
    # 前导 \ \ \ 这种空格命令（一个或多个）
    text = re.sub(r"^\s*(\\\s)+", "", text)
    # 末尾的 \ 空格命令
    text = re.sub(r"(\\\s)+\s*$", "", text)
    # 全局清理 \ （反斜杠+空格，LaTeX 空格命令），不限位置
    # 解决 ${\ K}_{1}$ 里 {} 内部的 \ 残留问题
    text = text.replace("\\ ", " ")
    # 清空槽
    for _ in range(3):
        new = re.sub(r"_\s*\{\s*\}", "", text)
        new = re.sub(r"\^\s*\{\s*\}", "", new)
        if new == text:
            break
        text = new
    return text.strip()


def to_unicode_super(s: str) -> str:
    s = s.strip()
    return "".join(SUPERSCRIPT.get(c, c) for c in s)


def to_unicode_sub(s: str) -> str:
    s = s.strip()
    return "".join(SUBSCRIPT.get(c, c) for c in s)


# ---------- convert_simple_latex 的内部步骤（拆成独立函数，便于单测） ----------

# 包装命令名（\mathbf{} \mathrm{} \text{} ... 的命令部分）
_WRAPPER_NAMES = (
    "mathbf|mathrm|mathit|mathsf|mathtt|mathnormal"
    "|mathcal|mathbb|mathfrak|mathscr"
    "|text|textrm|textbf|textit|texttt|textsf"
    "|boldsymbol|operatorname|emph"
    "|bf|rm|it|tt|sf|cal|frak|scr|bb"
)


def _strip_wrappers(text: str) -> str:
    """步骤 1：去除格式包装命令 \\mathbf{X} \\mathrm{X} ... 及圆括号变体 \\mathrm(NA)

    嵌套包装（\\mathbf{\\mathrm{X}}）需多轮剥离，跑到不再变化为止。
    同时处理裸露变体：
      - \\mathrm°C  → °C  （命令紧跟非字母字符）
      - \\bfΠ       → Π   （短命令紧跟单字母 + 非字母边界）
    """
    # 短命令名列表（用于 2d 步骤的单字母边界判定）
    _SHORT_CMD = "bf|rm|it|tt|sf|cal|frak|scr|bb"

    while True:
        # 1a. \cmd{X} → X
        new = re.sub(
            r"\\(?:" + _WRAPPER_NAMES + r")\s*\{([^{}]*)\}",
            r"\1",
            text,
        )
        # 1b. \cmd(X) → X  （圆括号变体）
        new = re.sub(
            r"\\(?:" + _WRAPPER_NAMES + r")\s*\(([^()]*)\)",
            r"\1",
            new,
        )
        # 1c. \cmd紧跟非字母非括号字符（如 \mathrm°C、\bfΠ）→ 去掉命令前缀
        #     排除 { 和 (，那些由 1a/1b 处理
        new = re.sub(
            r"\\(?:" + _WRAPPER_NAMES + r")(?=[^A-Za-z\s{(])",
            "",
            new,
        )
        # 1d. 短命令紧跟单字母 + 非字母边界（如 \bfq→q、\rmX→X、\bfΠ→Π）
        new = re.sub(
            r"\\(?:" + _SHORT_CMD + r")(?=.(?:[^A-Za-z]|$))",
            "",
            new,
        )
        if new == text:
            break
        text = new
    return text


def _convert_superscripts(text: str) -> str:
    """步骤 2：上标 ^{...} 或 ^x → Unicode 上标"""
    def sup_repl(m):
        content = m.group(1) if m.group(1) is not None else m.group(2)
        for sym in sorted(SYMBOL_MAP.keys(), key=len, reverse=True):
            content = content.replace(sym, SYMBOL_MAP[sym])
        return to_unicode_super(content)

    return re.sub(r"\^\s*\{([^{}]+)\}|\^\s*([A-Za-z0-9+\-])", sup_repl, text)


def _convert_subscripts(text: str) -> str:
    """步骤 3：下标 _{...} 或 _x → Unicode 下标"""
    def sub_repl(m):
        content = m.group(1) if m.group(1) is not None else m.group(2)
        for sym in sorted(SYMBOL_MAP.keys(), key=len, reverse=True):
            content = content.replace(sym, SYMBOL_MAP[sym])
        return to_unicode_sub(content)

    return re.sub(r"_\s*\{([^{}]+)\}|_\s*([A-Za-z0-9+\-])", sub_repl, text)


def _replace_symbols(text: str) -> str:
    """步骤 4：符号映射 \\le → ≤（按长度倒序，避免短命令先吃掉长命令前缀）"""
    for sym in sorted(SYMBOL_MAP.keys(), key=len, reverse=True):
        text = text.replace(sym, SYMBOL_MAP[sym])
    return text


def _strip_residual_braces(text: str) -> str:
    """步骤 5：去除残留花括号 {x} → x（嵌套花括号跑到不再变化为止）"""
    while True:
        new = re.sub(r"\{([^{}]*)\}", r"\1", text)
        if new == text:
            break
        text = new
    return text


def _collapse_spaces(text: str) -> str:
    """步骤 6：去除多余空格（单位/化学式里空格通常无意义）"""
    return re.sub(r"\s+", "", text)


def convert_simple_latex(latex: str) -> str:
    """把伪公式 LaTeX 转 Unicode 文本

    6 步流水线（每步对应一个独立函数，可单独测试）：
      1. _strip_wrappers         去包装命令
      2. _convert_superscripts   上标 → Unicode
      3. _convert_subscripts     下标 → Unicode
      4. _replace_symbols        符号映射
      5. _strip_residual_braces  去残留花括号
      6. _collapse_spaces        去空格
    """
    text = latex
    text = _strip_wrappers(text)
    text = _convert_superscripts(text)
    text = _convert_subscripts(text)
    text = _replace_symbols(text)
    text = _strip_residual_braces(text)
    text = _collapse_spaces(text)
    return text


# ---------- 裸露 LaTeX 包装清理 ----------


def clean_bare_wrapper_commands(md: str) -> Tuple[str, int]:
    """清理 $...$ 之外裸露的 LaTeX 包装命令。

    场景：MinerU 偶尔会输出未闭合在 $..$ 内的残渣，例如：
        \\bfΠ(\\bfq)          → Π(q)
        \\mathrm(NA)          → NA
        \\mathbf{X}（裸）     → X

    保护 $..$ 和 $$..$$ 区域不被误伤；只清理裸露片段。
    返回 (新文本, 清理次数)。
    """
    count = 0

    # 1) 用占位符保护已有的 $$...$$ 和 $...$ 公式块
    placeholder_token = uuid.uuid4().hex
    placeholders = []

    def _stash(m):
        placeholders.append(m.group(0))
        return f"\x00{placeholder_token}{len(placeholders) - 1}\x00"

    # 注意顺序：先吃 $$..$$，再吃 $..$
    protected = re.sub(r"\$\$[^$]+?\$\$", _stash, md, flags=re.DOTALL)
    protected = re.sub(r"(?<!\$)\$[^$\n]+?\$(?!\$)", _stash, protected)

    # 2) 在保护过的文本上做裸露清理
    # 2a. \xxx{Y} → Y
    pat_brace = re.compile(r"\\(?:" + _WRAPPER_NAMES + r")\s*\{([^{}]*)\}")
    while True:
        new, n = pat_brace.subn(r"\1", protected)
        if n == 0:
            break
        protected = new
        count += n

    # 2b. \xxx(Y) → Y  （圆括号变体，限制长度防跨行误吃）
    #     MinerU 的 \xxx(Y) 中 Y 通常是短文本（如 NA、CODCᵣ），
    #     限制在 60 字符内且不含换行，避免半角(与远处的半角)错误配对
    pat_paren = re.compile(
        r"\\(?:" + _WRAPPER_NAMES + r")\s*\(([^()\n]{1,60})\)"
    )
    while True:
        new, n = pat_paren.subn(r"\1", protected)
        if n == 0:
            break
        protected = new
        count += n

    # 2c. \bf 紧跟非字母字符（如 \bfΠ、\bfq）→ 去掉命令前缀，保留后续字符
    # 命令后面必须不是字母，否则会吞下后续命令名（避免误伤 \bfseries 这种）
    pat_attach = re.compile(r"\\(?:" + _WRAPPER_NAMES + r")(?=[^A-Za-z\s])")
    new, n = pat_attach.subn("", protected)
    protected = new
    count += n

    # 2d. 短命令紧跟「单字母 + 非字母边界」的情况：\bfq、\rmX、\bfΠ
    # 用 lookahead 校验「下一字符是字母，再下一字符是非字母或结尾」，
    # 这样 \bfq) 命中、\bfseries 不命中（\bf 后 s 后 e 还是字母）。
    pat_short_letter = re.compile(
        r"\\(?:bf|rm|it|tt|sf|cal|frak|scr|bb)(?=.(?:[^A-Za-z]|$))"
    )
    new, n = pat_short_letter.subn("", protected)
    protected = new
    count += n

    # 3) 恢复占位符
    def _unstash(m):
        return placeholders[int(m.group(1))]

    result = re.sub(r"\x00" + placeholder_token + r"(\d+)\x00", _unstash, protected)
    return result, count


# ---------- ASCII flatten：将公式外的 Unicode 上下标降为 ASCII ----------

def flatten_unicode_scripts_outside_formula(
    md: str,
    config: Optional[dict] = None,
) -> Tuple[str, int]:
    """
    把公式块 ($..$ / $$..$$) 之外的 Unicode 上下标字符直接映射为 ASCII。
    场景示例（决策 4 / B 方案）：
        m³       → m3       （单位降幂）
        m²·d     → m2·d
        Cᵢ       → Ci       （变量脱下标）
        C₀ᵢ      → C0i
        BOD₅     → BOD5
    运算符 ≤ ± × · 等保留 Unicode（不在映射表里，直接跳过）。
    希腊字母 α β γ 同样保留（不在映射表里）。

    返回 (新文本, 实际替换字符数)。
    """
    cfg = config or load_units_config()
    super_map: Dict[str, str] = cfg.get("super_to_ascii", {})
    sub_map: Dict[str, str] = cfg.get("sub_to_ascii", {})
    if not super_map and not sub_map:
        return md, 0

    # 1) 占位符保护 $$..$$ 和 $..$ 公式区
    placeholder_token = uuid.uuid4().hex
    placeholders = []

    def _stash(m):
        placeholders.append(m.group(0))
        return f"\x00{placeholder_token}{len(placeholders) - 1}\x00"

    protected = re.sub(r"\$\$[^$]+?\$\$", _stash, md, flags=re.DOTALL)
    protected = re.sub(r"(?<!\$)\$[^$\n]+?\$(?!\$)", _stash, protected)

    # 2) 在保护后的文本上做字符级 ASCII 替换
    count = 0
    out_chars = []
    for ch in protected:
        if ch in super_map:
            out_chars.append(super_map[ch])
            count += 1
        elif ch in sub_map:
            out_chars.append(sub_map[ch])
            count += 1
        else:
            out_chars.append(ch)
    protected = "".join(out_chars)

    # 3) 还原占位符（占位符里的公式不动）
    def _unstash(m):
        return placeholders[int(m.group(1))]

    result = re.sub(r"\x00" + placeholder_token + r"(\d+)\x00", _unstash, protected)
    return result, count


def process_md_text(
    md: str,
    mode: str = "flatten_to_ascii",
    config: Optional[dict] = None,
    block_clean: bool = True,
    inline_coerce: bool = True,
) -> Tuple[str, int, int]:
    """返回 (新文本, 转换公式数, 保留公式数)

    mode:
      - flatten_to_ascii  (默认) 公式内 Unicode 化 + 公式外上下标降为 ASCII
      - preserve_unicode  保留 Unicode 上下标（与脚本最初行为一致）

    block_clean:  块公式 $$..$$ 真公式做"语义不变"轻噪声清洗（默认开）
    inline_coerce: 行内 $..$ 预清洗后无强信号则强转 Unicode（默认开）

    转换公式数 = $...$ 内被还原为 Unicode 的伪公式数 + 裸露 LaTeX 命令清理数
    """
    converted = 0
    kept = 0

    # 步骤 0：先清理 $...$ 之外裸露的 LaTeX 包装命令
    # （如 \bfΠ(\bfq)、\mathrm(NA) 这种 MinerU 漏掉 $ 的残渣）
    md, n_bare = clean_bare_wrapper_commands(md)
    converted += n_bare

    def block_repl(match):
        """$$..$$ 块公式：真公式保留 + 轻清洗；伪公式转 Unicode"""
        nonlocal converted, kept
        latex = match.group("content")
        if is_complex_formula(latex):
            kept += 1
            if block_clean:
                cleaned = clean_block_formula_noise(latex)
                return f"$${cleaned}$$"
            return match.group(0)
        converted += 1
        return convert_simple_latex(latex)

    def inline_repl(match):
        """$..$ 行内公式：预清洗后无强信号则强转 Unicode（思路 3+5 混合）"""
        nonlocal converted, kept
        latex = match.group("content")

        if inline_coerce:
            pre = preclean_inline_latex(latex)
            # 清洗后若含强信号 → 视为真公式，做轻清洗后保留
            if any(s in pre for s in INLINE_STRONG_SIGNALS):
                kept += 1
                cleaned = clean_block_formula_noise(pre) if block_clean else pre
                return f"${cleaned}$"
            # 辅助信号：= 两侧有变量 → 真公式
            if _has_equation_with_variables(pre):
                kept += 1
                cleaned = clean_block_formula_noise(pre) if block_clean else pre
                return f"${cleaned}$"
            # 无强信号也无辅助信号 → 强转 Unicode
            converted += 1
            return convert_simple_latex(pre)

        # inline_coerce 关闭：走原始 is_complex_formula 判定
        if is_complex_formula(latex):
            kept += 1
            return match.group(0)
        converted += 1
        return convert_simple_latex(latex)

    # 先处理 $$...$$（块公式），再处理 $...$（行内）
    new_md = re.sub(
        r"\$\$(?P<content>[^$]+?)\$\$",
        block_repl,
        md,
        flags=re.DOTALL,
    )
    new_md = re.sub(
        r"(?<!\$)\$(?P<content>[^$\n]+?)\$(?!\$)",
        inline_repl,
        new_md,
    )

    # 步骤 final：flatten 模式额外做一遍公式外的 Unicode 上下标降 ASCII
    if mode == "flatten_to_ascii":
        new_md, _ = flatten_unicode_scripts_outside_formula(new_md, config)

    return new_md, converted, kept


# ---------- CLI ----------

def process_file(
    path: Path,
    output: Optional[Path],
    backup: bool,
    dry_run: bool,
    mode: str = "flatten_to_ascii",
    config: Optional[dict] = None,
    block_clean: bool = True,
    inline_coerce: bool = True,
) -> Tuple[int, int]:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = path.read_text(encoding="utf-8-sig")

    new_text, conv, keep = process_md_text(
        text, mode=mode, config=config,
        block_clean=block_clean, inline_coerce=inline_coerce,
    )

    if conv == 0 and keep == 0:
        print(f"  ⏭  {path.name}（无 $...$ 公式）")
        return 0, 0

    if dry_run:
        print(f"  [SCAN] {path.name}: 可转换 {conv} 个伪公式 / 保留 {keep} 个真公式")
        return conv, keep

    target = output or path
    if target == path and backup:
        target.with_suffix(target.suffix + ".bak").write_text(text, encoding="utf-8")
    target.write_text(new_text, encoding="utf-8")
    arrow = "→ 原地覆盖" if target == path else f"→ {target.name}"
    print(f"  [OK] {path.name}: 转换 {conv} / 保留 {keep} {arrow}")
    return conv, keep


def main():
    ap = argparse.ArgumentParser(
        description="把 markdown 里的伪 LaTeX 公式（单位/化学式）还原为纯文本",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("input", help="输入 .md 文件或目录")
    ap.add_argument("-o", "--output", help="输出文件（仅单文件）")
    ap.add_argument("-r", "--recursive", action="store_true", help="递归处理目录")
    ap.add_argument("--no-backup", action="store_true", help="原地覆盖不保留 .bak")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写文件")
    ap.add_argument(
        "--mode",
        choices=["flatten_to_ascii", "preserve_unicode"],
        default="flatten_to_ascii",
        help="flatten_to_ascii=RAG 友好默认（m³→m3，Cᵢ→Ci）；preserve_unicode=保留 Unicode（兼容旧库）",
    )
    ap.add_argument(
        "--config",
        default=None,
        help="单位/映射配置文件路径，默认 ./config/units.json",
    )
    ap.add_argument(
        "--no-block-clean",
        action="store_true",
        help="禁用块公式 $$..$$ 真公式轻噪声清洗（默认开启）",
    )
    ap.add_argument(
        "--no-inline-coerce",
        action="store_true",
        help="禁用行内 $..$ 强转策略（回到原始 is_complex_formula 判定）",
    )
    args = ap.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        sys.exit(f"[ERROR] 路径不存在：{input_path}")

    cfg_path = Path(args.config) if args.config else None
    config = load_units_config(cfg_path)

    backup = not args.no_backup
    block_clean = not args.no_block_clean
    inline_coerce = not args.no_inline_coerce
    total_files = total_conv = total_keep = 0

    if input_path.is_file():
        output = Path(args.output) if args.output else None
        c, k = process_file(
            input_path, output, backup, args.dry_run,
            mode=args.mode, config=config,
            block_clean=block_clean, inline_coerce=inline_coerce,
        )
        total_files = 1
        total_conv, total_keep = c, k
    else:
        files = sorted(input_path.glob("**/*.md" if args.recursive else "*.md"))
        if not files:
            sys.exit("[ERROR] 未找到 .md 文件（试试加 -r 递归）")
        print(
            f"[DIR] 找到 {len(files)} 个 .md 文件 / 模式 = {args.mode} "
            f"/ block_clean={block_clean} / inline_coerce={inline_coerce}\n"
        )
        for f in files:
            c, k = process_file(
                f, None, backup, args.dry_run,
                mode=args.mode, config=config,
                block_clean=block_clean, inline_coerce=inline_coerce,
            )
            total_conv += c
            total_keep += k
            total_files += 1

    action = "可转换" if args.dry_run else "转换"
    print(
        f"\n[DONE] 完成：处理 {total_files} 个文件，"
        f"{action} {total_conv} 个伪公式，保留 {total_keep} 个真公式"
    )


if __name__ == "__main__":
    main()
