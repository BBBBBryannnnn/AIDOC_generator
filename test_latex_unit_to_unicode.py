"""
test_latex_unit_to_unicode.py

latex_unit_to_unicode.py 的回归测试套件。

目的：把当前 convert_simple_latex / process_md_text 等函数的真实行为钉死，
后续拆函数、改 range(5) -> while、调整正则顺序时，一旦行为变化测试立刻报红。

运行：
    pytest test_latex_unit_to_unicode.py -v
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from latex_unit_to_unicode import (
    convert_simple_latex,
    to_unicode_super,
    to_unicode_sub,
    process_md_text,
    is_complex_formula,
    _has_equation_with_variables,
    clean_bare_wrapper_commands,
    flatten_unicode_scripts_outside_formula,
    _strip_wrappers,
    _convert_superscripts,
    _convert_subscripts,
    _replace_symbols,
    _strip_residual_braces,
    _collapse_spaces,
    load_units_config,
)


# ============================================================
# 1. 上下标 Unicode 转换（to_unicode_super / to_unicode_sub）
# ============================================================
class TestUnicodeScripts:
    def test_super_digits(self):
        assert to_unicode_super("3") == "³"
        assert to_unicode_super("2") == "²"
        assert to_unicode_super("0") == "⁰"

    def test_super_letters(self):
        assert to_unicode_super("i") == "ⁱ"
        assert to_unicode_super("n") == "ⁿ"

    def test_super_mixed(self):
        assert to_unicode_super("0i") == "⁰ⁱ"

    def test_super_unknown_char_kept(self):
        # 不在映射表里的字符原样保留
        assert to_unicode_super("Q") == "Q"

    def test_sub_digits(self):
        assert to_unicode_sub("0") == "₀"
        assert to_unicode_sub("5") == "₅"

    def test_sub_letters(self):
        assert to_unicode_sub("i") == "ᵢ"
        assert to_unicode_sub("r") == "ᵣ"

    def test_sub_strips_whitespace(self):
        assert to_unicode_sub(" 0 ") == "₀"


# ============================================================
# 2. convert_simple_latex —— 伪公式 LaTeX → Unicode
#    钉住当前 6 步流水线的真实输出
# ============================================================
class TestConvertSimpleLatex:
    # --- 步骤 1：去包装命令 ---
    def test_strip_mathbf_brace(self):
        assert convert_simple_latex(r"\mathbf{X}") == "X"

    def test_strip_mathrm_brace(self):
        assert convert_simple_latex(r"\mathrm{NA}") == "NA"

    def test_strip_paren_variant(self):
        # \mathrm(NA) 圆括号变体
        assert convert_simple_latex(r"\mathrm(NA)") == "NA"

    def test_strip_nested_wrappers(self):
        # 嵌套两层包装
        assert convert_simple_latex(r"\mathbf{\mathrm{X}}") == "X"

    # --- 步骤 2：上标 ---
    def test_super_brace(self):
        assert convert_simple_latex(r"m^{3}") == "m³"

    def test_super_single_char(self):
        assert convert_simple_latex(r"m^2") == "m²"

    def test_super_with_symbol_inside(self):
        # ^{} 内含 \circ 等命令应先替换再转上标
        assert convert_simple_latex(r"x^{\circ}") == "x°"

    # --- 步骤 3：下标 ---
    def test_sub_brace(self):
        assert convert_simple_latex(r"C_{i}") == "Cᵢ"

    def test_sub_single_char(self):
        assert convert_simple_latex(r"C_0") == "C₀"

    # --- 步骤 4：符号映射（顺序敏感，重点钉死） ---
    def test_symbol_leq_not_broken(self):
        # \leq 不能被 \le 先吃掉变成 ≤q
        assert convert_simple_latex(r"\leq") == "≤"

    def test_symbol_le(self):
        assert convert_simple_latex(r"\le") == "≤"

    def test_symbol_cdot(self):
        assert convert_simple_latex(r"\cdot") == "·"

    def test_symbol_times(self):
        assert convert_simple_latex(r"\times") == "×"

    def test_symbol_alpha(self):
        assert convert_simple_latex(r"\alpha") == "α"

    # --- 步骤 5：去残留花括号 ---
    def test_strip_residual_braces(self):
        assert convert_simple_latex(r"{S_{0}}") == "S₀"

    # --- 步骤 6：去空格 ---
    def test_collapse_spaces(self):
        assert convert_simple_latex(r"\mathbf{m} ^{3}") == "m³"

    # --- 综合真实场景 ---
    def test_unit_flow_rate(self):
        # MinerU 典型输出：m³/(m²·d)
        assert convert_simple_latex(r"m^{3}/(m^{2}\cdot d)") == "m³/(m²·d)"

    def test_mathbf_unit(self):
        assert convert_simple_latex(r"\mathbf{m}^{3}") == "m³"

    def test_frac_not_in_symbol_map_kept_as_text(self):
        # \frac 不在 SYMBOL_MAP，去空格后粘在一起——钉住当前行为
        assert convert_simple_latex(r"\frac {Q} {N}") == r"\fracQN"


# ============================================================
# 3. is_complex_formula —— 真公式判定
# ============================================================
class TestIsComplexFormula:
    def test_frac_is_complex(self):
        assert is_complex_formula(r"\frac{a}{b}") is True

    def test_int_is_complex(self):
        assert is_complex_formula(r"\int_0^1 x dx") is True

    def test_simple_unit_not_complex(self):
        assert is_complex_formula(r"\mathbf{m}^{3}") is False

    def test_cdot_not_complex(self):
        assert is_complex_formula(r"m^{2}\cdot d") is False


# ============================================================
# 4. _has_equation_with_variables —— = 辅助信号
# ============================================================
class TestEquationWithVariables:
    def test_no_equals(self):
        assert _has_equation_with_variables(r"m^{3}") is False

    def test_both_sides_variables(self):
        # 1 m = 100 cm：两侧都有字母 → True
        assert _has_equation_with_variables(r"1 m = 100 cm") is True

    def test_both_sides_numbers(self):
        # 100 = 100：两侧纯数字 → False
        assert _has_equation_with_variables(r"100 = 100") is False

    def test_one_side_empty(self):
        assert _has_equation_with_variables(r"= 100") is False

    def test_latex_command_counts_as_variable(self):
        # \mathbf{x} = y：左侧 LaTeX 命令含字母 → True
        assert _has_equation_with_variables(r"\mathbf{x} = y") is True


# ============================================================
# 5. process_md_text —— 整体流程（行内/块公式 + flatten）
# ============================================================
class TestProcessMdText:
    def test_inline_pseudo_formula_converted(self):
        # flatten_to_ascii 模式：m³ 会被进一步降为 m3
        out, conv, kept = process_md_text("$m^{3}$ 行内")
        assert "m3" in out
        assert conv == 1 and kept == 0

    def test_inline_frac_kept(self):
        out, conv, kept = process_md_text(r"$\frac{a}{b}$ 真公式保留")
        assert r"\frac{a}{b}" in out
        assert kept == 1

    def test_block_int_kept(self):
        out, conv, kept = process_md_text(r"$$\int_0^1 x dx$$ 块公式")
        assert r"\int" in out
        assert kept == 1

    def test_unit_outside_formula_flattened(self):
        # 公式外的 Unicode 上下标降为 ASCII
        out, _, _ = process_md_text("m³/(m²·d) 是单位")
        assert "m3" in out and "m2" in out

    def test_variable_outside_formula_flattened(self):
        out, _, _ = process_md_text("Ci / C0i 变量")
        # 已经是 ASCII，flatten 不改变
        assert "Ci" in out

    def test_mineru_typical_pseudo_formula(self):
        # MinerU 把 m³/(m²·d) 识别成伪 LaTeX
        inp = r"$\mathbf{m}^{3}/(\mathbf{m}^{2}{\cdot}\mathbf{d})$"
        out, conv, kept = process_md_text(inp)
        assert "m3/(m2·d)" in out
        assert conv == 1 and kept == 0

    def test_equation_with_variables_kept(self):
        # = 两侧有变量 → 保留为公式
        out, conv, kept = process_md_text("$1 m = 100 cm$")
        assert kept == 1
        assert "$" in out  # 仍是公式形态

    def test_backslash_space_inside_braces(self):
        # ${\ K}_{1}$ 里的 \ 空格命令应被清理
        out, conv, kept = process_md_text(r"${\ K}_{1}$------系数")
        assert "\\" not in out
        assert "K" in out

    def test_backslash_space_leading(self):
        # $\ \gamma_{b}$ 前导 \ 空格命令
        out, conv, kept = process_md_text(r"$\ \gamma_{b}$------容重")
        assert "\\" not in out or r"\gamma" in out  # gamma 可能保留为 LaTeX

    def test_backslash_space_multiple(self):
        # 多个 \ 空格命令混合出现
        out, _, _ = process_md_text(r"$\ L \ $ test")
        assert r"\ " not in out


# ============================================================
# 6. clean_bare_wrapper_commands —— 裸露 LaTeX 残渣清理
# ============================================================
class TestCleanBareWrapper:
    def test_bare_brace(self):
        out, n = clean_bare_wrapper_commands(r"前 \mathbf{X} 后")
        assert "X" in out and n >= 1

    def test_bare_paren(self):
        out, n = clean_bare_wrapper_commands(r"\mathrm(NA)")
        assert "NA" in out

    def test_formula_protected(self):
        # $...$ 内的 \mathbf 不应被清理
        inp = r"$\mathbf{m}^{3}$"
        out, n = clean_bare_wrapper_commands(inp)
        assert r"\mathbf" in out  # 公式内保留

    def test_bare_attached_non_letter(self):
        # \bfΠ → Π
        out, n = clean_bare_wrapper_commands(r"\bfΠ(\bfq)")
        assert "Π" in out and "q" in out


# ============================================================
# 7. flatten_unicode_scripts_outside_formula —— 公式外降 ASCII
# ============================================================
class TestFlattenOutsideFormula:
    def test_super_outside_flattened(self):
        out, n = flatten_unicode_scripts_outside_formula("m³")
        assert out == "m3" and n == 1

    def test_sub_outside_flattened(self):
        out, n = flatten_unicode_scripts_outside_formula("Cᵢ")
        assert out == "Ci" and n == 1

    def test_formula_protected(self):
        # 公式块内的 上下标不降
        inp = "$m³$"
        out, n = flatten_unicode_scripts_outside_formula(inp)
        assert "m³" in out  # 公式内保留

    def test_operator_kept(self):
        # ≤ ± × 等不在映射表，保留
        out, n = flatten_unicode_scripts_outside_formula("a ≤ b")
        assert "≤" in out

    def test_greek_kept(self):
        out, _ = flatten_unicode_scripts_outside_formula("α β γ")
        assert "α" in out and "β" in out


# ============================================================
# 8. 拆出来的 6 个小函数 —— 独立单元测试
#    每个 _xxx 函数只测它自己那一步，不依赖其他步骤
# ============================================================
class TestStripWrappers:
    def test_brace(self):
        assert _strip_wrappers(r"\mathbf{X}") == "X"

    def test_paren(self):
        assert _strip_wrappers(r"\mathrm(NA)") == "NA"

    def test_nested(self):
        assert _strip_wrappers(r"\mathbf{\mathrm{X}}") == "X"

    def test_no_wrapper(self):
        assert _strip_wrappers("m^{3}") == "m^{3}"

    def test_text_wrapper(self):
        assert _strip_wrappers(r"\text{kg}") == "kg"

    def test_bare_attach_non_letter(self):
        r"""mathrm°C → °C（命令紧跟非字母字符）"""
        assert _strip_wrappers(r"\mathrm°C") == "°C"

    def test_bare_attach_symbol(self):
        """\bfΠ → Π"""
        assert _strip_wrappers(r"\bfΠ") == "Π"

    def test_short_letter_boundary(self):
        """\bfq → q（短命令 + 单字母 + 非字母边界）"""
        assert _strip_wrappers(r"\bfq)") == "q)"

    def test_short_letter_end(self):
        """\rmX → X（短命令 + 单字母 + 字符串结尾）"""
        assert _strip_wrappers(r"\rmX") == "X"

    def test_long_cmd_not_misatken_as_short(self):
        """\bfseries 不应被短命令规则误伤"""
        assert _strip_wrappers(r"\bfseries{x}") == r"\bfseries{x}"


class TestConvertSuperscripts:
    def test_brace(self):
        assert _convert_superscripts(r"m^{3}") == "m³"

    def test_single_char(self):
        assert _convert_superscripts(r"m^2") == "m²"

    def test_symbol_inside(self):
        assert _convert_superscripts(r"x^{\circ}") == "x°"

    def test_no_super(self):
        assert _convert_superscripts("m3") == "m3"


class TestConvertSubscripts:
    def test_brace(self):
        assert _convert_subscripts(r"C_{i}") == "Cᵢ"

    def test_single_char(self):
        assert _convert_subscripts(r"C_0") == "C₀"

    def test_no_sub(self):
        assert _convert_subscripts("C0") == "C0"


class TestReplaceSymbols:
    def test_leq_not_broken_by_le(self):
        # 顺序敏感：\leq 不能被 \le 先吃成 ≤q
        assert _replace_symbols(r"\leq") == "≤"

    def test_le(self):
        assert _replace_symbols(r"\le") == "≤"

    def test_cdot(self):
        assert _replace_symbols(r"\cdot") == "·"

    def test_no_symbol(self):
        assert _replace_symbols("m3") == "m3"

    def test_multiple(self):
        assert _replace_symbols(r"\le \cdot \times") == "≤ · ×"


class TestStripResidualBraces:
    def test_single(self):
        assert _strip_residual_braces("{S}") == "S"

    def test_nested(self):
        assert _strip_residual_braces("{{S}}") == "S"

    def test_no_brace(self):
        assert _strip_residual_braces("m3") == "m3"

    def test_preserves_content(self):
        # 递归剥所有花括号，连内层 {0} 也剥
        assert _strip_residual_braces("{S_{0}}") == "S_0"


class TestCollapseSpaces:
    def test_single_space(self):
        assert _collapse_spaces("a b") == "ab"

    def test_multiple_spaces(self):
        assert _collapse_spaces("a   b") == "ab"

    def test_no_space(self):
        assert _collapse_spaces("m3") == "m3"

    def test_newline(self):
        assert _collapse_spaces("a\nb") == "ab"


# ============================================================
# 9. 配置加载（load_units_config）
# ============================================================
class TestLoadUnitsConfig:
    def test_default_config_loads(self):
        # 默认配置文件能正常加载，且包含所有必需字段
        cfg = load_units_config()
        for key in ("ascii_to_super", "ascii_to_sub", "super_to_ascii",
                    "sub_to_ascii", "latex_symbol_map", "complex_latex_markers"):
            assert key in cfg, f"配置缺少字段: {key}"

    def test_missing_file_raises(self):
        # 配置文件缺失时直接报错，不再降级兜底
        import pytest
        with pytest.raises(FileNotFoundError):
            load_units_config(Path("nonexistent_config.json"))

    def test_super_and_inverse_consistent(self):
        # ascii_to_super 与 super_to_ascii 互为逆映射，抽样校验一致性
        cfg = load_units_config()
        fwd = cfg["ascii_to_super"]
        rev = cfg["super_to_ascii"]
        for k, v in fwd.items():
            if v in rev:
                assert rev[v] == k, f"逆映射不一致: {k} -> {v} -> {rev[v]}"
