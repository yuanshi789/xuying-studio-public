"""Same-call order only: 500-word field first; keep every quality obligation.

This does not promise earlier visible tokens or shorter total model time.
"""
from copy import deepcopy
import validation as v
PROFILE = 'same-call-content-first-order-v1'
BODY_FIELDS = ('kind', 'episode', 'summary', 'synopsis', 'content', 'notes')
ORDER = ('kind', 'episode', 'content', 'synopsis', 'summary', 'notes')


def body_schema(base):
    if (list(base['properties']) != list(BODY_FIELDS)
            or base['required'] != list(BODY_FIELDS)
            or base.get('additionalProperties') is not False):
        raise v.InvalidOutput('closed original body field contract changed')
    result = deepcopy(base)
    result['properties'] = {key: deepcopy(base['properties'][key]) for key in ORDER}
    result['required'] = list(ORDER)
    return result


def body_prompt(original):
    marker = '\n模板正文原单元格：'
    if original.count(marker) != 1:
        raise v.InvalidOutput('single frozen source-context marker required')
    prefix, suffix = original.split(marker, 1)
    replacements = (
        ('按本阶段outputSchema一次返回summary、synopsis、content、notes。',
         '按本阶段outputSchema一次返回content、synopsis、summary、notes。'),
        ('净字数（Unicode字母数字各计1；标点空白不计）依次45-55、180-220、450-550。',
         '净字数（Unicode字母数字各计1；标点空白不计）：content450-550、synopsis180-220、summary45-55。'),
    )
    for old, new in replacements:
        if prefix.count(old) != 1:
            raise v.InvalidOutput('frozen body output order instruction changed')
        prefix = prefix.replace(old, new, 1)
    return prefix + marker + suffix
