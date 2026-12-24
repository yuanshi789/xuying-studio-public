"""Task admission capacity; local stage ledgers still decide allowed retries.

The desktop routes can spend up to four source requests and nine body/length
requests per episode. Existing bounded text recovery can add six requests.
The remaining thirteen slots per episode, plus sixty-four per task, provide
headroom for name groups, local evidence and final tables. Name group counts
depend on actual material: this is conservative capacity, not a promise that
every input completes. It does not authorize a new stage or retry.
"""
import re

PROFILE = 'stage-envelope-v2'
LEGACY_PROFILE = 'episode-scaled-v1'
MAX_EPISODES = 500
LEGACY_MAX_MODEL_CALLS = 120
MODEL_CALLS_PER_EPISODE = 32
MODEL_CALLS_TASK_RESERVE = 64
MAX_MODEL_CALLS = MODEL_CALLS_PER_EPISODE * MAX_EPISODES + MODEL_CALLS_TASK_RESERVE
UPGRADE_PROFILE = 'stage-envelope-runtime-upgrade-v1'
UPGRADE_FIELDS = frozenset({'profile', 'fromPolicy', 'toPolicy', 'sourceRunId',
    'sourceRevision', 'sourceInputFingerprint', 'sourceRuntimeFingerprint', 'sourceMaxModelCalls',
    'sourceModelCalls', 'sourceBudgetSeconds', 'targetRevision', 'targetRuntimeFingerprint',
    'targetMaxModelCalls', 'episodeCount'})


def model_call_limit(episode_count):
    if type(episode_count) is not int or not 1 <= episode_count <= MAX_EPISODES:
        raise ValueError('调用容量需要1至500集的有效清单')
    return max(LEGACY_MAX_MODEL_CALLS,
        episode_count * MODEL_CALLS_PER_EPISODE + MODEL_CALLS_TASK_RESERVE)


def validate_upgrade_proof(request):
    """Validate a declared migration; source state is authenticated by recovery.

    Ordinary requests need no proof. This declaration alone never authorizes
    replaying an exhausted/local/safety-terminal stage or authenticates source
    state: that requires the immutable source request and state at recovery.
    """
    if 'modelCallBudgetUpgrade' not in request:
        return
    proof = request['modelCallBudgetUpgrade']
    invalid = ValueError('自动调用预算升级证明与原运行、前驱或当前请求不一致')
    if not isinstance(proof, dict) or set(proof) != UPGRADE_FIELDS:
        raise invalid
    if (proof['profile'] != UPGRADE_PROFILE or proof['fromPolicy'] != LEGACY_PROFILE
            or proof['toPolicy'] != PROFILE):
        raise invalid
    bounds = {'sourceRevision': (0, 999_999), 'targetRevision': (1, 1_000_000),
        'sourceMaxModelCalls': (1, 500), 'sourceModelCalls': (0, 500),
        'sourceBudgetSeconds': (1, 86400), 'targetMaxModelCalls': (1, MAX_MODEL_CALLS),
        'episodeCount': (1, MAX_EPISODES)}
    if any(type(proof[key]) is not int or not low <= proof[key] <= high
            for key, (low, high) in bounds.items()):
        raise invalid
    for key, length in [('sourceRunId', 32), ('sourceInputFingerprint', 64),
            ('sourceRuntimeFingerprint', 64), ('targetRuntimeFingerprint', 64)]:
        if not isinstance(proof[key], str) or not re.fullmatch('[a-f0-9]{' + str(length) + '}', proof[key]):
            raise invalid
    data = request.get('input')
    if not isinstance(data, dict):
        raise invalid
    episodes = data.get('expectedEpisodes')
    if (not isinstance(episodes, list) or len(episodes) != proof['episodeCount']
            or any(type(episode) is not int or episode < 1 for episode in episodes)
            or len(set(episodes)) != len(episodes)):
        raise invalid
    count = proof['episodeCount']
    legacy_calls = 120 if count <= 20 else min(500, max(120, count * 5 + 40))
    legacy_seconds = 3600 if count <= 20 else min(86400, count * 900)
    if (proof['sourceMaxModelCalls'] != legacy_calls
            or proof['sourceModelCalls'] > proof['sourceMaxModelCalls']
            or proof['targetMaxModelCalls'] != model_call_limit(count)
            or proof['sourceBudgetSeconds'] != legacy_seconds
            or proof['sourceRevision'] + 1 != proof['targetRevision']
            or type(request.get('revision')) is not int or request['revision'] != proof['targetRevision']
            or type(request.get('maxModelCalls')) is not int or request['maxModelCalls'] != proof['targetMaxModelCalls']
            or type(request.get('budgetSeconds')) is not int or request['budgetSeconds'] != proof['sourceBudgetSeconds']
            or request.get('expectedRuntimeFingerprint') != proof['targetRuntimeFingerprint']
            or data.get('resumeFromRunId') != proof['sourceRunId']
            or data.get('previousInputFingerprint') != proof['sourceInputFingerprint']):
        raise invalid

