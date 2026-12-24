#!/usr/bin/python3
"""Offline Chinese ASR. Usage: /usr/bin/python3 tools/studio-transcribe.py audio.wav

Requires openai-whisper, torch, numpy, and faster-whisper's bundled Silero VAD
(onnxruntime). Only a complete, validated {"segments": [...]} goes to stdout.
"""

import argparse
import json
import math
import os
from pathlib import Path
import sys
import wave

RATE = 16000
MODEL = Path.home() / '.cache' / 'whisper' / 'small.pt'


def read_pcm(path):
    if not path.is_file() or not 44 < path.stat().st_size <= 20 * 1024 * 1024:
        raise ValueError('WAV 文件不存在、为空或超过 20 MiB')
    try:
        with wave.open(str(path), 'rb') as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(),
                    audio.getcomptype()) != (1, 2, RATE, 'NONE'):
                raise ValueError('需要 16 kHz 单声道 PCM16 WAV')
            frames = audio.getnframes()
            if not 0 < frames <= RATE * 600.1:
                raise ValueError('WAV 时长为空或超过单集 600 秒限制')
            data = audio.readframes(frames + 1)
            if len(data) != frames * 2:
                raise ValueError('WAV 数据与声明长度不符，音频可能已截断')
            return data
    except (wave.Error, EOFError) as exc:
        raise ValueError('无效的 PCM WAV 文件或文件头损坏') from exc


def transcribe(pcm):
    if not MODEL.is_file() or MODEL.stat().st_size == 0:
        raise FileNotFoundError(f'缺少本地 Whisper Small 模型：{MODEL}')
    # Only use the installed Silero ONNX asset and an absolute checkpoint path.
    # Passing a model name instead of a path would permit Whisper to download it.
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['HF_HUB_DISABLE_TELEMETRY'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    import numpy as np
    import whisper
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768.0
    speech = get_speech_timestamps(samples, VadOptions(min_silence_duration_ms=500))
    if not speech:
        return []
    model = whisper.load_model(str(MODEL), device='cpu')

    # Keep the original timeline. Join short pauses so ordinary dialogue does
    # not require a fresh 30-second Whisper window for every speaking turn.
    clips = []
    for region in speech:
        start, end = region['start'] / RATE, region['end'] / RATE
        if clips and start - clips[-1] <= 1.0:
            clips[-1] = end
        else:
            clips.extend((start, end))
    result = model.transcribe(
        samples, language='zh', task='transcribe', fp16=False, verbose=None,
        clip_timestamps=clips, word_timestamps=True, condition_on_previous_text=False,
        temperature=0.0, beam_size=5, no_speech_threshold=0.6,
        logprob_threshold=-1.0, compression_ratio_threshold=2.4,
    )
    segments = []
    duration = len(samples) / RATE
    for item in result['segments']:
        text = item['text'].strip()
        # Whisper can include placeholders for timestamp tokens with no words.
        if not text:
            continue
        start, end = round(float(item['start']), 3), round(float(item['end']), 3)
        if (not math.isfinite(start) or not math.isfinite(end)
                or not 0 <= start < end or start >= duration
                or (segments and start < segments[-1]['start'])):
            raise ValueError('Whisper 返回了无效、越界或乱序的语音时间戳')
        segments.append({'start': start, 'end': min(end, duration), 'text': text})
    for left, right in zip(clips[::2], clips[1::2]):
        if not any(s['start'] < right and s['end'] > left for s in segments):
            raise RuntimeError(f'{left:.2f}–{right:.2f} 秒检测到疑似人声，但未取得有效转写')
    return segments


def main():
    parser = argparse.ArgumentParser(description='使用本机 Whisper Small 离线转写中文对白')
    parser.add_argument('wav', type=Path, help='16 kHz 单声道 PCM16 WAV 路径')
    args = parser.parse_args()
    try:
        segments = transcribe(read_pcm(args.wav))
        payload = json.dumps({'segments': segments, 'text': ''.join(s['text'] for s in segments), 'language': 'zh'}, ensure_ascii=False, allow_nan=False,
                             separators=(',', ':')).encode('utf-8')
        if len(payload) + 1 > 2 * 1024 * 1024:
            raise ValueError('转写结果超过 2 MiB 限制')
        sys.stdout.buffer.write(payload + b'\n')
    except Exception as exc:
        message = f'本机语音转写失败（{type(exc).__name__}）：{exc}\n'
        sys.stderr.buffer.write(message.encode('utf-8', errors='replace'))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
