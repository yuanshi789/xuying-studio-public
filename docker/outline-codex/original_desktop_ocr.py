"""Default-off precomputed dense OCR input; unchanged full fact release gate."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor, wait
import json
from threading import Event
import time

import desktop_ocr_source as source
import media_tools as media
from original_lean_author import LeanOriginalRuntime, LeanOriginalWorkflow
from run_store import RunCancelled, safe_diagnostic
import validation as v
from workflow import WorkflowBlocked


class DesktopOCRRuntime(LeanOriginalRuntime):
    # Wire remains the lean prose contract. Source attachment identity is a
    # separate profile in both durable content and usage bindings.

    def source_inputs(self, episodes):
        sources, images, details = [], [], {}
        for episode in episodes:
            overview = self.w.prepare_media(episode)
            video = next(row for row in self.w.manifest['videos'] if row['episode'] == episode)
            projected = self.w.desktop_sources[episode]
            images.append(overview['overview'])
            details[overview['overview']] = {'kind': 'overview', 'episode': episode}
            for frame in source.initial_frames(projected):
                images.append(frame['file'])
                details[frame['file']] = {'kind': 'frame', 'episode': episode, 'id': frame['evidenceId'],
                    'sha256': frame['sha256'], 'timeSeconds': frame['timeSeconds']}
            sources.append({**video, 'evidence': self.w.identity_evidence(episode),
                'coverage': self.w.media_coverage[episode],
                'denseOCRNavigation': self.w.navigation(episode)})
        return sources, images, details

    def author_instructions(self, remaining_frames):
        return super().author_instructions(remaining_frames) + '\n' + source.NOTICE

class DesktopOCRWorkflow(LeanOriginalWorkflow):
    AUTHOR_SESSION = 'original-desktop-ocr-author'
    SOURCE_FLAG = source.FLAG
    SOURCE_PROFILE = source.PROFILE
    PREPARATION_MODE = 'precomputed-source-index-import'
    OCR_SECONDS_INCLUDED = False
    TIMING_FIELD = 'importSeconds'
    RUNTIME_CLASS = DesktopOCRRuntime

    def source_declarations(self, request):
        return source.declarations(request)

    def project_source(self, video):
        return source.project(self.desktop_declarations[video['episode']], video,
                              self.source_root, self.run_dir, self.active)

    def source_coverage(self, episode):
        return {}

    def _prepare_source_and_audio(self, episode, video):
        # The caller owns workflow state. This worker owns only the existing
        # cancellable ASR subprocesses, and always joins before readiness.
        cancelled = Event()
        deadline = time.monotonic() + 180

        def check_audio():
            if cancelled.is_set():
                raise RunCancelled()
            if time.monotonic() > deadline:
                raise TimeoutError('完整音轨预取达到180秒预算，保留原图及定点转写路线')

        def prepare_audio():
            started = time.monotonic()
            try:
                result = media.prefetch_subtitles(self.manifest, episode, check_audio, asr_timeout=90)
                return result, round(time.monotonic() - started, 6), None
            except (ValueError, TimeoutError, OSError) as error:
                return None, round(time.monotonic() - started, 6), safe_diagnostic(error)

        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='desktop-audio') as executor:
            audio = executor.submit(prepare_audio) if video.get('hasAudio') else None
            try:
                source_started = time.monotonic()
                projected = self.project_source(video)
                overview = source.overview(projected, self.run_dir, self.active)
                source_seconds = round(time.monotonic() - source_started, 6)
                while audio is not None and not audio.done():
                    self.active()
                    wait([audio], timeout=.1)
                self.active()
                prepared, audio_seconds, error = audio.result() if audio is not None else (None, 0.0, None)
                return projected, overview, prepared, source_seconds, audio_seconds, error
            finally:
                # Future.cancel() cannot stop a running ffmpeg/HTTP child.
                # run_process observes this signal, terminates/reaps, and the
                # executor joins before this method succeeds or raises.
                cancelled.set()

    def __init__(self, context, client):
        declarations = self.source_declarations(context.request)
        if context.request.get(self.SOURCE_FLAG) is not True:
            raise ValueError('Desktop source profile must be explicitly enabled')
        super().__init__(context, client)
        self.desktop_declarations = declarations
        self.desktop_sources = {}
        self.binding = v.digest({'base': self.binding, self.SOURCE_FLAG: self.SOURCE_PROFILE})
        self.usage_key = 'usage-' + self.binding
        saved = self.ctx.load_checkpoint(self.usage_key)
        self.usage = saved if isinstance(saved, dict) else {'calls': 0, 'sequence': 0}
        self.content_binding = v.digest({'base': self.content_binding, self.SOURCE_FLAG: self.SOURCE_PROFILE})
        self.joint_runtime = self.RUNTIME_CLASS(self)

    def prepare_media(self, episode):
        if episode in self.media_ready:
            return self.media_ready[episode]
        self.active()
        started = time.monotonic()
        video = next(row for row in self.manifest['videos'] if row['episode'] == episode)
        try:
            projected, overview, prepared, source_seconds, audio_seconds, asr_error = self._prepare_source_and_audio(episode, video)
        except (ValueError, OSError, KeyError) as error:
            raise WorkflowBlocked('Dense OCR source import rejected: ' + str(error)) from error
        self.active()
        self.desktop_sources[episode] = projected
        if prepared is not None:
            with self._document_lock:
                for evidence in prepared['evidence']:
                    self.docs = [item for item in self.docs if item['file'] != evidence['file']] + [evidence]
        # Full audio windows processed is not full dialogue/fact verification.
        # OCR observations remain separate from genuine ASR subtitle records.
        asr_status = ('prefetch_completed' if prepared is not None else
                      'prefetch_incomplete' if video.get('hasAudio') else 'no_audio_stream')
        audio_coverage = ('full-audio-windows-processed-transcript-unverified' if prepared is not None else
                          'unknown-until-local-transcribe' if video.get('hasAudio') else 'no-audio-stream')
        self.media_coverage[episode] = {
            'profile': self.SOURCE_PROFILE, 'recognitionStatus': 'unverified-ocr',
            'sourceObservationCoverage': projected['coverage'],
            'sourceFrameCount': len(projected['frames']), 'asrStatus': asr_status,
            'audioCoverage': audio_coverage,
            'tailCoverageUncertain': prepared['coverage']['tailCoverageUncertain'] if prepared is not None else bool(video.get('hasAudio')),
            'asrCoverage': deepcopy(prepared['coverage']) if prepared is not None else None,
            'asrPrefetchSeconds': audio_seconds, 'asrPrefetchError': asr_error,
            'asrSecondsIncludedInDesktopTotal': True,
            'desktopTotalPreparationSeconds': round(time.monotonic() - started, 6),
            'preparationTimingOverlaps': True,
            'factCoverage': 'requires-full-independent-source-audit',
            'preparationMode': self.PREPARATION_MODE,
            self.TIMING_FIELD: source_seconds,
            'ocrPreparationSecondsIncludedHere': self.OCR_SECONDS_INCLUDED,
            'ocrPreparationMustBeAddedToEndToEndTiming': not self.OCR_SECONDS_INCLUDED,
            **self.source_coverage(episode)}
        self.name_evidence[episode] = []
        self.tail_evidence[episode] = {'status': 'sampled-visual-source-only', 'locations': []}
        self.media_ready[episode] = overview
        receipt = {'profile': self.SOURCE_PROFILE, 'binding': self.content_binding, 'episode': episode,
            'indexFileSHA256': projected['indexFileSHA256'], 'engineProfileId': projected['engineProfileId'],
            'originalSource': projected['originalSource'], 'frameCount': len(projected['frames']),
            'authorizedSource': projected['authorizedSource'], 'sourceLocationRemapping': projected['sourceLocationRemapping'],
            'canonicalFrameBinding': v.digest(projected['frames']),
            'navigationSHA256': v.digest(projected['navigation']), 'coverage': self.media_coverage[episode]}
        receipt['sha256'] = v.digest(receipt)
        self.ctx.checkpoint('desktop-source-' + v.digest({'binding': self.content_binding, 'episode': episode}), receipt)
        return overview

    def navigation(self, episode):
        self.prepare_media(episode)
        projected = self.desktop_sources[episode]
        return {key: deepcopy(projected[key]) for key in ('profile', 'recognitionStatus', 'notice',
            'indexFileSHA256', 'engineProfileId', 'episode', 'coverage', 'navigation')}

    def restore_pending_evidence(self, saved, episode):
        # Only same-runtime recovery exposes a verified previous source
        # directory. Cross-runtime text import has no historical evidence to
        # relocate; normal current author/review preparation owns its media.
        # Retain canonical PNG preparation before same-runtime relocation.
        if getattr(self.ctx, 'previous_run_dir', None) is not None:
            self.prepare_media(episode)
        return super().restore_pending_evidence(saved, episode)

    def source_navigation_prompt(self, episode):
        return '\n完整denseOCRNavigation（仅未核实导航，不可引用为事实）：' + json.dumps(
            self.navigation(episode), ensure_ascii=False)

    def identity_evidence(self, episode):
        self.prepare_media(episode)
        frames = [{key: frame[key] for key in ('kind', 'file', 'sha256', 'episode', 'timeSeconds', 'evidenceId')}
                  for frame in self.desktop_sources[episode]['frames']]
        # Only genuine local ASR files can appear here. OCR observations are
        # supplied separately and never registered as subtitle or source.
        return {'frames': frames, 'subtitles': self.subtitle_index(episode)}

    def factual_image_details(self, episode):
        # Dense observations are neither confirmed names nor ASR tail cues.
        # Explicit initial source-image metadata is supplied separately.
        return {}

    def review_attachment_index(self,episode,selected):
        return [{'image':1,'kind':'overview','episode':episode}]+[
            {'image':i+2,'kind':'frame','id':row['evidenceId'],'file':row['file'],
             'sha256':row['sha256'],'episode':episode,'timeSeconds':row['timeSeconds']}
            for i,row in enumerate(selected)]

    def body_review_initial_images(self, episode, images):
        self.prepare_media(episode)
        return [self.media_ready[episode]['overview']] + [
            row['file'] for row in source.initial_frames(self.desktop_sources[episode])]

    def body_review_image_instruction(self, episode):
        self.prepare_media(episode)
        count = len(source.initial_frames(self.desktop_sources[episode]))
        return (f'\n证据使用上限：本轮初始附图为overview与{count}张已登记原PNG，按本轮实际图片顺序核对。'
                '概览仅用于定位，原图用于核字；结合完整导航与已有字幕独立核对。'
                '对具体遗漏、姓名、主体、回忆或视觉因果疑点定点补证，最多4帧、最多1次转写，禁止逐段遍历本集全部画面。')

    def _ask_body_review(self, draft, round_number, prompt, contract, validator, *, session, images, client,
                         spelling_completion=False):
        episode = draft['episode']
        self.prepare_media(episode)
        if not spelling_completion:
            # The independent reviewer gets the complete OCR timeline and
            # all canonical raw frame pointers. Only this explicit small
            # initial set is attached; it may view any existing raw PNG to
            # investigate a concrete uncertainty under the unchanged tools.
            prompt += self.source_navigation_prompt(episode)
            coverage = self.media_coverage[episode]
            prompt += ('\n仍须独立核对完整本集、全部三档正文及七域sourceAudit，不能因未附全部原图就缩小主动查漏。'
                       '不把OCR冒充真实字幕或已核实的发话人；'
                       '对无字幕画面、低信心字形、声画归属和回忆转换等具体疑点，使用导航定位原PNG或局部转写。')
            prompt += '\n本集实际语音预取状态（覆盖诊断不是剧情证据）：' + json.dumps(coverage, ensure_ascii=False)
            if coverage['asrStatus'] == 'prefetch_completed':
                prompt += ('\n完整音轨已由程序预取；使用本轮直接提供的真实subtitle编号和原始段落定位对白，'
                           '不重复转写已覆盖段。ASR同音字不确认专名汉字、发话人、旁白或回忆归属；'
                           '这些疑点仍独立核对原PNG，空转写和片尾覆盖不确定不表示没有对白。')
            elif coverage['asrStatus'] == 'prefetch_incomplete':
                prompt += '\n完整音轨预取未完成，已有真实片段仍可定位；缺口保留未知，需要时用本会话定点转写，不据此猜剧情。'
        return super()._ask_body_review(draft, round_number, prompt, contract, validator,
            session=session, images=images, client=client, spelling_completion=spelling_completion)
