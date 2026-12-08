#!/usr/bin/env python3
"""Read-only preflight linter for txxzhoubao (Feishu XML & Markdown drafts)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SHORT_ANCHOR_TERMS = (
    "方案",
    "需求单",
    "版本单",
    "使用说明",
    "协议梳理",
    "上架结果",
    "纪要",
)

FEISHU_DOC_URL_RE = re.compile(
    r"https?://[^/\s\"']*(?:feishu\.cn|larkoffice\.com)/(?:wiki|docx|docs)/",
    re.IGNORECASE,
)
XML_A_TAG_RE = re.compile(
    r"<a\b[^>]*\bhref\s*=\s*([\"'])(.*?)\1[^>]*>(.*?)</a>",
    re.IGNORECASE | re.DOTALL,
)
XML_HR_RE = re.compile(r"<hr\b[^>]*/?>", re.IGNORECASE)
XML_OL_RE = re.compile(r"<ol\b", re.IGNORECASE)
XML_UL_RE = re.compile(r"<ul\b", re.IGNORECASE)
XML_CITE_RE = re.compile(r"<cite\b", re.IGNORECASE)
XML_TAG_RE = re.compile(r"<[^>]+>")
XML_BLOCK_ITEM_RE = re.compile(r"<(li|p)\b[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
XML_NESTED_LIST_RE = re.compile(r"<(?:ol|ul)\b.*?</(?:ol|ul)>", re.IGNORECASE | re.DOTALL)

CODE_FENCE_RE = re.compile(r"^\s*(`{3,})(.*)$")
TEXT_FENCE_RE = re.compile(r"^\s*`{3,}\s*(?:text|txt|plain)?\s*$", re.IGNORECASE)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
BOLD_SPAN_RE = re.compile(r"\*\*[^*\n]+?\*\*")
MD_LINK_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
OPEN_CJK_PUNCTS = set("「『“‘（【《")
CLOSE_CJK_PUNCTS = set("」』”’）】》")
FAKE_ALPHA_SUBITEM_RE = re.compile(r"^\s+[a-z]\.(?:\s|$)")
LIST_ITEM_RE = re.compile(r"^(\s*)(?:(\d+)\.|([-*+]))\s+\S")
FOOTER_RULE_RE = re.compile(r"^\s*---\s*$")

VERSION_TOKEN_RE = re.compile(
    r"(?:\b[vV]\d+(?:\.\d+)+|\b\d+\.\d+\.\d+\b|\d{1,2}:\d{2}(?::\d{2})?)"
)
CN_DATE_RE = re.compile(r"\d{1,2}\s*月\s*\d{1,2}(?:\s*[-~–—至]\s*\d{1,2})?\s*[日号]")
ISO_DATE_RE = re.compile(r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b")
NUM_DATE_RE = re.compile(r"(?<![a-zA-Z0-9.])(\d{1,2})[./-](\d{1,2})(?![0-9.xX%])")
WEEKDAY_RE = re.compile(r"(?:周|星期)[一二三四五六日天]")

RISK_FIELD_RE = re.compile(
    r"^\s*(?:[-*+]|\d+\.)?\s*(?:\*\*)?(风险(?:提示|点|说明)?|需要(?:的)?资源|所需资源)(?:\*\*)?\s*[：:]\s*(.*)$"
)
ROUTINE_NON_RISK_RE = re.compile(
    r"测试(?:时间)?紧|待回归|待联调|待排期|排期紧张|待细化|暂未验收|尚未验收|待核对"
)
HARD_BLOCKER_HINT_RE = re.compile(r"跳票|阻塞|被拒|拒审|卡住|拍板|升级|审核|发版受阻")


def _strip_tags(fragment: str) -> str:
    return XML_TAG_RE.sub("", fragment)


def _visible_chars(text: str) -> int:
    return len(re.sub(r"\s+", "", text))


def _is_short_anchor(anchor_text: str) -> bool:
    cleaned = re.sub(r"[\s\[\]【】()（）《》「」『』]", "", anchor_text)
    if not cleaned:
        return False
    if cleaned in SHORT_ANCHOR_TERMS:
        return True
    if len(cleaned) <= 6 and any(term in cleaned for term in SHORT_ANCHOR_TERMS):
        return True
    return False


def _count_dates_in_line(text: str) -> tuple[int, int]:
    """Return (explicit_date_count, weekday_count) while ignoring version numbers."""
    scrubbed = VERSION_TOKEN_RE.sub(" ", text)

    date_count = 0
    for pattern in (ISO_DATE_RE, CN_DATE_RE):
        matches = list(pattern.finditer(scrubbed))
        date_count += len(matches)
        scrubbed = pattern.sub(" ", scrubbed)

    for m in NUM_DATE_RE.finditer(scrubbed):
        month, day = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            date_count += 1

    weekday_count = len(WEEKDAY_RE.findall(scrubbed))
    return date_count, weekday_count


def _find_bad_bold_spans(line: str) -> tuple[bool, bool]:
    positions = [m.start() for m in re.finditer(r"\*\*", line)]
    if not positions:
        return False, False
    if len(positions) % 2 != 0:
        return True, False
    for i in range(0, len(positions), 2):
        inner = line[positions[i] + 2 : positions[i + 1]]
        if not inner or inner[0].isspace() or inner[-1].isspace():
            return True, False
        if inner[0] in OPEN_CJK_PUNCTS or inner[-1] in CLOSE_CJK_PUNCTS:
            return False, True
    return False, False


def extract_xml_fingerprint(xml_text: str) -> dict:
    """Extract structural fingerprint from a Feishu cell XML snippet."""
    plain = _strip_tags(xml_text)
    hr_count = len(XML_HR_RE.findall(xml_text))
    return {
        "has_hr": hr_count > 0,
        "hr_count": hr_count,
        "has_ol": bool(XML_OL_RE.search(xml_text)),
        "has_ul": bool(XML_UL_RE.search(xml_text)),
        "has_cite": bool(XML_CITE_RE.search(xml_text)),
        "has_fullwidth_space": "\u3000" in plain,
        "char_count": _visible_chars(plain),
    }


def _check_budget(
    char_count: int,
    prev_chars: int | None,
    errors: list,
    warnings: list,
) -> None:
    if prev_chars is None or prev_chars <= 0:
        return
    ratio = char_count / prev_chars
    if ratio > 1.1:
        errors.append(
            {
                "code": "CHAR_BUDGET_EXCEEDED",
                "line": 1,
                "message": f"本期可见字数 {char_count} 约为上期（{prev_chars} 字）的 {ratio:.2f}x，超出 0.8x-1.1x 硬预算",
                "excerpt": "",
            }
        )
    elif ratio < 0.8:
        warnings.append(
            {
                "code": "CHAR_BUDGET_LOW",
                "line": 1,
                "message": f"本期可见字数 {char_count} 约为上期（{prev_chars} 字）的 {ratio:.2f}x，低于 0.8x，请确认无遗漏",
                "excerpt": "",
            }
        )


def _check_risk_line(
    line_text: str,
    line_no: int,
    allow_risk: bool,
    risk_counter: list[int],
    errors: list,
) -> None:
    m = RISK_FIELD_RE.match(line_text.strip())
    if not m:
        return
    field_name, body = m.group(1), m.group(2).strip()
    if "资源" in field_name:
        errors.append(
            {
                "code": "FORBIDDEN_RESOURCE_FIELD",
                "line": line_no,
                "message": "禁止单列「需要的资源」栏，跨团队配合需求请一句话并入进展或下周计划",
                "excerpt": line_text.strip()[:80],
            }
        )
        return

    risk_counter[0] += 1
    if not allow_risk:
        errors.append(
            {
                "code": "FORBIDDEN_RISK_FIELD",
                "line": line_no,
                "message": "风险栏默认 0 条；仅当同时满足硬阻塞+跳票/拒审+需拍板时才允许保留 1 行（并通过 --allow-risk 放行）",
                "excerpt": line_text.strip()[:80],
            }
        )
        return

    if risk_counter[0] > 1:
        errors.append(
            {
                "code": "EXCESSIVE_RISK_ITEMS",
                "line": line_no,
                "message": "满足白名单条件时每期/每模块最多保留 1 行硬阻塞风险，禁止多处铺写",
                "excerpt": line_text.strip()[:80],
            }
        )
    elif ROUTINE_NON_RISK_RE.search(body) and not HARD_BLOCKER_HINT_RE.search(body):
        errors.append(
            {
                "code": "NON_WHITELIST_RISK",
                "line": line_no,
                "message": "常规「测试紧/待回归/待排期/待联调」严禁单列风险栏",
                "excerpt": line_text.strip()[:80],
            }
        )


def lint_xml(
    xml_text: str,
    prev_xml: str | None = None,
    require_hr: bool = False,
    prev_chars: int | None = None,
    allow_risk: bool = False,
) -> dict:
    """Lint Feishu DocxXML cell content before writing to cloud doc."""
    errors = []
    warnings = []
    cur_fp = extract_xml_fingerprint(xml_text)
    prev_fp = extract_xml_fingerprint(prev_xml) if prev_xml is not None else None

    for m in XML_A_TAG_RE.finditer(xml_text):
        href = m.group(2).strip()
        anchor = _strip_tags(m.group(3)).strip()
        line_no = xml_text[: m.start()].count("\n") + 1
        if FEISHU_DOC_URL_RE.search(href):
            errors.append(
                {
                    "code": "FEISHU_DOC_A_TAG",
                    "line": line_no,
                    "message": "飞书 Wiki/Docx 链接禁止使用普通 <a href>，请改用原生提及 <cite type=\"doc\" doc-id=\"TOKEN\" file-type=\"wiki|docx\"/>",
                    "excerpt": m.group(0).strip()[:80],
                }
            )
        if _is_short_anchor(anchor):
            errors.append(
                {
                    "code": "SHORT_ANCHOR_TEXT",
                    "line": line_no,
                    "message": f"超链接锚文本「{anchor}」命中短锚黑名单，请改为来源对象的完整原标题",
                    "excerpt": m.group(0).strip()[:80],
                }
            )

    if (require_hr or (prev_fp and prev_fp["has_hr"])) and not cur_fp["has_hr"]:
        errors.append(
            {
                "code": "MISSING_HR_DIVIDER",
                "line": 1,
                "message": "上期单元格包含模块分割线 <hr/>，本期 XML 缺失 <hr/>，请补齐以保持结构指纹一致",
                "excerpt": "",
            }
        )

    if prev_fp:
        if prev_fp["has_ol"] and not cur_fp["has_ol"]:
            warnings.append(
                {
                    "code": "LIST_TAG_DRIFT",
                    "line": 1,
                    "message": "上期单元格包含有序列表 <ol>，本期未检测到 <ol>，请确认编号层级与上期一致",
                    "excerpt": "",
                }
            )
        if prev_fp["has_fullwidth_space"] and not cur_fp["has_fullwidth_space"]:
            warnings.append(
                {
                    "code": "FULLWIDTH_SPACE_DRIFT",
                    "line": 1,
                    "message": "上期单元格包含全角空格缩进特征，本期未检测到，请核对缩进对齐",
                    "excerpt": "",
                }
            )

    risk_counter = [0]
    items_checked = False
    for m in XML_BLOCK_ITEM_RE.finditer(xml_text):
        items_checked = True
        line_no = xml_text[: m.start()].count("\n") + 1
        body_xml = XML_NESTED_LIST_RE.sub("", m.group(2))
        text_item = re.sub(r"\s+", " ", _strip_tags(body_xml)).strip()
        if not text_item:
            continue
        date_count, weekday_count = _count_dates_in_line(text_item)
        if date_count >= 2 or weekday_count >= 2:
            errors.append(
                {
                    "code": "MULTI_DATE_LOG",
                    "line": line_no,
                    "message": "单条进展仅允许 0-1 个交付日期，严禁按多日/多周几罗列过程流水账",
                    "excerpt": text_item[:80],
                }
            )
        _check_risk_line(text_item, line_no, allow_risk, risk_counter, errors)

    if not items_checked:
        for idx, raw_line in enumerate(_strip_tags(xml_text).splitlines(), start=1):
            text_item = raw_line.strip()
            if not text_item:
                continue
            date_count, weekday_count = _count_dates_in_line(text_item)
            if date_count >= 2 or weekday_count >= 2:
                errors.append(
                    {
                        "code": "MULTI_DATE_LOG",
                        "line": idx,
                        "message": "单条进展仅允许 0-1 个交付日期，严禁按多日/多周几罗列过程流水账",
                        "excerpt": text_item[:80],
                    }
                )
            _check_risk_line(text_item, idx, allow_risk, risk_counter, errors)

    effective_prev_chars = prev_chars
    if effective_prev_chars is None and prev_fp and prev_fp["char_count"] >= 100:
        effective_prev_chars = prev_fp["char_count"]
    _check_budget(cur_fp["char_count"], effective_prev_chars, errors, warnings)

    return {
        "ok": len(errors) == 0,
        "mode": "xml",
        "char_count": cur_fp["char_count"],
        "fingerprint": cur_fp,
        "prev_fingerprint": prev_fp,
        "errors": errors,
        "warnings": warnings,
    }


def lint_md(
    md_text: str,
    prev_chars: int | None = None,
    allow_risk: bool = False,
    allow_plain: bool = False,
    strip_footer: bool = False,
) -> dict:
    """Lint Markdown draft meant for direct copy-paste into Feishu."""
    raw_lines = md_text.splitlines()
    if strip_footer:
        trimmed = []
        for line in raw_lines:
            if FOOTER_RULE_RE.match(line):
                break
            trimmed.append(line)
        lines = trimmed
    else:
        lines = raw_lines

    body_text = "\n".join(lines)
    errors = []
    warnings = []

    if (
        ("方式一" in body_text and "方式二" in body_text)
        or ("版本一" in body_text and "版本二" in body_text)
        or ("直接拖选复制" in body_text and re.search(r"Markdown\s*原文", body_text, re.IGNORECASE))
    ):
        errors.append(
            {
                "code": "DUAL_VERSION_OUTPUT",
                "line": 1,
                "message": "对话草稿只允许输出 1 份可直接粘贴的富文本 Markdown，严禁同时输出「方式一+方式二」双版本",
                "excerpt": "",
            }
        )

    in_fence = False
    has_bold = False
    prev_nonempty_is_list = False
    saw_blank_since_list = False
    blank_line_no = 0
    risk_counter = [0]

    for idx, line in enumerate(lines, start=1):
        if CODE_FENCE_RE.match(line):
            if not in_fence:
                in_fence = True
                if not allow_plain and TEXT_FENCE_RE.match(line):
                    errors.append(
                        {
                            "code": "CODE_BLOCK_DOWNGRADE",
                            "line": idx,
                            "message": "对话交付供粘贴周报草稿严禁放进 ```text 代码块，请直接输出带加粗的富文本 Markdown",
                            "excerpt": line.strip()[:80],
                        }
                    )
            else:
                in_fence = False
            prev_nonempty_is_list = False
            saw_blank_since_list = False
            continue

        if in_fence:
            continue

        if not line.strip():
            if prev_nonempty_is_list and not saw_blank_since_list:
                saw_blank_since_list = True
                blank_line_no = idx
            continue

        stripped_code = INLINE_CODE_RE.sub("", line)

        if not allow_plain:
            if BOLD_SPAN_RE.search(stripped_code):
                has_bold = True

            has_unpaired, has_cjk_punct_wrap = _find_bad_bold_spans(stripped_code)
            if has_unpaired:
                errors.append(
                    {
                        "code": "UNPAIRED_BOLD_ASTERISK",
                        "line": idx,
                        "message": "检测到未成对或含首尾空白的裸露 ** 标记，请检查加粗闭合",
                        "excerpt": line.strip()[:80],
                    }
                )
            if has_cjk_punct_wrap:
                errors.append(
                    {
                        "code": "BARE_ASTERISK_CJK_PUNCT",
                        "line": idx,
                        "message": "中文引号/括号内加粗必须写作「**词**」或（**词**），严禁跨标点出现裸星号",
                        "excerpt": line.strip()[:80],
                    }
                )

            is_fake_alpha = bool(FAKE_ALPHA_SUBITEM_RE.match(line))
            if is_fake_alpha:
                errors.append(
                    {
                        "code": "FAKE_ALPHA_LIST",
                        "line": idx,
                        "message": "禁止手写缩进假字母子项 a./b.，请改用 4 空格紧缩嵌套列表（    1.）",
                        "excerpt": line.strip()[:80],
                    }
                )
                if prev_nonempty_is_list and saw_blank_since_list:
                    errors.append(
                        {
                            "code": "LIST_BLANK_LINE",
                            "line": blank_line_no,
                            "message": "同一列表的主项与子项或同级列表项之间禁止插入空行，防止粘贴进飞书断层",
                            "excerpt": line.strip()[:80],
                        }
                    )
                prev_nonempty_is_list = True
                saw_blank_since_list = False
            else:
                list_match = LIST_ITEM_RE.match(line)
                if list_match:
                    indent = list_match.group(1)
                    if "\t" in indent or (len(indent) > 0 and len(indent) % 4 != 0):
                        errors.append(
                            {
                                "code": "BAD_LIST_INDENT",
                                "line": idx,
                                "message": "嵌套列表缩进应为 4 空格倍数（二级 4 空格 `    1.`，三级 8 空格 `        - `）",
                                "excerpt": line.strip()[:80],
                            }
                        )
                    if prev_nonempty_is_list and saw_blank_since_list:
                        errors.append(
                            {
                                "code": "LIST_BLANK_LINE",
                                "line": blank_line_no,
                                "message": "同一列表的主项与子项或同级列表项之间禁止插入空行，防止粘贴进飞书断层",
                                "excerpt": line.strip()[:80],
                            }
                        )
                    prev_nonempty_is_list = True
                    saw_blank_since_list = False
                else:
                    prev_nonempty_is_list = False
                    saw_blank_since_list = False

        for link_m in MD_LINK_RE.finditer(stripped_code):
            anchor = link_m.group(1).strip()
            if _is_short_anchor(anchor):
                errors.append(
                    {
                        "code": "SHORT_ANCHOR_TEXT",
                        "line": idx,
                        "message": f"超链接锚文本「{anchor}」命中短锚黑名单，请改为来源对象的完整原标题",
                        "excerpt": link_m.group(0)[:80],
                    }
                )

        plain_line = MD_LINK_RE.sub(r"\1", stripped_code)
        plain_line = plain_line.replace("**", "")
        date_count, weekday_count = _count_dates_in_line(plain_line)
        if date_count >= 2 or weekday_count >= 2:
            errors.append(
                {
                    "code": "MULTI_DATE_LOG",
                    "line": idx,
                    "message": "单条进展仅允许 0-1 个交付日期，严禁按多日/多周几罗列过程流水账",
                    "excerpt": line.strip()[:80],
                }
            )
        _check_risk_line(plain_line, idx, allow_risk, risk_counter, errors)

    if not allow_plain and not has_bold:
        errors.append(
            {
                "code": "MISSING_BOLD",
                "line": 1,
                "message": "对话草稿缺少重点 **加粗**，请保留真实加粗（除非用户明确要求纯文本）",
                "excerpt": lines[0].strip()[:80] if lines else "",
            }
        )

    visible_md = MD_LINK_RE.sub(r"\1", body_text)
    visible_md = re.sub(r"[#*`>-]", "", visible_md)
    char_count = _visible_chars(visible_md)
    _check_budget(char_count, prev_chars, errors, warnings)

    return {
        "ok": len(errors) == 0,
        "mode": "md",
        "char_count": char_count,
        "errors": errors,
        "warnings": warnings,
    }


def _read_input(path_arg: str) -> str:
    if path_arg == "-":
        return sys.stdin.read()
    return Path(path_arg).read_text(encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--xml", help="Feishu cell DocxXML file path (or '-' for stdin)")
    group.add_argument("--md", help="Markdown draft file path (or '-' for stdin)")
    parser.add_argument(
        "--prev-xml",
        help="Previous period Feishu cell XML file for structural fingerprint & budget check",
    )
    parser.add_argument(
        "--require-hr",
        action="store_true",
        help="Require at least one <hr/> module divider in XML mode",
    )
    parser.add_argument(
        "--prev-chars",
        type=int,
        default=None,
        help="Previous period visible character count for 0.8x-1.1x budget check",
    )
    parser.add_argument(
        "--allow-risk",
        action="store_true",
        help="Allow 1 whitelisted hard-blocker risk line (routine excuses still rejected)",
    )
    parser.add_argument(
        "--allow-plain",
        action="store_true",
        help="Markdown mode: allow plain text / text code block when user explicitly requested",
    )
    parser.add_argument(
        "--strip-footer",
        action="store_true",
        help="Markdown mode: only lint draft content before the first horizontal rule '---'",
    )
    parser.add_argument("--json", action="store_true", help="Print structured JSON output")
    args = parser.parse_args(argv)

    if args.xml is not None:
        xml_text = _read_input(args.xml)
        prev_xml = Path(args.prev_xml).read_text(encoding="utf-8") if args.prev_xml else None
        result = lint_xml(
            xml_text,
            prev_xml=prev_xml,
            require_hr=args.require_hr,
            prev_chars=args.prev_chars,
            allow_risk=args.allow_risk,
        )
    else:
        md_text = _read_input(args.md)
        result = lint_md(
            md_text,
            prev_chars=args.prev_chars,
            allow_risk=args.allow_risk,
            allow_plain=args.allow_plain,
            strip_footer=args.strip_footer,
        )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if result["ok"] else "FAIL"
        print(f"[{status}] mode={result['mode']} chars={result['char_count']}")
        for item in result["errors"]:
            print(f"  ERROR L{item['line']} [{item['code']}]: {item['message']}")
        for item in result["warnings"]:
            print(f"  WARN  L{item['line']} [{item['code']}]: {item['message']}")

    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
