"""Explicit test-only v1 route adapter; no source or assertion is rewritten.

19 tests retain the old v1 wire contract. Four other tests need only a v1
fixture; their later admission/replay checks still call the new real route.
Every other test, including adaptive tests, runs without this adapter.
"""
from contextlib import contextmanager
import importlib
import unittest
from unittest.mock import patch


_V1_REASONS = {
    'test_success_only_patches_original_spans_and_authenticates_receipt': '验证旧v1响应结构、逐位置修改及原生回执。',
    'test_same_run_replay_has_zero_new_http': '验证旧v1账本同run重放不重复请求。',
    'test_json_ancestor_replay_has_zero_new_http': '验证旧v1账本跨run JSON重放与owner。',
    'test_completed_reservation_crash_reconciles_without_http': '验证旧v1已完成保留槽中断恢复。',
    'test_unknown_reservation_never_reissues': '验证旧v1未知保留槽不得重发。',
    'test_two_semantic_failures_never_commit_and_persist_budget': '验证旧v1两次语义调用的原预算；不代表新v2恢复策略。',
    'test_video_transport_failure_retries_same_round': '验证旧v1视频传输失败的原请求次数与记录格式。',
    'test_text_transport_failure_retries_same_round': '验证旧v1盲核传输失败的原请求次数与记录格式。',
    'test_tampered_prompt_rejected_without_http': '验证旧v1请求prompt不得修改。',
    'test_tampered_frame_rejected_without_http': '验证旧v1原图字节不得修改。',
    'test_tampered_result_rejected_without_http': '验证旧v1响应不得修改。',
    'test_tampered_source_rejected_without_http': '验证旧v1来源观察不得修改。',
    'test_tampered_plan_rejected_without_http': '验证旧v1原预算不可重写。',
    'test_tampered_original_notes_rejected_without_http': '验证旧v1正文备注绑定。',
    'test_safety_failure_never_retries': '验证旧v1安全拒绝不自动重发。',
    'test_stop_never_opens_http': '验证旧v1停止状态不发送请求。',
    'test_initial_supported_name_stays_preloaded_without_duplicate_pixel': '验证旧v1 initialTextKeys、verificationKeys及预载语义。',
    'test_independent_names_share_one_concurrent_pixel_request': '验证旧v1多个姓名共享盲核请求。',
    'test_crash_after_completed_native_before_marker_never_repeats_http': '验证旧v1 HTTP完成而marker未写的崩溃窗口。',
}
ROUTE_REASONS = {
    'test_name_assertion_runtime.NameAssertionRuntimeTests.' + name: reason
    for name, reason in _V1_REASONS.items()
}
FIXTURE_REASONS = {
    'test_name_source_replay.SourceReplayNativeTests.test_forged_old_error_cannot_authorize_repeat_after_original_success':
        '仅构建旧v1成功账本；伪造错误之后的no_http仍使用新入口。',
    'test_name_source_replay.SourceReplayNativeTests.test_new_retry_inherits_authenticated_prior_citation_text':
        '仅构建旧v1两轮引文预载账本；同run/跨run重放仍使用新入口。',
    'test_name_source_replay.SourceReplayNativeTests.test_new_request_text_policy_cannot_be_removed_or_forged':
        '仅构建旧v1两轮引文预载账本；篡改policy后的admission仍使用新入口。',
    'test_committed_proof_admission.CommittedProofAdmission.test_removed_committed_citation_proof_is_rejected_before_new_http':
        '仅构建旧v1已提交fixture；受损commit阻止新HTTP的断言仍使用新入口。',
}
REASONS = {**ROUTE_REASONS, **FIXTURE_REASONS}
ADAPTED_TEST_IDS = sorted(REASONS)


@contextmanager
def _route():
    runtime = importlib.import_module('desktop_name_assertion_runtime')

    def legacy_v1_entry(flow):
        # Frozen baseline-candidate/desktop_name_assertion_runtime.py:593-611
        # orchestration, using the candidate's retained v1 target and shared
        # authentication. Keep original stop-on-unresolved behavior as well as
        # the v1 wire; do not translate errors or change baseline assertions.
        if (flow.kind != 'original' or flow.request.get('actualEngine') != 'gemini-native'
                or not flow.request.get('originalNativeAllGemini')):
            return
        plan = runtime._load(flow, runtime._history(flow))
        flow._name_assertion_ledger_lock = runtime.threading.RLock()
        flow._name_assertion_pixel_locks = {}
        if plan.get('status') == 'committed':
            from desktop_name_assertion_commit import validate_commit
            validate_commit(flow, plan)
        supported = runtime._check_sources(flow, plan)
        outcomes = {}
        for group in runtime._pending_groups(plan):
            outcomes[group['targetEpisode']] = runtime._legacy_resolve_target(flow, plan, group, supported)
        from desktop_name_assertion_commit import commit
        commit(flow, plan, outcomes)

    with patch.object(runtime, 'resolve_name_assertions', legacy_v1_entry):
        yield


@contextmanager
def _fixture_only(test_id):
    if test_id.startswith('test_committed_proof_admission.'):
        fixture = importlib.import_module('test_name_assertion_runtime').NameAssertionRuntimeTests
    else:
        fixture = importlib.import_module('test_name_source_replay').SourceReplayNativeTests
    original = fixture.resolve

    def resolve(instance, *args, **kwargs):
        with _route():
            return original(instance, *args, **kwargs)

    with patch.object(fixture, 'resolve', resolve):
        yield


class _AdaptedCase(unittest.TestSuite):
    def __init__(self, test):
        super().__init__([test])
        self.test_id = test.id()

    def run(self, result, debug=False):
        context = _route() if self.test_id in ROUTE_REASONS else _fixture_only(self.test_id)
        with context:
            return super().run(result, debug)


def _leaves(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _leaves(item)
        else:
            yield item


def adapt_suite(suite):
    """Return a serial suite with only the declared, exact test IDs adapted."""
    leaves = list(_leaves(suite))
    seen = [test.id() for test in leaves]
    missing = set(ADAPTED_TEST_IDS) - set(seen)
    duplicates = [test_id for test_id in ADAPTED_TEST_IDS if seen.count(test_id) > 1]
    if missing or duplicates:
        raise AssertionError('Legacy adapter scope missing or duplicated: '
                             + repr({'missing': sorted(missing), 'duplicates': duplicates}))
    return unittest.TestSuite(_AdaptedCase(test) if test.id() in REASONS else test for test in leaves)


def report():
    return {'adaptedTestIds': ADAPTED_TEST_IDS, 'reasons': REASONS,
            'legacyRouteTestCount': len(ROUTE_REASONS),
            'legacyFixtureOnlyTestCount': len(FIXTURE_REASONS),
            'baselineSourceAndAssertionsModified': False,
            'allOtherTestsUseRealEntry': True}
