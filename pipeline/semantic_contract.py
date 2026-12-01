"""Shared input, vocabulary and evidence checks for versioned model decisions."""
import hashlib
import json
import re

ENGINE_VERSION = "1.17"
CONTRACT_VERSION = "evidence-v3"
EVENT_STATES = ("计划中", "进行中", "已发生", "原文未说明", "不适用")
INITIAL_BODY = 1100
RETRY_BODY = 12000


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def record_id(item):
    fields = ("src", "date", "url", "doi", "title", "body")
    return "row:" + digest([item.get(k) or "" for k in fields])


def passage(item, expanded=False):
    body = item.get("body") or ""
    shown = {"src": item["src"], "title": item["title"] if expanded else item["title"][:160],
             "body": body[:RETRY_BODY if expanded else INITIAL_BODY]}
    # Only expose the DOI indicator needed by the carrier rule, not the entire source URL.
    if item.get("doi") or re.search(r"\b10\.\d{4,9}/\S+|arXiv[:\s]*\d+|\bDOI\b|doi\.org",
                                    item.get("url") or "", re.I):
        shown["doi"] = item.get("doi") or "链接含 DOI/arXiv 线索"
    return shown


def domain_menu(domains, extensions, leaves):
    menu = {d["name"]: d["no"] for d in domains}
    menu.update({d["path"]: d["no"] for d in extensions})
    registered = set(menu.values())
    for leaf in leaves:
        menu[leaf["path"]] = leaf["target"] if leaf["target"] in registered else ""
    return menu


def validate(dec, shown, domains, types):
    """Return the first actionable error, or an empty string for a valid judgment."""
    if "status" in dec and dec["status"] != "ok":
        return "判定状态无效或证据不足"
    path, no, tid = (dec.get(k) for k in ("domain_path", "domain_no", "type_id"))
    if not isinstance(path, str) or path not in domains or domains[path] != no:
        return "领域路径和编号必须为菜单中的同一对值"
    if not isinstance(tid, str) or tid not in types or tid == "T25":
        return "请选择当前菜单内的实型"
    if shown["src"] == "literature" and tid != "T01":
        return "文献源的类型须为 T01"
    if dec.get("confidence") not in ("high", "medium", "low"):
        return "confidence 须为 high、medium 或 low"
    for key in ("reason", "event"):
        if not isinstance(dec.get(key), str) or not dec[key].strip():
            return key + " 须为非空文本"
    if dec.get("event_state") not in EVENT_STATES:
        return "请填写主事件的 event_state"
    for key, maximum in (("terms", 4), ("alternatives", 3)):
        values = dec.get(key)
        if not isinstance(values, list) or len(values) > maximum:
            return key + " 须为限长列表"
        for value in values:
            if not isinstance(value, str) or not value.strip():
                return key + " 含无效值"
            if key == "alternatives" and (value not in types or value == "T25"):
                return "备选类型须为菜单内实型"
            if key == "terms" and not any(value in shown[f] for f in ("title", "body")):
                return "terms 应摘自当前标题或正文"
    for key in ("domain_evidence", "event_evidence"):
        error = evidence_error(dec.get(key), shown)
        if error:
            return key + " " + error
    return ""


def evidence_error(evidence, shown):
    if not isinstance(evidence, dict) or evidence.get("field") not in ("title", "body"):
        return "须注明 title 或 body"
    quote = evidence.get("quote")
    if not isinstance(quote, str) or not quote.strip() or quote not in shown[evidence["field"]]:
        return "引文未在指定输入字段逐字匹配"
    return ""


# Evidence gates for source text. These patterns never select a news type or set a score.
_STAGE_ACTION = re.compile(r"商业化运营|商业运营|正式运营|投入运营|投运|投产|并网|建成|交付|量产|开工")
_POLICY_MODAL = re.compile(r"(?:应当|应随|应与|应同步|须同步|必须|要求同步|要求.{0,6}同步)[^，,。；;！？!?\n]{0,48}$")
_CONDITIONAL_AFTER = re.compile(r"^(?:以?后|之后)[^。；;！？!?\n]{0,36}?(?:可|将|有望|预计|能够)")
_PAST_ANCHOR = re.compile(r"(?:已(?:经|于)?|去年|上月|昨日|日前|此前已|\d{4}年\d{1,2}月(?:\d{1,2}日)?)(?:正式|顺利)?$")


def _stage_context_error(source, start, end, quote_start, quote_end, state, future_landed):
    action = source[start:end]
    left = max(0, start - 60)
    before = source[left:start]
    for marker in future_landed.finditer(source, left, min(len(source), end + 8)):
        verb_start, verb_end = marker.span("action")
        if start < verb_end and end > verb_start and not (
                quote_start <= marker.start() and quote_end >= marker.end() and state == "计划中"):
            return f"S-A05：动作「{action}」须保留原文「{marker.group()}」并标为计划中"
    if state not in ("已发生", "进行中"):
        return ""
    if (re.search(r"为(?:后续|今后)[^。；;！？!?\n]{0,40}$", before)
            and re.match(r"[^，。；;！？!?\n]{0,16}(?:奠定|打下).{0,4}基础", source[end:end + 30])):
        return f"原文仅为后续「{action}」作准备，请另引实际进度"
    if _POLICY_MODAL.search(before):
        return f"原文要求「{action}」，请另引该动作实际发生的证据"
    if (_CONDITIONAL_AFTER.search(source[end:end + 45]) and not _PAST_ANCHOR.search(before)):
        return f"「{action}后」描述条件，单凭该句无法确认动作已经发生"
    if re.search(r"(?:拟|计划|即将|预计|尚未|暂未|还未|并未|未能)$", before):
        return f"动作「{action}」有计划或否定限定，请复核其状态"
    return ""


def _check_action_quote(shown, ev, action, state, future_landed):
    quote = ev["quote"]
    if quote.count(action) != 1:
        return "请逐字引用动作并用上下文定位到唯一一次"
    source = shown[ev["field"]]
    for occurrence in re.finditer(re.escape(quote), source):
        start = occurrence.start() + quote.index(action)
        issue = _stage_context_error(source, start, start + len(action),
                                     *occurrence.span(), state, future_landed)
        if issue:
            return issue
    return ""


def validate_stages(dec, shown, future_landed):
    facts = dec.get("stage_facts", [])
    if not isinstance(facts, list):
        return "stage_facts 须为动作事实列表"
    # Even outside T08/T10, an asserted milestone must be supported by its own source clause.
    # A release/report ABOUT a plan may already have occurred independently of the milestone.
    main = dec["event"]
    reporting = re.search(r"(?:发布|公布|介绍|报道|解读|宣布|签署|更新|研究|预测).{0,14}(?:计划|通知|目标|安排|时间表|要求|研究|订单)$", main)
    if not reporting:
        for verb in dict.fromkeys(_STAGE_ACTION.findall(main)):
            issue = _check_action_quote(shown, dec["event_evidence"], verb, dec["event_state"], future_landed)
            if issue:
                return issue
    if not facts and dec["type_id"] not in ("T08", "T10"):
        return ""
    selected = False
    for fact in facts:
        error = evidence_error(fact, shown)
        if error:
            return "stage_facts " + error
        action, state = fact.get("action"), fact.get("state")
        quote = fact["quote"]
        if not isinstance(action, str) or not action.strip() or action not in quote:
            return "动作须逐字摘自该条事实的引文"
        if state not in EVENT_STATES:
            return "请标明每个项目动作自己的状态"
        issue = _check_action_quote(shown, fact, action, state, future_landed)
        if issue:
            return issue
        # A longer extracted phrase must not hide a qualified verb inside the fact.
        for verb in dict.fromkeys(_STAGE_ACTION.findall(action)):
            if verb != action:
                issue = _check_action_quote(shown, fact, verb, state, future_landed)
                if issue:
                    return issue
        if (action == dec["event"] and state == dec["event_state"]
                and all(fact[k] == dec["event_evidence"][k] for k in ("field", "quote"))):
            selected = True
    if not selected:
        return "主事件的动作、状态和引文须对应同一条 stage_facts"
    return ""
