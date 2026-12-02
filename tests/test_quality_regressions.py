"""Regression cases for evidence adoption, identity and batch reporting."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from triage_engine import run
from triage_engine.cli import main
from triage_engine.io_rows import read_batch_dir
from triage_engine.llm import _runner, run_llm
from triage_engine.tests.test_semantic_contract import ENV, decision, rows


def test_domain_conflict_and_mixed_domain_positive():
    for title, expected in (("光伏器件研究", False), ("风电与光伏联合发电研究", True)):
        record = dict(rows()[1], title=title)

        def reply(env, system, message, timeout):
            req = json.loads(message)[0]
            dec = dict(decision(req), domain_path="风电", domain_no="D06")
            return json.dumps([dec])

        with TemporaryDirectory() as out, patch.object(_runner, "call_llm", side_effect=reply):
            got = run_llm([record], out, env=ENV, sleep=0, force_all=True)
            result = run([record], out, llm_decisions=got)["items"][0]
            assert result["llmJudged"] == expected
            if expected:
                assert result["domain"].startswith("D06")
            else:
                assert "光伏" in result["decisionReason"] and result["reviewFact"]
                with open(Path(out, "semantic_results.csv"), encoding="utf-8-sig", newline="") as f:
                    exported = next(csv.DictReader(f))
                assert exported["判定来源"] == "复核回退"
                assert exported["待核事实"] == result["reviewFact"]
                html = next(Path(out).glob("*.html")).read_text(encoding="utf-8")
                assert result["decisionReason"] in html and "esc(x.reviewFact" in html


def test_same_title_distinct_records_and_permuted_copies():
    news, paper = rows()
    paper = dict(paper, title=news["title"])
    richer = dict(news, url=news["url"] + "#copy", body=news["body"] + "新的工程进度。",
                  content_quality="full")
    other_paper = dict(paper, doi="10.1234/other")
    inputs = [news, paper, richer, other_paper]
    with TemporaryDirectory() as out:
        first = run(inputs, out)
        assert first == run(inputs[::-1], out)
        assert first["stats"]["records"] == 3 and first["stats"]["duplicates"] == 1
        published = next(x for x in first["items"] if x["src"] == "news-spider")
        assert published["url"] == richer["url"] and published["articleRefs"][0]["url"] == news["url"]


def test_legacy_replay_requires_opt_in():
    paper = rows()[1]
    old = {paper["doi"]: {"domain_path": "风电", "domain_no": "D06",
                         "type_id": "T09", "confidence": "high", "reason": "旧记录"}}
    with TemporaryDirectory() as out:
        current = run([paper], out, llm_decisions=old)["items"][0]
        replay = run([paper], out, llm_decisions=old, allow_legacy_decisions=True)["items"][0]
        assert current["typeId"] == "T01" and not current["llmJudged"]
        assert replay["typeId"] == "T09" and replay["decisionSource"] == "历史未核验，已采纳"


def test_batch_manifest_and_wechat_preview():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for directory in ("wechat", "literature"):
            (root / directory).mkdir()
        (root / "literature/news_with_abstract_2026-11-30.csv").write_text("title,pub_date\n", encoding="utf-8")
        (root / "wechat/2026-11-30.csv").write_text(
            "title,publish_time,clean_text,content_preview\n光伏项目,2026-11-30,   ,光伏电站正式投运。\n", encoding="utf-8")
        items, _ = read_batch_dir(tmp)
        assert items[0]["body"] == "光伏电站正式投运。" and items[0]["content_quality"] == "preview"
        assert main(["run", "--batch-dir", tmp, "--out", str(root / "out")]) == 0
        sources = json.loads((root / "out/semantic_results.json").read_text(encoding="utf-8"))["stats"]["inputSources"]
        assert sources["wechat"]["rows"] == 1 and sources["wechat"]["files"]
        assert sources["literature"]["status"] == "文件为空"
        assert sources["news-spider"]["status"] == "缺文件"


def test_conditional_ccus_fact_reaches_editor():
    row = dict(rows()[0], title="海上注碳增气技术示范项目陆地建设全面完工",
               body="项目陆地建设全面完工，转入海上安装阶段。投产后每年可在海底地层封存二氧化碳超100万吨。")

    def reply(env, system, message, timeout):
        req = json.loads(message)[0]
        ev = {"field": "body", "quote": "投产"}
        dec = dict(decision(req), type_id="T10", domain_no="D12", domain_path="CCUS", terms=[],
                   event="投产", event_state="已发生", event_evidence=ev,
                   stage_facts=[dict(ev, action="投产", state="已发生")])
        return json.dumps([dec])

    with TemporaryDirectory() as out, patch.object(_runner, "call_llm", side_effect=reply):
        got = run_llm([row], out, env=ENV, sleep=0)
        pure = run([row], out)["items"][0]
        actual = run([row], out, llm_decisions=got)["items"][0]
        assert actual["scoreBand"] == pure["scoreBand"]
        assert actual["decisionSource"] == "复核回退" and actual["reviewFact"] == "投产"
        assert "条件" in actual["decisionReason"]
        with open(Path(out, "semantic_results.csv"), encoding="utf-8-sig", newline="") as f:
            assert next(csv.DictReader(f))["待核事实"] == "投产"
