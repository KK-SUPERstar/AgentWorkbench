"""纯函数双 Reviewer 门禁：证据冻结、结构化解析、确定性裁决。

这些测试不启动 Agent Harness、不访问数据库，也不替换旧群组接力；只约束
后续单 Worker + 双 Chat Reviewer 收敛方向的内核契约。
"""

from __future__ import annotations

import pytest

from agent_workbench.runtime.group_review import (
    GateStatus,
    ReviewPayloadError,
    ReviewVerdict,
    REVIEWER_A,
    REVIEWER_B,
    build_round_evidence,
    check_round_evidence,
    decide_reviews,
    parse_review_result,
)


def _payload(
    reviewer_id: str,
    verdict: str,
    findings: list[dict] | None = None,
    *,
    round_id: str = "round-3",
    summary: str = "",
) -> dict[str, object]:
    return {
        "round_id": round_id,
        "reviewer_id": reviewer_id,
        "verdict": verdict,
        "summary": summary,
        "findings": findings or [],
    }


def _reviewer(reviewer_id: str, verdict: ReviewVerdict, findings=None):
    result = parse_review_result(
        _payload(reviewer_id, verdict.value, findings or []),
        reviewer_id=reviewer_id,
        expected_round_id="round-3",
    )
    return result


def _evidence() -> object:
    return build_round_evidence(
        group_id="g1",
        task_id="t1",
        round_no=3,
        objective="修复登录事务边界",
        worker_reply="已补提交与回滚，并完成定向测试。",
        baseline_snapshot={"a.py": "old"},
        final_snapshot={"a.py": "new"},
        diff="@@ -1,2 +1,2 @@",
        changed_files=["src/a.py"],
        tool_records=[{"tool": "run_command", "status": "ok"}],
        test_results=[{"command": "pytest", "status": "passed", "summary": "2 passed"}],
        acceptance_criteria=["事务完整", "回归通过"],
        worker_session_id="s-worker",
        worker_turn_id="turn-1",
    )


def test_both_pass_completes_round():
    decision = decide_reviews(_reviewer(REVIEWER_A, ReviewVerdict.PASS), _reviewer(REVIEWER_B, ReviewVerdict.PASS))
    assert decision.status is GateStatus.COMPLETE
    assert decision.pass_count == 2
    assert decision.blocked_by == ()
    assert decision.findings == ()


@pytest.mark.parametrize(
    ("first_rework", "second_pass"),
    [(REVIEWER_A, REVIEWER_B), (REVIEWER_B, REVIEWER_A)],
)
def test_single_rework_returns_to_worker(first_rework: str, second_pass: str):
    findings = [{
        "severity": "P1",
        "file": "src/a.py",
        "line": 12,
        "reason": "事务边界不完整",
        "required_fix": "补充原子提交与回滚",
    }]
    results = {
        REVIEWER_A: _reviewer(REVIEWER_A, ReviewVerdict.REWORK, findings) if first_rework == REVIEWER_A else _reviewer(REVIEWER_A, ReviewVerdict.PASS),
        REVIEWER_B: _reviewer(REVIEWER_B, ReviewVerdict.REWORK, findings) if first_rework == REVIEWER_B else _reviewer(REVIEWER_B, ReviewVerdict.PASS),
    }
    decision = decide_reviews(results[REVIEWER_A], results[REVIEWER_B])
    assert decision.status is GateStatus.REWORK
    assert decision.blocked_by == (first_rework,)
    assert decision.pass_count == 1
    assert decision.findings[0].required_fix == "补充原子提交与回滚"
    assert second_pass not in decision.blocked_by


def test_both_rework_merge_and_deduplicate_findings():
    finding = {
        "severity": "P0",
        "file": "src/b.py",
        "line": 3,
        "reason": "权限未收敛",
        "required_fix": "拒绝写工具",
    }
    decision = decide_reviews(
        _reviewer(REVIEWER_A, ReviewVerdict.REWORK, [finding]),
        _reviewer(REVIEWER_B, ReviewVerdict.REWORK, [finding]),
    )
    assert decision.status is GateStatus.REWORK
    assert decision.blocked_by == (REVIEWER_A, REVIEWER_B)
    assert len(decision.findings) == 1


def test_missing_reviewer_blocks_release():
    decision = decide_reviews(_reviewer(REVIEWER_A, ReviewVerdict.PASS), None, errors={REVIEWER_B: "timeout"})
    assert decision.status is GateStatus.BLOCKED
    assert decision.blocked_by == (REVIEWER_B,)
    assert decision.pass_count == 1


def test_invalid_reviewer_payload_blocks_release():
    with pytest.raises(ReviewPayloadError, match="未知 verdict"):
        parse_review_result(_payload(REVIEWER_A, "MAYBE"), reviewer_id=REVIEWER_A, expected_round_id="round-3")


def test_round_mismatch_is_payload_error():
    with pytest.raises(ReviewPayloadError, match="轮次不匹配"):
        parse_review_result(
            _payload(REVIEWER_A, "PASS", round_id="round-2"),
            reviewer_id=REVIEWER_A,
            expected_round_id="round-3",
        )


def test_reviewer_identity_mismatch_is_payload_error():
    with pytest.raises(ReviewPayloadError, match="身份不匹配"):
        parse_review_result(_payload(REVIEWER_B, "PASS"), reviewer_id=REVIEWER_A, expected_round_id="round-3")


def test_pass_with_blocking_finding_is_contradictory_block():
    finding = {
        "severity": "P1",
        "file": "src/a.py",
        "reason": "存在未修复回归",
        "required_fix": "先补回归",
    }
    decision = decide_reviews(
        _reviewer(REVIEWER_A, ReviewVerdict.PASS, [finding]),
        _reviewer(REVIEWER_B, ReviewVerdict.PASS),
    )
    assert decision.status is GateStatus.BLOCKED
    assert decision.blocked_by == (REVIEWER_A,)
    assert decision.findings[0].severity == "P1"


def test_evidence_is_frozen_hashed_and_checked():
    evidence = _evidence()
    assert evidence.evidence_hash
    assert check_round_evidence(evidence) == ()

    incomplete = build_round_evidence(
        group_id="g1",
        task_id="t1",
        round_no=1,
        objective="",
        worker_reply="",
    )
    issues = check_round_evidence(incomplete)
    assert "缺少原始任务/验收目标" in issues
    assert "缺少 Worker 最终回复" in issues
    assert "缺少 Worker 执行轮次绑定" in issues
    assert "缺少结束快照" in issues


def test_evidence_hash_is_stable_for_same_input():
    first = _evidence()
    second = _evidence()
    assert first.evidence_hash == second.evidence_hash
    assert first.changed_files == ("src/a.py",)
