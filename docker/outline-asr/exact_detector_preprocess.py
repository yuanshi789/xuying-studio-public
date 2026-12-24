"""Bit-equivalent uint8 detector normalization for RapidOCR 1.4.4.

RapidOCR exposes no preprocessing factory option. Its 1.4.4 TextDetector calls
get_preprocess on every frame, so replacing preprocess_op alone has no effect.
This instance-local adapter reuses the initialized model and postprocessor,
subclasses that one internal factory, and retains the original resize/permute.
Upgrading RapidOCR requires revalidating this contract and the tensor proof.
"""

from importlib.metadata import version

import numpy as np
from rapidocr_onnxruntime.ch_ppocr_det import TextDetector
from rapidocr_onnxruntime.ch_ppocr_det.utils import DetPreProcess

SUPPORTED_RAPIDOCR_VERSION = "1.4.4"


class ExactUint8DetectorPreprocess:
    """Precompute the original float intermediates for every channel/value.

Normalization is elementwise; each uint8 channel has only 256 possible inputs.
The table uses the original expression and its final float32 cast, including
the float64 mean/std intermediates. No approximate arithmetic is substituted.
"""

    def __init__(self, original):
        if type(original) is not DetPreProcess:
            raise ValueError("Exact detector preprocessing requires RapidOCR 1.4.4 DetPreProcess")
        self.original = original
        values = np.repeat(np.arange(256, dtype=np.uint8)[:, None, None], 3, axis=2)
        self.table = original.normalize(values).astype(np.float32)[:, 0, :].copy()
        self.uniform = all(np.array_equal(self.table[:, 0].view(np.uint32),
                                          self.table[:, channel].view(np.uint32)) for channel in (1, 2))
        self.table.flags.writeable = False

    def __call__(self, image):
        if (not isinstance(image, np.ndarray) or image.dtype != np.uint8
                or image.ndim != 3 or image.shape[2] != 3
                or image.shape[0] == 0 or image.shape[1] == 0):
            raise ValueError("Exact detector preprocessing requires a nonempty uint8 BGR image")
        resized = self.original.resize(image)
        if resized is None:
            return None
        if self.uniform:
            normalized = self.table[:, 0][resized]
        else:
            normalized = np.empty(resized.shape, dtype=np.float32)
            for channel in range(3):
                normalized[:, :, channel] = self.table[:, channel][resized[:, :, channel]]
        # Keep the original copy order and strides as well as the float32 bits.
        return np.expand_dims(self.original.permute(normalized), axis=0).astype(np.float32)


class _ExactTextDetector(TextDetector):
    def __init__(self, original):
        if type(original) is not TextDetector:
            raise ValueError("Exact detector adapter requires an unmodified RapidOCR 1.4.4 TextDetector")
        # These are all TextDetector instance fields in the pinned release.
        # Reuse the existing model session; constructing another wastes memory
        # and could alter inference settings selected by the engine factory.
        self.limit_side_len = original.limit_side_len
        self.limit_type = original.limit_type
        self.mean = original.mean
        self.std = original.std
        self.preprocess_op = None
        self.postprocess_op = original.postprocess_op
        self.infer = original.infer

    def get_preprocess(self, max_wh):
        return ExactUint8DetectorPreprocess(super().get_preprocess(max_wh))


def use_exact_detector_preprocess(engine):
    """Install only on this engine, rejecting unknown dependency contracts."""
    installed = version("rapidocr-onnxruntime")
    if installed != SUPPORTED_RAPIDOCR_VERSION:
        raise ValueError(f"Exact detector preprocessing requires RapidOCR {SUPPORTED_RAPIDOCR_VERSION}; got {installed}")
    engine.text_det = _ExactTextDetector(engine.text_det)
    return engine
