"""Gemini transport for the current canonical replacement workflow.

Canonical source verification, mapping, complete compact audits, the bounded
repair and core-last delivery remain owned by ReplacementNativeWorkflow.
Only the actual model transport and its truthful call receipt differ.
"""
from copy import copy, deepcopy
import time
import uuid

import native_video_evidence as native
import validation as v
from effective_execution_config import (HEADER, gateway_configuration_header,
    observe_gateway_configuration, ConfigurationMismatch)
from native_gemini_video_transport import (NativeGeminiTextClient,
    native_transport_failure, wait_native_retry)
from replacement_native_workflow import ReplacementNativeWorkflow
from run_store import MAX_STAGE_TIMEOUT_SECONDS, RunnerError


def enabled(request):
    try:
        return native.desktop_gemini_replacement_enabled(request)
    except ValueError as error:
        raise RunnerError('INVALID_NATIVE_PROFILE', str(error), 422) from error


class GeminiReplacementNativeWorkflow(ReplacementNativeWorkflow):
    def __init__(self, context, client=None):
        if not enabled(context.request):
            raise RunnerError('INVALID_NATIVE_PROFILE', '任务未选择Gemini替换工作流', 422)
        super().__init__(context, client)
        self.prepared.update(model=self.request['model'],
            requestedEffort='provider_default', effectiveEffort='provider_default')

    def ask(self, role, prompt, schema, validator):
        deadline = min(self.ctx.deadline,
            time.monotonic() + self.request.get('stageTimeoutSeconds', 900),
            time.monotonic() + MAX_STAGE_TIMEOUT_SECONDS)
        for attempt in range(3):
            self.active()
            scope = copy(self.ctx)
            scope.client_scope = 'replacement-gemini-' + uuid.uuid4().hex[:16]
            owned = time.monotonic()
            client = NativeGeminiTextClient(scope, stage_deadline=deadline,
                check=self.active, max_calls=1)
            self.clients.append(client)
            self.ctx.manager.register_client(self.ctx.run_id, client)
            session = 'replacement-' + role + '-' + uuid.uuid4().hex[:10] + '-http-' + str(attempt)
            try:
                try:
                    raw = client.ask(prompt, output_schema=schema, session=session,
                        timeout_seconds=max(.001, deadline - time.monotonic()))
                finally:
                    if not client.close() or not client.is_quiescent():
                        raise RunnerError('RPC_NOT_QUIESCENT', '替换Gemini连接未静止', 503)
            except RunnerError as error:
                saved = scope.session(session)
                disposition = native_transport_failure(error, saved)
                if attempt < 2 and disposition['retryableTransport'] and time.monotonic() < deadline:
                    self.progress['transportRetryCount'] += 1
                    self.ctx.persist(pipelineProgress=deepcopy(self.progress))
                    wait_native_retry(self.ctx, deadline, attempt, disposition, self.active)
                    continue
                raise
            saved = scope.session(session)
            native_receipt = saved.get('nativeTextReceipt', {})
            diagnostic = saved.get('responseDiagnostics', {})
            if (saved.get('status') != 'completed' or saved.get('httpRequests') != 1
                    or saved.get('httpRequestBodySent') is not True
                    or saved.get('transport') != 'gemini-native-text'
                    or diagnostic.get('nativeSTOPObserved') is not True
                    or diagnostic.get('completedResponseParsed') is not True
                    or saved.get('quiescent') is not True
                    or saved.get('executionId') != self.ctx.execution_id
                    or saved.get('result') != raw
                    or native_receipt.get('model') != self.request['model']
                    or native_receipt.get('effort') != 'provider_default'
                    or native_receipt.get('status') != 'completed'
                    or native_receipt.get('finishReason') != 'STOP'
                    or native_receipt.get('candidateCount') != 1
                    or native_receipt.get('resultSHA256') != v.digest(raw)):
                raise RunnerError('INVALID_NATIVE_COMPLETION', '替换Gemini输出缺自然完成调用收据', 502)
            observed = diagnostic.get('gatewayConfiguration')
            try:
                observe_gateway_configuration({HEADER: gateway_configuration_header({key: value
                    for key, value in (observed or {}).items() if key not in
                    ('gatewayConfigurationObserved', 'providerExecutionVerified')})}, self.request, video=False)
            except ConfigurationMismatch:
                raise RunnerError('CONFIGURATION_MISMATCH', '替换Gemini缺冻结网关实际模型与强度收据', 409) from None
            answer = validator(raw)
            self.call_sequence += 1
            receipt = {'role': role, 'callId': saved['attemptId'], 'session': session,
                'executionId': saved['executionId'], 'requestHash': saved['requestHash'],
                'resultSha256': v.digest(raw), 'durationSeconds': saved['durationSeconds'],
                'validatedResultSha256': v.digest(answer), 'callSequence': self.call_sequence,
                'ownedStageSeconds': round(time.monotonic() - owned, 6),
                'model': self.request['model'], 'requestedEffort': 'provider_default',
                'effectiveEffort': 'provider_default', 'finishReason': 'STOP',
                'completedResponseParsed': True, 'transport': 'gemini-native-text',
                'httpRequests': 1, 'quiescent': True,
                'nativeTextReceiptSha256': v.digest(native_receipt),
                'gatewayConfiguration': observed}
            return answer, receipt
        raise RunnerError('MODEL_ERROR', '替换Gemini预算用完', 502)

    def run(self):
        result = super().run()
        receipt = result.get('receipt')
        if isinstance(receipt, dict):
            receipt.update(actualEngine='gemini-native',
                nativeWorkflowProfile=self.request['nativeWorkflowProfile'],
                model=self.request['model'], effort='provider_default')
            if result.get('status') == 'completed':
                # Replace only this run's just-produced delivery checkpoint.
                # Historical input/workbook/state records stay untouched.
                self.ctx.checkpoint('replacement-native-delivery',
                    {'result': result['result'], 'receipt': receipt})
        return result


def run_gemini_replacement_desktop_workflow(context, client=None):
    # Preserve the dispatch name introduced with the closed replacement
    # profiles; execution uses canonical replacement rather than DesktopWorkflow.
    return GeminiReplacementNativeWorkflow(context, client).run()
