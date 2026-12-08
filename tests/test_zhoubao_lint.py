import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "zhoubao_lint.py"
spec = importlib.util.spec_from_file_location("zhoubao_lint", SCRIPT_PATH)
linter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(linter)


VALID_PREV_XML = """<p><b>模块一：客户端版本交付</b></p>
<ol>
  <li><b>事项</b>：推进 v2.1 版本提审与回归</li>
  <li><b>进展</b>：<ol>
    <li>完成 v2.1 提审包核对，11 月 27 日通过应用商店审核。</li>
  </ol></li>
</ol>
<hr/>
<p><b>模块二：异常提醒优化</b></p>
<ol>
  <li><b>进展</b>：<ol>
    <li>补齐离线重连规则文档 <cite type="doc" doc-id="DOC_PREV_1" file-type="wiki"/>。</li>
  </ol></li>
</ol>
"""

VALID_CUR_XML = """<p><b>模块一：客户端版本交付</b></p>
<ol>
  <li><b>事项</b>：完成 v2.2 版本发布与线上观察</li>
  <li><b>进展</b>：<ol>
    <li>完成 v2.2 提审准备，12 月 4 日通过应用商店审核并发布。</li>
    <li>同步需求文档 <cite type="doc" doc-id="DOC_CUR_1" file-type="wiki"/> 并核对埋点。</li>
  </ol></li>
</ol>
<hr/>
<p><b>模块二：数据回传兼容</b></p>
<ol>
  <li><b>进展</b>：<ol>
    <li>对齐跨版本兼容规则，项目单见 <a href="https://project.example.com/item/101">客户端与固件跨版本兼容规则评审需求</a>。</li>
  </ol></li>
</ol>
"""

VALID_MD_DRAFT = """**模块一：客户端版本交付**

1. **事项**：完成 v2.2 版本发布与线上观察
2. **进展**：
    1. 完成 v2.2 提审准备，**12 月 4 日**通过应用商店审核并发布。
    2. 对齐「**跨版本兼容规则**」并补充[客户端与固件跨版本兼容规则评审文档](https://example.com/doc/101)。
3. **下周计划**：
    1. 跟进 v2.2 线上反馈并启动 v2.3 需求评审。
"""


class ZhoubaoLintXmlTests(unittest.TestCase):
    def test_valid_xml_with_prev_fingerprint_passes(self):
        res = linter.lint_xml(VALID_CUR_XML, prev_xml=VALID_PREV_XML)
        self.assertTrue(res["ok"], res["errors"])
        self.assertTrue(res["fingerprint"]["has_hr"])
        self.assertTrue(res["prev_fingerprint"]["has_hr"])

    def test_feishu_doc_plain_a_tag_rejected(self):
        bad_xml = (
            '<p>更新文档 <a href="https://example.feishu.cn/wiki/ABC12345">客户端兼容方案完整标题</a></p><hr/>'
        )
        res = linter.lint_xml(bad_xml)
        codes = {e["code"] for e in res["errors"]}
        self.assertIn("FEISHU_DOC_A_TAG", codes)

    def test_short_anchor_blacklist_rejected_while_full_title_passes(self):
        for term in ("方案", "需求单", "版本单", "使用说明", "协议梳理", "上架结果", "纪要", "安卓上架结果"):
            bad_xml = f'<p>见 <a href="https://project.example.com/1">{term}</a></p>'
            res = linter.lint_xml(bad_xml)
            codes = {e["code"] for e in res["errors"]}
            self.assertIn("SHORT_ANCHOR_TEXT", codes, f"Expected failure for {term}")

        ok_xml = '<p>见 <a href="https://project.example.com/1">客户端离线缓存协议梳理与边界说明</a></p>'
        res_ok = linter.lint_xml(ok_xml)
        self.assertTrue(res_ok["ok"], res_ok["errors"])

    def test_multi_date_log_rejected_but_version_and_single_date_pass(self):
        bad_xml_dates = "<ol><li>11月28日拉会，12月1日改稿，12月3日再次对齐并定稿。</li></ol>"
        res1 = linter.lint_xml(bad_xml_dates)
        self.assertIn("MULTI_DATE_LOG", {e["code"] for e in res1["errors"]})

        bad_xml_weekdays = "<ol><li>周二拉会讨论兼容，周三修改三版，周四和后端对齐。</li></ol>"
        res2 = linter.lint_xml(bad_xml_weekdays)
        self.assertIn("MULTI_DATE_LOG", {e["code"] for e in res2["errors"]})

        ok_xml = "<ol><li>完成 v2.3.1 版本回归，12 月 4 日通过应用商店审核。</li></ol>"
        res3 = linter.lint_xml(ok_xml)
        self.assertTrue(res3["ok"], res3["errors"])

    def test_risk_and_resource_fields_blocked_by_default_and_whitelist_checked(self):
        xml_with_risk = "<ol><li><b>风险</b>：外部审核卡住，可能影响发版。</li></ol>"
        res_default = linter.lint_xml(xml_with_risk)
        self.assertIn("FORBIDDEN_RISK_FIELD", {e["code"] for e in res_default["errors"]})

        res_allowed = linter.lint_xml(xml_with_risk, allow_risk=True)
        self.assertTrue(res_allowed["ok"], res_allowed["errors"])

        xml_routine = "<ol><li><b>风险</b>：测试时间紧，部分用例待回归。</li></ol>"
        res_routine = linter.lint_xml(xml_routine, allow_risk=True)
        self.assertIn("NON_WHITELIST_RISK", {e["code"] for e in res_routine["errors"]})

        xml_resource = "<ol><li><b>需要的资源</b>：研发与测试配合。</li></ol>"
        res_resource = linter.lint_xml(xml_resource, allow_risk=True)
        self.assertIn("FORBIDDEN_RESOURCE_FIELD", {e["code"] for e in res_resource["errors"]})

    def test_missing_hr_when_prev_has_hr_fails(self):
        no_hr_xml = "<p><b>模块一</b></p><ol><li>完成评审。</li></ol>"
        res = linter.lint_xml(no_hr_xml, prev_xml=VALID_PREV_XML)
        self.assertIn("MISSING_HR_DIVIDER", {e["code"] for e in res["errors"]})

    def test_char_budget_exceeded_fails(self):
        long_xml = "<p>" + ("推进版本联调与验证。" * 30) + "</p>"
        res = linter.lint_xml(long_xml, prev_chars=200)
        self.assertIn("CHAR_BUDGET_EXCEEDED", {e["code"] for e in res["errors"]})


class ZhoubaoLintMdTests(unittest.TestCase):
    def test_valid_md_draft_passes(self):
        res = linter.lint_md(VALID_MD_DRAFT)
        self.assertTrue(res["ok"], res["errors"])

    def test_text_code_block_and_missing_bold_fail(self):
        bad_md = "```text\n模块一\n1. 完成发布\n```\n"
        res = linter.lint_md(bad_md)
        codes = {e["code"] for e in res["errors"]}
        self.assertIn("CODE_BLOCK_DOWNGRADE", codes)
        self.assertIn("MISSING_BOLD", codes)

    def test_dual_version_output_fails(self):
        bad_md = "**方式一：直接拖选复制**\n\n1. **进展**：完成评审。\n\n**方式二：Markdown 原文**\n\n1. **进展**：完成评审。\n"
        res = linter.lint_md(bad_md)
        self.assertIn("DUAL_VERSION_OUTPUT", {e["code"] for e in res["errors"]})

    def test_fake_alpha_blank_line_and_cjk_bare_asterisk_fail(self):
        bad_md = (
            "**模块一**\n\n"
            "1. **进展**：完成**「兼容性评审」**\n\n"
            "    a. 子项一\n\n"
            "    b. 子项二\n"
        )
        res = linter.lint_md(bad_md)
        codes = {e["code"] for e in res["errors"]}
        self.assertIn("BARE_ASTERISK_CJK_PUNCT", codes)
        self.assertIn("FAKE_ALPHA_LIST", codes)
        self.assertIn("LIST_BLANK_LINE", codes)

    def test_numeric_nested_list_blank_line_and_bad_indent_fail(self):
        bad_md = (
            "**模块一**\n\n"
            "1. **进展**：\n\n"
            "  1. 缩进错误且前方插空行\n\n"
            "    2. 同级子项间插空行\n"
        )
        res = linter.lint_md(bad_md)
        codes = {e["code"] for e in res["errors"]}
        self.assertIn("BAD_LIST_INDENT", codes)
        self.assertIn("LIST_BLANK_LINE", codes)

    def test_md_short_anchor_fails(self):
        bad_md = "**模块一**\n\n1. **进展**：补齐[协议梳理](https://example.com/1)。\n"
        res = linter.lint_md(bad_md)
        self.assertIn("SHORT_ANCHOR_TEXT", {e["code"] for e in res["errors"]})

    def test_cli_xml_and_md_json_modes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prev_path = Path(tmpdir) / "prev.xml"
            cur_path = Path(tmpdir) / "cur.xml"
            prev_path.write_text(VALID_PREV_XML, encoding="utf-8")
            cur_path.write_text(VALID_CUR_XML, encoding="utf-8")

            proc_xml = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "--xml",
                    str(cur_path),
                    "--prev-xml",
                    str(prev_path),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_xml.returncode, 0, proc_xml.stderr)
            self.assertTrue(json.loads(proc_xml.stdout)["ok"])

        proc_md = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--md", "-", "--json"],
            input=VALID_MD_DRAFT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_md.returncode, 0, proc_md.stderr)
        self.assertTrue(json.loads(proc_md.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
