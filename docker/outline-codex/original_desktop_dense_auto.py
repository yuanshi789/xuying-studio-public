"""Default-off source automation; unchanged author/full review/core-last gate."""
import os
from pathlib import Path
import time

import desktop_dense_auto as auto
import desktop_dense_generated as generated
from original_desktop_ocr import DesktopOCRRuntime, DesktopOCRWorkflow
import validation as v


class AutoDesktopOCRWorkflow(DesktopOCRWorkflow):
    AUTHOR_SESSION = 'original-desktop-dense-auto-author'
    SOURCE_FLAG = auto.FLAG
    SOURCE_PROFILE = generated.PROFILE
    PREPARATION_MODE = 'automatic-server-dense-source'
    OCR_SECONDS_INCLUDED = True
    TIMING_FIELD = 'sourceTotalPreparationSeconds'
    RUNTIME_CLASS = DesktopOCRRuntime

    def source_declarations(self, request):
        if not auto.enabled(request):
            raise ValueError('Automatic dense source must be explicitly enabled')
        return {}

    def __init__(self,context,client):
        super().__init__(context,client)
        self.auto_root=Path(os.environ.get('DENSE_AUTO_ROOT','/runner-state/dense-auto'))
        # Only source/input is mounted into the sidecar. Templates, audit
        # notes and completed workbooks must never enter that mount.
        self.auto_source_root=Path(self.source_root)/'input'
        self.source_generation={}
        self.source_requests={}

    def record_source_request(self,request):
        self.source_requests[request['jobKey']]=request
        # Persist before enqueue. The manager, not only the model client,
        # must retain source-process ownership on stop and service restart.
        self.ctx.persist(denseAutoSourceRequests=list(self.source_requests.values()))

    def project_source(self,video):
        owner=v.digest([self.ctx.run_id,self.ctx.execution_id])
        started=time.monotonic()
        declaration=auto.prepare(self.auto_root,owner,video,self.auto_source_root,self.active,
                                 on_request=self.record_source_request)
        prepared=time.monotonic()
        projected=generated.project(declaration,video,self.auto_source_root,self.auto_root,self.run_dir,self.active)
        self.source_generation[video['episode']]={'sourceCoordinatorProfile':auto.PROFILE,
            'sourceBinding':declaration['sourceBinding'],'sourceWaitSeconds':round(prepared-started,6),
            'projectionSeconds':round(time.monotonic()-prepared,6),'automatic':True}
        return projected

    def source_coverage(self,episode):
        return self.source_generation[episode]
