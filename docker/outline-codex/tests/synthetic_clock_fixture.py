"""Test data only: reply in the clock format only when the sent schema asks it.

Legacy numeric requests, supplements, text writing and malformed shapes remain
unchanged. This helper is never imported by the application or runtimeSources.
"""
from copy import deepcopy
from decimal import Decimal
import json


def adapt_synthetic_native_response(response, request):
    payload = json.loads(request.data)
    schema = payload.get('generationConfig', {}).get('responseSchema', {})
    props = schema.get('properties', {}).get('scenes', {}).get('items', {}).get('properties', {})
    if not {'startClock', 'endClock'} <= set(props) or {'start', 'end'} & set(props):
        return response
    result = deepcopy(response)
    for candidate in result.get('candidates', []):
        for part in candidate.get('content', {}).get('parts', []):
            if part.get('thought') is True or not isinstance(part.get('text'), str):
                continue
            try:
                value = json.loads(part['text'])
            except (ValueError, TypeError):
                continue
            if not isinstance(value, dict):
                continue
            for group in ('scenes', 'uncertainties'):
                rows = value.get(group)
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    for field in ('start', 'end'):
                        if type(row.get(field)) not in (int, float) or field + 'Clock' in row:
                            continue
                        millis = int(Decimal(str(row.pop(field))) * 1000)
                        minute, rest = divmod(millis, 60000)
                        second, fraction = divmod(rest, 1000)
                        row[field + 'Clock'] = f'{minute:02d}:{second:02d}.{fraction:03d}'
            part['text'] = json.dumps(value, ensure_ascii=False)
    return result
