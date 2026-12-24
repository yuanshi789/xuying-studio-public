"""Closed, byte-bound Gemini writer attachments shared by gateway and caller."""
from __future__ import annotations
import base64
import hashlib
import json
from attribution_attachment_contract import image_attachment_limit

MARKER = '\n<gemini_writer_request>\n'
END = '\n</gemini_writer_request>'
PROFILE = 'desktop-gemini-writer-v1'


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def bind_prompt(prompt, schema, video, images):
    if MARKER in prompt or END in prompt:
        raise ValueError('Duplicate writer request marker')
    binding = {'profile': PROFILE, 'schemaSHA256': digest(schema),
        'video': ({key: video[key] for key in ('episode', 'sha256', 'sizeBytes')} if video else None),
        'images': [{key: image[key] for key in ('sha256', 'sizeBytes', 'mimeType')} for image in images]}
    return prompt + MARKER + json.dumps(binding, ensure_ascii=False, separators=(',', ':')) + END





def writer_payload_valid(payload):
    """No truncation, guessed image data or unbound arbitrary multimodal part."""
    try:
        if set(payload) != {'contents', 'generationConfig'}:
            return False
        contents, config = payload['contents'], payload['generationConfig']
        if (len(contents) != 1 or set(contents[0]) != {'role', 'parts'} or contents[0]['role'] != 'user'
                or set(config) != {'responseMimeType', 'responseSchema'}
                or config['responseMimeType'] != 'application/json'):
            return False
        parts = contents[0]['parts']
        if not isinstance(parts, list) or not parts or set(parts[-1]) != {'text'}:
            return False
        text = parts[-1]['text']
        if not isinstance(text, str) or text.count(MARKER) != 1 or not text.endswith(END):
            return False
        binding = json.loads(text.split(MARKER)[1][:-len(END)])
        if (set(binding) != {'profile', 'schemaSHA256', 'video', 'images'}
                or binding['profile'] != PROFILE or binding['schemaSHA256'] != digest(config['responseSchema'])
                or not isinstance(binding['images'], list)
                or len(binding['images']) > image_attachment_limit(text, config['responseSchema'],
                    binding['video'], binding['images'], native_schema_format=True)):
            return False
        expected = []
        if binding['video'] is not None:
            video = binding['video']
            if (set(video) != {'episode', 'sha256', 'sizeBytes'} or type(video['episode']) is not int
                    or video['episode'] <= 0):
                return False
            expected.append(('video/mp4', video))
        expected.extend(('image/png', row) for row in binding['images'])
        if len(parts) != len(expected) + 1:
            return False
        for part, (mime, wanted) in zip(parts[:-1], expected):
            keys = {'inlineData', 'videoMetadata', 'mediaResolution'} if mime == 'video/mp4' else {'inlineData'}
            if set(part) != keys or set(part['inlineData']) != {'mimeType', 'data'} or part['inlineData']['mimeType'] != mime:
                return False
            if mime == 'video/mp4' and (part['videoMetadata'] != {'fps': 2}
                    or part['mediaResolution'] != {'level': 'MEDIA_RESOLUTION_HIGH'}):
                return False
            if mime == 'image/png' and (set(wanted) != {'sha256', 'sizeBytes', 'mimeType'} or wanted['mimeType'] != mime):
                return False
            raw = base64.b64decode(part['inlineData']['data'], validate=True)
            if (type(wanted['sizeBytes']) is not int or len(raw) != wanted['sizeBytes'] or not raw
                    or hashlib.sha256(raw).hexdigest() != wanted['sha256']):
                return False
            if mime == 'video/mp4' and raw[4:8] != b'ftyp':
                return False
            if mime == 'image/png' and not raw.startswith(b'\x89PNG\r\n\x1a\n'):
                return False
        return True
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False
