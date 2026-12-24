"""Default-off compact prompts; full source/citation/review gates retained."""
from pathlib import Path
from copy import deepcopy
from shlex import quote

import desktop_compact_prompt as compact
import author_png_preload as preload
from original_desktop_ocr import DesktopOCRRuntime
from focused_length_resume import FocusedLengthDesktopWorkflow
import validation as v


class CompactDesktopOCRRuntime(DesktopOCRRuntime):
    def materialize(self, record, decoded, *, replay=False):
        super().materialize(record, decoded, replay=replay)
        preload.snapshot(self.w, record, replay=replay)

    def source_inputs(self,episodes):
        sources,images,details=super().source_inputs(episodes)
        # The full canonical frame registry remains on disk and in evidence().
        # Every dense frame ID/time is already present in the OCR slot table.
        for row in sources:
            row['evidence']={key:value for key,value in row['evidence'].items() if key!='frames'}
            for key in ('path','sha256','sourceStat'):row.pop(key,None)
        for detail in details.values():detail.pop('sha256',None)
        return sources,images,details


class CompactDesktopOCRWorkflow(FocusedLengthDesktopWorkflow):
    # RPC source-batch scope stays the exact precomputed desktop author.
    # The distinct transport profile is bound into all durable cache keys.
    def __init__(self,context,client):
        if not compact.enabled(context.request):raise ValueError('Compact desktop prompt must be explicit')
        super().__init__(context,client)
        self.binding=v.digest({'base':self.binding,compact.FLAG:compact.PROFILE})
        self.usage_key='usage-'+self.binding
        saved=self.ctx.load_checkpoint(self.usage_key)
        self.usage=saved if isinstance(saved,dict) else {'calls':0,'sequence':0}
        self.content_binding=v.digest({'base':self.content_binding,compact.FLAG:compact.PROFILE})
        self.compact_indexes={}
        self.joint_runtime=CompactDesktopOCRRuntime(self)

    def prepare_media(self,episode):
        result=super().prepare_media(episode)
        if episode not in self.compact_indexes:
            index=compact.persist(self.desktop_sources[episode],self.run_dir,self.content_binding,self.active)
            index['resolveTool']=(f'python {quote(str(Path(compact.__file__).resolve()))} --context '
                f'{quote(str(self.run_dir / "media-context.json"))} --frame-id FRAME_ID')
            self.compact_indexes[episode]=index
        return result

    def navigation(self,episode):
        self.prepare_media(episode)
        return deepcopy(self.compact_indexes[episode])

    def body_review_initial_images(self, episode, images):
        initial = super().body_review_initial_images(episode, images)
        return preload.append_initial(self, episode, initial)

    def body_review_image_instruction(self, episode):
        original = super().body_review_image_instruction(episode)
        initial_count = len(super().body_review_initial_images(episode, [])) - 1
        actual_count = len(self.body_review_initial_images(episode, [])) - 1
        return original.replace(f'overview与{initial_count}张已登记原PNG',
            f'overview与{actual_count}张已登记原PNG', 1)

    def review_attachment_index(self,episode,selected):
        return [{'image':1,'kind':'overview','episode':episode}]+[
            {'image':i+2,'kind':'frame','id':row['evidenceId'],'episode':episode,'timeSeconds':row['timeSeconds']}
            for i,row in enumerate(selected)]

    def review_evidence_index(self,registry,episode):
        ids={slot[2] for slot in self.navigation(episode)['slots']}
        return [row for row in registry.index() if row['id'] not in ids]

    def review_frame_locations(self,frames,episode):
        ids={slot[2] for slot in self.navigation(episode)['slots']}
        return super().review_frame_locations([frame for frame in frames if frame['evidenceId'] not in ids],episode)
